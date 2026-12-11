"""Synthetic tests for the local model fit preflight."""
import pytest

from packages.core.model_fit import ModelFitRequest, estimate_model_fit


def request(**overrides):
    values = {
        "available_memory_bytes": 10_000,
        "model_memory_bytes": 4_000,
        "context_memory_bytes": 1_000,
        "runtime_overhead_bytes": 1_000,
        "available_disk_bytes": 20_000,
        "artifact_download_bytes": 5_000,
        "install_overhead_bytes": 1_000,
        "safety_margin": 0.1,
    }
    values.update(overrides)
    return ModelFitRequest(**values)


def test_fit_when_memory_and_disk_keep_safety_margin():
    result = estimate_model_fit(request())
    assert result["status"] == "fits"
    assert result["memory"]["required_bytes"] == 6_000
    assert result["memory"]["usable_bytes"] == 9_000
    assert result["disk"]["required_bytes"] == 6_000
    assert result["actions_taken"] == []


def test_context_cache_is_included_in_memory_requirement():
    result = estimate_model_fit(request(context_memory_bytes=4_500))
    assert result["memory"]["required_bytes"] == 9_500
    assert result["status"] == "borderline"


def test_memory_over_raw_limit_does_not_fit():
    result = estimate_model_fit(request(model_memory_bytes=9_000))
    assert result["status"] == "does_not_fit"
    assert "estimated_memory_exceeds_available_memory" in result["reasons"]


def test_disk_over_raw_limit_does_not_fit():
    result = estimate_model_fit(
        request(artifact_download_bytes=19_500, install_overhead_bytes=1_000)
    )
    assert result["status"] == "does_not_fit"
    assert "required_download_space_exceeds_available_disk" in result["reasons"]


def test_disk_that_uses_reserve_is_borderline():
    result = estimate_model_fit(
        request(artifact_download_bytes=17_500, install_overhead_bytes=1_000)
    )
    assert result["status"] == "borderline"


@pytest.mark.parametrize(
    "field",
    [
        "available_memory_bytes",
        "model_memory_bytes",
        "context_memory_bytes",
        "runtime_overhead_bytes",
        "available_disk_bytes",
        "artifact_download_bytes",
    ],
)
def test_missing_required_resource_fails_closed_to_unknown(field):
    result = estimate_model_fit(request(**{field: None}))
    assert result["status"] == "unknown"
    assert result["performance"] == "not_measured"
    assert result["medical_suitability"] == "not_evaluated"


def test_zero_safety_margin_is_supported():
    result = estimate_model_fit(request(safety_margin=0))
    assert result["status"] == "fits"
    assert result["memory"]["usable_bytes"] == 10_000


@pytest.mark.parametrize(
    "kwargs",
    [
        {"available_memory_bytes": -1},
        {"artifact_download_bytes": -1},
        {"install_overhead_bytes": -1},
        {"model_memory_bytes": 1.5},
        {"context_memory_bytes": True},
        {"safety_margin": -0.01},
        {"safety_margin": 0.51},
        {"safety_margin": float("inf")},
    ],
)
def test_invalid_resource_values_are_rejected(kwargs):
    with pytest.raises(ValueError):
        request(**kwargs)


def test_estimate_is_deterministic_and_declares_no_actions():
    first = estimate_model_fit(request())
    second = estimate_model_fit(request())
    assert first == second
    assert first["estimator_version"] == "1.0"
    assert first["actions_taken"] == []
