from streamlit.testing.v1 import AppTest

from frontend.app import (
    PROFILE_SAMPLE_ARCHIVE,
    SAMPLE_ARCHIVE,
    format_bytes,
    get_api_url,
    load_bundled_samples,
    load_profile_samples,
)


def test_api_url_is_configurable_and_invalid_values_are_safe() -> None:
    assert get_api_url({"BACKEND_API_URL": "http://api:9000/"}) == "http://api:9000"
    assert get_api_url({"BACKEND_API_URL": "file:///private/socket"}) == ("http://127.0.0.1:8000")


def test_format_bytes() -> None:
    assert format_bytes(512) == "512 B"
    assert format_bytes(1536) == "1.5 KB"
    assert format_bytes(2 * 1024**2) == "2.0 MB"


def test_bundled_zip_exposes_exactly_the_five_safe_formats() -> None:
    samples = load_bundled_samples(SAMPLE_ARCHIVE)

    assert set(samples) == {"pdf", "docx", "txt", "html", "csv"}
    assert all(sample.content for sample in samples.values())
    assert all("/" not in sample.name and "\\" not in sample.name for sample in samples.values())


def test_each_extraction_profile_has_one_safe_bundled_sample() -> None:
    workflows = (
        "general_document_extraction",
        "contract_extraction",
        "resume_extraction",
        "receipt_extraction",
        "meeting_notes_extraction",
        "purchase_order_extraction",
    )

    for workflow in workflows:
        samples = load_profile_samples(workflow, PROFILE_SAMPLE_ARCHIVE)
        assert list(samples) == [f"{workflow}.txt"]
        assert samples[f"{workflow}.txt"].content


def test_frontend_initial_view_explains_product_and_offline_state() -> None:
    app = AppTest.from_string(
        """
from frontend import app

def unavailable(*args, **kwargs):
    raise app.ApiProblem("offline", code="backend_unavailable")

app.api_get = unavailable
app.main()
"""
    )

    app.run(timeout=5)

    assert not app.exception
    visible = "\n".join(
        element.value
        for collection in (
            app.title,
            app.caption,
            app.info,
            app.markdown,
            app.warning,
        )
        for element in collection
    )
    assert "Document Summary & Extraction" in visible
    assert "PDF, DOCX, TXT, HTML, and CSV" in visible
    assert "OCR is not included" in visible
    assert "UNKNOWN" in visible
    assert "unavailable" in visible
    assert app.button[0].disabled


def test_frontend_defaults_to_openrouter_when_key_is_available_but_keeps_demo_choice() -> None:
    app = AppTest.from_string(
        """
from frontend import app

def fake_get(api_url, path):
    if path == "/health":
        return {
            "status": "ok",
            "mode": "openrouter",
            "default_mode": "openrouter",
            "available_modes": ["demo", "openrouter"],
            "default_model": "openai/gpt-oss-20b:free",
            "model_options": [
                {
                    "label": "Configured free model",
                    "model_id": "openai/gpt-oss-20b:free",
                    "provider": "openrouter",
                },
                {"label": "Auto", "model_id": "openrouter/auto", "provider": "openrouter"},
            ],
        }
    if path == "/workflows":
        return []
    return {}

app.api_get = fake_get
app.main()
"""
    )
    app.run(timeout=5)

    mode = next(item for item in app.radio if item.label == "Provider")
    assert mode.value == "openrouter"
    assert mode.options == ["Demo (offline)", "OpenRouter", "DeepSeek", "OpenAI (GPT)"]
    assert app.selectbox[0].label == "AI model"
    assert app.selectbox[0].value == "openai/gpt-oss-20b:free"


def test_frontend_exposes_direct_deepseek_and_openai_providers() -> None:
    app = AppTest.from_string(
        """
from frontend import app

def fake_get(api_url, path):
    if path == "/health":
        return {
            "status": "ok",
            "mode": "deepseek",
            "default_mode": "deepseek",
            "available_modes": ["demo", "deepseek", "openai"],
            "default_model": "deepseek-v4-flash",
            "model_options": [
                {
                    "label": "DeepSeek V4 Flash",
                    "model_id": "deepseek-v4-flash",
                    "provider": "deepseek",
                },
                {"label": "GPT-4o mini", "model_id": "gpt-4o-mini", "provider": "openai"},
            ],
        }
    if path == "/workflows":
        return []
    return {}

app.api_get = fake_get
app.main()
"""
    )
    app.run(timeout=5)

    provider = next(item for item in app.radio if item.label == "Provider")
    assert provider.options == [
        "Demo (offline)",
        "OpenRouter",
        "DeepSeek",
        "OpenAI (GPT)",
    ]
    assert provider.value == "deepseek"
    assert app.selectbox[0].value == "deepseek-v4-flash"


