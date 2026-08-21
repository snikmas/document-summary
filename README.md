# Document Summary & Extraction

Turn text-based business documents into a readable summary or structured,
reviewable data. Choose a profile, inspect the extracted fields, make
corrections, and export the result.

The app always offers an offline demo. It enables OpenRouter, DeepSeek, and
OpenAI when their corresponding keys are configured. You can switch providers
for each document.

![Document Summary result view](assets/03-result.png)

## Start with the offline demo

Requirements: Docker Desktop (or Docker Engine with Compose).

```bash
git clone https://github.com/snikmas/document-summary.git
cd document-summary
docker compose up --build
```

Open the app at <http://localhost:8501>.

Use **Provider** to choose **Demo (offline)**, **OpenRouter**, **DeepSeek**, or
**OpenAI (GPT)**. Each live provider appears only when its own key is configured.
The **AI model** menu then shows models belonging to that provider. Requests and
billing go directly to the selected provider.

1. Choose **Extract structured information**.
2. Select **Contract**, **Resume / CV**, **Receipt**, or another profile.
3. Leave **Try a bundled sample** selected.
4. Click **Analyze document**.
5. Review the summary, extracted fields, warnings, and source evidence.
6. Correct the fields and click **Save corrections and mark reviewed**.
7. Download JSON or CSV.
8. Expand local history to reopen the reviewed result.

Choose **Summarize a document** when you only need a summary and key points.
All bundled samples are fictional. Results are decision support and require
human review.

## What it does

- Supports General Document, Contract, Resume / CV, Invoice, Receipt, Meeting
  Notes, and Purchase Order profiles.
- Returns a universal summary plus fields relevant to the selected profile.
- Keeps the AI result separate from human corrections.
- Stores local history and provides JSON/CSV exports.

## Supported documents

- Summary and most profiles: text-based PDF, DOCX, TXT, HTML, and CSV.
- Invoice Extraction: text-based PDF, DOCX, HTML, and TXT.
- Scanned/image-only PDFs are not supported because OCR is not included.
- Upload size and processing limits are configurable.

Demo extraction is deterministic and label-based. Optional OpenRouter mode is
better suited to varied wording and real-world layouts, but its output still
needs review against the source.

Raw source files are not retained after processing. SQLite keeps safe metadata,
the job state, the extracted result, and (when used) a separate human-reviewed
result. Local history is intended for a single-user demo.

## Run the app without Docker

Requirements: Python 3.11+, [uv](https://docs.astral.sh/uv/), and system
`libmagic`.

```bash
uv sync --group dev --locked
cp .env.example .env
```

Start the API in one terminal:

```bash
uv run --no-sync uvicorn backend.main:app --reload
```

In a second terminal, start the UI:

```bash
uv run --no-sync streamlit run frontend/app.py
```

Open <http://localhost:8501>. Demo mode is deterministic and does not need an
API key.

## Connect an AI provider

Put the key only in your local `.env` file:

```dotenv
SUMMARY_MODE=auto
OPENROUTER_API_KEY=replace_with_your_key
OPENROUTER_MODEL=openai/gpt-oss-20b:free

DEEPSEEK_API_KEY=replace_with_your_key
DEEPSEEK_MODEL=deepseek-v4-flash

OPENAI_API_KEY=replace_with_your_key
OPENAI_MODEL=gpt-4o-mini
```

Check the current catalog with:

```bash
uv run --no-sync python scripts/check_openrouter_model.py
```

Model availability, pricing, and quotas may change. Automated tests never
contact external AI providers.

## Open the local services

- UI: <http://localhost:8501>
- API health: <http://localhost:8000/health>
- Interactive API docs: <http://localhost:8000/docs>

The API also exposes workflow discovery, job status, provenance, review, history,
and JSON/CSV export endpoints.

## Quality checks

All automated tests are offline.

```bash
uv run --no-sync python -m compileall -q backend frontend tests
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync pytest -q
uv run --no-sync python scripts/generate_samples.py --check
uv run --no-sync python scripts/check_public_artifacts.py
uv run --no-sync python scripts/check_secrets.py
```

The same checks run in GitHub Actions, including privacy and credential scans.

## Security and adaptations

Raw source bytes are not retained after processing, and routine logs exclude
document text and API keys. Filenames and DOCX archives are validated before
processing.

Profiles, extraction fields, validation rules, exports, branding, and deployment
can be adapted for a client project.

## Known limitations

- OCR is not included.
- Background work is in-process and intended for a local/demo service.
- SQLite is intended for a single local/demo service.
- PDF export may be limited for some non-Latin text; Markdown and DOCX preserve
  Unicode better.
- Profile selection is manual; automatic classification is not included.
- Layout-aware table geometry and user-created schemas are not included.
- Extraction is decision support, not accounting or legal certification.
- Authentication, billing, compliance controls, and public hosting are outside
  this portfolio demo.

## License

[MIT](LICENSE)
