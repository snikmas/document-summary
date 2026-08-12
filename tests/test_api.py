import asyncio
import csv
import io
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
from docx import Document
from fastapi import FastAPI
from pydantic import ValidationError
from pypdf import PdfReader

from backend.config import Settings, Status
from backend.jobs import JobRepository
from backend.main import create_app

AsyncCheck = Callable[[httpx.AsyncClient, FastAPI], Awaitable[None]]


def run_with_app(settings: Settings, check: AsyncCheck, *, repository=None) -> None:
    async def run() -> None:
        app = create_app(settings, repository=repository)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://test",
            ) as client:
                await check(client, app)

    asyncio.run(run())


async def upload_txt(
    client: httpx.AsyncClient,
    content: bytes = b"Revenue increased. Support improved.",
):
    return await client.post(
        "/process",
        files={"file": ("quarterly.txt", content, "text/plain")},
    )


def test_health_exposes_mode_without_secrets(settings: Settings) -> None:
    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        response = await client.get("/health")
        assert response.status_code == 200
        body = response.json()
        assert {
            key: body[key]
            for key in (
                "status",
                "mode",
                "default_mode",
                "available_modes",
                "default_model",
                "model_options",
            )
        } == {
            "status": "ok",
            "mode": "demo",
            "default_mode": "demo",
            "available_modes": ["demo"],
            "default_model": "deterministic-extractive-v1",
            "model_options": [],
        }
        assert [item["provider"] for item in body["provider_options"]] == [
            "demo",
            "openrouter",
            "deepseek",
            "openai",
        ]
        assert body["provider_options"][0]["configured"] is True
        assert all(item["configured"] is False for item in body["provider_options"][1:])
        assert "key" not in response.text.lower()

    run_with_app(settings, check)


def test_key_enables_openrouter_default_while_request_can_choose_demo(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'mode-choice.sqlite3'}",
        openrouter_api_key="sk-or-example-for-offline-test",
    )

    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        health = await client.get("/health")
        assert health.json()["default_mode"] == "openrouter"
        assert health.json()["available_modes"] == ["demo", "openrouter"]
        providers = {item["provider"]: item for item in health.json()["provider_options"]}
        assert providers["openrouter"]["configured"] is True
        assert providers["deepseek"]["configured"] is False
        assert providers["openai"]["configured"] is False
        assert health.json()["default_model"] == settings.openrouter_model
        assert {item["model_id"] for item in health.json()["model_options"]} >= {
            "openrouter/auto",
            settings.openrouter_model,
        }

        unknown_model = await client.post(
            "/process",
            data={"processing_mode": "openrouter", "model": "unknown/model"},
            files={"file": ("document.txt", b"A readable document.", "text/plain")},
        )
        assert unknown_model.status_code == 422
        assert unknown_model.json()["detail"]["code"] == "model_unknown"

        accepted = await client.post(
            "/process",
            data={"processing_mode": "demo"},
            files={"file": ("document.txt", b"A readable document.", "text/plain")},
        )
        result = await client.get(f"/jobs/{accepted.json()['job_id']}/result")
        assert result.json()["metadata"]["mode"] == "demo"

    run_with_app(settings, check)


def test_process_status_and_result_contract(settings: Settings) -> None:
    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        accepted = await upload_txt(client)

        assert accepted.status_code == 202
        assert accepted.json()["status"] == Status.PENDING.value
        job_id = accepted.json()["job_id"]

        status_response = await client.get(f"/jobs/{job_id}")
        assert status_response.status_code == 200
        status_body = status_response.json()
        assert status_body["job_id"] == job_id
        assert status_body["status"] == Status.COMPLETED.value
        assert status_body["filename"] == "quarterly.txt"
        assert status_body["input_format"] == "txt"
        assert status_body["error"] is None

        result_response = await client.get(f"/jobs/{job_id}/result")
        assert result_response.status_code == 200
        result = result_response.json()
        assert result["summary"]
        assert result["key_points"]
        assert result["word_count"] == 4
        assert result["metadata"]["mode"] == "demo"
        assert result["metadata"]["input_format"] == "txt"

    run_with_app(settings, check)


