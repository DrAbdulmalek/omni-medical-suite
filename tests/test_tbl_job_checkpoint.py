from __future__ import annotations

import json
import multiprocessing
import os
from pathlib import Path
import time

import pytest

from packages.medical.tbl_job_checkpoint import (
    CheckpointError, TranslationJobCheckpoint, _acquire_writer_lock,
    _release_writer_lock,
)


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

    with monkeypatch.context() as patch:
        patch.setattr("packages.medical.tbl_job_checkpoint.os.replace", fail_replace)
        with pytest.raises(OSError, match="synthetic replace failure"):
            job.record_chunk(0, chunks[0], "ترجمة اصطناعية")
    assert path.read_bytes() == before
    assert path.with_suffix(path.suffix + ".lock").exists()
    assert not list(tmp_path.glob("job.json.*.tmp"))
    job.record_chunk(0, chunks[0], "ترجمة بعد استعادة القفل")
    assert job.completed_indices() == {0}


def test_failed_write_does_not_mark_chunk_complete_in_memory(tmp_path, monkeypatch):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    job = TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )

    def fail_replace(_source, _target):
        raise OSError("synthetic replace failure")

    with monkeypatch.context() as patch:
        patch.setattr("packages.medical.tbl_job_checkpoint.os.replace", fail_replace)
        with pytest.raises(OSError, match="synthetic replace failure"):
            job.record_chunk(0, chunks[0], "ترجمة غير مثبتة")
    assert job.completed_indices() == set()
    assert TranslationJobCheckpoint.resume(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    ).completed_indices() == set()
    job.record_chunk(0, chunks[0], "ترجمة مستعادة")
    assert job.completed_indices() == {0}


