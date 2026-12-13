from __future__ import annotations

from packages.medical.tbl_medical_context import (
    collect_exact_review_candidates,
    import_tbl_glossary_as_review_candidates,
)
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


def test_tm_dictionary_conflicts_are_preserved_and_flagged_for_review():
    tm = ExactTranslationMemory([
        {"en": "acetabular roof", "ar": "سقف الحُقّ", "source": "orthopedic.tmx"},
    ])

    class ConflictingRouter:
        def lookup_translation_exact(self, text, target_lang):
            assert target_lang == "ar"
            if text == "acetabular roof":
                return [{"target": "قبة الحُقّ", "category": "anatomy", "dictionary": "ortho.csv"}]
            return []

    rows = collect_exact_review_candidates(
        ["acetabular roof"],
        translation_memory=tm,
        dictionary_router=ConflictingRouter(),
    )
    assert len(rows) == 2
    assert all(row["conflict"] is True for row in rows)
    assert all(row["conflicting_targets"] == ["سقف الحُقّ", "قبة الحُقّ"] for row in rows)
    assert all(row["export_eligible"] is False for row in rows)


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
        {"en": "negative for fracture", "ar": "سلبي للكسر"},
    ])
    rows = collect_exact_review_candidates(
        ["5 mg", "without fever", "negative for fracture"], translation_memory=tm, dictionary_router=FakeRouter()
    )
    assert rows == []


def test_import_tbl_json_glossary_as_untrusted_review_candidates(tmp_path):
    import json

    path = tmp_path / "tbl-glossary.json"
    path.write_text(json.dumps({
        "name": "synthetic",
        "source_lang": "English",
        "target_lang": "Arabic",
        "terms": [
            {"source": "femoral neck", "target": "عنق الفخذ", "category": "anatomy"},
            {"source": "fracture healing", "target": "التئام الكسر", "category": "orthopedics"},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    rows = import_tbl_glossary_as_review_candidates(path)
    assert len(rows) == 2
    assert all(row["status"] == "candidate" for row in rows)
    assert all(row["evidence_type"] == "tbl_glossary_import" for row in rows)
    assert all(row["validation"] == {"human_validated": False, "semantic_validated": False} for row in rows)
    assert all(row["export_eligible"] is False for row in rows)
    assert all(row["provenance"] == ["TranslateBooksWithLLMs glossary import"] for row in rows)


def test_import_tbl_csv_deduplicates_pairs_and_marks_conflicting_targets(tmp_path):
    path = tmp_path / "tbl-glossary.csv"
    path.write_text(
        "source,target,category\n"
        "femoral neck,عنق الفخذ,anatomy\n"
        "femoral neck,عنق الفخذ,anatomy\n"
        "femoral neck,رأس الفخذ,anatomy\n",
        encoding="utf-8",
    )
    rows = import_tbl_glossary_as_review_candidates(path)
    assert len(rows) == 2
    assert all(row["conflict"] is True for row in rows)
    assert all(row["conflicting_targets"] == ["رأس الفخذ", "عنق الفخذ"] for row in rows)
    assert all(row["status"] == "candidate" for row in rows)


def test_import_tbl_glossary_blocks_unsafe_medical_rows_and_language_mismatch(tmp_path):
    import json
    import pytest
    from packages.medical.tbl_interop import GlossaryValidationError

    dose_path = tmp_path / "unsafe.json"
    dose_path.write_text(json.dumps({
        "source_lang": "English", "target_lang": "Arabic",
        "terms": [{"source": "every 8 hours", "target": "كل ٨ ساعات"}],
    }, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(GlossaryValidationError, match="unsafe or invalid"):
        import_tbl_glossary_as_review_candidates(dose_path)

    pii_path = tmp_path / "contact.json"
    pii_path.write_text(json.dumps({
        "source_lang": "English", "target_lang": "Arabic",
        "terms": [{"source": "patient@example.org", "target": "عنوان"}],
    }, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(GlossaryValidationError, match="identifying data"):
        import_tbl_glossary_as_review_candidates(pii_path)

    language_path = tmp_path / "wrong-language.json"
    language_path.write_text(json.dumps({
        "source_lang": "French", "target_lang": "Arabic",
        "terms": [{"source": "femoral neck", "target": "عنق الفخذ"}],
    }, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(GlossaryValidationError, match="source language"):
        import_tbl_glossary_as_review_candidates(language_path)


def test_imported_tbl_candidates_never_enter_trusted_glossary(tmp_path):
    import json

    path = tmp_path / "tbl-glossary.json"
    path.write_text(json.dumps({
        "source_lang": "English", "target_lang": "Arabic",
        "terms": [{"source": "femoral neck", "target": "عنق الفخذ", "category": "anatomy"}],
    }, ensure_ascii=False), encoding="utf-8")
    rows = import_tbl_glossary_as_review_candidates(path)
    payload, stats = build_tbl_glossary(rows)
    assert payload["terms"] == []
    assert stats["skipped_unapproved"] == 1
