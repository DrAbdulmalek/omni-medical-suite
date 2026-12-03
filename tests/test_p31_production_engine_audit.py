"""tests/test_p31_production_engine_audit.py — P3-1 Option A, gaps G1 + G3.

End-to-end audit tests for the production OCR paths (issue #94 item 4).

Unlike tests/test_pr94_production_engine_decision.py, which exercises the
``_select_ocr_result`` helper in isolation, these tests call the real
``full_process()`` entry points — ``hf-space/app_core.py`` (HF Space path)
and ``app/gradio_full_hitl.py`` (local HITL app path) — with mocked engine
runners and assert that exactly one ``engine_selection`` decision record is
emitted per request, and that the logged outcome agrees with the
``ocr_status["selected_engine"]`` returned to the UI.

Engine runners are mocked (no paddleocr / tesseract binaries needed);
preprocessing runs for real on a small synthetic image (cv2/numpy only),
and the HITL correction step is stubbed (the correction itself is covered
by its own tests — this file pins the audit record only).
"""
from __future__ import annotations

import io
import json
import logging
import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
# Production path: tests/security/test_medical_behavior.py uses the same path
sys.path.insert(0, str(ROOT))
# hf-space must come AFTER ROOT so packages/core/spell_checker.py is found
# from the canonical location, but app_core is found from hf-space/.
HF_SPACE = ROOT / "hf-space"
if str(HF_SPACE) not in sys.path:
    sys.path.append(str(HF_SPACE))


def _capture_decision_logs() -> io.StringIO:
    """Attach a StringIO handler to the decision_log logger and return it."""
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(logging.Formatter("%(message)s"))
    dl_logger = logging.getLogger("app.decision_log")
    dl_logger.addHandler(handler)
    dl_logger.setLevel(logging.INFO)
    return buf


def _get_logged_decisions(buf: io.StringIO) -> list[dict]:
    """Parse JSON-lines decision logs from the StringIO buffer."""
    decisions = []
    for line in buf.getvalue().strip().split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            decisions.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return decisions


def _fake_image() -> np.ndarray:
    """Small synthetic RGB image — preprocessing runs for real on it."""
    return np.zeros((64, 64, 3), dtype=np.uint8)


class TestFullProcessEmitsEngineSelectionAudit:
    """Gap G1: one HF full_process() call → exactly one engine_selection record."""

    def test_paddle_selected_end_to_end(self):
        import app_core

        buf = _capture_decision_logs()
        try:
            with (
                patch.object(
                    app_core,
                    "_run_paddle_ocr",
                    return_value=("مرحبا بالعالم هذا نص طويل", [{"confidence": 0.95}], "ok"),
                ),
                patch.object(
                    app_core, "_run_tesseract", return_value=("short fallback", 0.80, "ok")
                ),
            ):
                result = app_core.full_process(_fake_image())
        finally:
            logging.getLogger("app.decision_log").handlers.clear()

        ocr_status = result[-1]
        assert ocr_status["selected_engine"] == "paddle"

        decisions = _get_logged_decisions(buf)
        assert len(decisions) == 1
        d = decisions[0]
        assert d["decision"] == "engine_selection"
        assert d["outcome"] == ["PaddleOCR"]
        # The logged outcome agrees with the status returned to the UI.
        assert ocr_status["selected_engine"] == "paddle"
        # No OCR text in the logged inputs (metadata only).
        assert "مرحبا بالعالم هذا نص طويل" not in json.dumps(d["inputs"], ensure_ascii=False)

    def test_tesseract_fallback_end_to_end(self):
        import app_core

        buf = _capture_decision_logs()
        try:
            with (
                patch.object(
                    app_core,
                    "_run_paddle_ocr",
                    return_value=("abc", [{"confidence": 0.5}], "ok"),
                ),
                patch.object(
                    app_core,
                    "_run_tesseract",
                    return_value=("هذا النص من tesseract", 0.85, "ok"),
                ),
            ):
                result = app_core.full_process(_fake_image())
        finally:
            logging.getLogger("app.decision_log").handlers.clear()

        ocr_status = result[-1]
        assert ocr_status["selected_engine"] == "tesseract"

        decisions = _get_logged_decisions(buf)
        assert len(decisions) == 1
        d = decisions[0]
        assert d["decision"] == "engine_selection"
        assert d["outcome"] == ["Tesseract"]
        assert "PaddleOCR" in d.get("skipped", [])
        assert ocr_status["selected_engine"] == "tesseract"