def test_result_openapi_schema_is_document_summary(settings: Settings) -> None:
    app = create_app(settings)

    schema = app.openapi()["paths"]["/jobs/{job_id}/result"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]

    assert schema == {"$ref": "#/components/schemas/DocumentSummary"}


def test_workflow_openapi_and_stable_intake_errors(settings: Settings) -> None:
    app = create_app(settings)
    schema = app.openapi()
    process_parameters = schema["paths"]["/process"]["post"]
    request_ref = process_parameters["requestBody"]["content"]["multipart/form-data"]["schema"][
        "$ref"
    ]
    request_schema = schema["components"]["schemas"][request_ref.rsplit("/", 1)[-1]]
    assert "workflow" in request_schema["properties"]
    structured_schema = schema["paths"]["/jobs/{job_id}/structured-result"]["get"]["responses"][
        "200"
    ]["content"]["application/json"]["schema"]
    assert "anyOf" in structured_schema
    assert {"DocumentSummary", "InvoiceResult", "ProfileExtractionResult"} <= {
        ref["$ref"].rsplit("/", 1)[-1] for ref in structured_schema["anyOf"]
    }

    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        repository: JobRepository = app.state.jobs
        unknown = await client.post(
            "/process",
            data={"workflow": "not_registered"},
            files={"file": ("invoice.txt", b"Invoice Number: 1", "text/plain")},
        )
        assert unknown.status_code == 422
        assert unknown.json()["detail"]["code"] == "workflow_unknown"
        assert repository.count() == 0

        unavailable_mode = await client.post(
            "/process",
            data={"processing_mode": "openrouter"},
            files={"file": ("document.txt", b"A readable document.", "text/plain")},
        )
        assert unavailable_mode.status_code == 422
        assert unavailable_mode.json()["detail"]["code"] == "processing_mode_unavailable"
        assert repository.count() == 0

        wrong_format = await client.post(
            "/process",
            data={"workflow": "invoice_extraction"},
            files={"file": ("table.csv", b"a,b\n1,2", "text/csv")},
        )
        assert wrong_format.status_code == 415
        assert wrong_format.json()["detail"]["code"] == "workflow_format_invalid"
        assert repository.count() == 0

    run_with_app(settings, check)


def test_completed_result_survives_application_restart(settings: Settings) -> None:
    job_id = ""

    async def create(client: httpx.AsyncClient, app: FastAPI) -> None:
        nonlocal job_id
        job_id = (await upload_txt(client)).json()["job_id"]

    run_with_app(settings, create)

    async def read(client: httpx.AsyncClient, app: FastAPI) -> None:
        response = await client.get(f"/jobs/{job_id}/result")
        assert response.status_code == 200
        assert response.json()["summary"]

    run_with_app(settings, read)


def test_startup_marks_interrupted_processing_failed(settings: Settings) -> None:
    repository = JobRepository(settings.database_url)
    repository.initialize()
    job = repository.create(
        filename="safe.txt",
        input_format="txt",
        byte_size=10,
        mode="demo",
        requested_model="deterministic-extractive-v1",
    )
    repository.mark_processing(job.id)

    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        response = await client.get(f"/jobs/{job.id}")
        assert response.status_code == 200
        assert response.json()["status"] == Status.FAILED.value
        assert response.json()["error"]["code"] == "processing_interrupted"

    run_with_app(settings, check)


def test_invalid_uploads_do_not_create_jobs(settings: Settings) -> None:
    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        repository: JobRepository = app.state.jobs
        cases = [
            (("empty.txt", b"", "text/plain"), 422, "empty_file"),
            (("malware.exe", b"MZ pretend", "application/octet-stream"), 415, "unsupported_format"),
            (("wrong.pdf", b"plain text", "application/pdf"), 415, "format_mismatch"),
            (("large.txt", b"x" * 2_049, "text/plain"), 413, "file_too_large"),
        ]

        for file_data, expected_status, expected_code in cases:
            before = repository.count()
            response = await client.post("/process", files={"file": file_data})
            assert response.status_code == expected_status
            assert response.json()["detail"]["code"] == expected_code
            assert repository.count() == before

    run_with_app(settings, check)


