"""Static contract tests for the multi-page scanner UI wiring."""
import ast
from pathlib import Path


def test_multipage_scanner_callbacks_are_defined():
    source = Path("app/advanced_review_app.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    names = {
        node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert {
        "load_scanner_queue",
        "update_scanner_queue",
        "select_scanner_queue_page",
        "process_scanner_queue",
        "export_scanner_queue",
    }.issubset(names)


def test_multipage_scanner_tab_exposes_required_controls():
    source = Path("app/advanced_review_app.py").read_text(encoding="utf-8")
    assert 'with gr.Tab("📚 مستند متعدد الصفحات")' in source
    for label in (
        "استيراد إلى قائمة الصفحات",
        "للأعلى",
        "للأسفل",
        "تدوير 90°",
        "إزالة الصفحة",
        "استعادة آخر محذوفة",
        "معالجة جميع الصفحات",
        "تصدير PDF",
    ):
        assert label in source
