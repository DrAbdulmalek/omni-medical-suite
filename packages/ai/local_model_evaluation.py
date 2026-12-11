"""Read-only, offline-first preflight and opt-in local model evaluation.

No model is downloaded, installed, removed, or selected automatically. The
Ollama probe accepts loopback URLs only. Resource-fit results are advisory.
"""
from __future__ import annotations

import ipaddress
import os
import platform
import re
import shutil
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit
from urllib.request import urlopen
import json


_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")


def valid_model_identifier(value: str) -> bool:
    return isinstance(value, str) and bool(_MODEL_ID_RE.fullmatch(value))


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
    size = metadata.get("weights_bytes")
    kv_per_token = metadata.get("kv_cache_bytes_per_token")
    context = context_length if context_length is not None else metadata.get("context_length")
    available = hardware.get("ram_available_bytes")
    if not all(isinstance(v, int) and v > 0 for v in (size, kv_per_token, context, available)):
        return {"status": "UNKNOWN", "reason": "missing_or_invalid_weights_kv_context_or_available_ram"}
    if not 0 <= safety_fraction < 1:
        return {"status": "UNKNOWN", "reason": "invalid_safety_fraction"}
    runtime = int(size * float(metadata.get("runtime_overhead_ratio", 0.20)))
    kv_bytes = kv_per_token * context
    required = size + runtime + kv_bytes
    usable = int(available * (1 - safety_fraction))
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
    }


def probe_ollama(base_url: str = "http://127.0.0.1:11434", *, timeout: float = 2.0) -> dict[str, Any]:
    """Read-only GET /api/tags, strictly limited to IPv4/IPv6 loopback."""
    try:
        parsed = urlsplit(base_url)
        host = parsed.hostname
        if (parsed.scheme != "http" or not host or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
            raise ValueError("Only plain HTTP loopback URLs are allowed.")
        loopback = host.lower() == "localhost"
        if not loopback:
            loopback = ipaddress.ip_address(host).is_loopback
        if not loopback:
            raise ValueError("Ollama probe rejected non-loopback host.")
        port = parsed.port or 11434
        if not 1 <= port <= 65535:
            raise ValueError("Invalid Ollama port.")
    except (ValueError, TypeError) as exc:
        return {"available": False, "error": str(exc), "network_scope": "loopback_only"}
    url = f"http://{host}:{port}/api/tags"
    try:
        with urlopen(url, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        models = payload.get("models", [])
        if not isinstance(models, list):
            raise ValueError("Malformed Ollama tags response.")
        names = [item.get("name") for item in models if isinstance(item, dict) and isinstance(item.get("name"), str)]
        return {"available": True, "models": names, "network_scope": "loopback_only", "read_only": True}
    except Exception as exc:
        return {"available": False, "error": type(exc).__name__, "network_scope": "loopback_only"}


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
    if not isinstance(prompt, str) or not prompt.strip() or generated_tokens <= 0:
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
