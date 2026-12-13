from __future__ import annotations

import json
from pathlib import Path
import urllib.request

import pytest

from packages.medical.local_model_evaluation import (
    EvaluationError,
    FitStatus,
    HardwareSnapshot,
    MedicalEvalCase,
    OllamaBenchmark,
    _NoRedirect,
    _open_loopback_request,
    _validated_ollama_url,
    benchmark_ollama,
    compare_ollama_models,
    probe_ollama,
    estimate_model_fit,
    evaluate_medical_outputs,
    evaluate_ollama_medical_cases,
    suggest_safe_context_length,
)


def hardware(**changes):
    values = dict(
        os_name="Linux", os_release="test", cpu_count=4,
        ram_total_bytes=16_000_000_000, ram_available_bytes=8_000_000_000,
        gpu_name=None, gpu_vram_available_bytes=None, disk_free_bytes=20_000_000_000,
    )
    values.update(changes)
    return HardwareSnapshot(**values)


def test_unknown_architecture_metadata_never_claims_fit():
    result = estimate_model_fit(
        hardware(), model_size_bytes=2_000_000_000,
        context_tokens=None, kv_cache_bytes_per_token=1000,
    )
    assert result.status is FitStatus.UNKNOWN
    assert result.estimated_required_bytes is None


def test_insufficient_ram_and_vram_is_no_fit():
    result = estimate_model_fit(
        hardware(ram_available_bytes=1_000_000_000),
        model_size_bytes=8_000_000_000, context_tokens=4096,
        kv_cache_bytes_per_token=100_000,
    )
    assert result.status is FitStatus.NO_FIT


def test_low_disk_space_is_no_fit_even_if_memory_fits():
    result = estimate_model_fit(
        hardware(disk_free_bytes=100),
        model_size_bytes=100_000, context_tokens=128,
        kv_cache_bytes_per_token=100, disk_required_bytes=101,
    )
    assert result.status is FitStatus.NO_FIT


def test_unknown_required_disk_size_or_free_space_never_reports_fit():
    unknown_required = estimate_model_fit(
        hardware(),
        model_size_bytes=1_000_000,
        context_tokens=128,
        kv_cache_bytes_per_token=100,
    )
    assert unknown_required.status is FitStatus.CAUTION
    assert any("Required artifact size is unknown" in warning for warning in unknown_required.warnings)
    unknown_free = estimate_model_fit(
        hardware(disk_free_bytes=None),
        model_size_bytes=1_000_000,
        context_tokens=128,
        kv_cache_bytes_per_token=100,
        disk_required_bytes=2_000_000,
    )
    assert unknown_free.status is FitStatus.CAUTION


def test_marginal_fit_is_caution_not_fit():
    result = estimate_model_fit(
        hardware(ram_available_bytes=2_200_000),
        model_size_bytes=1_500_000, context_tokens=100,
        kv_cache_bytes_per_token=1000, headroom_ratio=0.20,
    )
    assert result.status is FitStatus.CAUTION


def test_gpu_offload_is_caution_when_layer_placement_is_unknown():
    result = estimate_model_fit(
        hardware(ram_available_bytes=2_000_000, gpu_vram_available_bytes=4_000_000),
        model_size_bytes=3_000_000, context_tokens=100,
        kv_cache_bytes_per_token=1000,
    )
    assert result.status is FitStatus.CAUTION
    assert any("GPU offload" in warning for warning in result.warnings)


def test_loopback_ollama_url_requires_literal_loopback_ip():
    assert _validated_ollama_url("http://127.0.0.1:11434") == "http://127.0.0.1:11434"
    assert _validated_ollama_url("http://[::1]:11434") == "http://[::1]:11434"
    for url in (
        "http://0.0.0.0:11434", "http://192.168.1.2:11434",
        "https://127.0.0.1:11434", "http://localhost:11434",
        "http://example.com:11434", "http://127.0.0.1:0", "http://127.0.0.1:99999",
        "http://127.0.0.1:0", "http://127.0.0.2:11434",
        "http://127.0.0.1:11434/api", "http://user@127.0.0.1:11434",
    ):
        with pytest.raises(EvaluationError):
            _validated_ollama_url(url)


@pytest.mark.parametrize(
    "model",
    ["", "../model", "model name", "x;run-command", "namespace/../../escape", "a" * 129],
)
def test_malformed_model_identifiers_are_rejected_before_local_inference(model):
    from packages.medical.local_model_evaluation import _validate_model_id

    with pytest.raises(EvaluationError):
        _validate_model_id(model)


def test_namespaced_and_quantized_local_model_identifiers_are_accepted():
    from packages.medical.local_model_evaluation import _validate_model_id

    assert _validate_model_id("qwen3:14b") == "qwen3:14b"
    assert _validate_model_id("user/model:latest") == "user/model:latest"
    assert _validate_model_id("llama-3.1:8b-instruct-q4_K_M") == "llama-3.1:8b-instruct-q4_K_M"


