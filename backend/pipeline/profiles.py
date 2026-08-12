from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from backend.models import (
    Evidence,
    ProcessingMetadata,
    ProfileExtractionResult,
    ValidationWarning,
)
from backend.pipeline.llm import DemoProvider, count_words
from backend.workflows.base import ProfileFieldDefinition


@dataclass(frozen=True)
class ProfileSpec:
    workflow_id: str
    profile_id: str
    name: str
    description: str
    document_type: str
    fields: tuple[ProfileFieldDefinition, ...]


def _field(
    key: str,
    label: str,
    *aliases: str,
    description: str = "",
    kind: str = "text",
    required: bool = False,
) -> ProfileFieldDefinition:
    return ProfileFieldDefinition(
        key=key,
        label=label,
        description=description,
        kind=kind,
        required=required,
        aliases=tuple(dict.fromkeys((label, *aliases))),
    )


PROFILE_SPECS = (
    ProfileSpec(
        workflow_id="general_document_extraction",
        profile_id="general_document",
        name="General Document",
        description="Summarize a document and extract its purpose, topics, facts, and references.",
        document_type="General document",
        fields=(
            _field("title", "Title", "Document Title", "Subject"),
            _field("purpose", "Purpose", "Objective", "Document Purpose", kind="long_text"),
            _field("topics", "Topics", "Main Topics", "Themes", kind="list"),
            _field("important_facts", "Important facts", "Facts", "Important Facts", kind="list"),
            _field("references", "References", "Reference", "Sources", kind="list"),
        ),
    ),
    ProfileSpec(
        workflow_id="contract_extraction",
        profile_id="contract",
        name="Contract",
        description="Extract parties, dates, obligations, payment, termination, and governing law.",
        document_type="Contract",
        fields=(
            _field("contract_title", "Contract title", "Agreement Title", "Title"),
            _field("parties", "Parties", "Contracting Parties", kind="list", required=True),
            _field("effective_date", "Effective date", "Start Date", required=True),
            _field("expiration_date", "Expiration date", "End Date", "Termination Date"),
            _field("governing_law", "Governing law", "Jurisdiction"),
            _field("payment_terms", "Payment terms", "Fees", "Compensation", kind="long_text"),
            _field("termination_terms", "Termination terms", "Termination", kind="long_text"),
            _field("obligations", "Obligations", "Responsibilities", "Duties", kind="list"),
        ),
    ),
    ProfileSpec(
        workflow_id="resume_extraction",
        profile_id="resume",
        name="Resume / CV",
        description="Extract candidate details, skills, work experience, and education.",
        document_type="Resume",
        fields=(
            _field("candidate_name", "Candidate name", "Name", "Full Name", required=True),
            _field("email", "Email", "Email Address"),
            _field("phone", "Phone", "Phone Number", "Mobile"),
            _field("skills", "Skills", "Technical Skills", "Core Skills", kind="list"),
            _field("experience", "Experience", "Work Experience", "Employment", kind="list"),
            _field("education", "Education", "Academic Background", kind="list"),
            _field("languages", "Languages", "Language Skills", kind="list"),
        ),
    ),
    ProfileSpec(
        workflow_id="receipt_extraction",
        profile_id="receipt",
        name="Receipt",
        description="Extract merchant, purchase details, items, totals, and payment method.",
        document_type="Receipt",
        fields=(
            _field("merchant", "Merchant", "Store", "Vendor", "Seller", required=True),
            _field("receipt_number", "Receipt number", "Receipt #", "Transaction ID"),
            _field("purchase_date", "Purchase date", "Date", "Transaction Date", required=True),
            _field("currency", "Currency", required=True),
            _field("items", "Items", "Purchased Items", kind="list"),
            _field("subtotal", "Subtotal"),
            _field("tax", "Tax", "VAT"),
            _field("total", "Total", "Amount Paid", "Grand Total", required=True),
            _field("payment_method", "Payment method", "Paid With", "Tender"),
        ),
    ),
    ProfileSpec(
        workflow_id="meeting_notes_extraction",
        profile_id="meeting_notes",
        name="Meeting Notes",
        description="Extract participants, decisions, action items, owners, and deadlines.",
        document_type="Meeting notes",
        fields=(
            _field("meeting_title", "Meeting title", "Title", "Subject"),
            _field("meeting_date", "Meeting date", "Date"),
            _field("participants", "Participants", "Attendees", "Present", kind="list"),
            _field("decisions", "Decisions", "Decision", kind="list"),
            _field("action_items", "Action items", "Actions", "TODO", kind="list"),
            _field("owners", "Owners", "Assignees", kind="list"),
            _field("deadlines", "Deadlines", "Due Dates", kind="list"),
            _field("next_meeting", "Next meeting", "Next Meeting Date"),
        ),
    ),
    ProfileSpec(
        workflow_id="purchase_order_extraction",
        profile_id="purchase_order",
        name="Purchase Order",
        description="Extract purchase order parties, dates, items, delivery, and total.",
        document_type="Purchase order",
        fields=(
            _field("po_number", "Purchase order number", "PO Number", "PO #", required=True),
            _field("buyer", "Buyer", "Customer", "Bill To", required=True),
            _field("supplier", "Supplier", "Vendor", "Seller", required=True),
            _field("issue_date", "Issue date", "Order Date", "Date"),
            _field("delivery_date", "Delivery date", "Required By", "Ship Date"),
            _field("currency", "Currency", required=True),
            _field("items", "Items", "Line Items", "Products", kind="list"),
            _field("shipping_address", "Shipping address", "Ship To", kind="long_text"),
            _field("total", "Total", "Order Total", "Grand Total", required=True),
        ),
    ),
)

