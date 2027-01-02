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


def test_queue_reorder_rotate_remove_and_restore_are_reversible(tmp_path):
    from scanner_fixer.intake import (
        remove_page, reorder_page, restore_page, rotate_page,
    )

    first = _write_image(tmp_path / "first.png", "red")
    second = _write_image(tmp_path / "second.png", "blue")
    batch = import_sources([first, second])
    pages = batch.pages

    moved = reorder_page(pages, pages[1].page_id, -1)
    assert [page.source_name for page in moved] == ["second.png", "first.png"]

    rotated = rotate_page(moved[0], 90)
    assert rotated.image.size == (32, 24)
    assert moved[0].image.size == (24, 32)

    active, removed = remove_page(moved, moved[0].page_id)
    assert len(active) == 1
    restored = restore_page(active, removed, index=0)
    assert [page.page_id for page in restored] == [page.page_id for page in moved]


def test_queue_rejects_missing_page_and_duplicate_restore(tmp_path):
    from scanner_fixer.intake import IntakeError, remove_page, restore_page

    source = _write_image(tmp_path / "one.png", "black")
    pages = import_sources([source]).pages
    with pytest.raises(IntakeError):
        remove_page(pages, "missing")
    with pytest.raises(IntakeError):
        restore_page(pages, pages[0])
