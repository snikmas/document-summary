import asyncio
import json
import sqlite3
import zipfile
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from backend.config import Settings
from backend.exports import build_invoice_summary_csv
from backend.jobs import JobRepository
from backend.main import create_app
from backend.models import InvoiceResult
from backend.pipeline.extractor import extract_text
from backend.pipeline.invoice import get_invoice_from_llm
from backend.pipeline.llm import DemoProvider, OpenRouterProvider
from backend.workflows import build_registry, list_workflows


def test_bundled_invoice_samples_are_schema_valid_and_deterministic() -> None:
    expected = json.loads(Path("samples-invoices.expected.json").read_text())
    with zipfile.ZipFile("samples-invoices.zip") as archive:
        names = sorted(archive.namelist())
        assert names == [
            "demo-invoice-simple.pdf",
            "demo-invoice-vat.pdf",
            "demo-invoice-warning.pdf",
        ]
        for name in names:
            source = extract_text(archive.read(name), expected_format="pdf")
            first = get_invoice_from_llm([source], provider=DemoProvider(), input_format="pdf")
            second = get_invoice_from_llm([source], provider=DemoProvider(), input_format="pdf")
            assert first == second
            assert isinstance(first, InvoiceResult)
            assert first.invoice.invoice_number
            assert first.metadata.mode == "demo"
            facts = expected[name]
            assert first.invoice.invoice_number == facts["invoice_number"]
            assert first.invoice.supplier.name == facts["supplier"]
            assert first.invoice.customer.name == facts["customer"]
            assert first.invoice.currency == facts["currency"]
            assert len(first.invoice.line_items) == facts["line_item_count"]
            assert str(first.invoice.subtotal) == facts["subtotal"]
            assert str(first.invoice.total) == facts["total"]
            assert sorted(w.code for w in first.warnings) == sorted(facts["warning_codes"])


def test_workflow_registry_is_ordered_and_rejects_duplicates() -> None:
    assert [workflow.workflow_id for workflow in list_workflows()] == [
        "general_analysis",
        "invoice_extraction",
        "general_document_extraction",
        "contract_extraction",
        "resume_extraction",
        "receipt_extraction",
        "meeting_notes_extraction",
        "purchase_order_extraction",
    ]
    with pytest.raises(ValueError, match="duplicate workflow ID"):
        build_registry((list_workflows()[0], list_workflows()[0]))


def test_invoice_summary_csv_escapes_formula_like_values() -> None:
    result = get_invoice_from_llm(
        [
            "Supplier Name: =Unsafe\n"
            "Invoice Number: INV-1\n"
            "Currency: USD\n"
            "ITEM: =formula | 1 | 1.00 | 1.00\n"
            "Subtotal: 1.00\nTotal: 1.00"
        ],
        provider=DemoProvider(),
        input_format="txt",
    )
    csv_bytes = build_invoice_summary_csv(result)
    assert b"'=Unsafe" in csv_bytes


def test_demo_invoice_accepts_common_business_labels() -> None:
    result = get_invoice_from_llm(
        [
            "Vendor: Northstar Studio\n"
            "Bill To: Acme Labs\n"
            "Invoice #: NS-42\n"
            "Invoice Date: 2026-08-01\n"
            "Payment Due: 2026-08-15\n"
            "Currency: USD\n"
            "Amount Due: 125.00\n"
            "PO #: PO-7"
        ],
        provider=DemoProvider(),
        input_format="txt",
    )

    assert result.invoice.supplier.name == "Northstar Studio"
    assert result.invoice.customer.name == "Acme Labs"
    assert result.invoice.invoice_number == "NS-42"
    assert result.invoice.issue_date == "2026-08-01"
    assert result.invoice.due_date == "2026-08-15"
    assert result.invoice.total == Decimal("125.00")
    assert result.invoice.purchase_reference == "PO-7"