def test_frontend_keeps_unconfigured_provider_visible_with_setup_message() -> None:
    app = AppTest.from_string(
        """
from frontend import app

def fake_get(api_url, path):
    if path == "/health":
        return {
            "status": "ok",
            "mode": "openrouter",
            "default_mode": "openrouter",
            "available_modes": ["demo", "openrouter"],
            "default_model": "openrouter/auto",
            "model_options": [
                {
                    "label": "OpenRouter Auto",
                    "model_id": "openrouter/auto",
                    "provider": "openrouter",
                },
            ],
            "provider_options": [
                {
                    "provider": "deepseek",
                    "label": "DeepSeek",
                    "configured": False,
                    "default_model": "deepseek-v4-flash",
                    "models": [
                        {
                            "label": "DeepSeek V4 Flash",
                            "model_id": "deepseek-v4-flash",
                            "provider": "deepseek",
                        }
                    ],
                }
            ],
        }
    if path == "/workflows":
        return []
    return {}

app.api_get = fake_get
app.main()
"""
    )
    app.run(timeout=5)

    provider = next(item for item in app.radio if item.label == "Provider")
    provider.set_value("deepseek").run(timeout=5)

    assert next(item for item in app.selectbox if item.label == "AI model").value == (
        "deepseek-v4-flash"
    )
    assert any("DEEPSEEK_API_KEY" in item.value for item in app.warning)
    assert next(item for item in app.button if item.label == "Analyze document").disabled


def test_frontend_bundled_sample_completes_buyer_journey() -> None:
    app = AppTest.from_string(
        """
from frontend import app

RESULT = {
    "summary": "The quarter finished ahead of plan.",
    "key_points": ["Revenue grew", "Response time improved"],
    "language": "English",
    "word_count": 137,
    "metadata": {
        "mode": "demo",
        "provider": "deterministic",
        "requested_model": "deterministic-extractive-v1",
        "routed_model": None,
        "input_format": "csv",
        "chunk_count": 2,
        "processing_time_ms": 41,
    },
}

def fake_get(api_url, path):
    if path == "/health":
        return {"status": "ok", "mode": "demo"}
    if path.endswith("/result"):
        return RESULT
    return {
        "job_id": "safe-job",
        "status": "done",
        "workflow_id": "general_analysis",
        "filename": "northstar-quarterly-brief.csv",
        "input_format": "csv",
        "byte_size": 133,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:01Z",
        "error": None,
    }

def fake_upload(api_url, document, workflow, processing_mode, model):
    return {"job_id": "safe-job", "status": "pending"}

app.api_get = fake_get
app.api_upload = fake_upload
app.main()
"""
    )
    app.run(timeout=5)
    assert app.file_uploader
    source = next(item for item in app.radio if item.label == "Document source")
    source.set_value("Try a bundled sample").run(timeout=5)
    sample_format = next(item for item in app.selectbox if item.label == "Sample format")
    sample_format.select("csv").run(timeout=5)
    analyze = next(item for item in app.button if item.label == "Analyze document")
    analyze.click().run(timeout=5)
    app.run(timeout=5)

    assert not app.exception
    visible = "\n".join(
        element.value
        for collection in (app.success, app.subheader, app.markdown, app.metric)
        for element in collection
    )
    for expected in (
        "Document analysis complete",
        "The quarter finished ahead of plan.",
        "Revenue grew",
        "Response time improved",
        "English",
        "137",
        "demo",
        "deterministic",
        "deterministic-extractive-v1",
        "CSV",
        "2",
        "41 ms",
    ):
        assert expected in visible
    assert {button.label for button in app.download_button} == {
        "Markdown",
        "Word (.docx)",
        "PDF",
    }
    assert any(item.label == "Document source" for item in app.radio)
    assert any(item.value == "1. Add your document" for item in app.subheader)
    assert any(button.label == "Clear result" for button in app.button)


