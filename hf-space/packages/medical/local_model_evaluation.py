"""Read-only local-model preflight and synthetic medical translation evaluation.

No model is downloaded, installed, removed, or selected automatically. Network
probes and benchmarks are opt-in and restricted to loopback Ollama endpoints.
Benchmark results are engineering measurements, never clinical validation.
"""
from __future__ import annotations

import ipaddress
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
    gpu_vram_available_bytes: int | None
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
                [executable, "--query-gpu=name,memory.free", "--format=csv,noheader,nounits"],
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
        gpu_vram_available_bytes=gpu_vram,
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
    required_values = (model_size_bytes, context_tokens, kv_cache_bytes_per_token)
    if any(
        not isinstance(value, int) or isinstance(value, bool) or value <= 0
        for value in required_values
    ):
        return ModelFit(FitStatus.UNKNOWN, None, None, (),
                        ("Model size, context, or KV-cache metadata is unknown or invalid.",))
    weights_and_cache = model_size_bytes + context_tokens * kv_cache_bytes_per_token
    required = int(weights_and_cache * (1.0 + headroom_ratio))
    available_ram = hardware.ram_available_bytes
    available_vram = hardware.gpu_vram_available_bytes
    if available_ram is None:
        return ModelFit(FitStatus.UNKNOWN, required, None,
                        ("Weights + KV cache + runtime headroom estimate.",),
                        ("Available system RAM is unknown.",))
    # A combined RAM+VRAM sum is only a possible offload pool, not proof that
    # this model/runtime can split layers or KV cache across those devices.
    pooled_available = available_ram + (available_vram or 0)
    warnings: list[str] = []
    disk_unknown = True
    if disk_required_bytes is not None:
        if (not isinstance(disk_required_bytes, int) or isinstance(disk_required_bytes, bool)
                or disk_required_bytes < 0):
            raise EvaluationError("disk_required_bytes must be a non-negative integer")
        if hardware.disk_free_bytes is None:
            warnings.append("Free disk space is unknown.")
        elif hardware.disk_free_bytes < disk_required_bytes:
            return ModelFit(FitStatus.NO_FIT, required, pooled_available,
                            ("Weights + KV cache + runtime headroom estimate.",),
                            ("Insufficient free disk space for the declared artifact.",))
        else:
            disk_unknown = False
    else:
        warnings.append("Required artifact size is unknown; disk fit cannot be established.")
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
    if disk_unknown:
        return ModelFit(FitStatus.CAUTION, required, available_ram,
                        ("Weights + KV cache + runtime headroom estimate.",), tuple(warnings))
    if available_ram < int(required * 1.25):
        warnings.append("Fit is marginal; runtime fragmentation and other processes may cause OOM.")
        return ModelFit(FitStatus.CAUTION, required, available_ram,
                        ("Weights + KV cache + runtime headroom estimate.",), tuple(warnings))
    return ModelFit(FitStatus.FIT, required, available_ram,
                    ("Weights + KV cache + runtime headroom estimate.",), tuple(warnings))



