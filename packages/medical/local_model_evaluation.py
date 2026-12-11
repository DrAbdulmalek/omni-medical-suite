"""Read-only local-model preflight and synthetic medical translation evaluation.

No model is downloaded, installed, removed, or selected automatically. Network
probes and benchmarks are opt-in and restricted to loopback Ollama endpoints.
Benchmark results are engineering measurements, never clinical validation.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Sequence


class EvaluationError(ValueError):
    """Raised when local evaluation inputs violate safety constraints."""


class FitStatus(str, Enum):
    FIT = "FIT"
    CAUTION = "CAUTION"
    NO_FIT = "NO_FIT"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class HardwareSnapshot:
    os_name: str
    os_release: str
    cpu_count: int | None
    ram_total_bytes: int | None
    ram_available_bytes: int | None
    gpu_name: str | None
    gpu_vram_bytes: int | None
    disk_free_bytes: int | None


@dataclass(frozen=True)
class ModelFit:
    status: FitStatus
    estimated_required_bytes: int | None
    estimated_available_bytes: int | None
    assumptions: tuple[str, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class OllamaBenchmark:
    model: str
    load_duration_ns: int | None
    prompt_eval_count: int | None
    prompt_eval_duration_ns: int | None
    eval_count: int | None
    eval_duration_ns: int | None
    total_duration_ns: int | None
    tokens_per_second: float | None
    measured: bool = True


def _read_meminfo() -> tuple[int | None, int | None]:
    try:
        values: dict[str, int] = {}
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            key, raw = line.split(":", 1)
            match = re.search(r"(\d+)\s+kB", raw)
            if match:
                values[key] = int(match.group(1)) * 1024
        return values.get("MemTotal"), values.get("MemAvailable")
    except (OSError, ValueError):
        return None, None


def detect_hardware(*, disk_path: str | Path = ".") -> HardwareSnapshot:
    """Collect a best-effort, read-only snapshot; unknown fields remain None."""
    total, available = _read_meminfo()
    gpu_name = None
    gpu_vram = None
    executable = shutil.which("nvidia-smi")
    if executable:
        try:
            result = subprocess.run(
                [executable, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=2, check=False,
            )
            if result.returncode == 0 and result.stdout.strip():
                first = result.stdout.strip().splitlines()[0].split(",", 1)
                if len(first) == 2 and first[1].strip().isdigit():
                    gpu_name = first[0].strip() or None
                    gpu_vram = int(first[1].strip()) * 1024 * 1024
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        disk_free = shutil.disk_usage(Path(disk_path)).free
    except OSError:
        disk_free = None
    return HardwareSnapshot(
        os_name=platform.system(),
        os_release=platform.release(),
        cpu_count=os.cpu_count(),
        ram_total_bytes=total,
        ram_available_bytes=available,
        gpu_name=gpu_name,
        gpu_vram_bytes=gpu_vram,
        disk_free_bytes=disk_free,
    )


def estimate_model_fit(
    hardware: HardwareSnapshot,
    *,
    model_size_bytes: int | None,
    context_tokens: int | None,
    kv_cache_bytes_per_token: int | None,
    disk_required_bytes: int | None = None,
    headroom_ratio: float = 0.20,
) -> ModelFit:
    """Conservative fit estimate; missing architecture data never yields FIT."""
    if not 0.05 <= headroom_ratio <= 0.80:
        raise EvaluationError("headroom_ratio must be between 0.05 and 0.80")
    if (model_size_bytes is None or context_tokens is None
            or kv_cache_bytes_per_token is None
            or min(model_size_bytes, context_tokens, kv_cache_bytes_per_token) <= 0):
        return ModelFit(FitStatus.UNKNOWN, None, None, (),
                        ("Model size, context, or KV-cache metadata is unknown.",))
    weights_and_cache = model_size_bytes + context_tokens * kv_cache_bytes_per_token
    required = int(weights_and_cache * (1.0 + headroom_ratio))
    available_ram = hardware.ram_available_bytes
    available_vram = hardware.gpu_vram_bytes
    if available_ram is None:
        return ModelFit(FitStatus.UNKNOWN, required, None,
                        ("Weights + KV cache + runtime headroom estimate.",),
                        ("Available system RAM is unknown.",))
    # A combined RAM+VRAM sum is only a possible offload pool, not proof that
    # this model/runtime can split layers or KV cache across those devices.
    pooled_available = available_ram + (available_vram or 0)
    warnings: list[str] = []
    if disk_required_bytes is not None:
        if disk_required_bytes < 0:
            raise EvaluationError("disk_required_bytes cannot be negative")
        if hardware.disk_free_bytes is None:
            warnings.append("Free disk space is unknown.")
        elif hardware.disk_free_bytes < disk_required_bytes:
            return ModelFit(FitStatus.NO_FIT, required, pooled_available,
                            ("Weights + KV cache + runtime headroom estimate.",),
                            ("Insufficient free disk space for the declared artifact.",))
    if available_ram < required and pooled_available < required:
        return ModelFit(FitStatus.NO_FIT, required, pooled_available,
                        ("Weights + KV cache + runtime headroom estimate.",),
                        ("Estimated working set exceeds available RAM and reported VRAM combined.",))
    if available_ram < required:
        warnings.append(
            "Fit depends on GPU offload; layer placement and runtime allocation are not modeled."
        )
        return ModelFit(FitStatus.CAUTION, required, pooled_available,
                        ("Weights + KV cache + runtime headroom estimate.",), tuple(warnings))
    if available_ram < int(required * 1.25):
        warnings.append("Fit is marginal; runtime fragmentation and other processes may cause OOM.")
        return ModelFit(FitStatus.CAUTION, required, available_ram,
                        ("Weights + KV cache + runtime headroom estimate.",), tuple(warnings))
    return ModelFit(FitStatus.FIT, required, available_ram,
                    ("Weights + KV cache + runtime headroom estimate.",), tuple(warnings))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Prevent a loopback Ollama request from being redirected off-host."""

    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _open_loopback_request(request, *, timeout: float):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    return opener.open(request, timeout=timeout)


