"""Offline, bounded multi-page document intake for scanner workflows.

The module keeps imported source bytes immutable in memory and creates
independent page images for processing. PDF support is optional (PyMuPDF).
No network access, OCR, filesystem writes, or source mutation occur here.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import os
from pathlib import Path
import tempfile
from typing import Iterable, Sequence

from PIL import Image, ImageOps, UnidentifiedImageError

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
PDF_SUFFIXES = {".pdf"}


class IntakeError(ValueError):
    """Raised when an input cannot be safely admitted to the scan queue."""


@dataclass(frozen=True)
class ImportedSource:
    source_id: str
    name: str
    sha256: str
    original_bytes: bytes


@dataclass(frozen=True)
class IntakePage:
    page_id: str
    source_id: str
    source_name: str
    source_sha256: str
    page_number: int
    image: Image.Image


@dataclass(frozen=True)
class IntakeBatch:
    sources: tuple[ImportedSource, ...]
    pages: tuple[IntakePage, ...]


def _check_image_size(image: Image.Image, max_pixels: int) -> None:
    width, height = image.size
    if width <= 0 or height <= 0 or width * height > max_pixels:
        raise IntakeError("Image dimensions exceed the configured pixel limit")


def _image_page(data: bytes, max_pixels: int) -> Image.Image:
    try:
        with Image.open(io.BytesIO(data)) as opened:
            _check_image_size(opened, max_pixels)
            opened.load()
            return ImageOps.exif_transpose(opened).convert("RGB").copy()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise IntakeError("Unsupported or malformed image") from exc


def _pdf_pages(data: bytes, max_pixels: int, max_pdf_pages: int) -> list[Image.Image]:
    try:
        import fitz  # type: ignore
    except ImportError as exc:
        raise IntakeError("PDF import requires the optional PyMuPDF dependency") from exc

    pages: list[Image.Image] = []
    try:
        with fitz.open(stream=data, filetype="pdf") as document:
            if document.needs_pass:
                raise IntakeError("Encrypted PDFs are not supported")
            if document.page_count < 1 or document.page_count > max_pdf_pages:
                raise IntakeError("PDF page count is outside the configured limit")
            for page in document:
                rect = page.rect
                # Render at 1.5x for readable preview while bounding allocation.
                width, height = int(rect.width * 1.5), int(rect.height * 1.5)
                if width <= 0 or height <= 0 or width * height > max_pixels:
                    raise IntakeError("PDF page dimensions exceed the configured pixel limit")
                pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
                pages.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
    except IntakeError:
        raise
    except Exception as exc:
        raise IntakeError("Malformed or unreadable PDF") from exc
    return pages


def import_sources(
    paths: Iterable[os.PathLike[str] | str],
    *,
    max_file_bytes: int = 50 * 1024 * 1024,
    max_pages: int = 100,
    max_pdf_pages: int = 50,
    max_pixels: int = 40_000_000,
) -> IntakeBatch:
    """Import ordered image/PDF paths without modifying their source files."""
    if max_file_bytes <= 0 or max_pages <= 0 or max_pdf_pages <= 0 or max_pixels <= 0:
        raise ValueError("All intake limits must be positive")

    sources: list[ImportedSource] = []
    pages: list[IntakePage] = []
    for raw_path in paths:
        path = Path(raw_path)
        suffix = path.suffix.lower()
        if suffix not in IMAGE_SUFFIXES | PDF_SUFFIXES:
            raise IntakeError(f"Unsupported file type: {path.name}")
        try:
            size = path.stat().st_size
            if size <= 0 or size > max_file_bytes:
                raise IntakeError(f"File size is outside the configured limit: {path.name}")
            data = path.read_bytes()
        except OSError as exc:
            raise IntakeError(f"Cannot read input: {path.name}") from exc

        digest = hashlib.sha256(data).hexdigest()
        source_id = f"{digest[:12]}-{len(sources) + 1:04d}"
        source = ImportedSource(source_id, path.name, digest, data)
        source_pages = (
            _pdf_pages(data, max_pixels, max_pdf_pages)
            if suffix in PDF_SUFFIXES
            else [_image_page(data, max_pixels)]
        )
        if len(pages) + len(source_pages) > max_pages:
            raise IntakeError("Total imported page count exceeds the configured limit")

        sources.append(source)
        for index, image in enumerate(source_pages, start=1):
            pages.append(
                IntakePage(
                    page_id=f"{source_id}:{index}",
                    source_id=source_id,
                    source_name=path.name,
                    source_sha256=digest,
                    page_number=index,
                    image=image,
                )
            )
    if not pages:
        raise IntakeError("No pages were imported")
    return IntakeBatch(tuple(sources), tuple(pages))


def export_pages_pdf(
    pages: Sequence[IntakePage],
    output_path: os.PathLike[str] | str,
    *,
    overwrite: bool = False,
    resolution: int = 150,
) -> Path:
    """Export page images in their supplied order; never alters source bytes."""
    if not pages:
        raise IntakeError("Cannot export an empty page queue")
    if not 72 <= resolution <= 600:
        raise ValueError("resolution must be between 72 and 600")

    destination = Path(output_path).expanduser().resolve()
    if destination.suffix.lower() != ".pdf":
        raise IntakeError("Output path must end in .pdf")
    if destination.exists() and not overwrite:
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)

    prepared: list[Image.Image] = []
    for page in pages:
        image = page.image
        if not isinstance(image, Image.Image) or image.width * image.height > 40_000_000:
            raise IntakeError("Invalid or oversized page image")
        prepared.append(image.convert("RGB").copy())

    fd, temp_name = tempfile.mkstemp(prefix=".scan-export-", suffix=".pdf", dir=destination.parent)
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        prepared[0].save(
            temp_path,
            format="PDF",
            save_all=True,
            append_images=prepared[1:],
            resolution=float(resolution),
        )
        if destination.exists() and not overwrite:
            raise FileExistsError(destination)
        os.replace(temp_path, destination)
    finally:
        temp_path.unlink(missing_ok=True)
        for image in prepared:
            image.close()
    return destination


def process_pages(
    pages: Sequence[IntakePage],
    *,
    processor=None,
) -> tuple[IntakePage, ...]:
    """Process pages in order, returning new page records and retaining sources.

    By default this delegates to the existing scanner_fixer.fix_scan pipeline.
    A custom processor may accept and return a PIL image. Input page images are
    copied before processing; the original imported page and source bytes remain
    untouched.
    """
    if not pages:
        raise IntakeError("Cannot process an empty page queue")

    if processor is None:
        import cv2
        import numpy as np
        from .pipeline import fix_scan

        def processor(image: Image.Image) -> Image.Image:
            rgb = np.asarray(image.convert("RGB"))
            bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
            fixed = fix_scan(bgr)["image"]
            return Image.fromarray(cv2.cvtColor(fixed, cv2.COLOR_BGR2RGB))

    processed: list[IntakePage] = []
    for page in pages:
        try:
            result = processor(page.image.copy())
        except Exception as exc:
            raise IntakeError(f"Page processing failed: {page.page_id}") from exc
        if not isinstance(result, Image.Image):
            raise IntakeError("Page processor must return a PIL image")
        if result.width <= 0 or result.height <= 0 or result.width * result.height > 40_000_000:
            raise IntakeError("Processed page dimensions exceed the configured pixel limit")
        processed.append(
            IntakePage(
                page_id=page.page_id,
                source_id=page.source_id,
                source_name=page.source_name,
                source_sha256=page.source_sha256,
                page_number=page.page_number,
                image=result.convert("RGB").copy(),
            )
        )
    return tuple(processed)


def reorder_page(
    pages: Sequence[IntakePage], page_id: str, offset: int
) -> tuple[IntakePage, ...]:
    """Move a page by one or more positions without changing its image."""
    items = list(pages)
    if offset == 0:
        return tuple(items)
    try:
        index = next(i for i, page in enumerate(items) if page.page_id == page_id)
    except StopIteration as exc:
        raise IntakeError("Selected page is not in the active queue") from exc
    target = max(0, min(len(items) - 1, index + int(offset)))
    page = items.pop(index)
    items.insert(target, page)
    return tuple(items)


def rotate_page(page: IntakePage, degrees_clockwise: int = 90) -> IntakePage:
    """Return a rotated copy; only right-angle rotations are accepted."""
    if degrees_clockwise not in {90, 180, 270, -90, -180, -270}:
        raise ValueError("Rotation must be 90, 180, or 270 degrees")
    return IntakePage(
        page_id=page.page_id,
        source_id=page.source_id,
        source_name=page.source_name,
        source_sha256=page.source_sha256,
        page_number=page.page_number,
        image=page.image.rotate(-degrees_clockwise, expand=True).copy(),
    )


def remove_page(
    pages: Sequence[IntakePage], page_id: str
) -> tuple[tuple[IntakePage, ...], IntakePage]:
    """Remove one page from the active queue and return it for reversible restore."""
    items = list(pages)
    for index, page in enumerate(items):
        if page.page_id == page_id:
            return tuple(items[:index] + items[index + 1 :]), page
    raise IntakeError("Selected page is not in the active queue")


def restore_page(
    pages: Sequence[IntakePage], page: IntakePage, index: int | None = None
) -> tuple[IntakePage, ...]:
    """Restore a removed page at its former/selected position."""
    items = list(pages)
    if any(item.page_id == page.page_id for item in items):
        raise IntakeError("Page is already present in the active queue")
    position = len(items) if index is None else max(0, min(len(items), int(index)))
    items.insert(position, page)
    return tuple(items)