PROFILE_BY_WORKFLOW = {profile.workflow_id: profile for profile in PROFILE_SPECS}


def _label_matches(text: str, aliases: tuple[str, ...]) -> list[str]:
    matches: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        for alias in aliases:
            pattern = rf"^{re.escape(alias)}\s*(?::|=|-)?\s+(.+?)\s*$"
            match = re.match(pattern, line, flags=re.IGNORECASE)
            if match:
                value = match.group(1).strip()
                if value and value not in matches:
                    matches.append(value)
                break
    return matches


def _list_value(values: list[str]) -> list[str]:
    items: list[str] = []
    for value in values:
        parts = re.split(r"\s*(?:;|\||•)\s*", value)
        if len(parts) == 1 and "," in value:
            parts = [part.strip() for part in value.split(",")]
        for part in parts:
            normalized = part.strip(" -\t")
            if normalized and normalized not in items:
                items.append(normalized)
    return items


def _validate_profile_result(
    result: ProfileExtractionResult,
    profile: ProfileSpec,
) -> ProfileExtractionResult:
    if result.workflow_id != profile.workflow_id or result.profile_id != profile.profile_id:
        raise ValueError("The result does not match the selected document profile")
    allowed = {field.key for field in profile.fields}
    unknown = set(result.fields) - allowed
    if unknown:
        raise ValueError(f"Unknown profile fields: {', '.join(sorted(unknown))}")

    normalized_fields = {field.key: result.fields.get(field.key) for field in profile.fields}
    warnings = [
        warning
        for warning in result.warnings
        if warning.code not in {"required_field_missing", "profile_fields_empty"}
    ]
    for field in profile.fields:
        value = normalized_fields.get(field.key)
        if field.required and value in (None, "", []):
            warnings.append(
                ValidationWarning(
                    code="required_field_missing",
                    field_path=f"fields.{field.key}",
                    message=(
                        f"No {field.label.lower()} was extracted; confirm it against the source."
                    ),
                )
            )
    if not any(value not in (None, "", []) for value in normalized_fields.values()):
        warnings.append(
            ValidationWarning(
                code="profile_fields_empty",
                field_path="fields",
                message=(
                    "The document was summarized, but no profile-specific fields were found. "
                    "Confirm the selected profile or review the document manually."
                ),
            )
        )
    result.fields = normalized_fields
    result.warnings = list(
        {
            (warning.code, warning.field_path, warning.message): warning for warning in warnings
        }.values()
    )
    return result


