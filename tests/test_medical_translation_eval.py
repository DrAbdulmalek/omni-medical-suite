from __future__ import annotations

import json
from pathlib import Path

from packages.ai.medical_translation_eval import (
    compare_translation_models,
    evaluate_translation_cases,
)


FIXTURES = Path("data/evaluation/synthetic_medical_translation_cases.json")


def _cases():
    return json.loads(FIXTURES.read_text(encoding="utf-8"))


def test_synthetic_fixture_covers_required_medical_risk_categories():
    categories = {case["category"] for case in _cases()}
    assert {
        "anatomy", "negation", "dose", "units", "route_frequency",
        "arabic_indic_numerals", "decimal_separator",
    } <= categories


def test_evaluator_detects_negation_and_numeric_unit_loss():
    cases = [
        {"id": "negation", "category": "negation", "source": "No fracture",
         "required_output": ["لا", "كسر"], "protected_literals": []},
        {"id": "dose", "category": "dose", "source": "0.5 mg",
         "required_output": ["جرعة"], "protected_literals": ["0.5 mg"]},
    ]
    report = evaluate_translation_cases(lambda text: "كسر وجرعة", cases)
    assert report["passed"] == 0
    assert report["failed"] == 2
    assert report["clinical_validation"] is False


def test_model_comparison_uses_identical_synthetic_cases():
    cases = [{"id": "term", "category": "anatomy", "source": "femoral neck",
              "required_output": ["عنق الفخذ"], "protected_literals": []}]
    report = compare_translation_models({
        "good": lambda text: "عنق الفخذ",
        "bad": lambda text: "عنق",
    }, cases)
    assert report["models"]["good"]["pass_rate"] == 1.0
    assert report["models"]["bad"]["pass_rate"] == 0.0
    assert report["comparison_basis"] == "same_synthetic_cases"


def test_fixture_evaluation_is_repeatable_for_fixed_translator():
    cases = _cases()
    translator = lambda text: text
    first = evaluate_translation_cases(translator, cases)
    second = evaluate_translation_cases(translator, cases)
    assert first == second
    assert first["cases"] == 9
