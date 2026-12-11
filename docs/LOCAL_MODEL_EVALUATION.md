# Local model preflight and synthetic medical evaluation

## Read-only hardware report

`packages.ai.local_model_evaluation.collect_hardware_report()` reports OS,
CPU, logical cores, RAM where available, free disk, and an explicit unknown GPU
state. It does not install drivers, invoke shell commands, alter power settings,
or change host configuration.

## Conservative fit estimate

`estimate_model_fit(metadata, hardware)` requires model weight bytes, KV-cache
bytes per token, context length, and available RAM. It includes a configurable
runtime-overhead estimate and safety headroom. Missing or invalid metadata
returns `UNKNOWN`; the estimator does not count unknown VRAM as available.
All values are estimates, not measured requirements.


\`suggest_safe_context_length(metadata, hardware)\` estimates a conservative
context ceiling from available RAM, weight size, runtime overhead, KV-cache
bytes per token, and the model's declared context limit. It only returns a
suggestion; it never changes the model's context setting automatically.

## Ollama probe

`probe_ollama()` performs a read-only `GET /api/tags` only against IPv4/IPv6
literal loopback IP addresses (`127.0.0.1` or `::1`). Hostnames including `localhost` are rejected. Wildcard, LAN, public, credential-bearing, HTTPS,
and path-bearing URLs are rejected before a request is made. It never pulls a
model or starts a service.

## Benchmark and medical evaluation

`run_opt_in_benchmark()` requires an explicit consent flag and an injected
generation callable. It records elapsed time and caller-supplied generated
token count, not prompt/output text. `compare_translation_models()` evaluates
identical synthetic fixtures across explicitly supplied translators. The
fixtures cover anatomy, negation, decimal values, doses, concentrations, routes,
frequencies, and Arabic-Indic numerals. Scores are regression signals only:
they are not clinical validation, and uncertain or failed outputs require
qualified human review.

No model download, installation, removal, automatic switching, network exposure,
patient data, copyrighted book text, or model weights are part of this feature.


For an explicitly invoked local run, \`create_loopback_ollama_generator(model)\`
returns a lazy callable for Ollama's non-streaming generation endpoint. It
validates a literal loopback IP and model identifier before any request, and
uses no redirect-following behavior. Supply only synthetic fixture text to
this adapter when comparing models. The factory does not download or install
a model; the model must already be present locally.
