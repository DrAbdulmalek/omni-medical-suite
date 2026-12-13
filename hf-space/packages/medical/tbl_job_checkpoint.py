"""Crash-safe, local checkpoint primitives for long-document translation jobs.

This module is an Omni-owned adapter utility. It does not import or execute TBL.
Checkpoint files may contain translated text: keep them on a private local disk.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Iterable

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class CheckpointError(ValueError):
    """Raised when a checkpoint cannot be safely resumed."""


_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/_-]{0,127}$")


def _validate_model_id(model: str) -> str:
    if not isinstance(model, str) or ".." in model or not _MODEL_ID_RE.fullmatch(model):
        raise CheckpointError("A valid local model identifier is required.")
    return model.strip()


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _lock_path(path: Path) -> Path:
    return Path(path).with_suffix(Path(path).suffix + ".lock")


def _validate_checkpoint_path(path: Path, input_path: Path, glossary_path: Path) -> None:
    checkpoint = Path(path).resolve()
    lock = _lock_path(Path(path)).resolve()
    protected = {Path(input_path).resolve(), Path(glossary_path).resolve()}
    if checkpoint in protected:
        raise CheckpointError("Checkpoint path must not overwrite the source document or glossary.")
    if lock in protected:
        raise CheckpointError("Checkpoint lock path must be distinct from the source document and glossary.")


def _validate_output_path(path: Path, input_path: Path, glossary_path: Path, checkpoint_path: Path) -> None:
    output = Path(path).resolve()
    protected = {
        Path(input_path).resolve(), Path(glossary_path).resolve(),
        Path(checkpoint_path).resolve(), _lock_path(Path(checkpoint_path)).resolve(),
    }
    if output in protected:
        raise CheckpointError("Output path must be distinct from the source, glossary, checkpoint, and lock.")
    

def _acquire_writer_lock(path: Path) -> int:
    """Acquire an OS-managed advisory lock; the OS releases it after process death."""
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name == "nt":
            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"\\0")
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return descriptor
    except (BlockingIOError, OSError) as exc:
        os.close(descriptor)
        raise CheckpointError("Checkpoint is locked by another writer; no update was made.") from exc


def _release_writer_lock(descriptor: int) -> None:
    try:
        if os.name == "nt":
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


class TranslationJobCheckpoint:
    """Atomic, idempotent chunk checkpoint with strict resume validation."""

    VERSION = 2

    def __init__(
        self,
        path: Path,
        *,
        input_sha256: str,
        glossary_sha256: str,
        model: str,
        provider: str,
        chunk_hashes: Iterable[str],
        state: dict,
    ) -> None:
        self.path = Path(path)
        self.input_sha256 = input_sha256
        self.glossary_sha256 = glossary_sha256
        self.model = model
        self.provider = provider
        self.glossary_version = glossary_sha256
        self.chunk_hashes = tuple(chunk_hashes)
        self._state = state

    @classmethod
    def create(
        cls,
        path: Path,
        *,
        input_path: Path,
        glossary_path: Path,
        model: str,
        chunks: Iterable[str],
        provider: str = "ollama",
    ) -> "TranslationJobCheckpoint":
        path = Path(path)
        input_path, glossary_path = Path(input_path), Path(glossary_path)
        _validate_checkpoint_path(path, input_path, glossary_path)
        chunks = tuple(chunks)
        if provider != "ollama":
            raise CheckpointError("Only the explicitly local Ollama provider is supported.")
        model = _validate_model_id(model)
        if not chunks or any(not isinstance(chunk, str) for chunk in chunks):
            raise CheckpointError("A non-empty string chunk list and explicit model are required.")
        if path.exists():
            raise FileExistsError(f"Checkpoint already exists: {path}")
        state = {
            "version": cls.VERSION,
            "input_sha256": sha256_file(Path(input_path)),
            "glossary_sha256": sha256_file(Path(glossary_path)),
            "model": model.strip(),
            "provider": provider,
            "glossary_version": sha256_file(Path(glossary_path)),
            "chunk_hashes": [sha256_text(chunk) for chunk in chunks],
            "completed": {},
            "status": "running",
        }
        instance = cls(path, input_sha256=state["input_sha256"],
                       glossary_sha256=state["glossary_sha256"], model=state["model"],
                       provider=state["provider"], chunk_hashes=state["chunk_hashes"], state=state)
        instance._save(exclusive=True)
        return instance

    @classmethod
    def resume(
        cls,
        path: Path,
        *,
        input_path: Path,
        glossary_path: Path,
        model: str,
        chunks: Iterable[str],
        provider: str = "ollama",
    ) -> "TranslationJobCheckpoint":
        path = Path(path)
        input_path, glossary_path = Path(input_path), Path(glossary_path)
        _validate_checkpoint_path(path, input_path, glossary_path)
        model = _validate_model_id(model)
        if provider != "ollama":
            raise CheckpointError("Only the explicitly local Ollama provider is supported for resume.")
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise CheckpointError("Checkpoint is missing, unreadable, or corrupt.") from exc
        if not isinstance(state, dict):
            raise CheckpointError("Checkpoint root must be a JSON object.")
        chunks = tuple(chunks)
        if not chunks or any(not isinstance(chunk, str) for chunk in chunks):
            raise CheckpointError("Resume requires a non-empty string chunk plan.")
        expected = {
            "version": cls.VERSION,
            "input_sha256": sha256_file(Path(input_path)),
            "glossary_sha256": sha256_file(Path(glossary_path)),
            "model": model.strip(),
            "provider": provider,
            "glossary_version": sha256_file(Path(glossary_path)),
            "chunk_hashes": [sha256_text(chunk) for chunk in chunks],
        }
        if any(state.get(key) != value for key, value in expected.items()):
            raise CheckpointError("Resume rejected: input, glossary, model, or chunk plan changed.")
        if state.get("status") not in {"running", "complete"} or not isinstance(state.get("completed"), dict):
            raise CheckpointError("Checkpoint state is invalid.")
        for raw_index, record in state["completed"].items():
            try:
                index = int(raw_index)
                if str(index) != raw_index:
                    raise ValueError("non-canonical chunk index")
                output = record["text"]
                digest = record["sha256"]
            except (TypeError, KeyError, ValueError) as exc:
                raise CheckpointError("Checkpoint contains an invalid chunk record.") from exc
            if index < 0 or index >= len(chunks) or not isinstance(output, str) or sha256_text(output) != digest:
                raise CheckpointError("Checkpoint chunk integrity check failed.")
        if state["status"] == "complete" and len(state["completed"]) != len(chunks):
            raise CheckpointError("Completed checkpoint is missing chunk records.")
        if state["status"] == "running" and len(state["completed"]) == len(chunks):
            raise CheckpointError("Running checkpoint unexpectedly contains every chunk.")
        return cls(path, input_sha256=expected["input_sha256"],
                   glossary_sha256=expected["glossary_sha256"], model=expected["model"],
                   provider=expected["provider"], chunk_hashes=expected["chunk_hashes"], state=state)

    def completed_indices(self) -> set[int]:
        return {int(index) for index in self._state["completed"]}

    def record_chunk(self, index: int, source_text: str, translated_text: str) -> None:
        if not isinstance(index, int) or isinstance(index, bool):
            raise CheckpointError("Chunk index must be an integer.")
        if index < 0 or index >= len(self.chunk_hashes):
            raise CheckpointError("Chunk index is outside the declared plan.")
        if not isinstance(source_text, str) or sha256_text(source_text) != self.chunk_hashes[index]:
            raise CheckpointError("Source chunk does not match the checkpoint plan.")
        if not isinstance(translated_text, str) or not translated_text.strip():
            raise CheckpointError("Empty translation cannot be checkpointed.")
        record = {"text": translated_text, "sha256": sha256_text(translated_text)}
        previous = self._state["completed"].get(str(index))
        if previous is not None and previous != record:
            raise CheckpointError("Refusing to replace an already checkpointed chunk.")

        # Stage the change separately. A failed lock/write/replace must not leave
        # this in-memory object ahead of the durable checkpoint on disk.
        prior_state = self._state
        next_state = dict(prior_state)
        next_completed = dict(prior_state["completed"])
        next_completed[str(index)] = record
        next_state["completed"] = next_completed
        next_state["status"] = (
            "complete" if len(next_completed) == len(self.chunk_hashes) else "running"
        )
        self._state = next_state
        try:
            self._save()
        except Exception:
            self._state = prior_state
            raise

    def assemble(self) -> str:
        if len(self._state["completed"]) != len(self.chunk_hashes):
            raise CheckpointError("Cannot assemble: one or more chunks are incomplete.")
        return "\n\n".join(self._state["completed"][str(i)]["text"] for i in range(len(self.chunk_hashes)))

    def finalize(self, output_path: Path, *, input_path: Path, glossary_path: Path) -> Path:
        """Atomically create the translated output and persist its digest in the local manifest.

        A retry after a crash between output creation and manifest update verifies the
        existing output against the fully checkpointed chunks, then records the digest.
        Existing unrelated output is never overwritten.
        """
        output_path = Path(output_path)
        _validate_output_path(output_path, input_path, glossary_path, self.path)
        if len(self._state["completed"]) != len(self.chunk_hashes):
            raise CheckpointError("Cannot finalize: one or more chunks are incomplete.")
        assembled = self.assemble()
        expected_digest = sha256_text(assembled)
        recorded_digest = self._state.get("output_sha256")
        if recorded_digest is not None and recorded_digest != expected_digest:
            raise CheckpointError("Recorded output digest does not match checkpointed chunks.")
        if output_path.exists():
            if sha256_file(output_path) != expected_digest:
                raise FileExistsError(f"Refusing to overwrite unrelated output: {output_path}")
        else:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(
                prefix=output_path.name + ".", suffix=".tmp", dir=output_path.parent
            )
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                    stream.write(assembled)
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.link(temporary, output_path)
                except FileExistsError:
                    if sha256_file(output_path) != expected_digest:
                        raise FileExistsError(f"Refusing to overwrite unrelated output: {output_path}")
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        self._state["output_sha256"] = expected_digest
        self._save()
        return output_path

    def _save(self, *, exclusive: bool = False) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = _lock_path(self.path)
        descriptor = _acquire_writer_lock(lock)
        try:
            if exclusive and self.path.exists():
                raise FileExistsError(f"Checkpoint already exists: {self.path}")
            if not exclusive and self.path.exists():
                try:
                    latest = json.loads(self.path.read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                    raise CheckpointError("Existing checkpoint became unreadable; update refused.") from exc
                if not isinstance(latest, dict):
                    raise CheckpointError("Existing checkpoint root is invalid; update refused.")
                immutable = ("version", "input_sha256", "glossary_sha256", "model", "provider", "glossary_version", "chunk_hashes")
                if any(latest.get(key) != self._state.get(key) for key in immutable):
                    raise CheckpointError("Checkpoint identity changed during update.")
                merged = latest.get("completed")
                if not isinstance(merged, dict):
                    raise CheckpointError("Existing checkpoint completion map is invalid.")
                for index, record in self._state["completed"].items():
                    previous = merged.get(index)
                    if previous is not None and previous != record:
                        raise CheckpointError("Concurrent writer recorded a conflicting chunk.")
                    merged[index] = record
                self._state["completed"] = merged
                latest_output = latest.get("output_sha256")
                current_output = self._state.get("output_sha256")
                if latest_output and current_output and latest_output != current_output:
                    raise CheckpointError("Concurrent writer recorded a conflicting output digest.")
                if latest_output and not current_output:
                    self._state["output_sha256"] = latest_output
                self._state["status"] = "complete" if len(merged) == len(self.chunk_hashes) else "running"
            fd, temporary = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump(self._state, stream, ensure_ascii=False, sort_keys=True)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        finally:
            _release_writer_lock(descriptor)