def test_missing_upload_uses_stable_error_envelope(settings: Settings) -> None:
    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        repository: JobRepository = app.state.jobs

        response = await client.post("/process")

        assert response.status_code == 422
        assert response.json() == {
            "detail": {
                "code": "file_missing",
                "message": "A file upload is required.",
            }
        }
        assert repository.count() == 0

    run_with_app(settings, check)


def test_control_characters_in_filename_do_not_create_jobs(settings: Settings) -> None:
    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        repository: JobRepository = app.state.jobs

        response = await client.post(
            "/process",
            files={"file": ("unsafe\u202ename.txt", b"Safe source text.", "text/plain")},
        )

        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "filename_invalid"
        assert repository.count() == 0

    run_with_app(settings, check)


def test_paths_are_removed_from_stored_filename(settings: Settings) -> None:
    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        response = await client.post(
            "/process",
            files={"file": ("../../private/report.txt", b"Safe source text.", "text/plain")},
        )
        job_id = response.json()["job_id"]

        status_response = await client.get(f"/jobs/{job_id}")
        assert status_response.json()["filename"] == "report.txt"

    run_with_app(settings, check)


def test_download_filename_is_header_safe(settings: Settings) -> None:
    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        response = await client.post(
            "/process",
            files={"file": ('quoted"name.txt', b"Safe source text.", "text/plain")},
        )
        job_id = response.json()["job_id"]
        exported = await client.get(f"/jobs/{job_id}/export/markdown")
        assert exported.status_code == 200
        assert 'filename="quoted_name-markdown.md"' in exported.headers["content-disposition"]

    run_with_app(settings, check)


def test_missing_and_not_ready_jobs_have_stable_errors(settings: Settings) -> None:
    repository = JobRepository(settings.database_url)
    repository.initialize()
    pending = repository.create(
        filename="report.txt",
        input_format="txt",
        byte_size=10,
        mode="demo",
        requested_model="deterministic-extractive-v1",
    )

    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        missing = await client.get("/jobs/missing")
        not_ready = await client.get(f"/jobs/{pending.id}/result")

        assert missing.status_code == 404
        assert missing.json()["detail"]["code"] == "job_not_found"
        assert not_ready.status_code == 409
        assert not_ready.json()["detail"]["code"] == "job_not_ready"

    run_with_app(settings, check, repository=repository)


def test_corrupt_persisted_result_has_safe_api_error(settings: Settings) -> None:
    repository = JobRepository(settings.database_url)
    repository.initialize()
    job = repository.create(
        filename="report.txt",
        input_format="txt",
        byte_size=10,
        mode="demo",
        requested_model="deterministic-extractive-v1",
    )
    database_path = Path(settings.database_url.removeprefix("sqlite:///"))
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "UPDATE jobs SET status = ?, result_json = ? WHERE id = ?",
            (Status.COMPLETED.value, "{not-json", job.id),
        )

    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        for endpoint in (f"/jobs/{job.id}", f"/jobs/{job.id}/result"):
            response = await client.get(endpoint)
            assert response.status_code == 500
            assert response.json() == {
                "detail": {
                    "code": "stored_result_invalid",
                    "message": "The stored job result is invalid.",
                }
            }

    run_with_app(settings, check, repository=repository)


def test_logs_exclude_document_text_and_filename(settings: Settings, caplog) -> None:
    secret_text = "UNIQUE_PRIVATE_DOCUMENT_CONTENT"
    secret_filename = "private-customer-name.txt"
    caplog.set_level(logging.INFO)

    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        response = await client.post(
            "/process",
            files={"file": (secret_filename, secret_text.encode(), "text/plain")},
        )
        assert response.status_code == 202

    run_with_app(settings, check)
    assert secret_text not in caplog.text
    assert secret_filename not in caplog.text


