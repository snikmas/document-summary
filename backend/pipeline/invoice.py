from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from backend.models import (
    Evidence,
    InvoiceData,
    InvoiceLineItem,
    InvoiceParty,
    InvoiceResult,
    ProcessingMetadata,
    ValidationWarning,
)
from backend.pipeline.llm import DemoProvider

INVOICE_PROMPT = """Extract one business invoice from the source text.
Return only JSON matching the supplied schema. Use null for missing values.
Never invent parties, dates, identifiers, amounts, tax rates, or line items.
Money and quantities must be decimal numbers. Dates must use YYYY-MM-DD when clear.
Keep the invoice currency as one uppercase three-letter code. The application checks
arithmetic locally, so preserve source values rather than silently correcting totals.
"""

COMMON_ISO_CURRENCIES = {
    "AED",
    "ARS",
    "AUD",
    "BGN",
    "BRL",
    "CAD",
    "CHF",
    "CLP",
    "CNY",
    "COP",
    "CZK",
    "DKK",
    "EUR",
    "GBP",
    "HKD",
    "HUF",
    "IDR",
    "ILS",
    "INR",
    "ISK",
    "JPY",
    "KRW",
    "MXN",
    "MYR",
    "NOK",
    "NZD",
    "PEN",
    "PHP",
    "PLN",
    "RON",
    "RUB",
    "SAR",
    "SEK",
    "SGD",
    "THB",
    "TRY",
    "TWD",
    "UAH",
    "USD",
    "VND",
    "ZAR",
}


def _decimal(value: str | None) -> Decimal | None:
    if not value:
        return None
    try:
        return Decimal(value.strip().replace(",", ""))
    except InvalidOperation:
        return None


def _label(text: str, *names: str) -> str | None:
    for name in names:
        match = re.search(
            rf"(?im)^{re.escape(name)}\s*(?::|=|-)?\s+(.+?)\s*$",
            text,
        )
        if match:
            return match.group(1).strip()
    return None


def _party(text: str, *prefixes: str) -> InvoiceParty:
    return InvoiceParty(
        name=_label(text, *(f"{prefix} Name" for prefix in prefixes), *prefixes),
        address=_label(text, *(f"{prefix} Address" for prefix in prefixes)),
        tax_id=_label(
            text,
            *(f"{prefix} Tax ID" for prefix in prefixes),
            *(f"{prefix} VAT ID" for prefix in prefixes),
        ),
    )


def _demo_extract(text: str) -> InvoiceResult:
    items: list[InvoiceLineItem] = []
    evidence: list[Evidence] = []
    for raw in text.splitlines():
        if not raw.upper().startswith("ITEM:"):
            continue
        parts = [part.strip() for part in raw.split("|", 4)]
        if len(parts) < 4:
            continue
        description = parts[0].split(":", 1)[1].strip()
        items.append(
            InvoiceLineItem(
                description=description,
                quantity=_decimal(parts[1]),
                unit_price=_decimal(parts[2]),
                amount=_decimal(parts[3]),
                tax_rate=_decimal(parts[4]) if len(parts) == 5 else None,
            )
        )
        evidence.append(Evidence(field_path="invoice.line_items", snippet=raw[:500]))

    def value(names: tuple[str, ...], path: str) -> str | None:
        result = _label(text, *names)
        if result:
            evidence.append(Evidence(field_path=path, snippet=result[:500]))
        return result

    invoice = InvoiceData(
        supplier=_party(text, "Supplier", "Vendor", "Seller", "From"),
        customer=_party(text, "Customer", "Buyer", "Bill To", "Billed To"),
        invoice_number=value(
            ("Invoice Number", "Invoice #", "Invoice No", "Bill Number"),
            "invoice.invoice_number",
        ),
        issue_date=value(("Issue Date", "Invoice Date", "Date"), "invoice.issue_date"),
        due_date=value(("Due Date", "Payment Due"), "invoice.due_date"),
        currency=value(("Currency",), "invoice.currency"),
        line_items=items,
        subtotal=_decimal(value(("Subtotal", "Net Amount"), "invoice.subtotal")),
        discount=_decimal(value(("Discount",), "invoice.discount")),
        tax=_decimal(value(("Tax", "VAT", "Sales Tax"), "invoice.tax")),
        total=_decimal(value(("Total", "Grand Total", "Amount Due"), "invoice.total")),
        payment_terms=value(("Payment Terms", "Terms"), "invoice.payment_terms"),
        notes=value(("Notes", "Memo"), "invoice.notes"),
        purchase_reference=value(
            ("Purchase Reference", "PO Number", "PO #"),
            "invoice.purchase_reference",
        ),
    )
    return InvoiceResult(
        invoice=invoice,
        evidence=evidence,
        metadata=ProcessingMetadata(
            mode="demo",
            provider="local",
            requested_model="deterministic-invoice-v1",
            routed_model="deterministic-invoice-v1",
            input_format="unknown",
            chunk_count=1,
            processing_time_ms=0,
        ),
    )


