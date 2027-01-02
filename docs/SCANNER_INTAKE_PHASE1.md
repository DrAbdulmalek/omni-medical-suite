# Offline multi-page scanner intake — Phase 1

This slice adds a reusable local intake/export API under
`scanner_fixer.intake`. It accepts an ordered list of image/PDF paths,
keeps each source byte sequence and SHA-256 digest in an immutable
`ImportedSource`, and exposes ordered page images for non-destructive
processing. PDF rendering uses optional PyMuPDF (`pip install -e
packages/scanner_fixer[pdf]`).

## Limits and safety
- Default maximum source size: 50 MiB.
- Default maximum total pages: 100; maximum pages per PDF: 50.
- Default maximum rendered page area: 40 megapixels.
- Encrypted/malformed PDFs and malformed images fail closed.
- The API performs no network access, OCR, logging of content, or source writes.
- Export requires an explicit destination and refuses overwrite by default.
- Source bytes are retained in memory in this phase; durable source archival,
  GUI queue controls, and persistent document IDs are follow-up work.

## Minimal use

```python
from scanner_fixer.intake import import_sources, process_pages, export_pages_pdf

batch = import_sources(["page-1.jpg", "pages.pdf", "page-2.png"])
# Process copied page images through the existing scanner_fixer pipeline.
processed = process_pages(batch.pages)
export_pages_pdf(processed, "./output/medical-scan.pdf")
```