def test_invoice_live_provider_uses_shared_structured_transport() -> None:
    settings = Settings(
        _env_file=None,
        summary_mode="openrouter",
        openrouter_api_key="sk-or-offline-test",
        openrouter_model="example/requested",
        openrouter_max_retries=0,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body = {
            "workflow_id": "invoice_extraction",
            "schema_version": "1",
            "invoice": {
                "supplier": {"name": "Northstar Studio"},
                "customer": {"name": "Acme Labs"},
                "invoice_number": "LIVE-1",
                "currency": "USD",
                "line_items": [],
                "total": "10.00",
            },
            "evidence": [],
            "warnings": [],
        }
        assert b"invoice_extraction" in request.content
        return httpx.Response(
            200,
            json={
                "model": "example/routed",
                "choices": [{"message": {"content": json.dumps(body)}}],
            },
        )

    provider = OpenRouterProvider(settings, transport=httpx.MockTransport(handler))
    result = get_invoice_from_llm(["Invoice Number: LIVE-1"], provider=provider, input_format="txt")
    assert result.invoice.invoice_number == "LIVE-1"
    assert result.metadata.routed_model == "example/routed"


def test_invoice_api_review_persistence_history_and_exports(tmp_path: Path) -> None:
    async def run() -> None:
        database_url = f"sqlite:///{tmp_path / 'invoice.sqlite3'}"
        app = create_app(Settings(_env_file=None, database_url=database_url))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                source = (
                    b"Supplier Name: Northstar Studio\n"
                    b"Customer Name: Acme Labs\n"
                    b"Invoice Number: NS-1001\n"
                    b"Issue Date: 2026-01-10\nDue Date: 2026-02-09\n"
                    b"Currency: USD\nITEM: Support | 1 | 10.00 | 10.00\n"
                    b"Subtotal: 10.00\nTax: 0.00\nTotal: 10.00\n"
                )
                accepted = await client.post(
                    "/process",
                    data={"workflow": "invoice_extraction"},
                    files={"file": ("invoice.txt", source, "text/plain")},
                )
                assert accepted.status_code == 202
                job_id = accepted.json()["job_id"]
                result_response = await client.get(f"/jobs/{job_id}/structured-result")
                assert result_response.status_code == 200
                result = result_response.json()
                result["invoice"]["total"] = "12.00"
                review = await client.put(f"/jobs/{job_id}/review", json={"result": result})
                assert review.status_code == 200
                assert review.json()["review_status"] == "reviewed"
                effective = await client.get(f"/jobs/{job_id}/structured-result")
                assert effective.json()["invoice"]["total"] == "12.00"
                export = await client.get(f"/jobs/{job_id}/export/invoice_csv")
                assert export.status_code == 200
                assert "invoice_number" in export.text
                history = await client.get("/jobs")
                assert history.status_code == 200
                assert history.json()["total"] == 1

    asyncio.run(run())


def test_review_and_export_error_contracts(tmp_path: Path) -> None:
    async def run() -> None:
        app = create_app(
            Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'errors.sqlite3'}")
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            source = b"Supplier Name: Northstar\nCustomer Name: Acme\nTotal: 1.00"
            accepted = await client.post(
                "/process",
                data={"workflow": "invoice_extraction"},
                files={"file": ("invoice.txt", source, "text/plain")},
            )
            job_id = accepted.json()["job_id"]
            invalid_review = await client.put(f"/jobs/{job_id}/review", json={"result": {}})
            assert invalid_review.status_code == 422
            assert invalid_review.json()["detail"]["code"] == "review_payload_invalid"
            unsupported = await client.get(f"/jobs/{job_id}/export/markdown")
            assert unsupported.status_code == 422
            assert unsupported.json()["detail"]["code"] == "export_not_supported"

    asyncio.run(run())


def test_public_demo_disables_history(tmp_path: Path) -> None:
    async def run() -> None:
        settings = Settings(
            _env_file=None,
            database_url=f"sqlite:///{tmp_path / 'public.sqlite3'}",
            public_demo=True,
        )
        app = create_app(settings)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            response = await client.get("/jobs")
            assert response.status_code == 404
            assert response.json()["detail"]["code"] == "history_disabled"

    asyncio.run(run())


def test_v1_database_migrates_without_losing_result(tmp_path: Path) -> None:
    database = tmp_path / "legacy.sqlite3"
    result = DemoProvider().summarize("A legacy source.", input_format="txt")
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY, filename TEXT NOT NULL, input_format TEXT NOT NULL,
                byte_size INTEGER NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL, error_code TEXT, error_message TEXT,
                result_json TEXT, mode TEXT NOT NULL, provider TEXT,
                requested_model TEXT, routed_model TEXT
            )
            """
        )
        connection.execute(
            "INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "legacy",
                "legacy.txt",
                "txt",
                10,
                "done",
                "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:00+00:00",
                None,
                None,
                result.model_dump_json(),
                "demo",
                "local",
                result.metadata.requested_model,
                result.metadata.routed_model,
            ),
        )
    repository = JobRepository(f"sqlite:///{database}")
    repository.initialize()
    migrated = repository.get("legacy")
    assert migrated is not None
    assert migrated.workflow_id == "general_analysis"
    assert migrated.result == result
    with sqlite3.connect(database) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(jobs)")}
    assert {"ai_result_json", "reviewed_result_json", "review_status"} <= columns


def test_migration_is_versioned_and_repeatable(tmp_path: Path) -> None:
    database = tmp_path / "versioned.sqlite3"
    repository = JobRepository(f"sqlite:///{database}")
    repository.initialize()
    repository.initialize()
    with sqlite3.connect(database) as connection:
        versions = connection.execute(
            "SELECT version, name FROM schema_migrations ORDER BY version"
        ).fetchall()
        schema_version = connection.execute(
            "SELECT value FROM schema_meta WHERE key = 'jobs'"
        ).fetchone()[0]
    assert versions == [(1, "initial_jobs_table"), (2, "workflow_review_provenance")]
    assert schema_version == "2"


def test_invoice_chunk_merge_deduplicates_repeated_line_items() -> None:
    source = (
        "Supplier Name: Northstar Studio\nCustomer Name: Acme Labs\n"
        "Invoice Number: NS-1\nCurrency: USD\n"
        "ITEM: Support | 1 | 10.00 | 10.00\nSubtotal: 10.00\nTotal: 10.00"
    )
    result = get_invoice_from_llm([source, source], provider=DemoProvider(), input_format="txt")
    assert len(result.invoice.line_items) == 1
    assert result.invoice.total == Decimal("10.00")
    assert result.metadata.chunk_count == 2


def test_invoice_structural_currency_validation_rejects_malformed_code() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        InvoiceResult.model_validate(
            {
                "invoice": {"currency": "US", "line_items": []},
                "metadata": {
                    "mode": "demo",
                    "provider": "local",
                    "requested_model": "demo",
                },
            }
        )


@pytest.mark.parametrize(
    "bad_item",
    [
        {"description": "x", "quantity": "-1", "unit_price": "1", "amount": "-1"},
        {"description": "x", "quantity": "1", "unit_price": "1", "tax_rate": "101"},
    ],
)
def test_invoice_structural_validation_rejects_negative_or_impossible_values(bad_item) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        InvoiceResult.model_validate(
            {
                "invoice": {"line_items": [bad_item]},
                "metadata": {
                    "mode": "demo",
                    "provider": "local",
                    "requested_model": "demo",
                },
            }
        )


def test_provenance_endpoint_and_json_export_mark_ai_or_reviewed_source(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        app = create_app(
            Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'provenance.sqlite3'}")
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            source = (
                b"Supplier Name: Northstar\nCustomer Name: Acme\n"
                b"Invoice Number: 1\nCurrency: USD\nTotal: 1.00"
            )
            accepted = await client.post(
                "/process",
                data={"workflow": "invoice_extraction"},
                files={"file": ("invoice.txt", source, "text/plain")},
            )
            job_id = accepted.json()["job_id"]
            provenance = await client.get(f"/jobs/{job_id}/provenance")
            assert provenance.status_code == 200
            assert provenance.json()["review_status"] == "unreviewed"
            exported = await client.get(f"/jobs/{job_id}/export/json")
            assert exported.status_code == 200
            assert exported.json()["export_metadata"] == {
                "review_status": "unreviewed",
                "source": "ai",
            }
            reviewed = provenance.json()["effective_result"]
            reviewed["invoice"]["total"] = "2.00"
            saved = await client.put(f"/jobs/{job_id}/review", json={"result": reviewed})
            assert saved.status_code == 200
            reviewed_export = await client.get(f"/jobs/{job_id}/export/json")
            assert reviewed_export.json()["export_metadata"]["source"] == "reviewed"

    asyncio.run(run())


def test_all_general_sample_formats_complete_offline(tmp_path: Path) -> None:
    async def run() -> None:
        app = create_app(
            Settings(_env_file=None, database_url=f"sqlite:///{tmp_path / 'formats.sqlite3'}")
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            with zipfile.ZipFile("samples") as archive:
                for name in sorted(archive.namelist()):
                    extension = Path(name).suffix.lstrip(".")
                    response = await client.post(
                        "/process",
                        files={
                            "file": (
                                name,
                                archive.read(name),
                                "application/octet-stream",
                            )
                        },
                    )
                    assert response.status_code == 202, (name, response.text)
                    job_id = response.json()["job_id"]
                    result = await client.get(f"/jobs/{job_id}/result")
                    assert result.status_code == 200, (name, result.text)
                    assert result.json()["metadata"]["input_format"] == extension

    asyncio.run(run())


def test_reviewed_result_and_original_ai_result_survive_restart(tmp_path: Path) -> None:
    async def create_and_review(database_url: str) -> tuple[str, str]:
        app = create_app(Settings(_env_file=None, database_url=database_url))
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            source = (
                b"Supplier Name: Northstar\nCustomer Name: Acme\n"
                b"Invoice Number: 1\nCurrency: USD\nTotal: 1.00"
            )
            accepted = await client.post(
                "/process",
                data={"workflow": "invoice_extraction"},
                files={"file": ("invoice.txt", source, "text/plain")},
            )
            job_id = accepted.json()["job_id"]
            before = (await client.get(f"/jobs/{job_id}/structured-result")).json()
            after = {**before, "invoice": {**before["invoice"], "total": "2.00"}}
            review = await client.put(f"/jobs/{job_id}/review", json={"result": after})
            assert review.status_code == 200
            return job_id, before["invoice"]["total"]

    database_url = f"sqlite:///{tmp_path / 'restart-review.sqlite3'}"
    job_id, original_total = asyncio.run(create_and_review(database_url))

    async def reopen() -> None:
        app = create_app(Settings(_env_file=None, database_url=database_url))
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            details = await client.get(f"/jobs/{job_id}/provenance")
            assert details.status_code == 200
            body = details.json()
            assert body["ai_result"]["invoice"]["total"] == original_total
            assert body["effective_result"]["invoice"]["total"] == "2.00"
            assert body["review_status"] == "reviewed"
            history = await client.get("/jobs?workflow=invoice_extraction&review_status=reviewed")
            assert history.status_code == 200
            assert history.json()["total"] == 1
            assert history.json()["items"][0]["job_id"] == job_id

    asyncio.run(reopen())