def _live_extract(
    text: str,
    provider: Any,
    input_format: str,
    chunk_count: int,
) -> InvoiceResult:
    payload, routed_model, elapsed = provider.generate_json(
        text,
        system_prompt=INVOICE_PROMPT,
        schema=InvoiceResult.model_json_schema(),
        workflow_id="invoice_extraction",
    )
    payload.setdefault("workflow_id", "invoice_extraction")
    payload.setdefault("schema_version", "1")
    payload.setdefault("evidence", [])
    payload.setdefault("warnings", [])
    return InvoiceResult.model_validate(
        {
            **payload,
            "metadata": {
                "mode": getattr(provider, "provider_name", "openrouter"),
                "provider": getattr(provider, "provider_name", "openrouter"),
                "requested_model": getattr(provider, "model_name", "structured-provider"),
                "routed_model": routed_model,
                "input_format": input_format,
                "chunk_count": chunk_count,
                "processing_time_ms": elapsed,
            },
        }
    )


def get_invoice_from_llm(
    text_chunks: list[str],
    *,
    provider: Any,
    input_format: str,
) -> InvoiceResult:
    if not text_chunks or any(not chunk.strip() for chunk in text_chunks):
        raise ValueError("At least one non-empty text chunk is required")
    if isinstance(provider, DemoProvider):
        partials = [_demo_extract(chunk) for chunk in text_chunks]
    elif callable(getattr(provider, "generate_json", None)):
        partials = [_live_extract(chunk, provider, input_format, 1) for chunk in text_chunks]
    else:
        raise ValueError("The selected provider does not support invoice extraction")
    merged = _merge_invoice_results(partials, input_format=input_format)
    merged.metadata.chunk_count = len(text_chunks)
    return validate_invoice_result(merged)


def _merge_invoice_results(
    partials: Iterable[InvoiceResult],
    *,
    input_format: str,
) -> InvoiceResult:
    """Merge chunk results without adding duplicate line items or totals."""

    results = list(partials)
    if not results:
        raise ValueError("At least one invoice result is required")

    def first_value(values: Iterable[Any]) -> Any:
        return next((value for value in values if value not in (None, "")), None)

    def merge_text(path: str) -> str | None:
        values = [getattr(item.invoice, path) for item in results]
        return first_value(values)

    def merge_party(path: str) -> InvoiceParty:
        parties = [getattr(item.invoice, path) for item in results]
        return InvoiceParty(
            name=first_value(party.name for party in parties),
            address=first_value(party.address for party in parties),
            tax_id=first_value(party.tax_id for party in parties),
        )

    unique_items: list[InvoiceLineItem] = []
    seen_items: set[tuple[str, str, str, str, str]] = set()
    for result in results:
        for item in result.invoice.line_items:
            key = (
                item.description.strip().casefold(),
                str(item.quantity),
                str(item.unit_price),
                str(item.amount),
                str(item.tax_rate),
            )
            if key not in seen_items:
                seen_items.add(key)
                unique_items.append(item)

    evidence: list[Evidence] = []
    seen_evidence: set[tuple[str, str]] = set()
    warnings: list[ValidationWarning] = []
    seen_warnings: set[tuple[str, str | None, str]] = set()
    for result in results:
        for item in result.evidence:
            key = (item.field_path, item.snippet)
            if key not in seen_evidence:
                seen_evidence.add(key)
                evidence.append(item)
        for warning in result.warnings:
            key = (warning.code, warning.field_path, warning.message)
            if key not in seen_warnings:
                seen_warnings.add(key)
                warnings.append(warning)

    metadata = results[0].metadata.model_copy(
        update={"input_format": input_format, "chunk_count": len(results)}
    )
    invoice = InvoiceData(
        supplier=merge_party("supplier"),
        customer=merge_party("customer"),
        invoice_number=merge_text("invoice_number"),
        issue_date=merge_text("issue_date"),
        due_date=merge_text("due_date"),
        currency=merge_text("currency"),
        line_items=unique_items,
        subtotal=first_value(result.invoice.subtotal for result in results),
        discount=first_value(result.invoice.discount for result in results),
        tax=first_value(result.invoice.tax for result in results),
        total=first_value(result.invoice.total for result in results),
        payment_terms=merge_text("payment_terms"),
        notes=merge_text("notes"),
        purchase_reference=merge_text("purchase_reference"),
    )
    return InvoiceResult(
        invoice=invoice,
        evidence=evidence,
        warnings=warnings,
        metadata=metadata,
    )


