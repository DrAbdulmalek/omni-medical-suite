from __future__ import annotations

import json

import pytest

from packages.medical.tbl_book_workflow import prepare_tbl_book_context
from packages.medical.tbl_interop import GlossaryValidationError


def approved_row():
    return {
        "source_term": "femoral neck", "target_term": "عنق الفخذ",
        "category": "anatomy", "status": "trusted",
        "evidence_type": "explicit_translation",
        "validation": {"human_validated": True, "semantic_validated": True},
    }


class FakeRouter:
    specialty = "orthopedic_surgery"

    def lookup_translation_exact(self, text, target_lang):
        if text == "hip joint":
            return [{"target": "مفصل الورك", "category": "anatomy", "dictionary": "synthetic-ortho"}]
        return []


class FakeTM:
    def lookup_exact(self, text):
        if text == "hip joint":
            return [{"target": "مفصل الورك", "category": "anatomy", "provenance": "synthetic-tmx"}]
        return []


def test_book_context_exports_approved_terms_and_keeps_tm_hits_as_candidates(tmp_path):
    book = tmp_path / "synthetic-book.epub"
    book.write_bytes(b"synthetic-only")
    glossary = tmp_path / "medical-en-ar.json"
    output = tmp_path / "translated.epub"
    result = prepare_tbl_book_context(
        input_path=book, output_path=output, glossary_path=glossary,
        model="synthetic-local-model", approved_to_create_glossary=True,
        approved_glossary_rows=[approved_row()],
        terminology_phrases=["hip joint"], specialty="orthopedic_surgery",
        translation_memory=FakeTM(), dictionary_router=FakeRouter(),
    )
    payload = json.loads(glossary.read_text(encoding="utf-8"))
    assert payload["terms"] == [{
        "source": "femoral neck", "target": "عنق الفخذ", "category": "anatomy"
    }]
    candidate = result.review_candidates[0]
    assert candidate["status"] == "candidate"
    assert candidate["validation"] == {"human_validated": False, "semantic_validated": False}
    assert candidate["export_eligible"] is False
    assert "hip joint" not in {term["source"] for term in payload["terms"]}
    assert result.specialty == "orthopedic_surgery"
    assert result.approval_required is True
    assert result.cli_args[result.cli_args.index("--provider") + 1] == "ollama"


def test_book_context_imports_prior_tbl_glossary_only_into_review_queue(tmp_path):
    book = tmp_path / "synthetic-book.txt"
    book.write_text("synthetic", encoding="utf-8")
    imported = tmp_path / "prior-tbl-glossary.json"
    imported.write_text(json.dumps({
        "source_lang": "English",
        "target_lang": "Arabic",
        "terms": [{"source": "hip joint", "target": "مفصل الحوض", "category": "anatomy"}],
    }, ensure_ascii=False), encoding="utf-8")
    glossary = tmp_path / "new-approved-glossary.json"
    result = prepare_tbl_book_context(
        input_path=book, output_path=tmp_path / "translated.txt",
        glossary_path=glossary, model="qwen3:0.6b",
        approved_to_create_glossary=True, approved_glossary_rows=[approved_row()],
        terminology_phrases=["hip joint"], translation_memory=FakeTM(),
        dictionary_router=FakeRouter(), imported_tbl_glossary_path=imported,
    )
    rows = [row for row in result.review_candidates if row["source_term"] == "hip joint"]
    assert len(rows) == 2
    assert all(row["status"] == "candidate" for row in rows)
    assert all(row["validation"] == {"human_validated": False, "semantic_validated": False} for row in rows)
    assert all(row["export_eligible"] is False for row in rows)
    assert all(row["conflict"] is True for row in rows)
    assert all(row["conflicting_targets"] == ["مفصل الحوض", "مفصل الورك"] for row in rows)
    exported = json.loads(glossary.read_text(encoding="utf-8"))
    assert [row["source"] for row in exported["terms"]] == ["femoral neck"]
    assert imported.read_text(encoding="utf-8").startswith("{")

