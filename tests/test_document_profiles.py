import asyncio
import csv
import io
import json
import zipfile
from pathlib import Path

import httpx

from backend.config import Settings
from backend.main import create_app
from backend.pipeline.llm import DemoProvider, OpenRouterProvider
from backend.pipeline.profiles import PROFILE_BY_WORKFLOW, process_profile

CONTRACT_TEXT = """Service Agreement
Agreement Title: Website Support Agreement
Parties: Northstar Studio; Acme Labs
Effective Date: 2026-08-01
End Date: 2027-07-31
Governing Law: Singapore
Payment Terms: USD 500 monthly, payable within 15 days.
Termination: Either party may terminate with 30 days notice.
Obligations: Maintain the website; provide a monthly service report
"""


def test_demo_profile_extracts_universal_and_contract_fields() -> None:
    profile = PROFILE_BY_WORKFLOW["contract_extraction"]
    result = process_profile(
        [CONTRACT_TEXT],
        profile=profile,
        provider=DemoProvider(),
        input_format="txt",
    )

    assert result.profile_id == "contract"
    assert result.summary
    assert result.key_points
    assert result.fields["contract_title"] == "Website Support Agreement"
    assert result.fields["parties"] == ["Northstar Studio", "Acme Labs"]
    assert result.fields["effective_date"] == "2026-08-01"
    assert result.fields["governing_law"] == "Singapore"
    assert not [warning for warning in result.warnings if warning.code == "required_field_missing"]


def test_demo_profile_returns_visible_partial_result_warning() -> None:
    profile = PROFILE_BY_WORKFLOW["resume_extraction"]
    result = process_profile(
        ["A short document without resume labels."],
        profile=profile,
        provider=DemoProvider(),
        input_format="txt",
    )

    assert result.summary
    assert {warning.code for warning in result.warnings} == {
        "required_field_missing",
        "profile_fields_empty",
    }


def test_all_bundled_profile_samples_extract_expected_fields() -> None:
    expected = json.loads(Path("samples-profiles.expected.json").read_text(encoding="utf-8"))
    with zipfile.ZipFile("samples-profiles.zip") as archive:
        for filename, case in expected.items():
            workflow_id = Path(filename).stem
            result = process_profile(
                [archive.read(filename).decode("utf-8")],
                profile=PROFILE_BY_WORKFLOW[workflow_id],
                provider=DemoProvider(),
                input_format="txt",
            )

            assert result.profile_id == case["profile_id"]
            assert result.summary
            for field in case["required_fields"]:
                assert result.fields[field] not in (None, "", [])


