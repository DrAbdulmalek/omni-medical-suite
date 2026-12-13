# TranslateBooksWithLLMs medical translation bridge

## Purpose

This optional bridge connects Omni Medical Suite's reviewed bilingual terminology
to [TranslateBooksWithLLMs](https://github.com/hydropix/TranslateBooksWithLLMs)
(TBL), a separate long-document translation application. The production bridge
does not vendor, import, install, or execute TBL. A dedicated CI job
fetches a pinned upstream checkout into an ephemeral runner and executes its
real CLI for a synthetic-only integration smoke test. Omni remains MIT; TBL
remains separately licensed under AGPL-3.0.

## What this bridge provides

- Converts locally supplied JSON records into TBL's documented glossary JSON:
  `name`, `source_lang`, `target_lang`, and `terms[{source,target,category}]`.
- Exports only records with `status=trusted`, `evidence_type=explicit_translation`,
  `validation.human_validated=true`, and `validation.semantic_validated=true`.
- Skips candidate and legacy records without explicit review metadata.
- Blocks conflicting approved translations; identical pairs are deduplicated.
- Blocks contact details, URLs, numeric dose/unit expressions, and negation-bearing phrases from glossary injection.
- Refuses to overwrite existing glossary or translation output files.
- Produces a reviewable CLI argument vector but never starts a subprocess and
  never accepts or handles provider API keys.

## Build a reviewed glossary

Prepare a local JSON file containing records with the required approval fields.
The file and generated glossary remain local; do not commit either if they
contain copyrighted source material, private clinical text, or patient data.

    python -m packages.medical.tbl_interop \
      --input /path/to/reviewed-medical-terms.json \
      --output /path/to/private-output/medical-en-ar.json \
      --name "Omni Medical EN-AR" \
      --source-lang English --target-lang Arabic

Review the JSON before using it. The exporter deliberately does not infer
approval from confidence scores or from the presence of a term in an existing
dictionary. Existing Omni dictionaries have different semantic roles and
must not automatically be promoted to a trusted translation glossary.

## Translate with TBL

Install and run TBL separately according to its upstream documentation. For a
local Ollama setup, its CLI accepts:

    python translate.py -i /path/to/book.epub -o /path/to/book-ar.epub \
      -sl English -tl Arabic --provider ollama -m qwen3:14b \
      --glossary /path/to/private-output/medical-en-ar.json

The helper `build_tbl_cli_args()` constructs this argument vector for review
after validating the paths, model name, local provider, and non-existing output.
It does not execute it. The default workflow permits only local Ollama. A cloud
provider must be a separate explicit data-transfer decision and is not enabled
by this bridge.

## Medical safety requirements

- Never use TBL's automatic unreviewed glossary mode for clinical material.
- Treat extracted/LLM-proposed terms as candidates until independent human and
  semantic review is complete.
- Do not use glossary injection to rewrite whole clinical sentences.
- Keep drug strengths, dose values, concentrations, units, frequencies,
  negations, and patient-specific statements out of reusable glossary entries.
- Have a qualified medical translator review anatomy, diagnoses, procedures,
  drug names, dose/route/frequency, units, abbreviations, and negation.
- TBL supports text PDFs only; scanned PDFs require OCR first. Preserve the OCR
  source and compare output structure; do not assume original PDF pagination
  or layout is retained.
- Never send identifiable patient documents or copyrighted source books to a
  cloud provider without authorization and an explicit transfer decision.

## License boundary

TBL is AGPL-3.0. This bridge is a clean-room implementation of the documented
glossary interchange shape and does not copy upstream source or prompts. Keep
TBL separate. Review AGPL obligations before modifying, hosting, or combining
it into a distributed/network service. This is a technical note, not legal advice.

## Upstream document-format boundaries

The upstream CLI currently documents TXT, Markdown, EPUB, SRT, PGN, DOCX, PDF, and FB2 inputs.
Its PDF path accepts text PDFs only; scanned PDFs are not OCRed. PDF output is
reflowed: headings, paragraphs, lists, images, rebuilt ruled tables, paragraph
colours/background boxes, and font families are retained, but original page
layout and bold/colour within a sentence are not guaranteed. Multi-column
layouts are best effort, and PDF refinement is unavailable.

For medical books and reports, route scanned pages through the existing OCR
pipeline before TBL. Treat the original file as immutable, preserve it beside
the translated output, and perform a page/section-level human comparison of
tables, figures, captions, abbreviations, negation, measurements, and drug
strengths. The Omni adapter prepares the approved glossary and CLI arguments; it does not
verify clinical accuracy or full EPUB/DOCX/PDF layout preservation. The new
runtime smoke workflow uses a synthetic TXT fixture only and makes no claim
about the preservation of complex medical books or scanned PDFs.

Upstream CLI reference:
https://github.com/hydropix/TranslateBooksWithLLMs/blob/main/docs/CLI.md

## Limitations

This PR does not provide a separate book translation engine, OCR, or a web UI. It does not wire Omni's checkpoint primitive into TBL's internal chunk lifecycle, directly integrate a dictionary database, or automatically import TBL corrections into Omni. The actual upstream CLI/native-resume smoke is exercised by the dedicated CI job described below. No real medical document was processed by CI; the runtime workflow processes
only a synthetic glossary and synthetic TXT source.


## Local checkpoint and recovery contract

Omni provides `packages.medical.tbl_job_checkpoint.TranslationJobCheckpoint`
as a local adapter primitive. The caller supplies a stable ordered chunk plan,
the source file, the exact glossary file, and the selected local model id.
Each completed chunk is persisted with an output digest using atomic replacement.
A resumed job verifies source, glossary, model, and chunk-plan hashes before it
returns completed chunk indexes. It refuses changed inputs, corrupted state,
conflicting replay, and concurrent conflicting writes. A checkpoint may contain
translated text; store it only in a private local job directory and never commit
it. Writers use an OS-managed advisory lock on a persistent `.lock` sidecar;
the sidecar's presence alone does not mean a writer is active. The operating
system releases the lock automatically when a process exits or is killed, so
an interrupted writer does not leave a stale logical lock that blocks resume.
Do not delete the sidecar while any process may be writing. The local manifest also records the explicit provider (`ollama`), a glossary content version (SHA-256), and the final translated-output SHA-256. `finalize()` creates the output atomically without overwriting an existing file; if a process stops after output creation but before the manifest commit, retry verifies the output against the checkpointed chunks and completes the manifest. This primitive is not wired into the separate upstream TBL runtime. The
runtime smoke below exercises TBL's own native checkpoint implementation; it
does not establish that TBL calls Omni's checkpoint class.


## TBL native resume command

The upstream CLI documents native checkpoint recovery through
`python translate.py --resume cli_...`; it resumes the interrupted translation
or refinement phase and does not require the original input argument. The
helper `build_tbl_resume_args(resume_id)` validates the job identifier and
returns that argument vector for review. It does not execute TBL. Upstream
documentation: https://github.com/hydropix/TranslateBooksWithLLMs/blob/main/docs/CLI.md#exit-code-and-resume.

The synthetic checkpoint tests exercise Omni's local checkpoint primitive.
In addition, the `tbl-upstream-runtime` job in `.github/workflows/python-ci.yml` fetches the
upstream TBL repository at commit `f446ecf0fde09cb6f010b1a8d49ef195aa02b3f5`
into an ephemeral CI directory,
installs its runtime dependencies, starts a loopback-only Ollama service with
the small `qwen3:0.6b` model, exports a synthetic approved glossary, and invokes
the actual TBL CLI. The smoke harness observes a completed chunk in TBL's own
SQLite checkpoint, terminates the process abruptly, resumes the same job via
TBL's native `--resume` command, and verifies completed chunks remain unchanged
and the output is finalized. This does not vendor, modify, or commit AGPL upstream code. It is an
engineering integration smoke test only, not a translation-quality or
clinical-safety validation. Its status is determined by the exact-head CI run.

## Specialty TM and dictionary suggestions

`packages.medical.tbl_medical_context.collect_exact_review_candidates()`
collects exact EN→AR suggestions from Omni's specialty translation memory and
bilingual dictionary router. Results are marked `candidate`, retain provenance,
and have both validation flags false. They are not exported to the TBL glossary.
Only after an independent human and semantic review changes the source record
to the established trusted schema can the existing glossary exporter include it.
No sentence substring replacement or automatic trust promotion is performed.



## Importing TBL glossary edits safely

`import_tbl_glossary_as_review_candidates(path)` reads a local
TranslateBooksWithLLMs JSON or CSV glossary export (including human-edited glossary corrections) and converts every valid
pair into an Omni review candidate. The importer checks the declared EN→AR
language pair when JSON metadata is present, blocks PII, doses, measurements,
frequencies, and negation-bearing entries, deduplicates identical pairs, and
marks conflicting targets for the same source term. Every imported row has
`status=candidate`, both validation flags false, and
`export_eligible=false`. It does not update TMX, dictionaries,
or the trusted glossary. A human must independently review and validate a
candidate through the owning Omni workflow before it can become exportable.
The medical importer is English-to-Arabic only, local-only, and does not retain the source file path or raw
glossary file in provenance.

## Integrated per-book medical context preparation

The helper `packages.medical.tbl_book_workflow.prepare_tbl_book_context()`
requires `approved_to_create_glossary=True` as an explicit local file-creation approval
and prepares a reviewable TBL CLI argument vector for one book. It exports only
already-approved trusted term rows to the TBL glossary and collects exact
specialty TM/dictionary matches into a separate review-candidate list. An
optional `imported_tbl_glossary_path` reads a previous TBL JSON/CSV glossary
export and adds its terms to that same review queue; duplicate suggestions are
merged, cross-source conflicts are marked, and imported terms are never injected
into the trusted glossary or the current book job. A reviewer must independently
validate and promote a suggestion before a later export. Creating the glossary
requires the explicit `approved_to_create_glossary=True` approval argument.
The helper refuses existing glossary/output files and does not execute TBL or
manage its internal chunk loop.

The Omni checkpoint primitive remains separately testable and is not wired
into TBL's internal chunk lifecycle. The runtime workflow tests TBL's own
native checkpoint/resume path; it does not establish that TBL calls Omni's
checkpoint class.