def test_existing_os_lock_blocks_writer_without_mutating_checkpoint(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    job = TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    before = path.read_bytes()
    lock = path.with_suffix(path.suffix + ".lock")
    descriptor = _acquire_writer_lock(lock)
    try:
        with pytest.raises(CheckpointError, match="locked"):
            job.record_chunk(0, chunks[0], "ترجمة اصطناعية")
        assert path.read_bytes() == before
    finally:
        _release_writer_lock(descriptor)


def _hold_checkpoint_lock(path: str, ready) -> None:
    descriptor = _acquire_writer_lock(Path(path))
    try:
        ready.set()
        time.sleep(60)
    finally:
        _release_writer_lock(descriptor)


def test_abrupt_writer_process_exit_releases_checkpoint_lock(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    job = TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    lock = path.with_suffix(path.suffix + ".lock")
    ready = multiprocessing.Event()
    process = multiprocessing.Process(target=_hold_checkpoint_lock, args=(str(lock), ready))
    process.start()
    try:
        assert ready.wait(10), "writer process did not acquire the advisory lock"
        with pytest.raises(CheckpointError, match="locked"):
            job.record_chunk(0, chunks[0], "ترجمة أثناء القفل")
    finally:
        process.terminate()
        process.join(10)
    assert process.exitcode is not None
    # The lock file remains as a stable inode, but the OS lock is released
    # automatically when the killed writer process exits.
    job.record_chunk(0, chunks[0], "ترجمة بعد انقطاع العملية")
    assert job.completed_indices() == {0}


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
    checkpoint = tmp_path / "safe-job.json"
    lock_collision = checkpoint.with_suffix(checkpoint.suffix + ".lock")
    lock_collision.write_text("protected source", encoding="utf-8")
    with pytest.raises(CheckpointError, match="lock path"):
        TranslationJobCheckpoint.create(
            checkpoint, input_path=lock_collision, glossary_path=glossary,
            model="model", chunks=chunks,
        )
    assert lock_collision.read_text(encoding="utf-8") == "protected source"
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


def test_manifest_records_provider_glossary_version_and_final_output_digest(tmp_path):
    from packages.medical.tbl_job_checkpoint import sha256_file, sha256_text

    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    output = tmp_path / "translated-book.txt"
    job = TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="local-model",
        provider="ollama", chunks=chunks,
    )
    assert job.provider == "ollama"
    assert job.glossary_version == sha256_file(glossary)
    job.record_chunk(0, chunks[0], "الفصل الأول")
    with pytest.raises(CheckpointError, match="incomplete"):
        job.finalize(output, input_path=source, glossary_path=glossary)
    job.record_chunk(1, chunks[1], "الفصل الثاني")
    job.finalize(output, input_path=source, glossary_path=glossary)
    assert output.read_text(encoding="utf-8") == "الفصل الأول\n\nالفصل الثاني"
    state = json.loads(path.read_text(encoding="utf-8"))
    assert state["provider"] == "ollama"
    assert state["glossary_version"] == sha256_file(glossary)
    assert state["output_sha256"] == sha256_text(output.read_text(encoding="utf-8"))


def test_finalize_retry_recovers_after_output_creation_before_manifest_commit(tmp_path, monkeypatch):
    from packages.medical.tbl_job_checkpoint import sha256_file, sha256_text

    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    output = tmp_path / "translated-book.txt"
    job = TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    for index, chunk in enumerate(chunks):
        job.record_chunk(index, chunk, f"ترجمة {index}")
    original_save = job._save
    calls = {"count": 0}

    def fail_once(*, exclusive=False):
        calls["count"] += 1
        if calls["count"] == 1:
            raise OSError("synthetic manifest commit interruption")
        return original_save(exclusive=exclusive)

    monkeypatch.setattr(job, "_save", fail_once)
    with pytest.raises(OSError, match="manifest commit interruption"):
        job.finalize(output, input_path=source, glossary_path=glossary)
    assert output.exists()
    assert "output_sha256" not in json.loads(path.read_text(encoding="utf-8"))
    job.finalize(output, input_path=source, glossary_path=glossary)
    state = json.loads(path.read_text(encoding="utf-8"))
    assert state["output_sha256"] == sha256_text(output.read_text(encoding="utf-8"))
    assert sha256_file(output) == state["output_sha256"]


def test_finalize_refuses_existing_unrelated_output_and_path_collisions(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    job = TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary, model="model", chunks=chunks
    )
    for index, chunk in enumerate(chunks):
        job.record_chunk(index, chunk, f"ترجمة {index}")
    output = tmp_path / "translated.txt"
    output.write_text("unrelated existing data", encoding="utf-8")
    with pytest.raises(FileExistsError, match="unrelated output"):
        job.finalize(output, input_path=source, glossary_path=glossary)
    with pytest.raises(CheckpointError, match="distinct"):
        job.finalize(source, input_path=source, glossary_path=glossary)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with pytest.raises(CheckpointError, match="lock"):
        job.finalize(lock_path, input_path=source, glossary_path=glossary)
    assert source.read_text(encoding="utf-8").startswith("synthetic")
    assert output.read_text(encoding="utf-8") == "unrelated existing data"


def test_checkpoint_rejects_non_ollama_provider(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    with pytest.raises(CheckpointError, match="Ollama"):
        TranslationJobCheckpoint.create(
            tmp_path / "job.json", input_path=source, glossary_path=glossary,
            model="model", chunks=chunks, provider="openai",
        )

@pytest.mark.parametrize(
    "model",
    ["", "../model", "model name", "x;command", "namespace/../../escape", "a" * 129],
)
def test_checkpoint_rejects_malformed_local_model_identifiers(tmp_path, model):
    source, glossary, chunks = _inputs(tmp_path)
    with pytest.raises(CheckpointError, match="model identifier"):
        TranslationJobCheckpoint.create(
            tmp_path / "job.json", input_path=source, glossary_path=glossary,
            model=model, chunks=chunks,
        )


def test_checkpoint_accepts_namespaced_local_ollama_model_identifier(tmp_path):
    source, glossary, chunks = _inputs(tmp_path)
    path = tmp_path / "job.json"
    TranslationJobCheckpoint.create(
        path, input_path=source, glossary_path=glossary,
        model="huihui_ai/qwen3-abliterated:14b-v2", chunks=chunks,
    )
    resumed = TranslationJobCheckpoint.resume(
        path, input_path=source, glossary_path=glossary,
        model="huihui_ai/qwen3-abliterated:14b-v2", chunks=chunks,
    )
    assert resumed.model == "huihui_ai/qwen3-abliterated:14b-v2"
