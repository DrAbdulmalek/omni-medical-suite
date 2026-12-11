from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from packages.ai.local_model_evaluation import (
    collect_hardware_report,
    estimate_model_fit,
    probe_ollama,
    run_opt_in_benchmark,
    valid_model_identifier,
)


def test_hardware_report_is_read_only_and_reports_unknown_gpu(tmp_path):
    report = collect_hardware_report(tmp_path)
    assert report["read_only"] is True
    assert report["disk_free_bytes"] is not None
    assert report["gpu_vram_bytes"] is None
    assert report["gpu_status"] == "unknown_not_probed"


def test_model_fit_unknown_when_kv_or_weights_metadata_missing():
    result = estimate_model_fit({"weights_bytes": 1000}, {"ram_available_bytes": 10**9})
    assert result["status"] == "UNKNOWN"


def test_model_fit_accounts_for_weights_runtime_kv_and_safety_headroom():
    metadata = {"weights_bytes": 400, "kv_cache_bytes_per_token": 2, "context_length": 50,
                "runtime_overhead_ratio": 0.25}
    fit = estimate_model_fit(metadata, {"ram_available_bytes": 1000}, safety_fraction=0.2)
    assert fit["required_estimate_bytes"] == 625
    assert fit["usable_ram_after_safety_margin_bytes"] == 800
    assert fit["status"] == "FIT"
    no_fit = estimate_model_fit(metadata, {"ram_available_bytes": 500}, safety_fraction=0.2)
    assert no_fit["status"] == "NO_FIT"


@pytest.mark.parametrize("value", ["", "../model", "x;rm -rf /", "model name", "a" * 129])
def test_rejects_malformed_model_identifiers(value):
    assert not valid_model_identifier(value)


def test_accepts_simple_local_model_identifiers():
    assert valid_model_identifier("qwen3:14b")
    assert valid_model_identifier("llama-3.1:8b-instruct-q4_K_M")


@pytest.mark.parametrize("url", [
    "http://0.0.0.0:11434", "http://192.168.1.20:11434",
    "http://example.com:11434", "https://127.0.0.1:11434",
    "http://127.0.0.1:11434/path", "http://user:pass@127.0.0.1:11434",
])
def test_ollama_probe_rejects_non_loopback_or_ambiguous_urls(url):
    result = probe_ollama(url)
    assert result["available"] is False


def test_ollama_probe_reads_only_loopback_tags():
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return b'{"models":[{"name":"qwen3:14b"}]}'
    with patch("packages.ai.local_model_evaluation.urlopen", return_value=Response()) as request:
        result = probe_ollama("http://127.0.0.1:11434")
    request.assert_called_once()
    assert result["models"] == ["qwen3:14b"]
    assert result["read_only"] is True


def test_benchmark_requires_explicit_opt_in_and_reports_measured_rate():
    with pytest.raises(PermissionError):
        run_opt_in_benchmark(lambda prompt: "output", "synthetic prompt", generated_tokens=5)
    result = run_opt_in_benchmark(
        lambda prompt: "synthetic output", "synthetic prompt",
        generated_tokens=5, consent=True,
    )
    assert result["measurement_kind"] == "measured"
    assert result["tokens_per_second"] > 0
    assert result["output_content_retained"] is False
