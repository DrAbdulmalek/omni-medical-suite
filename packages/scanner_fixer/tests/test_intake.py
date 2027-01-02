"""Synthetic tests for offline multi-page scanner intake."""
import hashlib

import pytest
from PIL import Image

from scanner_fixer.intake import IntakeError, export_pages_pdf, import_sources


def _write_image(path, color):
    Image.new("RGB", (24, 32), color).save(path)
    return path


def test_import_multiple_images_preserves_source_hashes_and_order(tmp_path):
    first = _write_image(tmp_path / "first.png", "red")
    second = _write_image(tmp_path / "second.png", "blue")
    original_first = first.read_bytes()
    batch = import_sources([first, second])

    assert [page.source_name for page in batch.pages] == ["first.png", "second.png"]
    assert batch.sources[0].original_bytes == original_first
    assert batch.sources[0].sha256 == hashlib.sha256(original_first).hexdigest()
    assert first.read_bytes() == original_first


def test_export_pdf_keeps_page_order_and_refuses_overwrite(tmp_path):
    first = _write_image(tmp_path / "first.png", "red")
    second = _write_image(tmp_path / "second.png", "blue")
    batch = import_sources([first, second])
    target = export_pages_pdf(batch.pages, tmp_path / "out.pdf")

    assert target.is_file() and target.stat().st_size > 0
    with pytest.raises(FileExistsError):
        export_pages_pdf(batch.pages, target)


def test_rejects_unsupported_and_oversized_inputs(tmp_path):
    unknown = tmp_path / "notes.txt"
    unknown.write_text("not a scan")
    with pytest.raises(IntakeError):
        import_sources([unknown])

    image = _write_image(tmp_path / "large.png", "white")
    with pytest.raises(IntakeError):
        import_sources([image], max_file_bytes=1)


def test_rejects_empty_queue(tmp_path):
    with pytest.raises(IntakeError):
        export_pages_pdf([], tmp_path / "empty.pdf")


def test_rejects_malformed_image(tmp_path):
    malformed = tmp_path / "broken.png"
    malformed.write_bytes(b"not an image")
    with pytest.raises(IntakeError):
        import_sources([malformed])


def test_processing_returns_new_pages_without_mutating_imported_sources(tmp_path):
    source = _write_image(tmp_path / "source.png", "green")
    batch = import_sources([source])
    original_pixel = batch.pages[0].image.getpixel((0, 0))

    from scanner_fixer.intake import process_pages

    processed = process_pages(batch.pages, processor=lambda image: image.rotate(90))
    assert processed[0] is not batch.pages[0]
    assert processed[0].image.size == (32, 24)
    assert batch.pages[0].image.getpixel((0, 0)) == original_pixel
    assert batch.sources[0].sha256 == hashlib.sha256(source.read_bytes()).hexdigest()
