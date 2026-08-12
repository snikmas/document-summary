from __future__ import annotations

import csv
import io
import json
from collections.abc import Mapping

from docx import Document
from fpdf import FPDF

from backend.models import InvoiceResult, ProfileExtractionResult, StructuredResult


class PdfCharacterError(ValueError):
    """Raised when the lightweight PDF font cannot represent the result."""


def build_general_markdown(result: Mapping[str, object]) -> bytes:
    points = "\n".join(f"- {point}" for point in result.get("key_points", []))
    sections = []
    for title, key in (
        ("People and organizations", "people_or_organizations"),
        ("Dates", "dates"),
        ("Action items", "action_items"),
    ):
        values = result.get(key) or []
        if values:
            sections.append(f"## {title}\n\n" + "\n".join(f"- {value}" for value in values))
    text = (
        "# Document summary\n\n"
        f"{result.get('summary', '')}\n\n"
        "## Key points\n\n"
        f"{points}\n\n" + "\n\n".join(sections) + "\n"
    )
    return text.encode("utf-8")


def build_general_docx(result: Mapping[str, object]) -> bytes:
    document = Document()
    document.add_heading("Document summary", level=1)
    document.add_paragraph(str(result.get("summary", "")))
    document.add_heading("Key points", level=2)
    for point in result.get("key_points", []):
        document.add_paragraph(str(point), style="List Bullet")
    for title, key in (
        ("People and organizations", "people_or_organizations"),
        ("Dates", "dates"),
        ("Action items", "action_items"),
    ):
        values = result.get(key) or []
        if values:
            document.add_heading(title, level=2)
            for value in values:
                document.add_paragraph(str(value), style="List Bullet")
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


def build_general_pdf(result: Mapping[str, object]) -> bytes:
    values = [
        str(result.get("summary", "")),
        *(str(value) for value in result.get("key_points", [])),
    ]
    try:
        "\n".join(values).encode("latin-1")
    except UnicodeEncodeError as exc:
        raise PdfCharacterError(
            "PDF export supports Latin-1 text only; use Markdown or DOCX for Unicode."
        ) from exc
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(text="Document summary", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=11)
    pdf.multi_cell(w=0, text=values[0], new_x="LMARGIN", new_y="NEXT")
    for value in values[1:]:
        pdf.multi_cell(w=0, text=f"- {value}", new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def build_json(result: StructuredResult, *, review_status: str = "unreviewed") -> bytes:
    payload = result.model_dump(mode="json")
    # Keep the effective result fields at the top level for easy client use while
    # recording whether the export came from AI output or human-reviewed data.
    payload["export_metadata"] = {
        "review_status": review_status,
        "source": "reviewed" if review_status == "reviewed" else "ai",
    }
    return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _csv_safe(value: object) -> str:
    text = "" if value is None else str(value)
    if text.startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _csv_bytes(headers: list[str], rows: list[list[object]]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_csv_safe(value) for value in row])
    return output.getvalue().encode("utf-8-sig")


def build_invoice_summary_csv(
    result: InvoiceResult,
    *,
    review_status: str = "unreviewed",
) -> bytes:
    invoice = result.invoice
    return _csv_bytes(
        [
            "invoice_number",
            "supplier",
            "customer",
            "issue_date",
            "due_date",
            "currency",
            "subtotal",
            "discount",
            "tax",
            "total",
            "review_status",
            "warning_count",
        ],
        [
            [
                invoice.invoice_number,
                invoice.supplier.name,
                invoice.customer.name,
                invoice.issue_date,
                invoice.due_date,
                invoice.currency,
                invoice.subtotal,
                invoice.discount,
                invoice.tax,
                invoice.total,
                review_status,
                len(result.warnings),
            ]
        ],
    )


def build_invoice_line_items_csv(result: InvoiceResult) -> bytes:
    invoice = result.invoice
    return _csv_bytes(
        [
            "invoice_number",
            "currency",
            "description",
            "quantity",
            "unit_price",
            "tax_rate",
            "amount",
        ],
        [
            [
                invoice.invoice_number,
                invoice.currency,
                item.description,
                item.quantity,
                item.unit_price,
                item.tax_rate,
                item.amount,
            ]
            for item in invoice.line_items
        ],
    )


def build_profile_csv(
    result: ProfileExtractionResult,
    *,
    review_status: str = "unreviewed",
) -> bytes:
    """Build one portable row without assuming a profile-specific table layout."""

    field_keys = list(result.fields)

    def display(value: object) -> object:
        return " | ".join(str(item) for item in value) if isinstance(value, list) else value

    return _csv_bytes(
        [
            "profile_id",
            "document_type",
            "summary",
            "key_points",
            "people_or_organizations",
            "dates",
            "action_items",
            *field_keys,
            "review_status",
            "warning_count",
        ],
        [
            [
                result.profile_id,
                result.document_type,
                result.summary,
                display(result.key_points),
                display(result.people_or_organizations),
                display(result.dates),
                display(result.action_items),
                *(display(result.fields.get(key)) for key in field_keys),
                review_status,
                len(result.warnings),
            ]
        ],
    )