def test_book_context_fails_closed_without_approved_terms(tmp_path):
    book = tmp_path / "book.txt"
    book.write_text("synthetic", encoding="utf-8")
    with pytest.raises(GlossaryValidationError, match="No independently approved"):
        prepare_tbl_book_context(
            input_path=book, output_path=tmp_path / "out.txt",
            glossary_path=tmp_path / "glossary.json", model="model",
            approved_glossary_rows=[{**approved_row(), "status": "candidate"}],
            approved_to_create_glossary=True,
            terminology_phrases=[], translation_memory=FakeTM(),
            dictionary_router=FakeRouter(),
        )
    assert not (tmp_path / "glossary.json").exists()


def test_book_context_refuses_existing_glossary_and_output(tmp_path):
    book = tmp_path / "book.txt"
    book.write_text("synthetic", encoding="utf-8")
    glossary = tmp_path / "glossary.json"
    glossary.write_text("preserve", encoding="utf-8")
    with pytest.raises(FileExistsError, match="glossary"):
        prepare_tbl_book_context(
            input_path=book, output_path=tmp_path / "out.txt",
            glossary_path=glossary, model="model",
            approved_glossary_rows=[approved_row()], approved_to_create_glossary=True, terminology_phrases=[],
            translation_memory=FakeTM(), dictionary_router=FakeRouter(),
        )
    assert glossary.read_text(encoding="utf-8") == "preserve"


def test_book_context_rejects_invalid_model_before_creating_glossary(tmp_path):
    book = tmp_path / "book.txt"
    book.write_text("synthetic", encoding="utf-8")
    glossary = tmp_path / "glossary.json"
    with pytest.raises(GlossaryValidationError, match="model identifier"):
        prepare_tbl_book_context(
            input_path=book, output_path=tmp_path / "out.txt",
            glossary_path=glossary, model="--help",
            approved_glossary_rows=[approved_row()], approved_to_create_glossary=True, terminology_phrases=[],
            translation_memory=FakeTM(), dictionary_router=FakeRouter(),
        )
    assert not glossary.exists()


def test_book_context_rejects_model_path_traversal_before_writing_glossary(tmp_path):
    book = tmp_path / "book.txt"
    book.write_text("synthetic", encoding="utf-8")
    glossary = tmp_path / "glossary.json"
    with pytest.raises(GlossaryValidationError, match="model identifier"):
        prepare_tbl_book_context(
            input_path=book, output_path=tmp_path / "out.txt",
            glossary_path=glossary, model="namespace/../../escape",
            approved_glossary_rows=[approved_row()], approved_to_create_glossary=True,
            terminology_phrases=[],
            translation_memory=FakeTM(), dictionary_router=FakeRouter(),
        )
    assert not glossary.exists()


def test_book_context_rejects_same_glossary_and_output_path(tmp_path):
    book = tmp_path / "book.txt"
    book.write_text("synthetic", encoding="utf-8")
    shared = tmp_path / "shared.json"
    with pytest.raises(GlossaryValidationError, match="must be different"):
        prepare_tbl_book_context(
            input_path=book, output_path=shared, glossary_path=shared,
            model="qwen3:14b", approved_glossary_rows=[approved_row()],
            approved_to_create_glossary=True, terminology_phrases=[], translation_memory=FakeTM(),
            dictionary_router=FakeRouter(),
        )
    assert not shared.exists()


def test_book_context_requires_explicit_glossary_creation_approval(tmp_path):
    book = tmp_path / "book.txt"
    book.write_text("synthetic", encoding="utf-8")
    glossary = tmp_path / "glossary.json"
    with pytest.raises(PermissionError, match="Explicit approval"):
        prepare_tbl_book_context(
            input_path=book, output_path=tmp_path / "out.txt",
            glossary_path=glossary, model="qwen3:14b",
            approved_glossary_rows=[approved_row()], terminology_phrases=[],
            translation_memory=FakeTM(), dictionary_router=FakeRouter(),
        )
    assert not glossary.exists()
