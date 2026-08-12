from __future__ import annotations

from backend.models import DocumentSummary, InvoiceResult, ProfileExtractionResult
from backend.pipeline.invoice import get_invoice_from_llm, validate_invoice_result
from backend.pipeline.profiles import (
    PROFILE_SPECS,
    make_profile_processor,
    make_profile_validator,
)
from backend.workflows.base import ProfileFieldDefinition, WorkflowDefinition
from backend.workflows.general_analysis import process as general_process
from backend.workflows.general_analysis import validate as general_validate

LEGACY_WORKFLOWS = (
    WorkflowDefinition(
        workflow_id="general_analysis",
        name="Document Summary",
        description="Create a structured summary, key points, language, and source metadata.",
        supported_extensions=("pdf", "docx", "txt", "html", "csv"),
        schema_version="1",
        renderer="general",
        exports=("json", "markdown", "docx", "pdf"),
        review_supported=False,
        result_model=DocumentSummary,
        processor=general_process,
        business_validator=general_validate,
        task="summary",
    ),
    WorkflowDefinition(
        workflow_id="invoice_extraction",
        name="Invoice Extraction",
        description="Extract invoice fields and line items for human review and CSV export.",
        supported_extensions=("pdf", "docx", "html", "txt"),
        schema_version="1",
        renderer="invoice",
        exports=("json", "invoice_csv", "line_items_csv"),
        review_supported=True,
        result_model=InvoiceResult,
        processor=get_invoice_from_llm,
        business_validator=validate_invoice_result,
        profile_id="invoice",
        fields=(
            ProfileFieldDefinition("invoice_number", "Invoice number", required=True),
            ProfileFieldDefinition("supplier", "Supplier", required=True),
            ProfileFieldDefinition("customer", "Customer", required=True),
            ProfileFieldDefinition("issue_date", "Issue date"),
            ProfileFieldDefinition("due_date", "Due date"),
            ProfileFieldDefinition("currency", "Currency", required=True),
            ProfileFieldDefinition("total", "Total", required=True),
        ),
    ),
)

PROFILE_WORKFLOWS = tuple(
    WorkflowDefinition(
        workflow_id=profile.workflow_id,
        name=profile.name,
        description=profile.description,
        supported_extensions=("pdf", "docx", "txt", "html", "csv"),
        schema_version="1",
        renderer="profile",
        exports=("json", "csv"),
        review_supported=True,
        result_model=ProfileExtractionResult,
        processor=make_profile_processor(profile),
        business_validator=make_profile_validator(profile),
        task="structured_extraction",
        profile_id=profile.profile_id,
        fields=profile.fields,
    )
    for profile in PROFILE_SPECS
)

WORKFLOWS = LEGACY_WORKFLOWS + PROFILE_WORKFLOWS


def build_registry(workflows: tuple[WorkflowDefinition, ...]) -> dict[str, WorkflowDefinition]:
    registry: dict[str, WorkflowDefinition] = {}
    for workflow in workflows:
        if not workflow.workflow_id.strip():
            raise ValueError("workflow IDs must not be empty")
        if workflow.workflow_id in registry:
            raise ValueError(f"duplicate workflow ID: {workflow.workflow_id}")
        registry[workflow.workflow_id] = workflow
    return registry


_BY_ID = build_registry(WORKFLOWS)


def list_workflows() -> tuple[WorkflowDefinition, ...]:
    return WORKFLOWS


def get_workflow(workflow_id: str) -> WorkflowDefinition | None:
    return _BY_ID.get(workflow_id)
