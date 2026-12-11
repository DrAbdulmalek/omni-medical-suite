"""Read-only, offline-first preflight and opt-in local model evaluation.

No model is downloaded, installed, removed, or selected automatically. The
Ollama probe accepts loopback URLs only. Resource-fit results are advisory.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import math
import os
import platform
import re
import shutil
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/_-]{0,127}$")


def _valid_safety_fraction(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and 0 <= value < 1
    )


def valid_model_identifier(value: str) -> bool:
    return isinstance(value, str) and ".." not in value and bool(_MODEL_ID_RE.fullmatch(value))


def _memory_bytes() -> tuple[int | None, int | None]:
    try:
        import psutil  # type: ignore
        vm = psutil.virtual_memory()
        return int(vm.total), int(vm.available)
    except (ImportError, OSError, AttributeError):
        pass
    if hasattr(os, "sysconf"):
        try:
            page = int(os.sysconf("SC_PAGE_SIZE"))
            total = page * int(os.sysconf("SC_PHYS_PAGES"))
            available = page * int(os.sysconf("SC_AVPHYS_PAGES"))
            return total, available
        except (ValueError, OSError, TypeError):
            pass
    return None, None


def collect_hardware_report(storage_path: str | Path = ".") -> dict[str, Any]:
    """Collect OS/CPU/RAM/free-disk facts without changing host state."""
    total, available = _memory_bytes()
    try:
        disk_free = int(shutil.disk_usage(Path(storage_path)).free)
    except OSError:
        disk_free = None
    return {
        "os": platform.platform(),
        "architecture": platform.machine() or None,
        "cpu": platform.processor() or None,
        "logical_cpu_count": os.cpu_count(),
        "ram_total_bytes": total,
        "ram_available_bytes": available,
        "gpu_vram_bytes": None,
        "gpu_status": "unknown_not_probed",
        "disk_free_bytes": disk_free,
        "storage_path": str(Path(storage_path)),
        "read_only": True,
    }


def estimate_model_fit(
    metadata: dict[str, Any],
    hardware: dict[str, Any],
    *,
    context_length: int | None = None,
    safety_fraction: float = 0.20,
) -> dict[str, Any]:
    """Conservative RAM-only estimate; unknown metadata never reports FIT."""
    if "model_id" in metadata and not valid_model_identifier(metadata["model_id"]):
        return {"status": "UNKNOWN", "reason": "malformed_model_identifier"}
    size = metadata.get("weights_bytes")
    kv_per_token = metadata.get("kv_cache_bytes_per_token")
    context = context_length if context_length is not None else metadata.get("context_length")
    available = hardware.get("ram_available_bytes")
    if not all(type(v) is int and v > 0 for v in (size, kv_per_token, context, available)):
        return {"status": "UNKNOWN", "reason": "missing_or_invalid_weights_kv_context_or_available_ram"}
    if not _valid_safety_fraction(safety_fraction):
        return {"status": "UNKNOWN", "reason": "invalid_safety_fraction"}
    ratio = metadata.get("runtime_overhead_ratio", 0.20)
    if not isinstance(ratio, (int, float)) or isinstance(ratio, bool) or not math.isfinite(ratio) or ratio < 0 or ratio > 5:
        return {"status": "UNKNOWN", "reason": "invalid_runtime_overhead_ratio"}
    runtime = int(size * ratio)
    kv_bytes = kv_per_token * context
    required = size + runtime + kv_bytes
    usable = int(available * (1 - safety_fraction))
    disk_required = metadata.get("download_bytes")
    disk_free = hardware.get("disk_free_bytes")
    if disk_required is not None:
        if type(disk_required) is not int or disk_required <= 0 or type(disk_free) is not int:
            return {"status": "UNKNOWN", "reason": "download_size_or_free_disk_unknown"}
        if disk_required > disk_free:
            return {"status": "NO_FIT", "reason": "insufficient_free_disk",
                    "download_bytes": disk_required, "disk_free_bytes": disk_free}
    return {
        "status": "FIT" if required <= usable else "NO_FIT",
        "weights_bytes": size,
        "runtime_overhead_estimate_bytes": runtime,
        "kv_cache_estimate_bytes": kv_bytes,
        "required_estimate_bytes": required,
        "available_ram_bytes": available,
        "usable_ram_after_safety_margin_bytes": usable,
        "context_length": context,
        "basis": "estimate_not_measurement",
        "gpu_memory_included": False,
        "disk_status": "sufficient" if disk_required is not None else "not_assessed",
    }


def probe_ollama(base_url: str = "http://127.0.0.1:11434", *, timeout: float = 2.0) -> dict[str, Any]:
    """Read-only GET /api/tags, strictly limited to literal loopback IPs."""
    try:
        parsed = urlsplit(base_url)
        host = parsed.hostname
        if (parsed.scheme != "http" or not host or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
            raise ValueError("Only plain HTTP loopback IP URLs are allowed.")
        if not ipaddress.ip_address(host).is_loopback:
            raise ValueError("Ollama probe rejected non-loopback host.")
        port = parsed.port if parsed.port is not None else 11434
        if not 1 <= port <= 65535:
            raise ValueError("Invalid Ollama port.")
    except (ValueError, TypeError) as exc:
        return {"available": False, "error": str(exc), "network_scope": "loopback_only"}
    connection = None
    try:
        connection = http.client.HTTPConnection(host, port, timeout=timeout)
        connection.request("GET", "/api/tags")
        response = connection.getresponse()
        if response.status != 200:
            return {"available": False, "error": "HTTPStatusError", "network_scope": "loopback_only"}
        payload = json.loads(response.read().decode("utf-8"))
        models = payload.get("models", [])
        if not isinstance(models, list):
            raise ValueError("Malformed Ollama tags response.")
        names = [item.get("name") for item in models if isinstance(item, dict) and isinstance(item.get("name"), str)]
        return {"available": True, "models": names, "network_scope": "loopback_only", "read_only": True}
    except Exception as exc:
        return {"available": False, "error": type(exc).__name__, "network_scope": "loopback_only"}
    finally:
        if connection is not None:
            connection.close()


def run_opt_in_benchmark(
    generate: Callable[[str], str],
    prompt: str,
    *,
    generated_tokens: int,
    consent: bool = False,
) -> dict[str, Any]:
    """Measure an injected local generation callable only after explicit opt-in."""
    if consent is not True:
        raise PermissionError("Benchmark requires explicit opt-in.")
    if not isinstance(prompt, str) or not prompt.strip() or type(generated_tokens) is not int or generated_tokens <= 0:
        raise ValueError("A non-empty synthetic prompt and positive token count are required.")
    started = time.perf_counter()
    output = generate(prompt)
    elapsed = time.perf_counter() - started
    if not isinstance(output, str):
        raise TypeError("Generation callable must return text.")
    return {
        "success": bool(output),
        "elapsed_seconds": elapsed,
        "generated_tokens": generated_tokens,
        "tokens_per_second": generated_tokens / elapsed if elapsed > 0 else None,
        "measurement_kind": "measured",
        "output_content_retained": False,
    }


def require_explicit_download_approval(approved: bool) -> None:
    """Gate a caller's download action; this module never performs downloads."""
    if approved is not True:
        raise PermissionError("Model download requires explicit user approval.")


