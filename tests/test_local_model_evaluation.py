from __future__ import annotations

import json
from pathlib import Path

from packages.medical.local_model_evaluation import (
    EvaluationError, FitStatus, HardwareSnapshot, MedicalEvalCase,
    estimate_model_fit, evaluate_medical_outputs, compare_ollama_models,
    evaluate_ollama_medical_cases, suggest_safe_context_length,
    benchmark_ollama, _validated_ollama_url, _NoRedirect, _open_loopback_request,
)


def hardware(**changes):
    values = dict(
        os_name="Linux", os_release="test", cpu_count=4,
        ram_total_bytes=16_000_000_000, ram_available_bytes=8_000_000_000,
        gpu_name=None, gpu_vram_bytes=None, disk_free_bytes=20_000_000_000,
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


def test_marginal_fit_is_caution_not_fit():
    result = estimate_model_fit(
        hardware(ram_available_bytes=2_200_000),
        model_size_bytes=1_500_000, context_tokens=100,
        kv_cache_bytes_per_token=1000, headroom_ratio=0.20,
    )
    assert result.status is FitStatus.CAUTION


def test_loopback_ollama_url_allowlist():
    assert _validated_ollama_url("http://127.0.0.1:11434") == "http://127.0.0.1:11434"
    assert _validated_ollama_url("http://[::1]:11434") == "http://[::1]:11434"
    for url in (
        "http://0.0.0.0:11434", "http://192.168.1.2:11434",
        "https://127.0.0.1:11434", "http://user@localhost:11434",
        "http://localhost:11434", "http://example.com:11434",
        "http://127.0.0.1:99999", "http://localhost:11434", "http://localhost:11434/api",
    ):
        try:
            _validated_ollama_url(url)
        except EvaluationError:
            continue
        raise AssertionError(f"unsafe URL accepted: {url}")


def test_synthetic_medical_comparison_preserves_anatomy_negation_and_dose_units():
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
    try:
        evaluate_medical_outputs(cases, {})
    except EvaluationError:
        return
    raise AssertionError("duplicate case IDs were accepted")


def test_comparison_runs_only_explicit_unique_models_sequentially(monkeypatch):
    import packages.medical.local_model_evaluation as module

    calls = []

    def fake_benchmark(model, prompt, **kwargs):
        calls.append(model)
        return module.OllamaBenchmark(
            model=model, load_duration_ns=1, prompt_eval_count=2,
            prompt_eval_duration_ns=3, eval_count=4, eval_duration_ns=5,
            total_duration_ns=6, tokens_per_second=800_000_000.0,
        )

    monkeypatch.setattr(module, "benchmark_ollama", fake_benchmark)
    result = compare_ollama_models(["model-a", "model-b"], "synthetic prompt", consent=True)
    assert calls == ["model-a", "model-b"]
    assert [row["model"] for row in result] == ["model-a", "model-b"]
    for invalid in ([], ["same", "same"]):
        try:
            compare_ollama_models(invalid, "synthetic prompt", consent=True)
        except EvaluationError:
            continue
        raise AssertionError("empty or duplicate model list was accepted")


def test_loopback_http_redirects_are_not_followed():
    handler = _NoRedirect()
    redirected = handler.redirect_request(
        None, None, 302, "Found", {}, "http://example.invalid/collect"
    )
    assert redirected is None




def test_benchmark_and_comparison_require_explicit_consent(monkeypatch):
    import packages.medical.local_model_evaluation as module

    called = []
    monkeypatch.setattr(module, "_generate_ollama", lambda *a, **k: called.append(True))
    with pytest.raises(PermissionError, match="explicit opt-in"):
        benchmark_ollama("model-a", "synthetic prompt")
    with pytest.raises(PermissionError, match="explicit opt-in"):
        compare_ollama_models(["model-a"], "synthetic prompt")
    assert called == []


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


def test_end_to_end_synthetic_ollama_evaluation_is_opt_in_and_does_not_return_outputs(monkeypatch):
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
            }[prompt]
        else:
            response = "لا يوجد كسر"
        return {"response": response}, 123

    monkeypatch.setattr(module, "_generate_ollama", fake_generate)
    with pytest.raises(PermissionError):
        evaluate_ollama_medical_cases(cases, ["model-good"])
    assert calls == []

    report = evaluate_ollama_medical_cases(
        cases, ["model-good", "model-bad"], consent=True
    )
    assert len(calls) == 4
    assert report["execution"] == "explicit_opt_in_local_loopback_only"
    assert report["generated_text_persisted"] is False
    assert report["models"]["model-good"]["exact_match_rate"] == 1.0
    assert report["models"]["model-bad"]["exact_match_rate"] == 0.5
    assert all("source" not in row and "output" not in row
               for model in report["models"].values() for row in model["cases"])

