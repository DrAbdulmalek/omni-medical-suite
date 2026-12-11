# Local model preflight and synthetic medical evaluation

This module is an optional, read-only engineering utility. It does not download,
install, remove, select, or reconfigure models or host services.

- Hardware detection is best-effort; unavailable fields remain unknown.
- Model-fit calculations include declared weights, context KV-cache, and a
  configurable headroom. Unknown metadata yields UNKNOWN, never FIT.
- Ollama probing and generation benchmarks are opt-in and allow only HTTP
  loopback endpoints (localhost, 127.0.0.1, ::1).
- The benchmark accepts synthetic prompts only and does not persist prompts
  or generated text. Throughput is reported only when Ollama returns measured
  token counts and durations.
- Medical evaluation uses synthetic reference cases and reports exact-match
  and protected-span retention. Any mismatch is flagged for human review.
- These scores are not clinical validation, model safety certification, or
  evidence that a model is suitable for patient care.

No patient data, copyrighted source material, API keys, model weights, or
private model outputs belong in the repository.