def test_invoice_result_renders_review_warnings_and_exports() -> None:
    app = AppTest.from_string(
        """
from frontend import app

RESULT = {
    "workflow_id": "invoice_extraction",
    "schema_version": "1",
    "invoice": {
        "supplier": {"name": "Northstar Studio"},
        "customer": {"name": "Acme Labs"},
        "invoice_number": "NS-1001",
        "currency": "USD",
        "line_items": [{"description": "Support", "quantity": "1", "amount": "10.00"}],
        "subtotal": "10.00",
        "tax": "0.00",
        "total": "10.00",
    },
    "evidence": [],
    "warnings": [{
        "code": "total_mismatch",
        "field_path": "invoice.total",
        "message": "Review the total.",
        "severity": "warning",
    }],
    "metadata": {
        "mode": "demo",
        "provider": "local",
        "requested_model": "deterministic-invoice-v1",
        "routed_model": "deterministic-invoice-v1",
        "input_format": "pdf",
        "chunk_count": 1,
        "processing_time_ms": 0,
    },
}

app.api_get = lambda api_url, path: {
    "review_status": "unreviewed",
    "workflow_id": "invoice_extraction",
    "schema_version": "1",
    "validation_warnings": RESULT["warnings"],
}
app.api_export = lambda api_url, job_id, export_format: (b"data", "text/csv")
app.render_invoice_result(RESULT, "invoice.pdf", "safe-job")
"""
    )
    app.run(timeout=5)

    assert not app.exception
    visible = "\n".join(
        element.value
        for collection in (app.success, app.warning, app.subheader, app.caption, app.text_input)
        for element in collection
    )
    assert "Invoice extraction complete" in visible
    assert "total_mismatch" in visible or "Review the total" in visible
    assert "Save corrections and mark reviewed" in {button.label for button in app.button}
    assert {button.label for button in app.download_button} == {
        "JSON",
        "Invoice CSV",
        "Line items CSV",
    }


def test_profile_result_renders_schema_driven_review_and_exports() -> None:
    app = AppTest.from_string(
        """
from frontend import app

RESULT = {
    "workflow_id": "contract_extraction",
    "profile_id": "contract",
    "schema_version": "1",
    "document_type": "Contract",
    "summary": "A support agreement between two companies.",
    "key_points": ["Support begins in August."],
    "language": "English",
    "word_count": 40,
    "people_or_organizations": ["Northstar Studio", "Acme Labs"],
    "dates": ["2026-08-01"],
    "action_items": [],
    "fields": {
        "contract_title": "Support Agreement",
        "parties": ["Northstar Studio", "Acme Labs"],
        "effective_date": "2026-08-01",
    },
    "evidence": [{"field_path": "fields.effective_date", "snippet": "Effective Date: 2026-08-01"}],
    "warnings": [],
    "metadata": {
        "mode": "demo", "provider": "local", "requested_model": "deterministic-extractive-v1",
        "routed_model": "deterministic-extractive-v1", "input_format": "txt",
        "chunk_count": 1, "processing_time_ms": 0,
    },
}

def fake_get(api_url, path):
    if path == "/workflows":
        return [{
            "workflow_id": "contract_extraction",
            "fields": [
                {"key": "contract_title", "label": "Contract title", "kind": "text"},
                {"key": "parties", "label": "Parties", "kind": "list"},
                {"key": "effective_date", "label": "Effective date", "kind": "text"},
            ],
        }]
    return {
        "review_status": "unreviewed",
        "workflow_id": "contract_extraction",
        "schema_version": "1",
    }

app.api_get = fake_get
app.api_export = lambda api_url, job_id, export_format: (b"data", "application/octet-stream")
app.render_profile_result(RESULT, "contract.txt", "safe-job")
"""
    )
    app.run(timeout=5)

    assert not app.exception
    visible = "\n".join(
        element.value
        for collection in (app.success, app.subheader, app.text_input, app.text_area)
        for element in collection
    )
    assert "Contract extraction complete" in visible
    assert "Support Agreement" in visible
    assert "Northstar Studio" in visible
    assert "2026-08-01" in visible
    assert "Save corrections and mark reviewed" in {button.label for button in app.button}
    assert {button.label for button in app.download_button} == {"JSON", "CSV"}