def test_safe_context_ceiling_is_estimate_only_and_unknown_fails_closed():
    estimate = suggest_safe_context_length(
        hardware(ram_available_bytes=8_000_000_000),
        model_size_bytes=2_000_000_000,
        kv_cache_bytes_per_token=100_000,
        model_context_limit=32768,
    )
    assert estimate["status"] == "ESTIMATE"
    assert 0 < estimate["suggested_context_tokens"] <= 32768
    assert estimate["automatic_context_change"] is False
    unknown = suggest_safe_context_length(
        hardware(ram_available_bytes=None),
        model_size_bytes=2_000_000_000,
        kv_cache_bytes_per_token=100_000,
        model_context_limit=32768,
    )
    assert unknown["status"] == "UNKNOWN"
    assert unknown["automatic_context_change"] is False


def test_synthetic_medical_fixture_compares_anatomy_negation_and_doses():
    fixture_path = Path(__file__).parent / "fixtures" / "local_model_medical_eval.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    cases = [
        MedicalEvalCase(
            item["case_id"], item["category"], item["source"],
            item["expected"], tuple(item.get("protected_spans", [])),
        )
        for item in fixture
    ]
    report = evaluate_medical_outputs(cases, {
        "model-good": {case.case_id: case.expected for case in cases},
        "model-bad": {
            "anat-01": "عنق العضد",
            "neg-01": "يوجد دليل على وجود كسر",
            "dose-01": "أعطِ 5 mg فموياً كل 12 ساعة",
            "unit-01": "كلوريد الصوديوم 9%",
            "arabic-numeral-01": "٥٠ ملغ",
        },
    })
    good = report["models"]["model-good"]
    bad = report["models"]["model-bad"]
    assert good["exact_match_rate"] == 1.0
    assert good["protected_span_retention"] == 1.0
    assert bad["exact_match_rate"] == 0.0
    assert bad["protected_span_retention"] < 1.0
    assert bad["clinical_validation"] is False


def test_duplicate_case_ids_are_rejected():
    cases = [
        MedicalEvalCase("dup", "anatomy", "A", "B"),
        MedicalEvalCase("dup", "anatomy", "A", "B"),
    ]
    with pytest.raises(EvaluationError, match="unique"):
        evaluate_medical_outputs(cases, {})


def test_model_comparison_is_explicit_sequential_and_requires_consent(monkeypatch):
    import packages.medical.local_model_evaluation as module

    calls = []

    def fake_benchmark(model, prompt, **kwargs):
        calls.append(model)
        return OllamaBenchmark(
            model=model, load_duration_ns=1, prompt_eval_count=2,
            prompt_eval_duration_ns=3, eval_count=4, eval_duration_ns=5,
            total_duration_ns=6, tokens_per_second=800_000_000.0,
        )

    monkeypatch.setattr(module, "benchmark_ollama", fake_benchmark)
    with pytest.raises(PermissionError):
        compare_ollama_models(["model-a"], "synthetic prompt")
    with pytest.raises(PermissionError):
        compare_ollama_models(["model-a"], "synthetic prompt", consent=True)
    with pytest.raises(PermissionError):
        compare_ollama_models(["model-a"], "synthetic prompt", consent=True, local_model_confirmed=True)
    result = compare_ollama_models(
        ["model-a", "model-b"], "synthetic prompt",
        consent=True, local_model_confirmed=True, synthetic_data_confirmed=True,
    )
    assert calls == ["model-a", "model-b"]
    assert [row["model"] for row in result] == ["model-a", "model-b"]
    for invalid in ([], ["same", "same"]):
        with pytest.raises(EvaluationError):
            compare_ollama_models(
                invalid, "synthetic prompt", consent=True, local_model_confirmed=True,
                synthetic_data_confirmed=True,
            )


def test_ollama_probe_requires_explicit_consent_and_is_read_only(monkeypatch):
    import io

    with pytest.raises(PermissionError, match="explicit opt-in"):
        probe_ollama()

    requested = {}

    def fake_open(request, *, timeout):
        requested["url"] = request.full_url
        requested["method"] = request.get_method()
        requested["timeout"] = timeout
        return io.BytesIO(b'{"models":[{"name":"synthetic-model"}]}')

    monkeypatch.setattr(
        "packages.medical.local_model_evaluation._open_loopback_request",
        fake_open,
    )
    assert probe_ollama(consent=True) == {"reachable": True, "model_count": 1}
    assert requested == {
        "url": "http://127.0.0.1:11434/api/tags",
        "method": "GET",
        "timeout": 2.0,
    }


