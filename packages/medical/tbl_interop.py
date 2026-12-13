"""Safe interoperability helpers for the optional TranslateBooksWithLLMs engine.

This module does not install, import, or execute the AGPL-3.0 upstream app.
It only creates a reviewed glossary interchange file and a CLI argument list.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/_-]{0,127}$")

_ALLOWED_CATEGORIES = {
    "anatomy", "orthopedics", "pharmacology", "pathology", "diagnosis",
    "procedure", "imaging", "surgery", "general_medical", "other",
}
_DOSE_OR_NUMBER_RE = re.compile(
    r"(?<!\w)\d+(?:[.,٫٬]\d+)?\s*(?:mg|mcg|µg|μg|g|kg|ml|l|iu|unit|units|mm|cm|mEq|mmol|mol|mOsm|mmHg|bpm|%|"
    r"hr|hrs|h|hours?|days?|weeks?|times?|tablets?|capsules?|drops?|ampoules?|vials?|puffs?|"
    r"ملغ|مغ|ميكروغرام|غرام|غ|كغ|مل|لتر|وحدة|وحدات|مكغ|ساعة|ساعات|يوم|أيام|اسبوع|أسبوع|"
    r"أسابيع|مرة|مرات|قرص|أقراص|كبسولة|كبسولات|قطرة|قطرات|أمبولة|أمبولات)(?!\w)"
    r"|(?<!\w)q\d+(?:h|hr|hrs)(?!\w)"
    r"|(?<!\w)(?:once|twice|thrice)\s+(?:daily|a\s+day|per\s+day|weekly|a\s+week)(?!\w)"
    r"|(?<!\w)every\s+other\s+day(?!\w)"
    r"|(?<!\w)(?:q\.?d\.?|b\.?i\.?d\.?|t\.?i\.?d\.?|q\.?i\.?d\.?|q\.?h\.?s\.?|q\.?o\.?d\.?|p\.?r\.?n\.?)(?!\w)"
    r"|(?<!\w)(?:مرة|مرتين|ثلاث\s+مرات)\s*(?:يومياً|يوميا|في\s+اليوم|أسبوعياً|اسبوعياً)(?!\w)",
    re.IGNORECASE,
)
_PHONE_RE = re.compile(r"(?<!\w)(?:\+\s*[0-9٠-٩][0-9٠-٩\s().-]{7,}[0-9٠-٩])(?!\w)")
_CONTACT_RE = re.compile(
    r"(?:[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}|https?://|www\.)",
    re.IGNORECASE,
)
_NEGATION_RE = re.compile(
    r"\b(?:no|not|without|denies?|negative\s+for|absence\s+of|free\s+of|lack\s+of|"
    r"rule\s+out|not\s+detected|not\s+seen)\b|"
    r"(?<!\w)(?:لا|لم|لن|ليس|ليست|غير|بدون|دون|سلبي|سلبية|ينفي|تنفي|ينكر|تنكر|"
    r"عدم\s+وجود|انتفاء|خالي\s+من)(?!\w)",
    re.IGNORECASE,
)


class GlossaryValidationError(ValueError):
    """Raised when a glossary cannot safely be exported."""


def _is_approved(row: Mapping[str, Any]) -> bool:
    validation = row.get("validation")
    return (
        row.get("status") == "trusted"
        and row.get("evidence_type") == "explicit_translation"
        and isinstance(validation, Mapping)
        and validation.get("human_validated") is True
        and validation.get("semantic_validated") is True
        and isinstance(row.get("source_term"), str)
        and bool(row["source_term"].strip())
        and isinstance(row.get("target_term"), str)
        and bool(row["target_term"].strip())
    )


def _validate_term(source: str, target: str, category: str) -> tuple[str, str, str]:
    source, target, category = source.strip(), target.strip(), category.strip().lower()
    if not source or not target:
        raise GlossaryValidationError("Glossary terms must have non-empty source and target.")
    if len(source) > 200 or len(target) > 200:
        raise GlossaryValidationError("Glossary terms are limited to 200 characters.")
    if any(ord(ch) < 32 for ch in source + target):
        raise GlossaryValidationError("Control characters are not allowed in glossary terms.")
    if (_CONTACT_RE.search(source) or _CONTACT_RE.search(target)
            or _PHONE_RE.search(source) or _PHONE_RE.search(target)):
        raise GlossaryValidationError("Contact details and URLs are not valid medical glossary terms.")
    if _DOSE_OR_NUMBER_RE.search(source) or _DOSE_OR_NUMBER_RE.search(target):
        raise GlossaryValidationError("Numeric dose/unit expressions are blocked from glossary export.")
    if _NEGATION_RE.search(source) or _NEGATION_RE.search(target):
        raise GlossaryValidationError("Negation terms must not be injected as glossary replacements.")
    if category not in _ALLOWED_CATEGORIES:
        category = "other"
    return source, target, category


def build_tbl_glossary(
    rows: Iterable[Mapping[str, Any]],
    *,
    name: str = "Omni Medical EN-AR",
    source_lang: str = "English",
    target_lang: str = "Arabic",
) -> tuple[dict[str, Any], dict[str, int]]:
    """Build TBL's documented JSON glossary shape from approved term records.

    Unreviewed/candidate/legacy rows are skipped. Conflicting approved pairs
    block the whole export; no last-write-wins behavior is permitted.
    """
    if not name.strip() or not source_lang.strip() or not target_lang.strip():
        raise GlossaryValidationError("Glossary name and language labels are required.")

    approved: dict[str, dict[str, Any]] = {}
    stats = {"rows_read": 0, "approved": 0, "skipped_unapproved": 0, "duplicates": 0}
    for row in rows:
        stats["rows_read"] += 1
        if not isinstance(row, Mapping) or not _is_approved(row):
            stats["skipped_unapproved"] += 1
            continue

        source, target, category = _validate_term(
            row["source_term"], row["target_term"], str(row.get("category") or "other")
        )
        key = source.casefold()
        previous = approved.get(key)
        if previous is not None:
            if previous["target"] != target:
                raise GlossaryValidationError(
                    f"Conflicting approved translations for source term {source!r}; "
                    "resolve the conflict before export."
                )
            stats["duplicates"] += 1
            continue

        approved[key] = {"source": source, "target": target, "category": category}
        stats["approved"] += 1

    terms = [approved[key] for key in sorted(approved)]
    return {
        "name": name.strip(),
        "source_lang": source_lang.strip(),
        "target_lang": target_lang.strip(),
        "terms": terms,
    }, stats


def write_tbl_glossary(payload: Mapping[str, Any], output: Path) -> None:
    """Create a glossary without overwriting an existing file."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def build_tbl_cli_args(
    *,
    input_path: Path,
    output_path: Path,
    glossary_path: Path,
    model: str,
    provider: str = "ollama",
    source_lang: str = "English",
    target_lang: str = "Arabic",
) -> list[str]:
    """Return a reviewable CLI argument vector; never executes a process or key."""
    if provider != "ollama":
        raise GlossaryValidationError(
            "Only the local Ollama provider is allowed by the default medical workflow. "
            "Cloud providers require a separate explicit data-transfer decision."
        )
    for label, path in (("input", input_path), ("glossary", glossary_path)):
        if not path.is_file():
            raise FileNotFoundError(f"{label} file does not exist: {path}")
    if output_path.exists():
        raise FileExistsError(f"Refusing to overwrite output: {output_path}")
    if not isinstance(model, str) or ".." in model or not _MODEL_ID_RE.fullmatch(model):
        raise GlossaryValidationError("A valid explicit local model identifier is required.")
    for label, language in (("source", source_lang), ("target", target_lang)):
        if (not isinstance(language, str) or not language.strip() or language.startswith("-")
                or any(ord(ch) < 32 for ch in language)):
            raise GlossaryValidationError(f"Invalid {label} language label.")
    return [
        "python", "translate.py",
        "-i", str(input_path.resolve()),
        "-o", str(output_path.resolve()),
        "-sl", source_lang,
        "-tl", target_lang,
        "--provider", "ollama",
        "-m", model,
        "--glossary", str(glossary_path.resolve()),
    ]



