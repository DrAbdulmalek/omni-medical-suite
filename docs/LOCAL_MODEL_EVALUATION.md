# Local model preflight and synthetic medical evaluation

This module is an optional, read-only engineering utility. It does not download,
install, remove, select, or reconfigure models or host services.

- Hardware detection is best-effort; unavailable fields remain unknown.
- Model-fit calculations include declared weights, context KV-cache, and a
  configurable headroom. Unknown model metadata yields UNKNOWN; unknown required disk capacity yields CAUTION, never FIT. The optional
  context ceiling is a RAM-only estimate and never changes runtime settings.
- Ollama probing and generation benchmarks require explicit opt-in consent and allow only plain HTTP
  to literal loopback IPs (127.0.0.1 or ::1); hostnames, redirects, LAN and public
  endpoints are rejected. Benchmark and multi-model evaluation calls require an
  explicit `consent=True`, `local_model_confirmed=True`, and
  `synthetic_data_confirmed=True` arguments. These are caller attestations,
  not technical proofs: verify that every selected model is local/offline and
  that every prompt/case is synthetic before sending it.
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
