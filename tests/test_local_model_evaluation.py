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
    require_explicit_download_approval,
    create_loopback_ollama_generator,
    suggest_safe_context_length,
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
    assert fit["required_estimate_bytes"] == 600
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
    assert not valid_model_identifier("namespace/../../escape")


@pytest.mark.parametrize("url", [
    "http://0.0.0.0:11434", "http://192.168.1.20:11434",
    "http://example.com:11434", "http://localhost:11434", "https://127.0.0.1:11434",
    "http://127.0.0.1:11434/path", "http://127.0.0.1:0", "http://user:pass@127.0.0.1:11434",
])
def test_ollama_probe_rejects_non_loopback_or_ambiguous_urls(url):
    result = probe_ollama(url)
    assert result["available"] is False


def test_ollama_probe_reads_only_loopback_tags():
    class Response:
        status = 200
        def read(self): return b'{"models":[{"name":"qwen3:14b"}]}'
    class Connection:
        def __init__(self, host, port, timeout):
            assert host == "127.0.0.1"
            assert port == 11434
        def request(self, method, path):
            assert (method, path) == ("GET", "/api/tags")
        def getresponse(self): return Response()
        def close(self): pass
    with patch("packages.ai.local_model_evaluation.http.client.HTTPConnection", Connection):
        result = probe_ollama("http://127.0.0.1:11434")
    assert result["models"] == ["qwen3:14b"]
    assert result["read_only"] is True


def test_benchmark_requires_explicit_opt_in_and_reports_measured_rate():
    with pytest.raises(PermissionError):
        run_opt_in_benchmark(lambda prompt: "output", "synthetic prompt", generated_tokens=5)
    with pytest.raises(ValueError):
        run_opt_in_benchmark(lambda prompt: "output", "synthetic prompt", generated_tokens=True, consent=True)
    result = run_opt_in_benchmark(
        lambda prompt: "synthetic output", "synthetic prompt",
        generated_tokens=5, consent=True,
    )
    assert result["measurement_kind"] == "measured"
    assert result["tokens_per_second"] > 0
    assert result["output_content_retained"] is False


def test_model_fit_rejects_insufficient_disk_and_download_requires_approval():
    metadata = {"weights_bytes": 100, "kv_cache_bytes_per_token": 1, "context_length": 10,
                "download_bytes": 900, "model_id": "qwen3:14b"}
    hardware = {"ram_available_bytes": 10_000, "disk_free_bytes": 500}
    result = estimate_model_fit(metadata, hardware)
    assert result["status"] == "NO_FIT"
    assert result["reason"] == "insufficient_free_disk"
    with pytest.raises(PermissionError):
        require_explicit_download_approval(False)
    assert require_explicit_download_approval(True) is None


def test_loopback_ollama_generator_is_lazy_and_posts_only_to_loopback():
    class Response:
        status = 200
        def read(self): return b'{"response":"عنق الفخذ"}'
    class Connection:
        calls = []
        def __init__(self, host, port, timeout):
            assert host == "127.0.0.1"
            assert port == 11434
        def request(self, method, path, body, headers):
            self.calls.append((method, path, json.loads(body.decode("utf-8"))))
        def getresponse(self): return Response()
        def close(self): pass
    with patch("packages.ai.local_model_evaluation.http.client.HTTPConnection", Connection):
        translate = create_loopback_ollama_generator("qwen3:14b")
        assert Connection.calls == []
        assert translate("synthetic femoral neck") == "عنق الفخذ"
    assert Connection.calls == [
        ("POST", "/api/generate", {"model": "qwen3:14b", "prompt": "synthetic femoral neck", "stream": False})
    ]


def test_loopback_ollama_generator_rejects_remote_endpoint_and_bad_model():
    with pytest.raises(ValueError):
        create_loopback_ollama_generator("qwen3:14b", "http://10.0.0.2:11434")
    with pytest.raises(ValueError):
        create_loopback_ollama_generator("../bad")


def test_safe_context_estimate_accounts_for_kv_cache_and_headroom():
    result = suggest_safe_context_length(
        {"weights_bytes": 400, "kv_cache_bytes_per_token": 2, "runtime_overhead_ratio": 0.25,
         "context_length": 4096},
        {"ram_available_bytes": 1000},
        safety_fraction=0.2,
    )
    assert result["status"] == "ESTIMATE"
    assert result["suggested_context_length"] == 150
    assert result["automatic_context_change"] is False


def test_safe_context_estimate_fails_closed_when_memory_is_insufficient():
    result = suggest_safe_context_length(
        {"weights_bytes": 900, "kv_cache_bytes_per_token": 100, "context_length": 4096},
        {"ram_available_bytes": 1000},
    )
    assert result["status"] == "NO_FIT"


@pytest.mark.parametrize("safety_fraction", ["0.2", True, float("nan"), 1.0])
def test_model_fit_rejects_invalid_safety_fraction(safety_fraction):
    result = estimate_model_fit(
        {"weights_bytes": 100, "kv_cache_bytes_per_token": 1, "context_length": 10},
        {"ram_available_bytes": 1000},
        safety_fraction=safety_fraction,
    )
    assert result["status"] == "UNKNOWN"