def build_tbl_resume_args(resume_id: str) -> list[str]:
    """Return TBL's documented resume command without executing it."""
    if not isinstance(resume_id, str) or not re.fullmatch(r"cli_[A-Za-z0-9_-]{1,64}", resume_id):
        raise GlossaryValidationError("Invalid TBL resume job identifier.")
    return ["python", "translate.py", "--resume", resume_id]

def _load_rows(path: Path) -> Sequence[Mapping[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("terms", data) if isinstance(data, dict) else data
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise GlossaryValidationError("Input must be a JSON array or an object containing a terms array.")
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="Local JSON file of reviewed term records")
    parser.add_argument("--output", required=True, type=Path, help="New TBL glossary JSON path")
    parser.add_argument("--name", default="Omni Medical EN-AR")
    parser.add_argument("--source-lang", default="English")
    parser.add_argument("--target-lang", default="Arabic")
    args = parser.parse_args(argv)
    try:
        payload, stats = build_tbl_glossary(
            _load_rows(args.input), name=args.name,
            source_lang=args.source_lang, target_lang=args.target_lang,
        )
        if not payload["terms"]:
            raise GlossaryValidationError("No terms passed the medical approval gate; no file written.")
        write_tbl_glossary(payload, args.output)
    except (OSError, json.JSONDecodeError, GlossaryValidationError) as exc:
        print(f"TBL glossary export blocked: {exc}", file=sys.stderr)
        return 2
    print(
        f"Exported {len(payload['terms'])} approved terms; "
        f"skipped {stats['skipped_unapproved']} unapproved rows; "
        f"duplicates {stats['duplicates']}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
