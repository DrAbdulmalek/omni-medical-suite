from __future__ import annotations

import json
from pathlib import Path

import pytest

from packages.medical.tbl_interop import (
    GlossaryValidationError,
    build_tbl_cli_args,
    build_tbl_resume_args,
    build_tbl_glossary,
    write_tbl_glossary,
)


def row(**updates):
    item = {
        "id": "term-001",
        "source_term": "femoral neck",
        "target_term": "عنق الفخذ",
        "category": "anatomy",
        "status": "trusted",
        "evidence_type": "explicit_translation",
        "validation": {"human_validated": True, "semantic_validated": True},
    }
    item.update(updates)
    return item


def test_exports_only_human_and_semantically_validated_pairs():
    payload, stats = build_tbl_glossary([
        row(),
        row(id="candidate", source_term="heart", target_term="القلب", status="candidate"),
        row(id="legacy", source_term="lung", target_term="الرئة", validation={}),
        row(id="definition", evidence_type="definition_or_context"),
    ])
    assert payload["terms"] == [{
        "source": "femoral neck", "target": "عنق الفخذ", "category": "anatomy"
    }]
    assert stats["skipped_unapproved"] == 3


def test_identical_approved_pairs_are_deduplicated():
    payload, stats = build_tbl_glossary([
        row(), row(id="term-002", source_term="Femoral Neck")
    ])
    assert len(payload["terms"]) == 1
    assert stats["duplicates"] == 1


def test_conflicting_approved_pairs_block_entire_export():
    with pytest.raises(GlossaryValidationError, match="Conflicting approved"):
        build_tbl_glossary([row(), row(id="term-002", target_term="رأس الفخذ")])


@pytest.mark.parametrize("source,target", [
    ("5 mg", "٥ ملغ"), ("dose 10ml", "جرعة"), ("patient@example.org", "مريض"),
    ("without fever", "دون حمى"), ("لا", "no"),
    ("fever: لا", "fever"), ("without-fever", "no-fever"),
    ("5%", "five percent"), ("5 mg", "five milligrams"),
    ("0.9%", "saline"), ("5 mg", "dose"),
    ("\u0665 \u0645\u0644\u063a", "dose"),
    ("every 8 hours", "كل ٨ ساعات"), ("كل ٨ ساعات", "every 8 hours"),
    ("2 tablets", "قرصان"), ("3 times daily", "ثلاث مرات يومياً"),
    ("q8h", "كل ٨ ساعات"), ("5 mmol/L", "خمسة مليمول/لتر"),
    ("10 µg", "عشرة ميكروغرام"), ("5 mEq/L", "خمسة ملي مكافئ/لتر"),
    ("twice daily", "مرتين يومياً"), ("PRN", "عند اللزوم"),
    ("bid", "مرتين يومياً"), ("مرة يومياً", "once daily"),
    ("negative for fracture", "سلبي للكسر"), ("denies fever", "ينفي الحمى"),
    ("absence of fracture", "عدم وجود كسر"),
])
def test_blocks_dose_contact_and_negation_terms(source, target):
    with pytest.raises(GlossaryValidationError):
        build_tbl_glossary([row(source_term=source, target_term=target)])


def test_unknown_category_is_normalized_to_other():
    payload, _ = build_tbl_glossary([row(category="untrusted-category")])
    assert payload["terms"][0]["category"] == "other"


def test_output_creation_never_overwrites(tmp_path: Path):
    target = tmp_path / "glossary.json"
    target.write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError):
        write_tbl_glossary({"terms": []}, target)
    assert target.read_text(encoding="utf-8") == "keep"


def test_cli_args_are_local_and_do_not_accept_cloud_provider(tmp_path: Path):
    source = tmp_path / "source.epub"
    glossary = tmp_path / "glossary.json"
    output = tmp_path / "translated.epub"
    source.write_bytes(b"synthetic")
    glossary.write_text('{"terms":[]}', encoding="utf-8")
    args = build_tbl_cli_args(
        input_path=source, output_path=output, glossary_path=glossary,
        model="qwen3:14b",
    )
    assert args[args.index("-i") + 1] == str(source)
    assert args[args.index("-o") + 1] == str(output)
    assert args[args.index("-sl") + 1] == "English"
    assert args[args.index("-tl") + 1] == "Arabic"
    assert args[args.index("-m") + 1] == "qwen3:14b"
    assert "--provider" in args and args[args.index("--provider") + 1] == "ollama"
    assert "--glossary" in args
    with pytest.raises(GlossaryValidationError, match="local Ollama"):
        build_tbl_cli_args(
            input_path=source, output_path=output, glossary_path=glossary,
            model="gpt", provider="openai",
        )


def test_cli_args_refuse_existing_output(tmp_path: Path):
    source, glossary, output = (tmp_path / "in.txt", tmp_path / "glossary.json", tmp_path / "out.txt")
    source.write_text("synthetic", encoding="utf-8")
    glossary.write_text("{}", encoding="utf-8")
    output.write_text("preserve", encoding="utf-8")
    with pytest.raises(FileExistsError):
        build_tbl_cli_args(
            input_path=source, output_path=output, glossary_path=glossary, model="qwen3:14b"
        )


def test_tbl_native_resume_command_is_built_without_execution():
    assert build_tbl_resume_args("cli_1a2b3c4d") == [
        "python", "translate.py", "--resume", "cli_1a2b3c4d"
    ]


@pytest.mark.parametrize("resume_id", ["", "../cli_12345678", "cli_abc;rm -rf /", "cli_" + "a" * 65])
def test_tbl_native_resume_rejects_malformed_job_identifiers(resume_id):
    with pytest.raises(GlossaryValidationError, match="resume"):
        build_tbl_resume_args(resume_id)


def test_cli_builder_rejects_option_injection_in_model_name(tmp_path):
    source, glossary, output = tmp_path / "book.txt", tmp_path / "glossary.json", tmp_path / "out.txt"
    source.write_text("synthetic", encoding="utf-8")
    glossary.write_text("{}", encoding="utf-8")
    with pytest.raises(GlossaryValidationError, match="model identifier"):
        build_tbl_cli_args(
            input_path=source, output_path=output, glossary_path=glossary, model="--help"
        )


def test_trusted_glossary_still_rejects_phone_number_pii():
    row = {
        "source_term": "+1 555 123 4567",
        "target_term": "رقم هاتف",
        "status": "trusted",
        "evidence_type": "explicit_translation",
        "validation": {"human_validated": True, "semantic_validated": True},
    }
    with pytest.raises(GlossaryValidationError, match="Contact details"):
        build_tbl_glossary([row])


def test_cli_builder_accepts_quantized_local_model_identifier(tmp_path):
    source, glossary, output = tmp_path / "book.txt", tmp_path / "glossary.json", tmp_path / "out.txt"
    source.write_text("synthetic", encoding="utf-8")
    glossary.write_text("{}", encoding="utf-8")
    args = build_tbl_cli_args(
        input_path=source, output_path=output, glossary_path=glossary,
        model="llama-3.1:8b-instruct-q4_K_M",
    )
    assert args[args.index("-m") + 1] == "llama-3.1:8b-instruct-q4_K_M"
