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


@pytest.mark.parametrize("value", [None, "", " ", "\t", "\n"])
def test_hf_space_requires_non_empty_explicit_token(value):
    assert has_explicit_hf_token(value) is False


def test_hf_space_accepts_non_empty_explicit_token():
    assert has_explicit_hf_token("hf-test-token") is True


# The Space uploader is intentionally disabled until it uses the primary
# application's durable, content-bound consent ledger and destination grant.
import ast


def _load_space_save_callback(token):
    source = (ROOT / "hf-space" / "app_core.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "save_to_hf"
    )
    module = ast.Module(body=[function], type_ignores=[])
    namespace = {
        "HF_TOKEN": token,
        "has_explicit_hf_token": has_explicit_hf_token,
    }
    exec(compile(module, "hf-space/app_core.py", "exec"), namespace)
    return namespace["save_to_hf"], function, source


def test_hf_space_export_is_blocked_even_with_token_and_approval():
    callback, _, _ = _load_space_save_callback("hf-test-token")
    result = callback("synthetic corrected", "synthetic raw", "{}", "prescription", True, 100.0)
    assert "BLOCKED" in result
    assert "disabled" in result
    assert "No data was uploaded" in result


def test_hf_space_export_without_token_is_blocked_before_network():
    callback, _, _ = _load_space_save_callback("")
    result = callback("synthetic corrected", "synthetic raw", "{}", "prescription", True, 100.0)
    assert "BLOCKED" in result
    assert "HF_TOKEN is required" in result
    assert "no Hub read or write" in result


def test_hf_space_save_callback_has_no_remote_egress_calls():
    _, function, _ = _load_space_save_callback("hf-test-token")
    forbidden = {
        "push_to_hub", "load_dataset", "upload_file", "upload_folder",
        "dataset_upload", "HfApi", "requests", "post", "put",
    }
    calls = {
        node.func.id if isinstance(node.func, ast.Name)
        else node.func.attr if isinstance(node.func, ast.Attribute)
        else ""
        for node in ast.walk(function) if isinstance(node, ast.Call)
    }
    assert calls.isdisjoint(forbidden), sorted(calls & forbidden)


def test_hf_space_export_ui_controls_are_disabled():
    _, _, source = _load_space_save_callback("hf-test-token")
    assert 'save_btn = gr.Button("HF Dataset export disabled", variant="secondary", interactive=False)' in source
    assert 'approved = gr.Checkbox(label="HF export is disabled pending durable consent-ledger parity", value=False, interactive=False)' in source
