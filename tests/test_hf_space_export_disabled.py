"""Regression tests for the HF Space's disabled direct dataset exporter.

The Space uploader must remain non-operative until it shares the primary
application's durable, content-bound consent ledger and destination-scoped
authorization. These tests avoid importing the heavy Gradio/OCR runtime.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_CORE = ROOT / "hf-space" / "app_core.py"


def _save_callback():
    tree = ast.parse(APP_CORE.read_text(encoding="utf-8"))
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "save_to_hf"
    )
    module = ast.Module(body=[function], type_ignores=[])
    namespace = {}
    exec(compile(module, str(APP_CORE), "exec"), namespace)
    return namespace["save_to_hf"], function


def test_hf_space_save_callback_is_blocked():
    callback, _ = _save_callback()
    result = callback(
        corrected_text="synthetic corrected text",
        original_text="synthetic raw text",
        ner_text="{}",
        category="prescription",
        approved=True,
        confidence=100.0,
    )
    assert "BLOCKED" in result
    assert "No data was uploaded" in result


def test_hf_space_save_callback_contains_no_remote_egress_calls():
    _, function = _save_callback()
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


def test_hf_space_export_controls_are_disabled_in_ui():
    source = APP_CORE.read_text(encoding="utf-8")
    assert 'save_btn = gr.Button("HF Dataset export disabled", variant="secondary", interactive=False)' in source
    assert 'approved = gr.Checkbox(label="HF export is disabled pending durable consent-ledger parity", value=False, interactive=False)' in source
