# 2026-12-04 (RC Gate fix): `packages/` was a namespace package (no
# __init__.py). mypy, invoked as `mypy src/ packages/core packages/nlp`,
# reported packages/core/classifier.py as "Source file found twice
# under different module names". Declaring `packages` a regular package
# pins every module name to `packages.*` and removes that ambiguity.
# Empty on purpose, matching the repo convention (app/__init__.py is
# empty). No runtime behaviour change: there is only one `packages/`
# directory, so nothing relies on namespace-package splitting.