def _demo_extract(
    text: str,
    *,
    profile: ProfileSpec,
    provider: DemoProvider,
    input_format: str,
) -> ProfileExtractionResult:
    summary = provider.summarize(text, input_format=input_format, chunk_count=1)
    values: dict[str, str | list[str] | None] = {}
    evidence: list[Evidence] = []
    for field in profile.fields:
        matches = _label_matches(text, field.aliases)
        if field.kind == "list":
            value: str | list[str] | None = _list_value(matches)
        else:
            value = matches[0] if matches else None
        values[field.key] = value
        for match in matches[:3]:
            evidence.append(Evidence(field_path=f"fields.{field.key}", snippet=match[:500]))

    result = ProfileExtractionResult(
        workflow_id=profile.workflow_id,
        profile_id=profile.profile_id,
        document_type=profile.document_type,
        summary=summary.summary,
        key_points=summary.key_points,
        language=summary.language,
        word_count=summary.word_count,
        people_or_organizations=summary.people_or_organizations,
        dates=summary.dates,
        action_items=summary.action_items,
        fields=values,
        evidence=evidence,
        warnings=[],
        metadata=ProcessingMetadata(
            mode="demo",
            provider="local",
            requested_model="deterministic-profile-v1",
            routed_model="deterministic-profile-v1",
            input_format=input_format,
            chunk_count=1,
            processing_time_ms=0,
        ),
    )
    return _validate_profile_result(result, profile)


def _provider_schema(profile: ProfileSpec) -> dict[str, Any]:
    field_properties: dict[str, Any] = {}
    for field in profile.fields:
        value_type: Any
        if field.kind == "list":
            value_type = {"type": ["array", "null"], "items": {"type": "string"}}
        else:
            value_type = {"type": ["string", "null"]}
        field_properties[field.key] = {
            **value_type,
            "description": field.description or field.label,
        }
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "summary": {"type": "string"},
            "key_points": {"type": "array", "items": {"type": "string"}},
            "language": {"type": "string"},
            "people_or_organizations": {
                "type": "array",
                "items": {"type": "string"},
            },
            "dates": {"type": "array", "items": {"type": "string"}},
            "action_items": {"type": "array", "items": {"type": "string"}},
            "fields": {
                "type": "object",
                "additionalProperties": False,
                "properties": field_properties,
                "required": [field.key for field in profile.fields],
            },
            "evidence": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "field_path": {"type": "string"},
                        "snippet": {"type": "string"},
                    },
                    "required": ["field_path", "snippet"],
                },
            },
        },
        "required": [
            "summary",
            "key_points",
            "language",
            "people_or_organizations",
            "dates",
            "action_items",
            "fields",
            "evidence",
        ],
    }


def _live_extract(
    text: str,
    *,
    profile: ProfileSpec,
    provider: Any,
    input_format: str,
    chunk_count: int,
) -> ProfileExtractionResult:
    field_instructions = "\n".join(
        f"- {field.key} ({field.kind}): {field.description or field.label}; "
        f"known labels include {', '.join(field.aliases)}"
        for field in profile.fields
    )
    prompt = f"""Analyze one {profile.document_type.lower()}.
Return a concise source-grounded summary and only the fields in the supplied schema.
Use null or an empty list when a value is absent. Never invent names, dates, amounts,
obligations, or identifiers. Evidence snippets must be copied from the source.

Profile fields:
{field_instructions}
"""
    payload, routed_model, elapsed = provider.generate_json(
        text,
        system_prompt=prompt,
        schema=_provider_schema(profile),
        workflow_id=profile.workflow_id,
    )
    source_folded = " ".join(text.split()).casefold()
    evidence = []
    for item in payload.get("evidence") or []:
        candidate = Evidence.model_validate(item)
        if " ".join(candidate.snippet.split()).casefold() in source_folded:
            evidence.append(candidate)
    result = ProfileExtractionResult(
        workflow_id=profile.workflow_id,
        profile_id=profile.profile_id,
        document_type=profile.document_type,
        summary=payload.get("summary"),
        key_points=payload.get("key_points"),
        language=payload.get("language"),
        word_count=count_words(text),
        people_or_organizations=payload.get("people_or_organizations") or [],
        dates=payload.get("dates") or [],
        action_items=payload.get("action_items") or [],
        fields=payload.get("fields") or {},
        evidence=evidence,
        warnings=[],
        metadata=ProcessingMetadata(
            mode=provider.provider_name,
            provider=provider.provider_name,
            requested_model=provider.model_name,
            routed_model=routed_model,
            input_format=input_format,
            chunk_count=chunk_count,
            processing_time_ms=elapsed,
        ),
    )
    return _validate_profile_result(result, profile)


