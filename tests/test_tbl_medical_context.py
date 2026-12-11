from __future__ import annotations

from packages.medical.tbl_medical_context import collect_exact_review_candidates
from packages.medical.tbl_interop import build_tbl_glossary
from packages.medical.translation_memory import ExactTranslationMemory


class FakeRouter:
    def lookup_translation_exact(self, text, target_lang):
        assert target_lang == "ar"
        if text == "femoral neck":
            return [{"target": "عنق الفخذ", "category": "anatomy", "dictionary": "ortho-en-ar.csv"}]
        if text == "contact term":
            return [{"target": "doctor@example.org", "category": "other", "dictionary": "unsafe.csv"}]
        return []


def test_tm_and_specialty_dictionary_feed_review_candidates_without_promotion():
    tm = ExactTranslationMemory([
        {"en": "femoral neck", "ar": "عنق الفخذ", "source": "orthopedic.tmx", "category": "anatomy"},
        {"en": "fracture healing", "ar": "التئام الكسر", "source": "orthopedic.tmx", "category": "orthopedics"},
    ])
    rows = collect_exact_review_candidates(
        ["femoral neck", "fracture healing", "not present", "patient@example.org", "contact term"],
        specialty="orthopedics",
        translation_memory=tm,
        dictionary_router=FakeRouter(),
    )
    assert len(rows) == 2
    femoral = next(row for row in rows if row["source_term"] == "femoral neck")
    assert femoral["status"] == "candidate"
    assert femoral["export_eligible"] is False
    assert femoral["validation"] == {"human_validated": False, "semantic_validated": False}
    assert set(femoral["provenance"]) == {"orthopedic.tmx", "ortho-en-ar.csv"}


def test_candidate_context_cannot_enter_trusted_tbl_glossary():
    tm = ExactTranslationMemory([{"en": "fracture healing", "ar": "التئام الكسر"}])
    rows = collect_exact_review_candidates(
        ["fracture healing"], translation_memory=tm, dictionary_router=FakeRouter()
    )
    payload, stats = build_tbl_glossary(rows)
    assert payload["terms"] == []
    assert stats["skipped_unapproved"] == 1


def test_candidate_context_rejects_doses_and_negation_phrases():
    tm = ExactTranslationMemory([
        {"en": "5 mg", "ar": "٥ ملغ"},
        {"en": "without fever", "ar": "دون حمى"},
    ])
    rows = collect_exact_review_candidates(
        ["5 mg", "without fever"], translation_memory=tm, dictionary_router=FakeRouter()
    )
    assert rows == []