def test_history_filters_and_pending_review_error(settings: Settings) -> None:
    repository = JobRepository(settings.database_url)
    repository.initialize()
    pending = repository.create(
        filename="invoice.txt",
        input_format="txt",
        byte_size=10,
        mode="demo",
        requested_model="deterministic-invoice-v1",
        workflow_id="invoice_extraction",
    )

    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        response = await client.get("/jobs?workflow=invoice_extraction&status=pending")
        assert response.status_code == 200
        assert response.json()["total"] == 1
        assert response.json()["items"][0]["job_id"] == pending.id

        review = await client.put(
            f"/jobs/{pending.id}/review",
            json={"result": {}},
        )
        assert review.status_code == 409
        assert review.json()["detail"]["code"] == "review_not_ready"

    run_with_app(settings, check, repository=repository)


def test_general_exports_are_openable_through_api(settings: Settings) -> None:
    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        accepted = await upload_txt(client)
        job_id = accepted.json()["job_id"]
        exports = {
            "json": (b"{", "application/json"),
            "markdown": (b"# Document summary", "text/markdown"),
            "docx": (b"PK", "application/vnd.openxmlformats"),
            "pdf": (b"%PDF-", "application/pdf"),
        }
        for export_format, (prefix, content_type) in exports.items():
            response = await client.get(f"/jobs/{job_id}/export/{export_format}")
            assert response.status_code == 200
            assert response.content.startswith(prefix)
            assert content_type in response.headers["content-type"]

    run_with_app(settings, check)


def test_all_api_exports_are_parseable(settings: Settings) -> None:
    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        general_job = (await upload_txt(client)).json()["job_id"]
        markdown = await client.get(f"/jobs/{general_job}/export/markdown")
        assert markdown.content.startswith(b"# Document summary")
        docx = await client.get(f"/jobs/{general_job}/export/docx")
        assert Document(io.BytesIO(docx.content)).paragraphs
        pdf = await client.get(f"/jobs/{general_job}/export/pdf")
        assert PdfReader(io.BytesIO(pdf.content)).pages

        invoice = await client.post(
            "/process",
            data={"workflow": "invoice_extraction"},
            files={
                "file": (
                    "invoice.txt",
                    b"Supplier Name: Northstar\nCustomer Name: Acme\n"
                    b"Invoice Number: INV-1\nCurrency: USD\n"
                    b"ITEM: Support | 1 | 10.00 | 10.00\nSubtotal: 10.00\nTotal: 10.00",
                    "text/plain",
                )
            },
        )
        invoice_job = invoice.json()["job_id"]
        payload = json.loads((await client.get(f"/jobs/{invoice_job}/export/json")).content)
        assert payload["workflow_id"] == "invoice_extraction"
        summary_rows = list(
            csv.DictReader(
                io.StringIO(
                    (await client.get(f"/jobs/{invoice_job}/export/invoice_csv")).content.decode(
                        "utf-8-sig"
                    )
                )
            )
        )
        line_rows = list(
            csv.DictReader(
                io.StringIO(
                    (await client.get(f"/jobs/{invoice_job}/export/line_items_csv")).content.decode(
                        "utf-8-sig"
                    )
                )
            )
        )
        assert len(summary_rows) == 1
        assert len(line_rows) == 1
        assert line_rows[0]["invoice_number"] == "INV-1"

    run_with_app(settings, check)


def test_schema_validation_failure_has_stable_error_code(settings: Settings) -> None:
    class BadProvider:
        def summarize(self, *args, **kwargs):
            raise ValidationError.from_exception_data(
                "DocumentSummary",
                [{"type": "missing", "loc": ("summary",), "input": {}}],
            )

    async def check(client: httpx.AsyncClient, app: FastAPI) -> None:
        app.state.providers["demo"] = BadProvider()
        accepted = await upload_txt(client)
        status_response = await client.get(f"/jobs/{accepted.json()['job_id']}")
        assert status_response.json()["status"] == "failed"
        assert status_response.json()["error"]["code"] == "result_schema_invalid"

    run_with_app(settings, check)
