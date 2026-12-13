#!/usr/bin/env python3
"""Run a real, synthetic-only TranslateBooksWithLLMs CLI/Ollama integration.

The upstream TBL checkout is fetched separately by CI at a pinned commit. This
script does not vendor or modify upstream code. It exercises TBL's real CLI,
glossary loader, Ollama provider, SQLite checkpoint persistence, crash recovery,
and native --resume command. No clinical or copyrighted material is used.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time


REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))


def _read_job(db_path: Path):
    if not db_path.is_file():
        return None
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2) as conn:
            row = conn.execute(
                "SELECT translation_id, status, progress FROM translation_jobs "
                "ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            progress = json.loads(row[2] or "{}")
            chunks = conn.execute(
                "SELECT chunk_index, translated_text FROM checkpoint_chunks "
                "WHERE translation_id=? AND phase='translate' AND status='completed' "
                "ORDER BY chunk_index",
                (row[0],),
            ).fetchall()
            try:
                current_chunk_index = int(progress.get("current_chunk_index", -1))
            except (TypeError, ValueError):
                current_chunk_index = -1
            highest_saved = max((int(index) for index, _ in chunks), default=-1)
            return {
                "id": row[0],
                "status": row[1],
                "total": int(progress.get("total_chunks") or 0),
                "current_chunk_index": current_chunk_index,
                "cursor_caught_up": current_chunk_index >= highest_saved,
                "completed": chunks,
            }
    except (sqlite3.Error, json.JSONDecodeError, OSError, TypeError, ValueError):
        return None


def _run_resume(tbl_root: Path, job_id: str, env: dict[str, str], log_path: Path) -> int:
    from packages.medical.tbl_interop import build_tbl_resume_args

    command = build_tbl_resume_args(job_id) + ["--no-color"]
    with log_path.open("w", encoding="utf-8") as log:
        result = subprocess.run(
            command,
            cwd=tbl_root,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=1800,
            check=False,
        )
    return result.returncode


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: run_tbl_upstream_smoke.py /path/to/pinned/TBL/checkout", file=sys.stderr)
        return 2

    tbl_root = Path(sys.argv[1]).resolve()
    if not (tbl_root / "translate.py").is_file() or not (tbl_root / "src/core/job/runner.py").is_file():
        print("TBL checkout is incomplete", file=sys.stderr)
        return 2

    env = os.environ.copy()
    env.update({
        "API_ENDPOINT": "http://127.0.0.1:11434/api/generate",
        "OLLAMA_API_ENDPOINT": "http://127.0.0.1:11434/api/generate",
        "DEFAULT_MODEL": os.environ.get("TBL_SMOKE_MODEL", "qwen3:0.6b"),
        "LLM_PROVIDER": "ollama",
        "MAX_TOKENS_PER_CHUNK": "48",
        "PARALLEL_TRANSLATIONS": "1",
        "OLLAMA_NUM_CTX": "4096",
        "REQUEST_TIMEOUT": "300",
        "WRITE_FAILURE_REPORT": "false",
        "NOTIFY_ON_SUCCESS": "false",
        "NOTIFY_ON_FAILURE": "false",
        "NOTIFY_ON_INTERRUPTION": "false",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    })
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(key, None)
        os.environ.pop(key, None)
    # Force the upstream CLI onto the local Ollama provider; do not let an
    # inherited cloud credential become a silent fallback path.
    for key in (
        "OPENAI_API_KEY", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY", "DEEPSEEK_API_KEY", "MISTRAL_API_KEY",
        "AZURE_OPENAI_API_KEY",
    ):
        env.pop(key, None)
        os.environ.pop(key, None)

    # Import TBL only after its root is selected as cwd and the isolated runtime
    # environment is installed, so config/database/proxy settings match the
    # subprocess and remain separate from the Omni repository.
    os.environ.update(env)
    os.chdir(tbl_root)
    sys.path.insert(0, str(tbl_root))
    from translate import build_parser
    from src.core.job.config import JobConfig
    from packages.medical.tbl_book_workflow import prepare_tbl_book_context
    from packages.medical.dictionary_router import SpecialtyDictionaryRouter
    from packages.medical.translation_memory import ExactTranslationMemory

    with tempfile.TemporaryDirectory(prefix="omni-tbl-runtime-") as temp:
        work = Path(temp)
        source = work / "synthetic-orthopaedic-chapter.txt"
        glossary = work / "synthetic-medical-en-ar.json"
        output = work / "translated-synthetic-chapter.txt"

        paragraph = (
            "The femoral neck connects the femoral head to the femoral shaft. "
            "A closed fracture is described in this synthetic training passage. "
            "There is no fever and no evidence of infection. "
            "The patient is advised to protect weight bearing and attend follow-up imaging."
        )
        source.write_text("\n\n".join(paragraph for _ in range(16)), encoding="utf-8")

        approved_rows = [{
            "source_term": "femoral neck",
            "target_term": "عنق الفخذ",
            "category": "anatomy",
            "status": "trusted",
            "evidence_type": "explicit_translation",
            "validation": {"human_validated": True, "semantic_validated": True},
        }]
        context = prepare_tbl_book_context(
            input_path=source,
            output_path=output,
            glossary_path=glossary,
            model=env["DEFAULT_MODEL"],
            approved_glossary_rows=approved_rows,
            terminology_phrases=[],
            approved_to_create_glossary=True,
            specialty="orthopedic_surgery",
            translation_memory=ExactTranslationMemory([]),
            dictionary_router=SpecialtyDictionaryRouter("orthopedic_surgery"),
        )
        if context.glossary_stats.get("approved") != 1:
            raise RuntimeError(f"Expected one approved glossary term: {context.glossary_stats}")

        # Exercise the upstream CLI parser and its actual JSON glossary loader
        # before starting the model-backed job.
        args = list(context.cli_args[2:])
        parsed = build_parser().parse_args(args)
        job = JobConfig.from_cli_args(parsed)
        if job.prompt_options.get("glossary_terms", {}).get("femoral neck") != "عنق الفخذ":
            raise RuntimeError("TBL did not load the approved medical glossary mapping")

        db_path = tbl_root / "data" / "jobs.db"
        first_log = work / "first-attempt.log"
        command = list(context.cli_args) + ["--no-color"]
        with first_log.open("w", encoding="utf-8") as log:
            process = subprocess.Popen(
                command,
                cwd=tbl_root,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            deadline = time.monotonic() + 420
            checkpoint = None
            while time.monotonic() < deadline:
                checkpoint = _read_job(db_path)
                if checkpoint and checkpoint["total"] > 1:
                    done = len(checkpoint["completed"])
                    # TBL persists the chunk row and progress cursor in two
                    # separate SQLite commits. Do not kill between those
                    # commits: resume would legitimately see a stale cursor
                    # and re-run a chunk that was already written.
                    if (0 < done < checkpoint["total"]
                            and checkpoint["cursor_caught_up"]):
                        break
                if process.poll() is not None:
                    break
                time.sleep(0.5)

            if (not checkpoint or checkpoint["total"] <= 1
                    or not (0 < len(checkpoint["completed"]) < checkpoint["total"])
                    or not checkpoint["cursor_caught_up"]):
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=20)
                details = first_log.read_text(encoding="utf-8", errors="replace")[-6000:]
                raise RuntimeError(
                    "Could not observe a persisted partial TBL job for resume testing. "
                    f"Checkpoint={checkpoint!r}\nTBL log tail:\n{details}"
                )

            job_id = checkpoint["id"]
            before = {int(index): translated for index, translated in checkpoint["completed"]}
            process.kill()  # Simulate an abrupt runner/process loss after a saved chunk.
            process.wait(timeout=20)

        resume_log = work / "resume.log"
        exit_code = _run_resume(tbl_root, job_id, env, resume_log)
        if exit_code != 0:
            details = resume_log.read_text(encoding="utf-8", errors="replace")[-8000:]
            raise RuntimeError(f"TBL --resume failed with exit code {exit_code}:\n{details}")

        final = _read_job(db_path)
        if not final or final["id"] != job_id:
            raise RuntimeError("TBL resume did not preserve the original job record")
        after = {int(index): translated for index, translated in final["completed"]}
        if not before or any(after.get(index) != value for index, value in before.items()):
            raise RuntimeError("TBL resume changed a previously completed chunk")
        if final["total"] <= 1 or len(after) != final["total"] or final["status"] != "completed":
            raise RuntimeError(
                f"TBL resume did not complete every chunk: "
                f"status={final['status']}, completed={len(after)}, total={final['total']}"
            )
        if not output.is_file() or not output.read_text(encoding="utf-8").strip():
            raise RuntimeError("TBL did not create a non-empty translated output")

        print(
            "TBL_UPSTREAM_RUNTIME_SMOKE=PASS "
            f"model={env['DEFAULT_MODEL']} job={job_id} "
            f"chunks={final['total']} resumed_from={len(before)} "
            "glossary=loaded output=nonempty"
        )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"TBL_UPSTREAM_RUNTIME_SMOKE=FAIL {type(exc).__name__}: {exc}", file=sys.stderr)
        raise
