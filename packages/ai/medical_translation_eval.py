"""Synthetic medical translation regression and model-comparison metrics.

This is a deterministic string-preservation/terminology check, not clinical
validation, diagnosis, or a substitute for expert review.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Callable, Iterable


def evaluate_translation_cases(
    translate: Callable[[str], str],
    cases: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    results = []
    category_totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for case in cases:
        category = str(case["category"])
        try:
            output = translate(str(case["source"]))
            if not isinstance(output, str):
                raise TypeError("translator returned non-text output")
            terms_ok = all(term in output for term in case.get("required_output", []))
            literals_ok = all(literal in output for literal in case.get("protected_literals", []))
            passed = terms_ok and literals_ok
            error = None
        except Exception as exc:
            passed, terms_ok, literals_ok = False, False, False
            error = type(exc).__name__
        category_totals[category][1] += 1
        category_totals[category][0] += int(passed)
        results.append({
            "id": str(case["id"]),
            "category": category,
            "passed": passed,
            "required_terms_preserved": terms_ok,
            "protected_literals_preserved": literals_ok,
            "error_type": error,
        })
    total = len(results)
    passed = sum(int(item["passed"]) for item in results)
    return {
        "cases": total,
        "passed": passed,
        "failed": total - passed,
        "pass_rate": passed / total if total else None,
        "by_category": {
            name: {"passed": values[0], "cases": values[1],
                   "pass_rate": values[0] / values[1] if values[1] else None}
            for name, values in sorted(category_totals.items())
        },
        "results": results,
        "clinical_validation": False,
    }


def compare_translation_models(
    translators: dict[str, Callable[[str], str]],
    cases: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    """Run identical synthetic cases against each explicitly supplied model."""
    frozen_cases = tuple(cases)
    report = {}
    for model_name, translate in translators.items():
        report[model_name] = evaluate_translation_cases(translate, frozen_cases)
    return {
        "models": report,
        "comparison_basis": "same_synthetic_cases",
        "clinical_validation": False,
    }
