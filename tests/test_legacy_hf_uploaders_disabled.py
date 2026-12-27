"""Security regression checks for legacy desktop Hugging Face exporters.

The legacy desktop upload paths stay local until they share the primary
application's durable, content-bound consent ledger and destination grant.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AUTO = ROOT / "desktop" / "hf_auto_dataset.py"
CONNECTOR = ROOT / "desktop" / "hf_connector.py"

REMOTE_CALLS = {
    "push_to_hub", "load_dataset", "upload_file", "upload_folder",
    "dataset_upload", "send_correction_to_hf",
}


def _method(path: Path, class_name: str, method_name: str):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    cls = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == class_name
    )
    return next(
        node for node in cls.body
        if isinstance(node, ast.FunctionDef) and node.name == method_name
    )


def _called_names(node: ast.AST) -> set[str]:
    return {
        child.func.id if isinstance(child.func, ast.Name)
        else child.func.attr if isinstance(child.func, ast.Attribute)
        else ""
        for child in ast.walk(node) if isinstance(child, ast.Call)
    }


def test_legacy_manager_medical_upload_methods_are_local_only():
    for method in ("add_correction_record", "add_scanner_log", "add_training_pair"):
        node = _method(AUTO, "HFAutoDatasetManager", method)
        assert _called_names(node).isdisjoint(REMOTE_CALLS), method
        assert "_save_local_backup" in _called_names(node), method
        assert any(isinstance(n, ast.Constant) and n.value is False for n in ast.walk(node)), method


def test_legacy_dataset_creation_defaults_private_and_requires_verified_token():
    node = _method(AUTO, "HFAutoDatasetManager", "create_dataset")
    assert node.args.args[-1].arg == "private"
    assert isinstance(node.args.defaults[-1], ast.Constant)
    assert node.args.defaults[-1].value is True
    source = AUTO.read_text(encoding="utf-8")
    method_source = source[source.index("    def create_dataset"):source.index("    def add_correction_record")]
    assert "if not self.hf_token or self.api is None" in method_source
    assert "if private is not True" in method_source
    assert "dataset_info(repo_id=dataset_name)" in method_source
    assert method_source.index("dataset_info(repo_id=dataset_name)") < method_source.index("upload_file(")


def test_hf_connector_correction_upload_is_disabled():
    node = _method(CONNECTOR, "HFConnector", "send_correction_to_hf")
    assert _called_names(node).isdisjoint(REMOTE_CALLS)
    assert "_save_local_backup" in _called_names(node)
    assert any(isinstance(n, ast.Constant) and n.value is False for n in ast.walk(node))


def test_hf_connector_local_sync_is_disabled():
    node = _method(CONNECTOR, "HFConnector", "sync_local_to_hf")
    assert _called_names(node).isdisjoint(REMOTE_CALLS)
    assert any(isinstance(n, ast.Constant) and n.value is False for n in ast.walk(node))


def test_automatic_correction_upload_is_disabled_before_file_access():
    node = _method(CONNECTOR, "DesktopHFIntegration", "auto_upload_corrections")
    names = _called_names(node)
    assert names.isdisjoint(REMOTE_CALLS | {"glob", "open"})
    assert any(isinstance(n, ast.Constant) and n.value is False for n in ast.walk(node))
