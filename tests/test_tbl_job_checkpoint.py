from __future__ import annotations

import json
from pathlib import Path

import pytest

from packages.medical.tbl_job_checkpoint import CheckpointError, TranslationJobCheckpoint


def _inputs(tmp_path: Path):
    source = tmp_path / "synthetic-book.txt"
    glossary = tmp_path / "synthetic-glossary.json"
    source.write_text("synthetic chapter one\nsynthetic chapter two", encoding="utf-8")
    glossary.write_text('{"terms":[{"source":"femoral neck","target":"عنق الفخذ"}]}', encoding="utf-8")
    return source, glossary, ["synthetic chapter one", "synthetic chapter two"]


def test_resume_skips_completed_chunks_and_recovers_after_interruption(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.checkpoint.json"
    job = TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="synthetic-local-model", chunks=chunks
    )
    job.record_chunk(0, chunks[0], "الفصل الاصطناعي الأول")

    resumed = TranslationJobCheckpoint.resume(
        path, input_path=source, glossary_path=glossary, model="synthetic-local-model", chunks=chunks
    )
    assert resumed.completed_indices() == {0}
    resumed.record_chunk(1, chunks[1], "الفصل الاصطناعي الثاني")
    assert resumed.assemble() == "الفصل الاصطناعي الأول\n\nالفصل الاصطناعي الثاني"
    assert TranslationJobCheckpoint.resume(
        path, input_path=source, glossary_path=glossary, model="synthetic-local-model", chunks=chunks
    ).completed_indices() == {0, 1}


def test_resume_rejects_changed_input_glossary_model_or_chunk_plan(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="model-a", chunks=chunks
    )
    with pytest.raises(CheckpointError, match="Resume rejected"):
        TranslationJobCheckpoint.resume(
            path, input_path=source, glossary_path=glossary, model="model-b", chunks=chunks
        )
    source.write_text("changed source", encoding="utf-8")
    with pytest.raises(CheckpointError, match="Resume rejected"):
        TranslationJobCheckpoint.resume(
            path, input_path=source, glossary_path=glossary, model="model-a", chunks=chunks
        )


