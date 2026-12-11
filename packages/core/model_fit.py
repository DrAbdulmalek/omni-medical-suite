"""Deterministic, side-effect-free local model fit preflight.

This module evaluates caller-supplied resource estimates. It does not detect
hardware, inspect model repositories, download artifacts, start runtimes, or
switch models. Missing inputs fail closed to unknown.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Optional

ESTIMATOR_VERSION = "1.0"


@dataclass(frozen=True)
class ModelFitRequest:
    """Resource facts supplied by a trusted local inventory or caller.

    model_memory_bytes must describe estimated resident model memory for the
    selected runtime/device. It is deliberately not inferred from quantized
    file size because runtime loading and offloading differ.
    """

    available_memory_bytes: Optional[int]
    model_memory_bytes: Optional[int]
    context_memory_bytes: Optional[int]
    runtime_overhead_bytes: Optional[int]
    available_disk_bytes: Optional[int]
    artifact_download_bytes: Optional[int]
    install_overhead_bytes: int = 0
    safety_margin: float = 0.15

    def __post_init__(self) -> None:
        byte_fields = (
            "available_memory_bytes",
            "model_memory_bytes",
            "context_memory_bytes",
            "runtime_overhead_bytes",
            "available_disk_bytes",
            "artifact_download_bytes",
            "install_overhead_bytes",
        )
        for field_name in byte_fields:
            value = getattr(self, field_name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise ValueError(f"{field_name} must be a non-negative integer or None")

        margin = self.safety_margin
        if isinstance(margin, bool) or not isinstance(margin, (int, float)):
            raise ValueError("safety_margin must be a number between 0 and 0.5")
        if not math.isfinite(margin) or not 0 <= margin <= 0.5:
            raise ValueError("safety_margin must be finite and between 0 and 0.5")


def estimate_model_fit(request: ModelFitRequest) -> dict[str, object]:
    """Return a JSON-serializable estimate without performing any actions.

    The estimate is unknown unless every memory and disk input is known.
    borderline means it fits raw reported resources but consumes the safety
    reserve. does_not_fit means it exceeds a raw resource limit. fits means
    both resources retain the reserve.

    This is not a speed benchmark, runtime guarantee, or medical-quality score.
    """
    memory_inputs = (
        request.available_memory_bytes,
        request.model_memory_bytes,
        request.context_memory_bytes,
        request.runtime_overhead_bytes,
    )
    disk_inputs = (
        request.available_disk_bytes,
        request.artifact_download_bytes,
    )
    known = all(value is not None for value in memory_inputs + disk_inputs)

    memory_required = None
    if all(
        value is not None
        for value in (
            request.model_memory_bytes,
            request.context_memory_bytes,
            request.runtime_overhead_bytes,
        )
    ):
        memory_required = (
            request.model_memory_bytes
            + request.context_memory_bytes
            + request.runtime_overhead_bytes
        )

    disk_required = None
    if request.artifact_download_bytes is not None:
        disk_required = (
            request.artifact_download_bytes + request.install_overhead_bytes
        )

    memory_usable = (
        int(request.available_memory_bytes * (1 - request.safety_margin))
        if request.available_memory_bytes is not None
        else None
    )
    disk_usable = (
        int(request.available_disk_bytes * (1 - request.safety_margin))
        if request.available_disk_bytes is not None
        else None
    )

    status = "unknown"
    reasons: list[str] = []
    if known:
        # Narrow Optional values after the complete-input gate above.
        assert memory_required is not None
        assert request.available_memory_bytes is not None
        assert request.available_disk_bytes is not None
        assert disk_required is not None
        assert memory_usable is not None
        assert disk_usable is not None
        memory_available = request.available_memory_bytes
        disk_available = request.available_disk_bytes
        if memory_required > memory_available:
            status = "does_not_fit"
            reasons.append("estimated_memory_exceeds_available_memory")
        elif disk_required > disk_available:
            status = "does_not_fit"
            reasons.append("required_download_space_exceeds_available_disk")
        elif memory_required > memory_usable:
            status = "borderline"
            reasons.append("estimated_memory_uses_safety_reserve")
        elif disk_required > disk_usable:
            status = "borderline"
            reasons.append("required_disk_space_uses_safety_reserve")
        else:
            status = "fits"
            reasons.append("estimated_resources_fit_with_safety_reserve")
    else:
        reasons.append("one_or_more_required_resource_estimates_are_unknown")

    return {
        "schema_version": "1",
        "estimator_version": ESTIMATOR_VERSION,
        "status": status,
        "safety_margin": float(request.safety_margin),
        "memory": {
            "required_bytes": memory_required,
            "available_bytes": request.available_memory_bytes,
            "usable_bytes": memory_usable,
        },
        "disk": {
            "required_bytes": disk_required,
            "available_bytes": request.available_disk_bytes,
            "usable_bytes": disk_usable,
        },
        "performance": "not_measured",
        "medical_suitability": "not_evaluated",
        "reasons": reasons,
        "actions_taken": [],
    }