def _validated_ollama_url(base_url: str) -> str:
    parsed = urllib.parse.urlsplit(base_url)
    if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in {"", "/"}):
        raise EvaluationError("Ollama URL must be plain HTTP on localhost, 127.0.0.1, or ::1 only.")
    return base_url.rstrip("/")


def probe_ollama(base_url: str = "http://127.0.0.1:11434", *, timeout: float = 2.0) -> dict[str, Any]:
    """Opt-in, read-only /api/tags probe restricted to loopback."""
    if not 0.1 <= timeout <= 10:
        raise EvaluationError("timeout must be between 0.1 and 10 seconds")
    url = _validated_ollama_url(base_url) + "/api/tags"
    request = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with _open_loopback_request(request, timeout=timeout) as response:
            payload = json.loads(response.read(2_000_001).decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvaluationError("Local Ollama probe failed or returned invalid JSON.") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("models", []), list):
        raise EvaluationError("Local Ollama response schema is invalid.")
    return {"reachable": True, "model_count": len(payload.get("models", []))}


def benchmark_ollama(
    model: str,
    synthetic_prompt: str,
    *,
    base_url: str = "http://127.0.0.1:11434",
    timeout: float = 120.0,
) -> OllamaBenchmark:
    """Run an explicit single synthetic prompt benchmark; never persists prompt/output."""
    base = _validated_ollama_url(base_url)
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", model):
        raise EvaluationError("Invalid local model identifier.")
    if not isinstance(synthetic_prompt, str) or not synthetic_prompt.strip() or len(synthetic_prompt) > 4000:
        raise EvaluationError("A non-empty synthetic prompt of at most 4000 characters is required.")
    if not 1 <= timeout <= 300:
        raise EvaluationError("timeout must be between 1 and 300 seconds")
    body = json.dumps({"model": model, "prompt": synthetic_prompt, "stream": False},
                      ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        base + "/api/generate", data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    started = time.perf_counter_ns()
    try:
        with _open_loopback_request(request, timeout=timeout) as response:
            payload = json.loads(response.read(2_000_001).decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvaluationError("Local Ollama benchmark failed or returned invalid JSON.") from exc
    elapsed = time.perf_counter_ns() - started
    if not isinstance(payload, dict) or not isinstance(payload.get("response"), str):
        raise EvaluationError("Local Ollama generation response schema is invalid.")
    count = payload.get("eval_count")
    duration = payload.get("eval_duration")
    tps = (float(count) * 1_000_000_000 / float(duration)
           if isinstance(count, int) and count >= 0 and isinstance(duration, int) and duration > 0
           else None)
    return OllamaBenchmark(
        model=model,
        load_duration_ns=payload.get("load_duration") if isinstance(payload.get("load_duration"), int) else None,
        prompt_eval_count=payload.get("prompt_eval_count") if isinstance(payload.get("prompt_eval_count"), int) else None,
        prompt_eval_duration_ns=payload.get("prompt_eval_duration") if isinstance(payload.get("prompt_eval_duration"), int) else None,
        eval_count=count if isinstance(count, int) else None,
        eval_duration_ns=duration if isinstance(duration, int) else None,
        total_duration_ns=payload.get("total_duration") if isinstance(payload.get("total_duration"), int) else elapsed,
        tokens_per_second=tps,
    )


def compare_ollama_models(
    models: Sequence[str],
    synthetic_prompt: str,
    *,
    base_url: str = "http://127.0.0.1:11434",
    timeout: float = 120.0,
) -> list[dict[str, Any]]:
    """Benchmark only the explicitly listed local models, sequentially."""
    if not models or len(models) != len(set(models)):
        raise EvaluationError("Provide a non-empty list of unique, explicit model identifiers.")
    return [
        asdict(benchmark_ollama(
            model, synthetic_prompt, base_url=base_url, timeout=timeout
        ))
        for model in models
    ]


@dataclass(frozen=True)
class MedicalEvalCase:
    case_id: str
    category: str
    source: str
    expected: str
    protected_spans: tuple[str, ...] = ()


def evaluate_medical_outputs(
    cases: Sequence[MedicalEvalCase],
    outputs_by_model: Mapping[str, Mapping[str, str]],
) -> dict[str, Any]:
    """Score synthetic translations for exact reference and protected-span retention."""
    if not cases:
        raise EvaluationError("At least one synthetic evaluation case is required.")
    ids = [case.case_id for case in cases]
    if len(ids) != len(set(ids)):
        raise EvaluationError("Evaluation case identifiers must be unique.")
    report: dict[str, Any] = {"evaluation_kind": "synthetic_translation_only", "models": {}}
    for model, outputs in outputs_by_model.items():
        rows = []
        exact = protected_total = protected_kept = 0
        for case in cases:
            output = outputs.get(case.case_id, "")
            is_exact = output.strip() == case.expected.strip()
            exact += int(is_exact)
            missing = [span for span in case.protected_spans if span not in output]
            protected_total += len(case.protected_spans)
            protected_kept += len(case.protected_spans) - len(missing)
            rows.append({
                "case_id": case.case_id, "category": case.category,
                "exact_match": is_exact, "missing_protected_spans": missing,
                "needs_human_review": bool(missing) or not is_exact,
            })
        report["models"][model] = {
            "cases": rows,
            "exact_match_rate": exact / len(cases),
            "protected_span_retention": protected_kept / protected_total if protected_total else 1.0,
            "case_count": len(cases),
            "clinical_validation": False,
        }
    return report
