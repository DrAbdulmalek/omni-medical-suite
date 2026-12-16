"""
Waraqa OCR Engine
=================

Wraps the Waraqa Arabic OCR system (ieasybooks/waraqa) for offline,
CPU-only recognition of modern and classical (turath) printed Arabic,
via the ``waraqa`` CLI (Apache-2.0; ONNX models auto-download on first
use, ~224 MB total).

Strengths
---------
- Faithful reproduction of printed tashkeel, ي/ى, ه/ة, Arabic numerals
  and Quranic glyphs (zero-refusal, fully offline).
- Whole-book awareness: headings, matn/sharh, marginalia, footnotes,
  poetry couplets and tables via its layout model.
- Tiny footprint: 24.3 MB FP16 reader (14.4 MB INT8 option) — no GPU,
  no PyTorch, no API keys.

The engine shells out to the ``waraqa`` CLI so the Python package does
not need to be installed inside this project's environment; point
``bin_path`` (or the ``WARAQA_BIN`` environment variable) at any waraqa
entrypoint (e.g. a dedicated venv's ``bin/waraqa``).

Example
-------
>>> from src.engines.waraqa_engine import WaraqaEngine
>>> engine = WaraqaEngine()                    # page mode by default
>>> result = engine.ocr("scanned_page.png")
>>> result.text
'استعراض الإجراءات القضائية ...'
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Sequence
from typing import Any

import numpy as np
from PIL import Image

from src.engines.base_engine import ImageInput, OCREngine, OCRResult

logger = logging.getLogger(__name__)

# waraqa writes per-page marker lines ('--- ص 1 ---') into book.txt
_PAGE_MARK_PREFIX = "---"


class WaraqaEngine(OCREngine):
    """Arabic-first OCR engine backed by the Waraqa CLI.

    Parameters
    ----------
    model : str
        Reader model version passed to ``--version`` (``v1`` FP16 or
        ``v1-int8`` for the smaller/faster edge model).
    bin_path : str | None
        Explicit path to the waraqa CLI. Falls back to ``WARAQA_BIN``,
        then to ``waraqa`` on ``PATH``.
    page_mode : bool
        Treat inputs as whole pages (``--page``) instead of single
        text-line images. Pages are the common case for this pipeline.
    timeout : float
        Per-image subprocess timeout in seconds.
    """

    def __init__(
        self,
        model: str = "v1",
        bin_path: str | None = None,
        page_mode: bool = True,
        timeout: float = 300.0,
    ) -> None:
        super().__init__(engine_name="waraqa")
        self.model = model
        self._bin_override = bin_path
        self.page_mode = page_mode
        self.timeout = timeout
        self._available: bool | None = None

    # ------------------------------------------------------------------
    # Availability
    # ------------------------------------------------------------------

    def resolve_binary(self) -> str | None:
        """Locate the waraqa CLI (override > env > PATH)."""
        candidate = (
            self._bin_override
            or os.environ.get("WARAQA_BIN")
            or "waraqa"
        )
        if os.path.isfile(candidate):
            return candidate
        return shutil.which(candidate)

    def is_available(self) -> bool:
        if self._available is None:
            self._available = self.resolve_binary() is not None
        return self._available

    # ------------------------------------------------------------------
    # OCR interface
    # ------------------------------------------------------------------

    def ocr(self, image: ImageInput) -> OCRResult:
        """Run Waraqa OCR on a single page/line image.

        The engine writes the input to a temporary PNG (waraqa reads
        files, not streams), runs the CLI into a throwaway output dir,
        and returns the recognised text. Waraqa does not report an
        overall confidence through the CLI, so ``confidence`` is 0.0
        and the raw per-page marker lines are stripped.
        """
        started = time.perf_counter()
        binp = self.resolve_binary()
        if binp is None:
            return OCRResult(
                text="",
                confidence=0.0,
                engine_name=self.engine_name,
                processing_time=0.0,
                metadata={"error": "waraqa CLI not found (set WARAQA_BIN)"},
            )

        tmpd = tempfile.mkdtemp(prefix="omni-waraqa-")
        try:
            img_path = os.path.join(tmpd, "input.png")
            out_dir = os.path.join(tmpd, "out")
            self._write_png(image, img_path)

            cmd = [binp, img_path]
            if self.page_mode:
                cmd.append("--page")
            cmd += ["--version", self.model, "-o", out_dir]

            env = dict(os.environ)
            env.setdefault(
                "HF_HOME", os.path.join(tempfile.gettempdir(), "hf-cache")
            )
            subprocess.run(
                cmd,
                capture_output=True,
                timeout=self.timeout,
                env=env,
                check=False,
            )

            text = self._read_output(out_dir)
            elapsed = time.perf_counter() - started
            return OCRResult(
                text=text,
                confidence=0.0,  # CLI does not report overall confidence
                bbox=None,
                engine_name=self.engine_name,
                processing_time=round(elapsed, 3),
                metadata={
                    "backend": "waraqa-cli",
                    "model": self.model,
                    "page_mode": self.page_mode,
                },
            )
        except Exception as exc:  # stay defensive like the other engines
            self._logger.warning("Waraqa OCR failed: %s", exc)
            return OCRResult(
                text="",
                confidence=0.0,
                engine_name=self.engine_name,
                processing_time=round(time.perf_counter() - started, 3),
                metadata={"error": str(exc)},
            )
        finally:
            shutil.rmtree(tmpd, ignore_errors=True)

    def ocr_batch(self, images: Sequence[ImageInput]) -> list[OCRResult]:
        """Run Waraqa OCR on a sequence of images (sequential; the CLI
        already parallelises internally for whole-book conversions)."""
        return [self.safe_ocr(img) for img in images]

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _write_png(image: ImageInput, path: str) -> None:
        """Normalise any accepted input (path/array/PIL) to a PNG file."""
        if isinstance(image, (str, os.PathLike)):
            shutil.copyfile(str(image), path)
            return
        if isinstance(image, np.ndarray):
            pil = Image.fromarray(image)
        elif isinstance(image, Image.Image):
            pil = image
        else:
            raise TypeError(f"unsupported image input: {type(image)!r}")
        pil.save(path, format="PNG")

    @staticmethod
    def _read_output(out_dir: str) -> str:
        """Read waraqa's book.txt, dropping '--- ص N ---' page markers."""
        book = os.path.join(out_dir, "book.txt")
        if not os.path.isfile(book):
            return ""
        with open(book, encoding="utf-8", errors="replace") as f:
            lines = [
                ln.rstrip()
                for ln in f
                if ln.strip() and not ln.lstrip().startswith(_PAGE_MARK_PREFIX)
            ]
        return "\n".join(lines).strip()