def suggest_safe_context_length(
    hardware: HardwareSnapshot,
    *,
    model_size_bytes: int | None,
    kv_cache_bytes_per_token: int | None,
    model_context_limit: int | None,
    headroom_ratio: float = 0.20,
) -> dict[str, Any]:
    """Estimate a RAM-only context ceiling; never changes runtime settings."""
    values = (model_size_bytes, kv_cache_bytes_per_token, model_context_limit)
    if (any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in values)
            or hardware.ram_available_bytes is None
            or not 0.05 <= headroom_ratio <= 0.80):
        return {"status": "UNKNOWN", "automatic_context_change": False}
    usable = int(hardware.ram_available_bytes * (1.0 - headroom_ratio))
    base_required = int(model_size_bytes * (1.0 + headroom_ratio))
    remaining = usable - base_required
    if remaining < kv_cache_bytes_per_token:
        return {
            "status": "NO_FIT",
            "automatic_context_change": False,
            "reason": "insufficient_memory_for_minimum_context",
        }
    suggested = min(remaining // kv_cache_bytes_per_token, model_context_limit)
    return {
        "status": "ESTIMATE",
        "suggested_context_tokens": int(suggested),
        "model_context_limit": model_context_limit,
        "usable_ram_bytes": usable,
        "weights_and_runtime_estimate_bytes": base_required,
        "kv_cache_bytes_per_token": kv_cache_bytes_per_token,
        "basis": "ram_only_estimate_not_measurement",
        "automatic_context_change": False,
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Prevent a loopback Ollama request from being redirected off-host."""

    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _open_loopback_request(request, *, timeout: float):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    return opener.open(request, timeout=timeout)


def _validated_ollama_url(base_url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(base_url)
        host = parsed.hostname
        port = parsed.port
        port = 11434 if port is None else port
        address = ipaddress.ip_address(host) if host else None
    except (TypeError, ValueError) as exc:
        raise EvaluationError("Ollama URL must use a literal loopback IP address and valid port.") from exc
    if (parsed.scheme != "http" or address not in {
            ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("::1")
        }
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in {"", "/"} or not 1 <= port <= 65535):
        raise EvaluationError("Ollama URL must be plain HTTP on literal 127.0.0.1 or ::1 only.")
    return base_url.rstrip("/")


def probe_ollama(
    base_url: str = "http://127.0.0.1:11434",
    *,
    timeout: float = 2.0,
    consent: bool = False,
) -> dict[str, Any]:
    """Explicitly approved, read-only /api/tags probe restricted to loopback."""
    if consent is not True:
        raise PermissionError("Ollama probing requires explicit opt-in consent.")
    if not 0.1 <= timeout <= 10:
        raise EvaluationError("timeout must be between 0.1 and 10 seconds")
    url = _validated_ollama_url(base_url) + "/api/tags"
    request = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with _open_loopback_request(request, timeout=timeout) as response:
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise EvaluationError("Local Ollama probe response exceeded the 2 MB safety limit.")
            payload = json.loads(raw.decode("utf-8"))
    except EvaluationError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvaluationError("Local Ollama probe failed or returned invalid JSON.") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("models", []), list):
        raise EvaluationError("Local Ollama response schema is invalid.")
    return {"reachable": True, "model_count": len(payload.get("models", []))}


_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")


def _validate_model_id(model: str) -> str:
    if (not isinstance(model, str) or not _MODEL_ID_RE.fullmatch(model)
            or ".." in model or model.endswith("/")):
        raise EvaluationError("Invalid local model identifier.")
    return model


def _generate_ollama(
    model: str,
    synthetic_prompt: str,
    *,
    base_url: str,
    timeout: float,
) -> tuple[dict[str, Any], int]:
    """Generate one synthetic response in memory; never persists prompt/output."""
    base = _validated_ollama_url(base_url)
    _validate_model_id(model)
    if not isinstance(synthetic_prompt, str) or not synthetic_prompt.strip() or len(synthetic_prompt) > 4000:
        raise EvaluationError("A non-empty synthetic prompt of at most 4000 characters is required.")
    if not 1 <= timeout <= 300:
        raise EvaluationError("timeout must be between 1 and 300 seconds")
    body = json.dumps({
        "model": model,
        "prompt": synthetic_prompt,
        "stream": False,
        "options": {"temperature": 0, "seed": 42},
    }, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        base + "/api/generate", data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    started = time.perf_counter_ns()
    try:
        with _open_loopback_request(request, timeout=timeout) as response:
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise EvaluationError("Local Ollama response exceeded the 2 MB safety limit.")
            payload = json.loads(raw.decode("utf-8"))
    except EvaluationError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvaluationError("Local Ollama generation failed or returned invalid JSON.") from exc
    elapsed = time.perf_counter_ns() - started
    if not isinstance(payload, dict) or not isinstance(payload.get("response"), str):
        raise EvaluationError("Local Ollama generation response schema is invalid.")
    return payload, elapsed


def benchmark_ollama(
    model: str,
    synthetic_prompt: str,
    *,
    base_url: str = "http://127.0.0.1:11434",
    timeout: float = 120.0,
    consent: bool = False,
    local_model_confirmed: bool = False,
    synthetic_data_confirmed: bool = False,
) -> OllamaBenchmark:
    """Run an explicitly approved synthetic prompt benchmark; no output is persisted."""
    if (consent is not True or local_model_confirmed is not True
            or synthetic_data_confirmed is not True):
        raise PermissionError(
            "Benchmarking requires opt-in plus explicit local-model and synthetic-data attestations."
        )
    payload, elapsed = _generate_ollama(
        model, synthetic_prompt, base_url=base_url, timeout=timeout
    )
    count = payload.get("eval_count")
    duration = payload.get("eval_duration")
    tps = (float(count) * 1_000_000_000 / float(duration)
           if isinstance(count, int) and not isinstance(count, bool) and count >= 0
           and isinstance(duration, int) and not isinstance(duration, bool) and duration > 0
           else None)
    return OllamaBenchmark(
        model=model,
        load_duration_ns=payload.get("load_duration") if isinstance(payload.get("load_duration"), int) else None,
        prompt_eval_count=payload.get("prompt_eval_count") if isinstance(payload.get("prompt_eval_count"), int) else None,
        prompt_eval_duration_ns=payload.get("prompt_eval_duration") if isinstance(payload.get("prompt_eval_duration"), int) else None,
        eval_count=count if isinstance(count, int) and not isinstance(count, bool) else None,
        eval_duration_ns=duration if isinstance(duration, int) and not isinstance(duration, bool) else None,
        total_duration_ns=payload.get("total_duration") if isinstance(payload.get("total_duration"), int) else elapsed,
        tokens_per_second=tps,
    )


def compare_ollama_models(
    models: Sequence[str],
    synthetic_prompt: str,
    *,
    base_url: str = "http://127.0.0.1:11434",
    timeout: float = 120.0,
    consent: bool = False,
    local_model_confirmed: bool = False,
    synthetic_data_confirmed: bool = False,
) -> list[dict[str, Any]]:
    """Benchmark only explicitly listed, caller-confirmed local models sequentially."""
    if (consent is not True or local_model_confirmed is not True
            or synthetic_data_confirmed is not True):
        raise PermissionError(
            "Model comparison requires opt-in plus explicit local-model and synthetic-data attestations."
        )
    if not models or any(not isinstance(model, str) for model in models) or len(models) != len(set(models)):
        raise EvaluationError("Provide a non-empty list of unique, explicit model identifiers.")
    for model in models:
        _validate_model_id(model)
    return [
        asdict(benchmark_ollama(
            model, synthetic_prompt, base_url=base_url, timeout=timeout,
            consent=True, local_model_confirmed=True, synthetic_data_confirmed=True
        ))
        for model in models
    ]


def evaluate_ollama_medical_cases(
    cases: Sequence["MedicalEvalCase"],
    models: Sequence[str],
    *,
    base_url: str = "http://127.0.0.1:11434",
    timeout: float = 120.0,
    consent: bool = False,
    local_model_confirmed: bool = False,
    synthetic_data_confirmed: bool = False,
) -> dict[str, Any]:
    """Run the same synthetic medical cases on explicitly named local models.

    Generated translations stay in memory for scoring and are not included in
    the returned report or written to disk.
    """
    if (consent is not True or local_model_confirmed is not True
            or synthetic_data_confirmed is not True):
        raise PermissionError(
            "Synthetic evaluation requires opt-in plus explicit local-model and synthetic-data attestations."
        )
    if not cases or len({case.case_id for case in cases}) != len(cases):
        raise EvaluationError("Provide non-empty synthetic cases with unique identifiers.")
    if not models or any(not isinstance(model, str) for model in models) or len(models) != len(set(models)):
        raise EvaluationError("Provide a non-empty list of unique, explicit model identifiers.")
    for model in models:
        _validate_model_id(model)
    outputs_by_model: dict[str, dict[str, str]] = {}
    for model in models:
        model_outputs: dict[str, str] = {}
        for case in cases:
            prompt = (
                "Translate the following English medical text into Arabic. "
                "Preserve anatomy, negation, all numbers, decimal separators, "
                "drug strengths, units, concentrations, routes, and frequencies. "
                "Return only the Arabic translation.\n\n"
                f"TEXT:\n{case.source}"
            )
            payload, _elapsed = _generate_ollama(
                model, prompt, base_url=base_url, timeout=timeout
            )
            model_outputs[case.case_id] = payload["response"]
        outputs_by_model[model] = model_outputs
    report = evaluate_medical_outputs(cases, outputs_by_model)
    report["execution"] = "explicit_opt_in_local_loopback_only"
    report["generated_text_persisted"] = False
    return report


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
        by_category: dict[str, list[int]] = {}
        for case in cases:
            raw_output = outputs.get(case.case_id, "")
            output = raw_output if isinstance(raw_output, str) else ""
            is_exact = output.strip() == case.expected.strip()
            exact += int(is_exact)
            missing = [span for span in case.protected_spans if span not in output]
            kept = len(case.protected_spans) - len(missing)
            protected_total += len(case.protected_spans)
            protected_kept += kept
            category = by_category.setdefault(case.category, [0, 0, 0, 0])
            category[0] += int(is_exact)
            category[1] += 1
            category[2] += kept
            category[3] += len(case.protected_spans)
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
            "category_metrics": {
                category: {
                    "exact_match_rate": values[0] / values[1],
                    "protected_span_retention": values[2] / values[3] if values[3] else 1.0,
                    "case_count": values[1],
                    "protected_span_count": values[3],
                }
                for category, values in sorted(by_category.items())
            },
            "clinical_validation": False,
        }
    return report
