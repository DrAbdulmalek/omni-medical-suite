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


## Multi-page queue UI (Phase 2)

The Advanced Review app now includes a **مستند متعدد الصفحات** tab:
- Import multiple image files and PDF files into one ordered queue.
- Preview a selected page and move it up/down.
- Rotate a page by 90 degrees without changing the imported page object.
- Remove a page into a reversible in-memory holding list; restore the most recently removed page at its prior position.
- Process all active pages through the existing scanner_fixer pipeline and export either the processed pages or, if processing was not run, the current page images.
- Export is local and writes a new PDF under a temporary output directory; it does not overwrite the source files.

The queue and original source bytes are held in the Gradio session state and memory only.
They are not uploaded to a remote OCR service by this workflow. The app itself must
still be deployed on a trusted local host; do not expose the Gradio server publicly
when handling identifiable medical documents. Review processed output against the
original before clinical use.