def test_gpu_offload_is_caution_when_layer_placement_is_unknown():
    result = estimate_model_fit(
        hardware(ram_available_bytes=2_000_000, gpu_vram_bytes=4_000_000),
        model_size_bytes=3_000_000, context_tokens=100,
        kv_cache_bytes_per_token=1000,
    )
    assert result.status is FitStatus.CAUTION
    assert any("GPU offload" in warning for warning in result.warnings)


def test_loopback_requests_disable_environment_proxies(monkeypatch):
    import urllib.request

    captured = []

    class FakeOpener:
        def open(self, request, timeout):
            return (request.full_url, timeout)

    def fake_build_opener(*handlers):
        captured.extend(handlers)
        return FakeOpener()

    monkeypatch.setattr(urllib.request, "build_opener", fake_build_opener)
    result = _open_loopback_request(
        urllib.request.Request("http://127.0.0.1:11434/api/tags"), timeout=1
    )
    assert result == ("http://127.0.0.1:11434/api/tags", 1)
    assert any(isinstance(handler, urllib.request.ProxyHandler)
               and handler.proxies == {} for handler in captured)
    assert any(isinstance(handler, _NoRedirect) for handler in captured)


def test_ollama_benchmark_uses_only_measured_token_metrics(monkeypatch):
    import json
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
        calls.append((request.full_url, timeout))
        return FakeResponse()

    monkeypatch.setattr(module, "_open_loopback_request", fake_open)
    result = benchmark_ollama("synthetic-model", "synthetic prompt", consent=True)
    assert calls == [("http://127.0.0.1:11434/api/generate", 120.0)]
    assert result.eval_count == 12
    assert result.tokens_per_second == 6.0
    assert result.measured is True


def test_benchmark_and_comparison_require_explicit_consent():
    import pytest

    with pytest.raises(PermissionError, match="explicit opt-in"):
        benchmark_ollama("synthetic-model", "synthetic prompt")
    with pytest.raises(PermissionError, match="explicit opt-in"):
        compare_ollama_models(["synthetic-model"], "synthetic prompt")


def test_safe_context_suggestion_is_advisory_and_never_applies_changes():
    unknown = suggest_safe_context_length(
        hardware(ram_available_bytes=None), model_size_bytes=2_000_000,
        kv_cache_bytes_per_token=1000, model_context_limit=4096,
    )
    assert unknown == {"status": "UNKNOWN", "automatic_context_change": False}
    estimate = suggest_safe_context_length(
        hardware(ram_available_bytes=8_000_000),
        model_size_bytes=2_000_000, kv_cache_bytes_per_token=1000,
        model_context_limit=4096,
    )
    assert estimate["status"] == "ESTIMATE"
    assert estimate["suggested_context_tokens"] <= 4096
    assert estimate["automatic_context_change"] is False


def test_live_local_synthetic_case_runner_keeps_generated_text_out_of_report(monkeypatch):
    import packages.medical.local_model_evaluation as module

    case = MedicalEvalCase(
        "synthetic-01", "anatomy", "femoral neck", "عنق الفخذ",
        ("عنق الفخذ",),
    )
    calls = []

    def fake_generate(model, prompt, **kwargs):
        calls.append((model, prompt))
        text = "عنق الفخذ" if model == "model-good" else "عنق العضد"
        return {"response": text, "eval_count": 2, "eval_duration": 100}, 200

    monkeypatch.setattr(module, "_generate_ollama", fake_generate)
    report = evaluate_ollama_medical_cases(
        [case], ["model-good", "model-bad"], consent=True
    )
    assert calls == [
        ("model-good", "femoral neck"), ("model-bad", "femoral neck")
    ]
    assert report["models"]["model-good"]["exact_match_rate"] == 1.0
    assert report["models"]["model-bad"]["exact_match_rate"] == 0.0
    assert report["execution"] == "explicit_opt_in_local_loopback_only"
    assert report["generated_text_persisted"] is False
    assert "عنق الفخذ" not in str(report)