class TestHitlFullProcessEmitsEngineSelectionAudit:
    """Gap G3: the local HITL app path must emit the same audit record."""

    def test_hitl_paddle_selected_end_to_end(self):
        import app.services.ocr_service as ocr_service
        import gradio_full_hitl

        buf = _capture_decision_logs()
        try:
            with (
                patch.object(
                    gradio_full_hitl,
                    "_preprocess_image",
                    return_value=(_fake_image(), ["test"]),
                ),
                patch.object(
                    gradio_full_hitl,
                    "_run_paddle_ocr",
                    return_value=("مرحبا بالعالم هذا نص طويل", [{"confidence": 0.95}], "ok"),
                ),
                patch.object(
                    gradio_full_hitl,
                    "_run_tesseract",
                    return_value=("short fallback", 0.80, "ok"),
                ),
                patch.object(
                    gradio_full_hitl,
                    "_auto_correct_ocr_with_status",
                    return_value=("مرحبا بالعالم هذا نص طويل", [], False),
                ),
                patch.object(ocr_service, "get_spell_checker", return_value=None),
                patch("app.services.review_service.get_proofreader", return_value=None),
                patch("app.services.review_service.get_ner", return_value=None),
            ):
                result = gradio_full_hitl.full_process(_fake_image())
        finally:
            logging.getLogger("app.decision_log").handlers.clear()

        ocr_status = result[-1]
        assert ocr_status["selected_engine"] == "paddle"

        decisions = _get_logged_decisions(buf)
        assert len(decisions) == 1
        d = decisions[0]
        assert d["decision"] == "engine_selection"
        assert d["outcome"] == ["PaddleOCR"]
        assert ocr_status["selected_engine"] == "paddle"
        assert "مرحبا بالعالم هذا نص طويل" not in json.dumps(d["inputs"], ensure_ascii=False)

    def test_hitl_tesseract_fallback_end_to_end(self):
        import app.services.ocr_service as ocr_service
        import gradio_full_hitl

        buf = _capture_decision_logs()
        try:
            with (
                patch.object(
                    gradio_full_hitl,
                    "_preprocess_image",
                    return_value=(_fake_image(), ["test"]),
                ),
                patch.object(
                    gradio_full_hitl,
                    "_run_paddle_ocr",
                    return_value=("abc", [{"confidence": 0.5}], "ok"),
                ),
                patch.object(
                    gradio_full_hitl,
                    "_run_tesseract",
                    return_value=("هذا النص من tesseract", 0.85, "ok"),
                ),
                patch.object(
                    gradio_full_hitl,
                    "_auto_correct_ocr_with_status",
                    return_value=("هذا النص من tesseract", [], False),
                ),
                patch.object(ocr_service, "get_spell_checker", return_value=None),
                patch("app.services.review_service.get_proofreader", return_value=None),
                patch("app.services.review_service.get_ner", return_value=None),
            ):
                result = gradio_full_hitl.full_process(_fake_image())
        finally:
            logging.getLogger("app.decision_log").handlers.clear()

        ocr_status = result[-1]
        assert ocr_status["selected_engine"] == "tesseract"

        decisions = _get_logged_decisions(buf)
        assert len(decisions) == 1
        d = decisions[0]
        assert d["decision"] == "engine_selection"
        assert d["outcome"] == ["Tesseract"]
        assert "PaddleOCR" in d.get("skipped", [])
        assert ocr_status["selected_engine"] == "tesseract"
