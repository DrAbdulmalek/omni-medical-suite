"""Focused fail-closed policy tests for the independent HF Space exporter."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hf-space"))

from security_policy import has_explicit_hf_token, hf_dataset_is_private  # noqa: E402


@pytest.mark.parametrize("value", [None, "", " ", "garbage", "0", "False", "FALSE", "true"])
def test_hf_space_visibility_defaults_to_private(value):
    assert hf_dataset_is_private(value) is True


def test_hf_space_visibility_public_requires_exact_false_literal():
    assert hf_dataset_is_private("false") is False
    assert hf_dataset_is_private(" false ") is False


@pytest.mark.parametrize("value", [None, "", " ", "\\t", "\\n"])
def test_hf_space_requires_non_empty_explicit_token(value):
    assert has_explicit_hf_token(value) is False


def test_hf_space_accepts_non_empty_explicit_token():
    assert has_explicit_hf_token("hf-test-token") is True