def test_identical_chunk_replay_is_idempotent_and_incomplete_assembly_is_blocked(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    job = TranslationJobCheckpoint.create(
        tmp_path / "job.json", input_path=source, glossary_path=glossary,
        model="model", chunks=chunks,
    )
    with pytest.raises(CheckpointError, match="incomplete"):
        job.assemble()
    job.record_chunk(0, chunks[0], "ترجمة ثابتة")
    before = job.path.read_bytes()
    job.record_chunk(0, chunks[0], "ترجمة ثابتة")
    assert job.completed_indices() == {0}
    assert job.path.read_bytes() == before
    assert TranslationJobCheckpoint.resume(
        job.path, input_path=source, glossary_path=glossary,
        model="model", chunks=chunks,
    ).completed_indices() == {0}


def test_checkpoint_rejects_out_of_plan_and_conflicting_replay(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    job = TranslationJobCheckpoint.create(
        tmp_path / "job.json", input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    with pytest.raises(CheckpointError, match="outside"):
        job.record_chunk(4, "bad", "bad")
    job.record_chunk(0, chunks[0], "translation A")
    with pytest.raises(CheckpointError, match="replace"):
        job.record_chunk(0, chunks[0], "translation B")


def test_corrupt_checkpoint_and_tampered_chunk_fail_closed(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    data["completed"]["0"] = {"text": "tampered", "sha256": "wrong"}
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(CheckpointError, match="integrity"):
        TranslationJobCheckpoint.resume(
            path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
        )


def test_checkpoint_refuses_existing_manifest_and_empty_translation(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    with pytest.raises(FileExistsError):
        TranslationJobCheckpoint.create(
            path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
        )
    with pytest.raises(CheckpointError, match="Empty"):
        TranslationJobCheckpoint.resume(
            path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
        ).record_chunk(0, chunks[0], " ")


def test_independent_resumers_merge_non_conflicting_chunk_progress(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    writer_a = TranslationJobCheckpoint.resume(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    writer_b = TranslationJobCheckpoint.resume(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    writer_a.record_chunk(0, chunks[0], "الفصل الأول")
    writer_b.record_chunk(1, chunks[1], "الفصل الثاني")
    recovered = TranslationJobCheckpoint.resume(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    assert recovered.completed_indices() == {0, 1}
    assert recovered.assemble() == "الفصل الأول\n\nالفصل الثاني"


@pytest.mark.parametrize("change", ["glossary", "chunk_plan"])
def test_resume_rejects_changed_glossary_or_chunk_plan(tmp_path, change):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    if change == "glossary":
        glossary.write_text('{"terms":[]}', encoding="utf-8")
        next_chunks = chunks
    else:
        next_chunks = [chunks[0], "different second chunk"]
    with pytest.raises(CheckpointError, match="Resume rejected"):
        TranslationJobCheckpoint.resume(
            path, input_path=source, glossary_path=glossary, model="model", chunks=next_chunks
        )


def test_atomic_write_failure_preserves_previous_checkpoint_and_releases_lock(tmp_path, monkeypatch):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    job = TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    before = path.read_bytes()

    def fail_replace(_source, _target):
        raise OSError("synthetic replace failure")

    monkeypatch.setattr("packages.medical.tbl_job_checkpoint.os.replace", fail_replace)
    with pytest.raises(OSError, match="synthetic replace failure"):
        job.record_chunk(0, chunks[0], "ترجمة اصطناعية")
    assert path.read_bytes() == before
    assert not path.with_suffix(path.suffix + ".lock").exists()
    assert not list(tmp_path.glob("job.json.*.tmp"))


def test_failed_write_does_not_mark_chunk_complete_in_memory(tmp_path, monkeypatch):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    job = TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )

    def fail_replace(_source, _target):
        raise OSError("synthetic replace failure")

    monkeypatch.setattr("packages.medical.tbl_job_checkpoint.os.replace", fail_replace)
    with pytest.raises(OSError, match="synthetic replace failure"):
        job.record_chunk(0, chunks[0], "ترجمة غير مثبتة")
    assert job.completed_indices() == set()
    assert TranslationJobCheckpoint.resume(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    ).completed_indices() == set()


def test_existing_lock_blocks_writer_without_mutating_checkpoint(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    job = TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    before = path.read_bytes()
    lock = path.with_suffix(path.suffix + ".lock")
    lock.write_text("active writer marker", encoding="utf-8")
    with pytest.raises(CheckpointError, match="locked"):
        job.record_chunk(0, chunks[0], "ترجمة اصطناعية")
    assert path.read_bytes() == before
    assert lock.read_text(encoding="utf-8") == "active writer marker"


def test_malformed_checkpoint_json_is_rejected_without_reinitializing(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    path.write_text("{not-json", encoding="utf-8")
    with pytest.raises(CheckpointError, match="corrupt"):
        TranslationJobCheckpoint.resume(
            path, input_path=source, glossary_path=glossary,
            model="model", chunks=chunks,
        )
    assert path.read_text(encoding="utf-8") == "{not-json"


def test_checkpoint_path_cannot_overwrite_source_or_glossary(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    source_before = source.read_bytes()
    glossary_before = glossary.read_bytes()
    with pytest.raises(CheckpointError, match="must not overwrite"):
        TranslationJobCheckpoint.create(
            source, input_path=source, glossary_path=glossary, model="model", chunks=chunks
        )
    with pytest.raises(CheckpointError, match="must not overwrite"):
        TranslationJobCheckpoint.create(
            glossary, input_path=source, glossary_path=glossary, model="model", chunks=chunks
        )
    assert source.read_bytes() == source_before
    assert glossary.read_bytes() == glossary_before


def test_checkpoint_rejects_non_integer_chunk_indexes_and_non_string_source(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    job = TranslationJobCheckpoint.create(
        tmp_path / "job.json", input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    for index in (True, 0.0, "0"):
        with pytest.raises(CheckpointError, match="integer"):
            job.record_chunk(index, chunks[0], "ترجمة اصطناعية")
    with pytest.raises(CheckpointError, match="Source chunk"):
        job.record_chunk(0, None, "ترجمة اصطناعية")
    assert job.completed_indices() == set()


def test_resume_rejects_inconsistent_running_status_with_all_chunks(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    job = TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    job.record_chunk(0, chunks[0], "ترجمة أولى")
    job.record_chunk(1, chunks[1], "ترجمة ثانية")
    state = json.loads(path.read_text(encoding="utf-8"))
    state["status"] = "running"
    path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(CheckpointError, match="unexpectedly contains every chunk"):
        TranslationJobCheckpoint.resume(
            path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
        )
