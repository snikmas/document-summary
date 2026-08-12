# Release notes

## 0.3.0 — document summary and profile-based extraction

### Added

- Task-first UI for either document summarization or structured extraction.
- Reusable profiles for general documents, contracts, resumes, receipts,
  meeting notes, and purchase orders, with Invoice retained as a specialized
  profile.
- Universal summaries, schema-driven review fields, evidence, explicit partial
  result warnings, and JSON/CSV exports.
- Deterministic fictional samples and field-level checks for every profile.
- Chunk-aware live extraction and compatibility with existing summary and
  invoice records.
- Per-job Demo/OpenRouter/DeepSeek/OpenAI selection, with providers enabled only
  when their own API key is configured.

### Deliberate limitations

- Users select a profile manually; automatic classification is deferred.
- OCR, layout-aware table geometry, custom schemas, authentication, and batch
  processing are not included.

## 0.2.0 — invoice workflow and reusable processing architecture

### Added

- Code-defined workflow registry with General Analysis and Invoice Extraction.
- Invoice Pydantic schema with decimal money fields, evidence snippets, and
  business-rule warnings.
- Deterministic invoice samples and field-level offline evaluation.
- Separate AI and reviewed results, additive SQLite migration, local history,
  review endpoint, and workflow-aware structured results.
- JSON, invoice-summary CSV, and line-items CSV exports.
- Invoice-first Streamlit review journey with configurable public-demo history.
- Fictional invoice workflow, history, and export screenshots plus a short demo script.
- Machine-readable public-artifact allowlist and release privacy/secret checks.

### Deliberate limitations

- Invoice input is limited to text-based PDF, DOCX, HTML, and TXT.
- No OCR, authentication, accounting integration, batch processing, or
  distributed queue.

## 0.1.0 — portfolio release

This release turns the original document-summary prototype into a reproducible
product demonstration.

### Added

- Deterministic offline demo mode and provider-neutral OpenRouter integration.
- Typed configuration with clear live-mode credential validation.
- Durable SQLite jobs, explicit lifecycle transitions, restart recovery, and
  stable API error envelopes.
- Safe intake and extraction for PDF, DOCX, TXT, HTML, and CSV.
- Deterministic fictional sample documents and full five-format integration
  coverage.
- DOCX archive-expansion safeguards.
- Complete Streamlit buyer journey with bundled samples and recovery states.
- Markdown, DOCX, and constrained PDF exports.
- Offline tests, Ruff quality gates, GitHub Actions, Dockerfile, and Compose.

### Deliberate limitations

- No OCR, authentication, distributed queue, multi-tenant isolation, or public
  deployment.
- In-process jobs interrupted by a restart are marked failed and require a new
  upload.
- PDF output supports Latin-1; use Markdown or DOCX for other scripts.