def test_live_profile_uses_shared_structured_provider_and_grounded_evidence() -> None:
    settings = Settings(
        _env_file=None,
        summary_mode="openrouter",
        openrouter_api_key="sk-or-offline-test",
        openrouter_model="example/requested",
        openrouter_max_retries=0,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert b"contract_extraction" in request.content
        body = {
            "summary": "A support agreement between Northstar Studio and Acme Labs.",
            "key_points": ["Monthly support is provided."],
            "language": "English",
            "people_or_organizations": ["Northstar Studio", "Acme Labs"],
            "dates": ["2026-08-01"],
            "action_items": [],
            "fields": {
                "contract_title": "Website Support Agreement",
                "parties": ["Northstar Studio", "Acme Labs"],
                "effective_date": "2026-08-01",
                "expiration_date": "2027-07-31",
                "governing_law": "Singapore",
                "payment_terms": "USD 500 monthly, payable within 15 days.",
                "termination_terms": "Either party may terminate with 30 days notice.",
                "obligations": ["Maintain the website", "provide a monthly service report"],
            },
            "evidence": [
                {"field_path": "fields.effective_date", "snippet": "Effective Date: 2026-08-01"},
                {"field_path": "fields.parties", "snippet": "invented evidence"},
            ],
        }
        return httpx.Response(
            200,
            json={
                "model": "example/routed",
                "choices": [{"message": {"content": json.dumps(body)}}],
            },
        )

    provider = OpenRouterProvider(settings, transport=httpx.MockTransport(handler))
    result = process_profile(
        [CONTRACT_TEXT],
        profile=PROFILE_BY_WORKFLOW["contract_extraction"],
        provider=provider,
        input_format="txt",
    )

    assert result.metadata.routed_model == "example/routed"
    assert [item.snippet for item in result.evidence] == ["Effective Date: 2026-08-01"]


def test_live_profile_merges_fields_from_multiple_chunks() -> None:
    settings = Settings(
        _env_file=None,
        summary_mode="openrouter",
        openrouter_api_key="sk-or-offline-test",
        openrouter_model="example/requested",
        openrouter_max_retries=0,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        second = b"second chunk" in request.content
        fields = {
            "contract_title": None,
            "parties": [],
            "effective_date": None,
            "expiration_date": None,
            "governing_law": None,
            "payment_terms": None,
            "termination_terms": None,
            "obligations": [],
        }
        if second:
            fields["effective_date"] = "2026-08-01"
            fields["obligations"] = ["Provide support"]
        else:
            fields["contract_title"] = "Support Agreement"
            fields["parties"] = ["Northstar Studio", "Acme Labs"]
        body = {
            "summary": "Second section." if second else "First section.",
            "key_points": ["Support"],
            "language": "English",
            "people_or_organizations": fields["parties"],
            "dates": [fields["effective_date"]] if fields["effective_date"] else [],
            "action_items": [],
            "fields": fields,
            "evidence": [],
        }
        return httpx.Response(
            200,
            json={
                "model": "example/routed",
                "choices": [{"message": {"content": json.dumps(body)}}],
            },
        )

    result = process_profile(
        ["first chunk", "second chunk"],
        profile=PROFILE_BY_WORKFLOW["contract_extraction"],
        provider=OpenRouterProvider(settings, transport=httpx.MockTransport(handler)),
        input_format="txt",
    )

    assert result.metadata.chunk_count == 2
    assert result.fields["parties"] == ["Northstar Studio", "Acme Labs"]
    assert result.fields["effective_date"] == "2026-08-01"
    assert result.fields["obligations"] == ["Provide support"]
    assert not [warning for warning in result.warnings if warning.code == "required_field_missing"]


def test_profile_api_review_export_history_and_restart(tmp_path: Path) -> None:
    database_url = f"sqlite:///{tmp_path / 'profiles.sqlite3'}"
    job_id = ""

    async def create_and_review() -> None:
        nonlocal job_id
        app = create_app(Settings(_env_file=None, database_url=database_url))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                workflows = await client.get("/workflows")
                contract = next(
                    item
                    for item in workflows.json()
                    if item["workflow_id"] == "contract_extraction"
                )
                assert contract["task"] == "structured_extraction"
                assert contract["profile_id"] == "contract"
                assert any(field["key"] == "parties" for field in contract["fields"])

                accepted = await client.post(
                    "/process",
                    data={"workflow": "contract_extraction"},
                    files={"file": ("contract.txt", CONTRACT_TEXT.encode(), "text/plain")},
                )
                assert accepted.status_code == 202
                job_id = accepted.json()["job_id"]

                result_response = await client.get(f"/jobs/{job_id}/structured-result")
                assert result_response.status_code == 200
                reviewed = result_response.json()
                reviewed["fields"]["payment_terms"] = "USD 450 monthly"

                saved = await client.put(f"/jobs/{job_id}/review", json={"result": reviewed})
                assert saved.status_code == 200
                assert saved.json()["review_status"] == "reviewed"

                exported = await client.get(f"/jobs/{job_id}/export/csv")
                assert exported.status_code == 200
                rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
                assert rows[0]["profile_id"] == "contract"
                assert rows[0]["payment_terms"] == "USD 450 monthly"

                history = await client.get("/jobs?workflow=contract_extraction")
                assert history.status_code == 200
                assert history.json()["total"] == 1

                reviewed["fields"]["unexpected"] = "not allowed"
                invalid = await client.put(f"/jobs/{job_id}/review", json={"result": reviewed})
                assert invalid.status_code == 422
                assert invalid.json()["detail"]["code"] == "review_payload_invalid"

    async def reopen() -> None:
        app = create_app(Settings(_env_file=None, database_url=database_url))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get(f"/jobs/{job_id}/structured-result")
                assert response.status_code == 200
                assert response.json()["fields"]["payment_terms"] == "USD 450 monthly"

    asyncio.run(create_and_review())
    asyncio.run(reopen())
