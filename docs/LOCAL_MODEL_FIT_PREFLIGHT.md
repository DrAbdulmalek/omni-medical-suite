# Local model fit preflight (phase 1)

This module implements a small, deterministic resource-fit check inspired by
hardware-aware local model selectors such as
https://github.com/51bodila/all-uncensored-ai. It is a clean-room implementation
and does not depend on, install, or copy code from that project.

## Contract

The packages.core.model_fit.ModelFitRequest accepts caller-supplied facts:

- available memory for the chosen execution target;
- estimated resident model memory for the chosen runtime/device;
- context/KV-cache memory estimate;
- runtime overhead estimate;
- available disk space, artifact download size, and install overhead;
- a configurable safety margin (default 15%).

The model-memory estimate must come from a trusted local model/runtime inventory
or measured data. It is **not** inferred from GGUF file size: quantization,
architecture, runtime buffers, offloading, and context length can change actual
memory use. Missing required facts produce unknown, not an optimistic guess.

## Status meanings

- fits: memory and disk estimates both fit while retaining the safety margin.
- borderline: estimates fit raw reported capacity but consume the reserved margin.
- does_not_fit: a known estimate exceeds raw available memory or disk.
- unknown: one or more required resource estimates are unavailable.

The JSON-serializable result includes schema and estimator versions, byte counts,
reasons, and explicit performance=not_measured and
medical_suitability=not_evaluated fields.

## Safety boundaries

- Pure calculation only: no hardware discovery, network access, port scanning,
  Ollama/llama.cpp probing, model download, installation, switching, server
  startup, deletion, or firewall changes.
- This phase does not change the model router or runtime dependencies.
- A fit estimate is not a speed benchmark or a guarantee that a model will load.
- Technical fit is not medical suitability. Do not use uncensored/refusal scores
  as a medical quality signal. Arabic OCR and medical translation need separate,
  independently annotated benchmarks and human review.
- Do not send patient documents, prompts, OCR output, or identifiers to a model
  catalog or external scoring service.

## Example

    from packages.core.model_fit import ModelFitRequest, estimate_model_fit

    result = estimate_model_fit(
        ModelFitRequest(
            available_memory_bytes=12 * 1024**3,
            model_memory_bytes=7 * 1024**3,
            context_memory_bytes=1 * 1024**3,
            runtime_overhead_bytes=1 * 1024**3,
            available_disk_bytes=30 * 1024**3,
            artifact_download_bytes=6 * 1024**3,
            install_overhead_bytes=2 * 1024**3,
        )
    )

This is phase 1 of issue #223. Hardware discovery, provider inventory, and
runtime-specific memory estimators remain separate follow-up work and require
their own tests and review.
