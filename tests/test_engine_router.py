"""Tests for modules.core.engine_router.EngineRouter"""

class TestEngineRouter:
    """Test EngineRouter - pure logic, no file I/O."""

    def test_default_init(self):
        from packages.core.engine_router import EngineRouter
        router = EngineRouter()
        assert router.summary()["profile"] == "balanced"

    def test_low_profile(self):
        from packages.core.engine_router import EngineRouter
        router = EngineRouter(profile="low")
        s = router.summary()
        assert s["profile"] == "low"

    def test_high_profile(self):
        from packages.core.engine_router import EngineRouter
        router = EngineRouter(profile="high")
        engines, _ = router.select(image_quality=0.9, language="ar")
        assert len(engines) >= 2

    def test_select_returns_engines(self):
        from packages.core.engine_router import EngineRouter
        router = EngineRouter()
        engines, reasons = router.select(language="ar")
        assert isinstance(engines, list)
        assert isinstance(reasons, list)
        assert len(engines) > 0

    def test_select_handwriting_block(self):
        from packages.core.engine_router import EngineRouter
        router = EngineRouter()
        engines, _ = router.select(block_type="handwriting")
        assert len(engines) > 0

    def test_estimate_time(self):
        from packages.core.engine_router import EngineRouter
        router = EngineRouter()
        time_est = router.estimate_time(["EasyOCR", "TrOCR"])
        assert isinstance(time_est, float)
        assert time_est > 0

    def test_filter_by_ram(self):
        from packages.core.engine_router import EngineRouter
        router = EngineRouter(available_ram_gb=1.0)
        engines, _ = router.select()
        # Should not include heavy engines
        for e in engines:
            assert e in ["EasyOCR", "Tesseract"]

    def test_gpu_mode(self):
        from packages.core.engine_router import EngineRouter
        router = EngineRouter(use_gpu=True, profile="high")
        engines, _ = router.select(language="en")
        assert len(engines) > 0


# ---------------------------------------------------------------------------
# P3-1 (Option A, gap G2): EngineRouter.select() decision logging
# ---------------------------------------------------------------------------
# select() already calls log_decision() (lazy import inside select()), but
# no test ever captured or asserted on the emitted record. These tests pin
# the audit contract: exactly one engine_selection record per call, with the
# expected schema and metadata-only inputs.

import io
import json
import logging


def _capture_decision_logs() -> io.StringIO:
    """Attach a StringIO handler to the decision_log logger and return it.

    Same pattern as tests/test_pr94_production_engine_decision.py.
    """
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


class TestEngineRouterDecisionLogging:
    """Gap G2: select() must emit exactly one engine_selection record."""

    def test_select_emits_one_engine_selection_record(self):
        """2a: main path — one record, expected schema, outcome == returned engines."""
        from packages.core.engine_router import EngineRouter

        router = EngineRouter()
        buf = _capture_decision_logs()
        try:
            engines, reasons = router.select(language="ar")
        finally:
            logging.getLogger("app.decision_log").handlers.clear()

        decisions = _get_logged_decisions(buf)
        assert len(decisions) == 1
        d = decisions[0]
        assert d["decision"] == "engine_selection"
        assert d["outcome"] == engines
        # Default router (no registry): balanced profile, Arabic → EasyOCR
        # only (Tesseract is added only for low image quality < 0.60).
        assert d["outcome"] == ["EasyOCR"]
        assert reasons == ["Arabic/mixed language (ar)"]
        # Skipped lists the allowed engines that were not selected.
        assert d.get("skipped", []) == [
            "Tesseract",
            "TrOCR",
            "Arabic-handwritten-OCR (Qwen)",
            "QARI",
        ]
        assert set(d["inputs"].keys()) == {
            "profile",
            "language",
            "image_quality",
            "block_type",
            "has_diacritics",
            "document_type",
            "prefer_structured_output",
            "allowed",
            "max_engines",
            "available_ram_gb",
        }
        assert isinstance(d["duration_ms"], (int, float))

    def test_low_profile_early_return_emits_one_record(self):
        """2b: profile='low' early return — same schema, without the RAM keys."""
        from packages.core.engine_router import EngineRouter

        router = EngineRouter(profile="low")
        buf = _capture_decision_logs()
        try:
            engines, reasons = router.select(language="ar")
        finally:
            logging.getLogger("app.decision_log").handlers.clear()

        decisions = _get_logged_decisions(buf)
        assert len(decisions) == 1
        d = decisions[0]
        assert d["decision"] == "engine_selection"
        assert d["outcome"] == engines
        assert d["outcome"] == ["Tesseract"]
        assert reasons == ["low-end profile — single engine mode"]
        assert d.get("skipped", []) == ["EasyOCR"]
        assert set(d["inputs"].keys()) == {
            "profile",
            "language",
            "image_quality",
            "block_type",
            "has_diacritics",
            "document_type",
            "prefer_structured_output",
            "allowed",
        }
        assert isinstance(d["duration_ms"], (int, float))

    def test_registry_filtered_select_logs_tesseract_only(self):
        """2c: registry reporting only Tesseract → outcome ["Tesseract"].

        NOTE (deviation from the P3-1 scope's expectation): the scope
        expected ``skipped`` to list the engines the registry filtered out.
        Against the live code, ``skipped`` is computed from ``self._allowed``
        — which the registry intersection has already narrowed to
        ["Tesseract"] — so ``skipped`` is empty here. The registry filtering
        is instead visible in the logged ``inputs["allowed"]``, which is
        what this test pins.
        """
        from packages.core.engine_router import EngineRouter

        class _StubRegistry:
            _probed = True

            def __init__(self, names):
                self._names = list(names)

            def available_engine_names(self):
                return list(self._names)

        router = EngineRouter(registry=_StubRegistry(["Tesseract"]))
        buf = _capture_decision_logs()
        try:
            engines, _reasons = router.select(language="ar")
        finally:
            logging.getLogger("app.decision_log").handlers.clear()

        assert engines == ["Tesseract"]
        decisions = _get_logged_decisions(buf)
        assert len(decisions) == 1
        d = decisions[0]
        assert d["decision"] == "engine_selection"
        assert d["outcome"] == ["Tesseract"]
        assert d["inputs"]["allowed"] == ["Tesseract"]
        assert d.get("skipped", []) == []

    def test_no_ocr_text_in_logged_inputs(self):
        """2d: decision log inputs contain metadata only — no 'text' key."""
        from packages.core.engine_router import EngineRouter

        router = EngineRouter()
        buf = _capture_decision_logs()
        try:
            router.select(language="ar", block_type="paragraph")
        finally:
            logging.getLogger("app.decision_log").handlers.clear()

        decisions = _get_logged_decisions(buf)
        assert len(decisions) == 1
        d = decisions[0]
        assert "text" not in d["inputs"]
        assert "ocr_text" not in d["inputs"]
        assert "raw_text" not in d["inputs"]
        # The inputs key set is exactly the metadata set — nothing else.
        assert set(d["inputs"].keys()) == {
            "profile",
            "language",
            "image_quality",
            "block_type",
            "has_diacritics",
            "document_type",
            "prefer_structured_output",
            "allowed",
            "max_engines",
            "available_ram_gb",
        }
