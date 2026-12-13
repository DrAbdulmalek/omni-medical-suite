"""Prepare safe medical context for a separately installed TBL book job.

Approved terminology is exported to the TBL glossary. Exact TM/dictionary
matches remain separate review candidates and are never injected automatically.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any, Iterable, Mapping

from packages.medical.tbl_interop import (
    GlossaryValidationError, build_tbl_cli_args, build_tbl_glossary, write_tbl_glossary,
)
from packages.medical.tbl_medical_context import (
    collect_exact_review_candidates,
    import_tbl_glossary_as_review_candidates,
)
from packages.medical.translation_memory import ExactTranslationMemory
from packages.medical.dictionary_router import SpecialtyDictionaryRouter


_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/_-]{0,127}$")


@dataclass(frozen=True)
class TBLBookContext:
    cli_args: tuple[str, ...]
    glossary_stats: Mapping[str, int]
    review_candidates: tuple[Mapping[str, Any], ...]
    specialty: str
    approval_required: bool = True


def _merge_review_candidates(*groups: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    targets_by_source: dict[str, set[str]] = {}
    for group in groups:
        for candidate in group:
            if (candidate.get("status") != "candidate"
                    or candidate.get("export_eligible") is not False
                    or candidate.get("validation") != {
                        "human_validated": False, "semantic_validated": False
                    }):
                raise GlossaryValidationError("Review queue accepts untrusted candidates only.")
            source = candidate.get("source_term")
            target = candidate.get("target_term")
            if not isinstance(source, str) or not isinstance(target, str):
                raise GlossaryValidationError("Review candidate source and target must be text.")
            key = (source.casefold(), target)
            targets_by_source.setdefault(source.casefold(), set()).add(target)
            existing = merged.get(key)
            if existing is None:
                existing = dict(candidate)
                existing["provenance"] = list(candidate.get("provenance", []))
                existing["evidence_types"] = [str(candidate.get("evidence_type", "unknown"))]
                merged[key] = existing
            else:
                for item in candidate.get("provenance", []):
                    if item not in existing["provenance"]:
                        existing["provenance"].append(item)
                evidence_type = str(candidate.get("evidence_type", "unknown"))
                if evidence_type not in existing["evidence_types"]:
                    existing["evidence_types"].append(evidence_type)
                    existing["evidence_types"].sort()
                    existing["evidence_type"] = "mixed_review_candidate"
    for (source_key, _target), record in merged.items():
        targets = sorted(targets_by_source[source_key])
        if len(targets) > 1:
            record["conflict"] = True
            record["conflicting_targets"] = targets
        else:
            record["conflict"] = bool(record.get("conflict", False))
    return [merged[key] for key in sorted(merged)]


def prepare_tbl_book_context(
    *,
    input_path: Path,
    output_path: Path,
    glossary_path: Path,
    model: str,
    approved_glossary_rows: Iterable[Mapping[str, Any]],
    terminology_phrases: Iterable[str],
    approved_to_create_glossary: bool = False,
    specialty: str = "general_medical",
    translation_memory: ExactTranslationMemory | None = None,
    dictionary_router: SpecialtyDictionaryRouter | None = None,
    imported_tbl_glossary_path: Path | None = None,
) -> TBLBookContext:
    """Build trusted glossary + separate review queue; never executes TBL."""
    if approved_to_create_glossary is not True:
        raise PermissionError("Explicit approval is required to create the local TBL glossary.")
    if not input_path.is_file():
        raise FileNotFoundError(f"Book input does not exist: {input_path}")
    if not isinstance(model, str) or ".." in model or not _MODEL_ID_RE.fullmatch(model):
        raise GlossaryValidationError("A valid explicit local model identifier is required.")
    if output_path.exists():
        raise FileExistsError(f"Refusing to overwrite translated book: {output_path}")
    if glossary_path.exists():
        raise FileExistsError(f"Refusing to overwrite glossary: {glossary_path}")
    if output_path.resolve() == glossary_path.resolve():
        raise GlossaryValidationError("Glossary and translated output paths must be different.")
    router = dictionary_router if dictionary_router is not None else SpecialtyDictionaryRouter(specialty)
    tm = translation_memory if translation_memory is not None else ExactTranslationMemory.from_specialty(specialty)
    tm_candidates = collect_exact_review_candidates(
        terminology_phrases, specialty=specialty,
        translation_memory=tm, dictionary_router=router,
    )
    imported_candidates = (
        import_tbl_glossary_as_review_candidates(imported_tbl_glossary_path)
        if imported_tbl_glossary_path is not None else []
    )
    candidates = _merge_review_candidates(tm_candidates, imported_candidates)
    payload, stats = build_tbl_glossary(approved_glossary_rows)
    if not payload["terms"]:
        raise GlossaryValidationError(
            "No independently approved medical terms are available; TBL context was not created."
        )
    write_tbl_glossary(payload, glossary_path)
    args = build_tbl_cli_args(
        input_path=input_path, output_path=output_path,
        glossary_path=glossary_path, model=model, provider="ollama",
    )
    return TBLBookContext(
        cli_args=tuple(args), glossary_stats=dict(stats),
        review_candidates=tuple(candidates), specialty=router.specialty,
    )
