"""Review-only bridge from Omni specialty TM/dictionaries to TBL workflows.

Lookup results are suggestions, never trusted glossary entries. This module
accepts isolated terminology phrases only; callers must not pass book text,
patient text, or document chunks.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Iterable, Any, Mapping

from packages.medical.translation_memory import ExactTranslationMemory, contains_runtime_pii
from packages.medical.dictionary_router import SpecialtyDictionaryRouter
from packages.medical.tbl_interop import GlossaryValidationError, _validate_term


def collect_exact_review_candidates(
    phrases: Iterable[str],
    *,
    specialty: str = "general_medical",
    translation_memory: ExactTranslationMemory | None = None,
    dictionary_router: SpecialtyDictionaryRouter | None = None,
) -> list[dict[str, Any]]:
    """Collect exact EN→AR suggestions as untrusted, human-review candidates.

    TM and bilingual dictionary resources retain provenance. No result is
    promoted to trusted, and these records are intentionally rejected by the
    existing TBL trusted-glossary exporter until independent review metadata
    is added by the owning workflow.
    """
    tm = translation_memory if translation_memory is not None else ExactTranslationMemory.from_specialty(specialty)
    router = dictionary_router if dictionary_router is not None else SpecialtyDictionaryRouter(specialty)
    candidates: dict[tuple[str, str], dict[str, Any]] = {}
    targets_by_source: dict[str, set[str]] = {}
    for phrase in phrases:
        if not isinstance(phrase, str) or not phrase.strip() or contains_runtime_pii(phrase):
            continue
        source = phrase.strip()
        suggestions: list[tuple[str, str, str]] = []
        for item in tm.lookup_exact(source):
            target = item.get("target")
            if not isinstance(target, str) or contains_runtime_pii(target):
                continue
            suggestions.append((
                target,
                str(item.get("category", "translation_memory")),
                str(item.get("provenance", "unknown")),
            ))
        for item in router.lookup_translation_exact(source, "ar"):
            target = item.get("target")
            if not isinstance(target, str) or contains_runtime_pii(target):
                continue
            suggestions.append((
                target,
                str(item.get("category", "other")),
                str(item.get("dictionary", "unknown")),
            ))
        for target, category, provenance in suggestions:
            if not target:
                continue
            try:
                safe_source, safe_target, safe_category = _validate_term(source, target, category)
            except GlossaryValidationError:
                continue
            key = (safe_source.casefold(), safe_target)
            record = candidates.setdefault(key, {
                "source_term": safe_source,
                "target_term": safe_target,
                "category": safe_category,
                "status": "candidate",
                "evidence_type": "suggestion",
                "validation": {"human_validated": False, "semantic_validated": False},
                "provenance": [],
                "export_eligible": False,
                "conflict": False,
            })
            targets_by_source.setdefault(safe_source.casefold(), set()).add(safe_target)
            if provenance not in record["provenance"]:
                record["provenance"].append(provenance)
    for (source_key, _target), record in candidates.items():
        targets = sorted(targets_by_source[source_key])
        if len(targets) > 1:
            record["conflict"] = True
            record["conflicting_targets"] = targets
    return [candidates[key] for key in sorted(candidates)]


def _language_code(value: str) -> str:
    normalized = value.strip().casefold()
    if normalized in {"en", "eng", "english"}:
        return "en"
    if normalized in {"ar", "ara", "arabic"}:
        return "ar"
    return normalized


def import_tbl_glossary_as_review_candidates(
    path: Path,
    *,
    source_lang: str = "English",
    target_lang: str = "Arabic",
) -> list[dict[str, Any]]:
    """Import a TBL JSON/CSV glossary as untrusted candidates, never as trusted terms.

    Conflicting translations are preserved and explicitly marked. Unsafe or
    malformed rows block the whole import; no partial candidate set is returned.
    The local file path and glossary contents are never copied into provenance.
    """
    path = Path(path)
    if not path.is_file():
        raise GlossaryValidationError("TBL glossary import requires an existing regular file.")
    try:
        if path.stat().st_size > 5_000_000:
            raise GlossaryValidationError("TBL glossary import exceeds the 5 MB safety limit.")
    except OSError as exc:
        raise GlossaryValidationError("TBL glossary file metadata is unavailable.") from exc
    if path.suffix.casefold() == ".json":
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise GlossaryValidationError("TBL glossary JSON is unreadable or malformed.") from exc
        if isinstance(payload, Mapping):
            rows = payload.get("terms")
            declared_source = payload.get("source_lang")
            declared_target = payload.get("target_lang")
        else:
            rows = payload
            declared_source = declared_target = None
    elif path.suffix.casefold() == ".csv":
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                if not reader.fieldnames or not {"source", "target"}.issubset(reader.fieldnames):
                    raise GlossaryValidationError("TBL glossary CSV requires source and target columns.")
                rows = list(reader)
        except OSError as exc:
            raise GlossaryValidationError("TBL glossary CSV is unreadable.") from exc
        declared_source = declared_target = None
    else:
        raise GlossaryValidationError("TBL glossary import accepts only JSON or CSV files.")

    if not isinstance(rows, list) or not rows:
        raise GlossaryValidationError("TBL glossary import must contain a non-empty terms list.")
    if not isinstance(source_lang, str) or not source_lang.strip():
        raise GlossaryValidationError("Expected source language is required.")
    if not isinstance(target_lang, str) or not target_lang.strip():
        raise GlossaryValidationError("Expected target language is required.")
    if _language_code(source_lang) != "en" or _language_code(target_lang) != "ar":
        raise GlossaryValidationError("Medical TBL glossary import supports English-to-Arabic only.")
    if declared_source is not None and _language_code(str(declared_source)) != _language_code(source_lang):
        raise GlossaryValidationError("TBL glossary source language does not match the expected language.")
    if declared_target is not None and _language_code(str(declared_target)) != _language_code(target_lang):
        raise GlossaryValidationError("TBL glossary target language does not match the expected language.")

    candidates: dict[tuple[str, str], dict[str, Any]] = {}
    targets_by_source: dict[str, set[str]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            raise GlossaryValidationError("TBL glossary contains a malformed term row.")
        source, target = row.get("source"), row.get("target")
        category = row.get("category") or "other"
        if not isinstance(source, str) or not isinstance(target, str) or not isinstance(category, str):
            raise GlossaryValidationError("TBL glossary terms must use text source, target, and category fields.")
        if contains_runtime_pii(source) or contains_runtime_pii(target):
            raise GlossaryValidationError(
                "TBL glossary contains contact or identifying data; import was blocked."
            )
        try:
            safe_source, safe_target, safe_category = _validate_term(source, target, category)
        except GlossaryValidationError as exc:
            raise GlossaryValidationError(
                "TBL glossary contains an unsafe or invalid medical term; import was blocked."
            ) from exc
        key = (safe_source.casefold(), safe_target)
        targets_by_source.setdefault(safe_source.casefold(), set()).add(safe_target)
        candidates.setdefault(key, {
            "source_term": safe_source,
            "target_term": safe_target,
            "category": safe_category,
            "status": "candidate",
            "evidence_type": "tbl_glossary_import",
            "validation": {"human_validated": False, "semantic_validated": False},
            "provenance": ["TranslateBooksWithLLMs glossary import"],
            "source_language": source_lang.strip(),
            "target_language": target_lang.strip(),
            "export_eligible": False,
            "conflict": False,
        })

    for (source_key, _target), record in candidates.items():
        targets = sorted(targets_by_source[source_key])
        if len(targets) > 1:
            record["conflict"] = True
            record["conflicting_targets"] = targets

    return [candidates[key] for key in sorted(candidates)]