def validate_invoice_result(result: InvoiceResult) -> InvoiceResult:
    warnings: list[ValidationWarning] = []

    def add_warning(warning: ValidationWarning) -> None:
        key = (warning.code, warning.field_path, warning.message)
        if not any(
            (existing.code, existing.field_path, existing.message) == key for existing in warnings
        ):
            warnings.append(warning)

    for warning in result.warnings:
        add_warning(warning)
    invoice = result.invoice
    required_values = (
        ("invoice.invoice_number", invoice.invoice_number),
        ("invoice.currency", invoice.currency),
        ("invoice.total", invoice.total),
        ("invoice.supplier.name", invoice.supplier.name),
        ("invoice.customer.name", invoice.customer.name),
    )
    for field_path, value in required_values:
        if value in (None, ""):
            add_warning(
                ValidationWarning(
                    code="missing_value",
                    field_path=field_path,
                    message="No value was extracted; confirm it against the source.",
                )
            )
    if invoice.currency and not re.fullmatch(r"[A-Z]{3}", invoice.currency):
        add_warning(
            ValidationWarning(
                code="currency_invalid",
                field_path="invoice.currency",
                message="Currency must be a three-letter code.",
            )
        )
    elif invoice.currency and invoice.currency not in COMMON_ISO_CURRENCIES:
        add_warning(
            ValidationWarning(
                code="currency_unknown",
                field_path="invoice.currency",
                message="Currency is well-formed but is not in the supported common ISO list.",
            )
        )
    for field_name, value in (("issue_date", invoice.issue_date), ("due_date", invoice.due_date)):
        if value and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            add_warning(
                ValidationWarning(
                    code="date_unparsed",
                    field_path=f"invoice.{field_name}",
                    message="Date needs human review.",
                )
            )
    if invoice.issue_date and invoice.due_date:
        try:
            if date.fromisoformat(invoice.due_date) < date.fromisoformat(invoice.issue_date):
                add_warning(
                    ValidationWarning(
                        code="date_order",
                        field_path="invoice.due_date",
                        message="Due date is earlier than issue date.",
                    )
                )
        except ValueError:
            pass
    for index, item in enumerate(invoice.line_items):
        if item.quantity is not None and item.unit_price is not None and item.amount is not None:
            expected = item.quantity * item.unit_price
            if abs(expected - item.amount) > Decimal("0.02"):
                add_warning(
                    ValidationWarning(
                        code="line_total_mismatch",
                        field_path=f"invoice.line_items[{index}].amount",
                        message="Quantity multiplied by unit price does not match the line amount.",
                    )
                )
    if invoice.subtotal is not None and invoice.line_items:
        amounts = [item.amount for item in invoice.line_items if item.amount is not None]
        if amounts and abs(sum(amounts, Decimal(0)) - invoice.subtotal) > Decimal("0.02"):
            add_warning(
                ValidationWarning(
                    code="subtotal_mismatch",
                    field_path="invoice.subtotal",
                    message="Line items do not match subtotal.",
                )
            )
    if invoice.subtotal is not None and invoice.total is not None:
        expected_total = (
            invoice.subtotal - (invoice.discount or Decimal(0)) + (invoice.tax or Decimal(0))
        )
        if abs(expected_total - invoice.total) > Decimal("0.02"):
            add_warning(
                ValidationWarning(
                    code="total_mismatch",
                    field_path="invoice.total",
                    message="Subtotal, discount, tax, and total do not reconcile.",
                )
            )
    return result.model_copy(update={"warnings": warnings})