def _merge_profile_results(
    partials: list[ProfileExtractionResult],
    *,
    profile: ProfileSpec,
    input_format: str,
) -> ProfileExtractionResult:
    if not partials:
        raise ValueError("At least one profile result is required")

    def unique(values: list[str]) -> list[str]:
        return list(dict.fromkeys(value for value in values if value))

    merged_fields: dict[str, str | list[str] | None] = {}
    for definition in profile.fields:
        values = [partial.fields.get(definition.key) for partial in partials]
        if definition.kind == "list":
            merged_fields[definition.key] = unique(
                [str(item) for value in values if isinstance(value, list) for item in value]
            )
        else:
            merged_fields[definition.key] = next(
                (str(value) for value in values if value not in (None, "", [])),
                None,
            )

    evidence_by_key = {
        (item.field_path, item.snippet): item for partial in partials for item in partial.evidence
    }
    warnings_by_key = {
        (item.code, item.field_path, item.message): item
        for partial in partials
        for item in partial.warnings
    }
    result = ProfileExtractionResult(
        workflow_id=profile.workflow_id,
        profile_id=profile.profile_id,
        document_type=profile.document_type,
        summary=" ".join(unique([partial.summary for partial in partials])),
        key_points=unique([point for partial in partials for point in partial.key_points]),
        language=next((partial.language for partial in partials if partial.language), "Unknown"),
        word_count=sum(partial.word_count for partial in partials),
        people_or_organizations=unique(
            [value for partial in partials for value in partial.people_or_organizations]
        ),
        dates=unique([value for partial in partials for value in partial.dates]),
        action_items=unique([value for partial in partials for value in partial.action_items]),
        fields=merged_fields,
        evidence=list(evidence_by_key.values()),
        warnings=list(warnings_by_key.values()),
        metadata=ProcessingMetadata(
            mode=partials[0].metadata.mode,
            provider=partials[0].metadata.provider,
            requested_model=partials[0].metadata.requested_model,
            routed_model=next(
                (
                    partial.metadata.routed_model
                    for partial in partials
                    if partial.metadata.routed_model
                ),
                None,
            ),
            input_format=input_format,
            chunk_count=len(partials),
            processing_time_ms=sum(partial.metadata.processing_time_ms for partial in partials),
        ),
    )
    return _validate_profile_result(result, profile)


def process_profile(
    chunks: list[str],
    *,
    profile: ProfileSpec,
    provider: Any,
    input_format: str,
) -> ProfileExtractionResult:
    if not chunks or any(not chunk.strip() for chunk in chunks):
        raise ValueError("At least one non-empty text chunk is required")
    text = "\n\n".join(chunks)
    if isinstance(provider, DemoProvider):
        result = _demo_extract(
            text,
            profile=profile,
            provider=provider,
            input_format=input_format,
        )
        result.metadata.chunk_count = len(chunks)
        return result
    if callable(getattr(provider, "generate_json", None)):
        partials = [
            _live_extract(
                chunk,
                profile=profile,
                provider=provider,
                input_format=input_format,
                chunk_count=1,
            )
            for chunk in chunks
        ]
        return _merge_profile_results(
            partials,
            profile=profile,
            input_format=input_format,
        )
    raise ValueError("The selected provider does not support profile extraction")


def make_profile_processor(profile: ProfileSpec) -> Callable[..., ProfileExtractionResult]:
    def processor(
        chunks: list[str], *, provider: Any, input_format: str
    ) -> ProfileExtractionResult:
        return process_profile(
            chunks,
            profile=profile,
            provider=provider,
            input_format=input_format,
        )

    return processor


def make_profile_validator(profile: ProfileSpec) -> Callable[[Any], ProfileExtractionResult]:
    def validator(result: Any) -> ProfileExtractionResult:
        parsed = ProfileExtractionResult.model_validate(result)
        return _validate_profile_result(parsed, profile)

    return validator
