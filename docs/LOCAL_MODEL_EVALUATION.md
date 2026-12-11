# Local model preflight and synthetic medical evaluation

This module is an optional, read-only engineering utility. It does not download,
install, remove, select, or reconfigure models or host services.

- Hardware detection is best-effort; unavailable fields remain unknown.
- Model-fit calculations include declared weights, context KV-cache, and a
  configurable headroom. Unknown model metadata yields UNKNOWN; unknown required disk capacity yields CAUTION, never FIT. The optional
  context ceiling is a RAM-only estimate and never changes runtime settings.
- Ollama probing and generation benchmarks are opt-in and allow only plain HTTP
  to literal loopback IPs (127.0.0.1 or ::1); hostnames, redirects, LAN and public
  endpoints are rejected. Benchmark and multi-model evaluation calls require an
  explicit `consent=True` and `local_model_confirmed=True` arguments.
  The latter is a caller attestation, not an automatic proof of backend locality:
  verify that each selected Ollama model is stored locally and is not a cloud-
  backed model before sending even synthetic prompts.
- The benchmark accepts synthetic prompts only and does not persist prompts
  or generated text. Throughput is reported only when Ollama returns measured
  token counts and durations.
- Generation uses fixed temperature 0 and seed 42 so model comparisons use
  repeatable sampling settings where the backend honors them.
- Medical evaluation runs the same synthetic cases sequentially against only
  caller-specified local model IDs, reports exact-match and protected-span
  retention, and flags every mismatch for human review. Generated text is held
  in memory only and is omitted from the returned report.
- GPU-offload fit estimates remain CAUTION unless RAM alone is sufficient; layer placement is not modeled.
- These scores are not clinical validation, model safety certification, or
  evidence that a model is suitable for patient care.

No patient data, copyrighted source material, API keys, model weights, or
private model outputs belong in the repository.
