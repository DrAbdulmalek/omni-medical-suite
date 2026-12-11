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
from packages.medical.tbl_medical_context import collect_exact_review_candidates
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
    router = dictionary_router or SpecialtyDictionaryRouter(specialty)
    tm = translation_memory or ExactTranslationMemory.from_specialty(specialty)
    candidates = collect_exact_review_candidates(
        terminology_phrases, specialty=specialty,
        translation_memory=tm, dictionary_router=router,
    )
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
