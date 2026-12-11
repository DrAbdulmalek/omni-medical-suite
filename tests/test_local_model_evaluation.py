from __future__ import annotations

import json
from pathlib import Path

from packages.medical.local_model_evaluation import (
    EvaluationError, FitStatus, HardwareSnapshot, MedicalEvalCase,
    estimate_model_fit, evaluate_medical_outputs, compare_ollama_models,
    _validated_ollama_url, _NoRedirect,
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
        "http://localhost:11434/api",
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
    result = compare_ollama_models(["model-a", "model-b"], "synthetic prompt")
    assert calls == ["model-a", "model-b"]
    assert [row["model"] for row in result] == ["model-a", "model-b"]
    for invalid in ([], ["same", "same"]):
        try:
            compare_ollama_models(invalid, "synthetic prompt")
        except EvaluationError:
            continue
        raise AssertionError("empty or duplicate model list was accepted")


def test_loopback_http_redirects_are_not_followed():
    handler = _NoRedirect()
    redirected = handler.redirect_request(
        None, None, 302, "Found", {}, "http://example.invalid/collect"
    )
    assert redirected is None


def test_gpu_offload_is_caution_when_layer_placement_is_unknown():
    result = estimate_model_fit(
        hardware(ram_available_bytes=2_000_000, gpu_vram_bytes=4_000_000),
        model_size_bytes=3_000_000, context_tokens=100,
        kv_cache_bytes_per_token=1000,
    )
    assert result.status is FitStatus.CAUTION
    assert any("GPU offload" in warning for warning in result.warnings)