def test_redirects_are_not_followed():
    assert _NoRedirect().redirect_request(
        None, None, 302, "Found", {}, "http://example.invalid/collect"
    ) is None


def test_loopback_requests_disable_environment_proxies(monkeypatch):
    captured = []

    class FakeOpener:
        def open(self, request, timeout):
            return request.full_url, timeout

    def fake_build_opener(*handlers):
        captured.extend(handlers)
        return FakeOpener()

    monkeypatch.setattr(urllib.request, "build_opener", fake_build_opener)
    result = _open_loopback_request(
        urllib.request.Request("http://127.0.0.1:11434/api/tags"), timeout=1
    )
    assert result == ("http://127.0.0.1:11434/api/tags", 1)
    assert any(
        isinstance(handler, urllib.request.ProxyHandler) and handler.proxies == {}
        for handler in captured
    )
    assert any(isinstance(handler, _NoRedirect) for handler in captured)


def test_benchmark_requires_consent_and_uses_measured_token_metrics(monkeypatch):
    import packages.medical.local_model_evaluation as module

    payload = {
        "response": "synthetic output", "load_duration": 10,
        "prompt_eval_count": 5, "prompt_eval_duration": 20,
        "eval_count": 12, "eval_duration": 2_000_000_000,
        "total_duration": 3_000_000_000,
    }

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _limit):
            return json.dumps(payload).encode("utf-8")

    calls = []

    def fake_open(request, *, timeout):
        body = json.loads(request.data.decode("utf-8"))
        calls.append((request.full_url, timeout, body.get("options")))
        return FakeResponse()

    monkeypatch.setattr(module, "_open_loopback_request", fake_open)
    with pytest.raises(PermissionError):
        benchmark_ollama("synthetic-model", "synthetic prompt")
    with pytest.raises(PermissionError):
        benchmark_ollama("synthetic-model", "synthetic prompt", consent=True)
    with pytest.raises(PermissionError):
        benchmark_ollama("synthetic-model", "synthetic prompt", consent=True, local_model_confirmed=True)
    result = benchmark_ollama(
        "synthetic-model", "synthetic prompt",
        consent=True, local_model_confirmed=True, synthetic_data_confirmed=True,
    )
    assert calls == [(
        "http://127.0.0.1:11434/api/generate", 120.0,
        {"temperature": 0, "seed": 42},
    )]
    assert result.eval_count == 12
    assert result.tokens_per_second == 6.0
    assert result.measured is True


def test_end_to_end_synthetic_model_evaluation_is_opt_in_and_does_not_return_outputs(monkeypatch):
    import packages.medical.local_model_evaluation as module

    cases = [
        MedicalEvalCase("anatomy", "anatomy", "synthetic anatomy", "عنق الفخذ", ("عنق الفخذ",)),
        MedicalEvalCase("negation", "negation", "synthetic negation", "لا يوجد كسر", ("لا",)),
    ]
    calls = []

    def fake_generate(model, prompt, **kwargs):
        calls.append((model, prompt))
        if model == "model-good":
            response = {
                "synthetic anatomy": "عنق الفخذ",
                "synthetic negation": "لا يوجد كسر",
            }["synthetic anatomy" if "synthetic anatomy" in prompt else "synthetic negation"]
        else:
            response = "لا يوجد كسر"
        return {"response": response}, 123

    monkeypatch.setattr(module, "_generate_ollama", fake_generate)
    with pytest.raises(PermissionError):
        evaluate_ollama_medical_cases(cases, ["model-good"])
    assert calls == []

    report = evaluate_ollama_medical_cases(
        cases, ["model-good", "model-bad"],
        consent=True, local_model_confirmed=True, synthetic_data_confirmed=True,
    )
    assert len(calls) == 4
    assert report["execution"] == "explicit_opt_in_local_loopback_only"
    assert report["generated_text_persisted"] is False
    assert report["models"]["model-good"]["exact_match_rate"] == 1.0
    assert report["models"]["model-good"]["category_metrics"]["anatomy"]["exact_match_rate"] == 1.0
    assert report["models"]["model-good"]["category_metrics"]["negation"]["exact_match_rate"] == 1.0
    assert report["models"]["model-bad"]["exact_match_rate"] == 0.5
    assert all(
        "source" not in row and "output" not in row
        for model in report["models"].values() for row in model["cases"]
    )


def test_unknown_disk_capacity_is_caution_when_disk_requirement_is_declared():
    result = estimate_model_fit(
        hardware(disk_free_bytes=None),
        model_size_bytes=1_000_000, context_tokens=100,
        kv_cache_bytes_per_token=1000, disk_required_bytes=1_000_000,
    )
    assert result.status is FitStatus.CAUTION
    assert any("disk space is unknown" in warning for warning in result.warnings)
