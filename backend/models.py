from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.config import ReviewStatus, Status


class ProcessingMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["demo", "openrouter", "deepseek", "openai"]
    provider: str = Field(min_length=1)
    requested_model: str = Field(min_length=1)
    routed_model: str | None = None
    input_format: str = Field(default="unknown", min_length=1)
    chunk_count: int = Field(default=1, ge=1)
    processing_time_ms: int = Field(default=0, ge=0)

    @field_validator("provider", "requested_model", "routed_model", "input_format")
    @classmethod
    def trim_metadata(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("metadata text must not be empty")
        return value


class DocumentSummary(BaseModel):
    """Trusted application result; counts and metadata are supplied locally."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1)
    key_points: list[str] = Field(min_length=1, max_length=10)
    language: str = Field(min_length=1)
    word_count: int = Field(ge=1)
    people_or_organizations: list[str] = Field(default_factory=list, max_length=20)
    dates: list[str] = Field(default_factory=list, max_length=20)
    action_items: list[str] = Field(default_factory=list, max_length=20)
    metadata: ProcessingMetadata

    @field_validator("summary", "language")
    @classmethod
    def trim_required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("text must not be empty")
        return value

    @field_validator("key_points")
    @classmethod
    def trim_key_points(cls, values: list[str]) -> list[str]:
        cleaned = [value.strip() for value in values if value.strip()]
        if not cleaned:
            raise ValueError("at least one non-empty key point is required")
        return cleaned


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field_path: str = Field(min_length=1)
    snippet: str = Field(min_length=1, max_length=500)


class ValidationWarning(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1)
    field_path: str | None = None
    severity: Literal["warning", "error"] = "warning"
    message: str = Field(min_length=1)


class ProfileFieldInfo(BaseModel):
    """Public description used to render and review one profile field."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1)
    label: str = Field(min_length=1)
    description: str = ""
    kind: Literal["text", "long_text", "list"] = "text"
    required: bool = False


class ProfileExtractionResult(BaseModel):
    """Reusable structured result shared by non-invoice document profiles."""

    model_config = ConfigDict(extra="forbid")

    workflow_id: str = Field(min_length=1)
    profile_id: str = Field(min_length=1)
    schema_version: str = Field(default="1", min_length=1)
    document_type: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    key_points: list[str] = Field(min_length=1, max_length=10)
    language: str = Field(min_length=1)
    word_count: int = Field(ge=1)
    people_or_organizations: list[str] = Field(default_factory=list, max_length=20)
    dates: list[str] = Field(default_factory=list, max_length=20)
    action_items: list[str] = Field(default_factory=list, max_length=20)
    fields: dict[str, str | list[str] | None] = Field(default_factory=dict)
    evidence: list[Evidence] = Field(default_factory=list, max_length=100)
    warnings: list[ValidationWarning] = Field(default_factory=list, max_length=100)
    metadata: ProcessingMetadata

    @field_validator("workflow_id", "profile_id", "document_type", "summary", "language")
    @classmethod
    def trim_required_profile_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("text must not be empty")
        return value

    @field_validator(
        "key_points", "people_or_organizations", "dates", "action_items", mode="before"
    )
    @classmethod
    def clean_profile_lists(cls, values: object) -> object:
        if not isinstance(values, list):
            return values
        return [str(value).strip() for value in values if str(value).strip()]

    @field_validator("fields")
    @classmethod
    def clean_profile_fields(
        cls, values: dict[str, str | list[str] | None]
    ) -> dict[str, str | list[str] | None]:
        cleaned: dict[str, str | list[str] | None] = {}
        for key, value in values.items():
            normalized_key = key.strip()
            if not normalized_key:
                raise ValueError("field keys must not be empty")
            if isinstance(value, list):
                cleaned[normalized_key] = [item.strip() for item in value if item.strip()]
            elif isinstance(value, str):
                cleaned[normalized_key] = value.strip() or None
            else:
                cleaned[normalized_key] = value
        return cleaned


class InvoiceParty(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    address: str | None = None
    tax_id: str | None = None

    @field_validator("name", "address", "tax_id")
    @classmethod
    def trim_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class InvoiceLineItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(min_length=1)
    quantity: Decimal | None = Field(default=None, ge=0)
    unit_price: Decimal | None = Field(default=None, ge=0)
    tax_rate: Decimal | None = Field(default=None, ge=0, le=100)
    amount: Decimal | None = Field(default=None, ge=0)

    @field_validator("description")
    @classmethod
    def trim_description(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("description must not be empty")
        return value


class InvoiceData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supplier: InvoiceParty = Field(default_factory=InvoiceParty)
    customer: InvoiceParty = Field(default_factory=InvoiceParty)
    invoice_number: str | None = None
    issue_date: str | None = None
    due_date: str | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    line_items: list[InvoiceLineItem] = Field(default_factory=list, max_length=100)
    subtotal: Decimal | None = Field(default=None, ge=0)
    discount: Decimal | None = Field(default=None, ge=0)
    tax: Decimal | None = Field(default=None, ge=0)
    total: Decimal | None = Field(default=None, ge=0)
    payment_terms: str | None = None
    notes: str | None = None
    purchase_reference: str | None = None

    @field_validator(
        "invoice_number",
        "issue_date",
        "due_date",
        "payment_terms",
        "notes",
        "purchase_reference",
    )
    @classmethod
    def trim_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().upper()
        if not normalized.isalpha() or len(normalized) != 3:
            raise ValueError("currency must be a three-letter ISO-style code")
        return normalized


class InvoiceResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_id: Literal["invoice_extraction"] = "invoice_extraction"
    schema_version: str = Field(default="1", min_length=1)
    invoice: InvoiceData
    evidence: list[Evidence] = Field(default_factory=list, max_length=100)
    warnings: list[ValidationWarning] = Field(default_factory=list, max_length=100)
    metadata: ProcessingMetadata


StructuredResult = DocumentSummary | InvoiceResult | ProfileExtractionResult


class ErrorDetail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1)
    message: str = Field(min_length=1)


class JobAccepted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    status: Status
    workflow_id: str = "general_analysis"


class JobStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    status: Status
    filename: str
    input_format: str
    byte_size: int = Field(gt=0)
    created_at: datetime
    updated_at: datetime
    error: ErrorDetail | None = None
    workflow_id: str = "general_analysis"
    schema_version: str = "1"
    result_schema_version: str = "1"
    review_status: ReviewStatus = ReviewStatus.UNREVIEWED


class AiModelInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    model_id: str
    provider: Literal["openrouter", "deepseek", "openai"]


class AiProviderInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["demo", "openrouter", "deepseek", "openai"]
    label: str
    configured: bool
    default_model: str
    models: list[AiModelInfo] = Field(default_factory=list)


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"]
    mode: Literal["demo", "openrouter", "deepseek", "openai"]
    default_mode: Literal["demo", "openrouter", "deepseek", "openai"]
    available_modes: list[Literal["demo", "openrouter", "deepseek", "openai"]]
    default_model: str
    model_options: list[AiModelInfo]
    provider_options: list[AiProviderInfo]


class WorkflowInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_id: str
    name: str
    description: str
    supported_extensions: list[str]
    schema_version: str
    result_schema_version: str
    renderer: str
    exports: list[str]
    review_supported: bool
    task: Literal["summary", "structured_extraction"] = "structured_extraction"
    profile_id: str | None = None
    fields: list[ProfileFieldInfo] = Field(default_factory=list)


class JobListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[JobStatusResponse]
    limit: int
    offset: int
    total: int
    workflow: str | None = None
    status: Status | None = None
    review_status: ReviewStatus | None = None


class JobResultDetails(BaseModel):
    """Provenance-aware result envelope; the direct result endpoint stays compatible."""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    workflow_id: str
    schema_version: str
    review_status: ReviewStatus
    ai_result: StructuredResult
    reviewed_result: StructuredResult | None = None
    effective_result: StructuredResult
    validation_warnings: list[ValidationWarning] = Field(default_factory=list)


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result: dict[str, Any]
