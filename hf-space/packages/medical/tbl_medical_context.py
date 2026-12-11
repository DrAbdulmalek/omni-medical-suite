"""Review-only bridge from Omni specialty TM/dictionaries to TBL workflows.

Lookup results are suggestions, never trusted glossary entries. This module
accepts isolated terminology phrases only; callers must not pass book text,
patient text, or document chunks.
"""
from __future__ import annotations

from typing import Iterable, Any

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
    tm = translation_memory or ExactTranslationMemory.from_specialty(specialty)
    router = dictionary_router or SpecialtyDictionaryRouter(specialty)
    candidates: dict[tuple[str, str], dict[str, Any]] = {}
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
            })
            if provenance not in record["provenance"]:
                record["provenance"].append(provenance)
    return [candidates[key] for key in sorted(candidates)]