def create_loopback_ollama_generator(
    model: str,
    base_url: str = "http://127.0.0.1:11434",
    *,
    timeout: float = 120.0,
) -> Callable[[str], str]:
    """Create a lazy local Ollama /api/generate callable; performs no request yet.

    Use synthetic evaluation prompts only. The returned callable never follows
    redirects, contacts non-loopback hosts, pulls models, or starts Ollama.
    """
    if not valid_model_identifier(model):
        raise ValueError("Malformed local model identifier.")
    try:
        parsed = urlsplit(base_url)
        host = parsed.hostname
        if (parsed.scheme != "http" or not host or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path not in ("", "/")
                or not ipaddress.ip_address(host).is_loopback):
            raise ValueError("Only literal HTTP loopback IP URLs are allowed.")
        port = parsed.port if parsed.port is not None else 11434
        if not 1 <= port <= 65535:
            raise ValueError("Invalid Ollama port.")
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid loopback Ollama URL.") from exc

    def generate(prompt: str) -> str:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("A non-empty synthetic prompt is required.")
        connection = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            body = json.dumps({"model": model, "prompt": prompt, "stream": False}).encode("utf-8")
            connection.request("POST", "/api/generate", body=body,
                               headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError("Local Ollama generation request failed.")
            payload = json.loads(response.read().decode("utf-8"))
            output = payload.get("response")
            if not isinstance(output, str):
                raise ValueError("Malformed local Ollama generation response.")
            return output
        finally:
            connection.close()

    return generate


def suggest_safe_context_length(
    metadata: dict[str, Any],
    hardware: dict[str, Any],
    *,
    safety_fraction: float = 0.20,
    maximum_context_cap: int = 32768,
) -> dict[str, Any]:
    """Estimate a conservative context ceiling; never changes model settings."""
    size = metadata.get("weights_bytes")
    kv_per_token = metadata.get("kv_cache_bytes_per_token")
    available = hardware.get("ram_available_bytes")
    model_context_limit = metadata.get("context_length")
    ratio = metadata.get("runtime_overhead_ratio", 0.20)
    if (not all(type(value) is int and value > 0 for value in (size, kv_per_token, available, maximum_context_cap, model_context_limit))
            or not isinstance(ratio, (int, float)) or isinstance(ratio, bool)
            or not math.isfinite(ratio) or ratio < 0 or ratio > 5
            or not _valid_safety_fraction(safety_fraction)):
        return {"status": "UNKNOWN", "reason": "missing_or_invalid_context_metadata"}
    usable = int(available * (1 - safety_fraction))
    base_required = size + int(size * ratio)
    remaining = usable - base_required
    if remaining < kv_per_token:
        return {"status": "NO_FIT", "reason": "insufficient_memory_for_minimum_context"}
    suggested = min(remaining // kv_per_token, maximum_context_cap, model_context_limit)
    return {
        "status": "ESTIMATE",
        "suggested_context_length": int(suggested),
        "usable_ram_bytes": usable,
        "weights_and_runtime_estimate_bytes": base_required,
        "kv_cache_bytes_per_token": kv_per_token,
        "basis": "estimate_not_measurement",
        "automatic_context_change": False,
    }
