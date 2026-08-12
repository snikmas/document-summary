"""Generate the project's original, legal-to-share five-format sample archive."""

from __future__ import annotations

import argparse
import io
import json
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_PATH = PROJECT_ROOT / "samples"
INVOICE_ARCHIVE_PATH = PROJECT_ROOT / "samples-invoices.zip"
PROFILE_ARCHIVE_PATH = PROJECT_ROOT / "samples-profiles.zip"
PROFILE_EXPECTED_PATH = PROJECT_ROOT / "samples-profiles.expected.json"
FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)

TITLE = "Northstar Studio Quarterly Brief"
PARAGRAPHS = (
    "Northstar Studio is a fictional company created for this portfolio demonstration.",
    "In the second quarter, revenue increased by twelve percent while support response "
    "time fell from nine hours to five hours.",
    "The team recommends expanding the customer onboarding guide, reviewing campaign "
    "costs, and tracking support satisfaction each month.",
)


def _zip_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, FIXED_ZIP_TIME)
    info.compress_type = zipfile.ZIP_STORED
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    return info


def _pdf_bytes() -> bytes:
    lines = (TITLE, *PARAGRAPHS)
    commands = ["BT", "/F1 11 Tf", "72 740 Td"]
    for index, line in enumerate(lines):
        if index:
            commands.append("0 -24 Td")
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"({escaped}) Tj")
    commands.append("ET")
    stream = "\n".join(commands).encode("ascii")

    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    )
    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode())
        output.extend(body)
        output.extend(b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
        ).encode()
    )
    return bytes(output)


def _invoice_pdf_bytes(lines: tuple[str, ...]) -> bytes:
    commands = ["BT", "/F1 10 Tf", "48 740 Td"]
    for index, line in enumerate(lines):
        if index:
            commands.append("0 -18 Td")
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"({escaped}) Tj")
    commands.append("ET")
    stream = "\n".join(commands).encode("ascii")
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    )
    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode())
        output.extend(body)
        output.extend(b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
        ).encode()
    )
    return bytes(output)


def _docx_bytes() -> bytes:
    paragraphs = "".join(
        f"<w:p><w:r><w:t>{escape(line)}</w:t></w:r></w:p>" for line in (TITLE, *PARAGRAPHS)
    )
    files = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            'wordprocessingml.document.main+xml"/>'
            "</Types>"
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'officeDocument" Target="word/document.xml"/>'
            "</Relationships>"
        ),
        "word/document.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{paragraphs}<w:sectPr/></w:body></w:document>"
        ),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(_zip_info(name), content.encode("utf-8"))
    return buffer.getvalue()


def _sample_files() -> dict[str, bytes]:
    plain_text = f"{TITLE}\n\n" + "\n\n".join(PARAGRAPHS) + "\n"
    html = (
        '<!doctype html><html><head><meta charset="utf-8">'
        "<title>Northstar sample</title><style>.hidden{display:none}</style></head>"
        f"<body><h1>{TITLE}</h1>"
        + "".join(f"<p>{escape(paragraph)}</p>" for paragraph in PARAGRAPHS)
        + "<script>privateNoise = 'not extracted';</script></body></html>"
    )
    csv_text = (
        "metric,previous,current\n"
        "Revenue growth,0 percent,12 percent\n"
        "Support response time,9 hours,5 hours\n"
        "Company,Fictional,Northstar Studio\n"
    )
    return {
        "northstar-quarterly-brief.pdf": _pdf_bytes(),
        "northstar-quarterly-brief.docx": _docx_bytes(),
        "northstar-quarterly-brief.txt": plain_text.encode("utf-8"),
        "northstar-quarterly-brief.html": html.encode("utf-8"),
        "northstar-quarterly-brief.csv": csv_text.encode("utf-8"),
    }


def _invoice_files() -> dict[str, bytes]:
    invoices = {
        "demo-invoice-simple.pdf": (
            "Invoice Extraction Demo 1",
            "Supplier Name: Northstar Studio",
            "Supplier Address: 1 Demo Way",
            "Supplier Tax ID: NS-001",
            "Customer Name: Acme Labs",
            "Customer Address: 9 Example Road",
            "Invoice Number: NS-1001",
            "Issue Date: 2026-01-10",
            "Due Date: 2026-02-09",
            "Currency: USD",
            "ITEM: Monthly support | 1 | 120.00 | 120.00 | 0",
            "Subtotal: 120.00",
            "Tax: 0.00",
            "Total: 120.00",
            "Payment Terms: Due within 30 days",
        ),
        "demo-invoice-vat.pdf": (
            "Invoice Extraction Demo 2",
            "Supplier Name: Cedar Works",
            "Supplier Address: 22 Fiction Lane",
            "Supplier Tax ID: CW-002",
            "Customer Name: Blue Harbor",
            "Invoice Number: CW-2042",
            "Issue Date: 2026-02-01",
            "Due Date: 2026-03-03",
            "Currency: EUR",
            "ITEM: Design review | 2 | 75.00 | 150.00 | 20",
            "ITEM: Implementation | 4 | 100.00 | 400.00 | 20",
            "Subtotal: 550.00",
            "Discount: 50.00",
            "Tax: 100.00",
            "Total: 600.00",
            "Payment Terms: Bank transfer",
        ),
        "demo-invoice-warning.pdf": (
            "Invoice Extraction Demo 3",
            "Supplier Name: Fictional Cloud",
            "Customer Name: Example Retail",
            "Invoice Number: FC-3003",
            "Issue Date: 2026-03-05",
            "Currency: USD",
            "ITEM: Storage | 3 | 10.00 | 25.00 | 0",
            "Subtotal: 25.00",
            "Tax: 5.00",
            "Total: 40.00",
            "Notes: Demo intentionally contains arithmetic warnings.",
        ),
    }
    return {name: _invoice_pdf_bytes(lines) for name, lines in invoices.items()}


def _profile_files() -> dict[str, bytes]:
    samples = {
        "general_document_extraction.txt": (
            "Document Title: Northstar Support Improvement Brief\n"
            "Purpose: Record the fictional team's customer-support improvement plan.\n"
            "Main Topics: onboarding; response time; satisfaction tracking\n"
            "Important Facts: response time fell from nine hours to five hours; "
            "revenue increased by twelve percent\n"
            "References: fictional Q2 service report\n"
        ),
        "contract_extraction.txt": (
            "Agreement Title: Website Support Agreement\n"
            "Parties: Northstar Studio; Acme Labs\n"
            "Effective Date: 2026-08-01\n"
            "End Date: 2027-07-31\n"
            "Governing Law: Singapore\n"
            "Payment Terms: USD 500 monthly, payable within 15 days.\n"
            "Termination: Either party may terminate with 30 days notice.\n"
            "Obligations: Maintain the website; provide a monthly service report\n"
        ),
        "resume_extraction.txt": (
            "Full Name: Maya Chen\n"
            "Email: maya.chen@example.test\n"
            "Phone: +00 555 0101\n"
            "Technical Skills: Python; FastAPI; PostgreSQL; Docker\n"
            "Work Experience: Backend Intern at Fictional Systems; API Developer at Demo Labs\n"
            "Education: BSc Computer Science, Example University\n"
            "Languages: English; Chinese\n"
        ),
        "receipt_extraction.txt": (
            "Merchant: Example Corner Shop\n"
            "Receipt #: RC-2048\n"
            "Purchase Date: 2026-08-10\n"
            "Currency: USD\n"
            "Purchased Items: Notebook 4.00; Pen 2.00\n"
            "Subtotal: 6.00\n"
            "Tax: 0.60\n"
            "Amount Paid: 6.60\n"
            "Payment Method: Card\n"
        ),
        "meeting_notes_extraction.txt": (
            "Meeting Title: Fictional Product Review\n"
            "Meeting Date: 2026-08-11\n"
            "Attendees: Maya Chen; Alex Stone; Jordan Lee\n"
            "Decisions: Use a profile-based document workflow; keep OCR in phase two\n"
            "Actions: Maya drafts the API contract; Alex prepares sample documents\n"
            "Owners: Maya; Alex\n"
            "Due Dates: 2026-08-14; 2026-08-15\n"
            "Next Meeting Date: 2026-08-18\n"
        ),
        "purchase_order_extraction.txt": (
            "PO Number: PO-7001\n"
            "Buyer: Example Retail\n"
            "Vendor: Northstar Supplies\n"
            "Order Date: 2026-08-09\n"
            "Required By: 2026-08-20\n"
            "Currency: USD\n"
            "Line Items: 10 demo notebooks; 20 sample pens\n"
            "Ship To: 5 Fictional Avenue, Demo City\n"
            "Order Total: 140.00\n"
        ),
    }
    return {name: content.encode("utf-8") for name, content in samples.items()}


def _profile_expected() -> dict[str, dict[str, object]]:
    return {
        "general_document_extraction.txt": {
            "profile_id": "general_document",
            "required_fields": ["title", "purpose", "topics", "important_facts", "references"],
        },
        "contract_extraction.txt": {
            "profile_id": "contract",
            "required_fields": ["contract_title", "parties", "effective_date", "governing_law"],
        },
        "resume_extraction.txt": {
            "profile_id": "resume",
            "required_fields": ["candidate_name", "email", "skills", "experience", "education"],
        },
        "receipt_extraction.txt": {
            "profile_id": "receipt",
            "required_fields": ["merchant", "receipt_number", "purchase_date", "currency", "total"],
        },
        "meeting_notes_extraction.txt": {
            "profile_id": "meeting_notes",
            "required_fields": [
                "meeting_title",
                "meeting_date",
                "participants",
                "decisions",
                "action_items",
            ],
        },
        "purchase_order_extraction.txt": {
            "profile_id": "purchase_order",
            "required_fields": ["po_number", "buyer", "supplier", "currency", "total"],
        },
    }


def build_archive() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in _sample_files().items():
            archive.writestr(_zip_info(name), content)
    return buffer.getvalue()


def build_invoice_archive() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in _invoice_files().items():
            archive.writestr(_zip_info(name), content)
    return buffer.getvalue()


def build_profile_archive() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in _profile_files().items():
            archive.writestr(_zip_info(name), content)
    return buffer.getvalue()


def build_profile_expected() -> bytes:
    return (json.dumps(_profile_expected(), indent=2, sort_keys=True) + "\n").encode()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify that the committed archive matches deterministic output.",
    )
    args = parser.parse_args()
    expected = build_archive()

    if args.check:
        if not ARCHIVE_PATH.is_file() or ARCHIVE_PATH.read_bytes() != expected:
            print(f"{ARCHIVE_PATH} is missing or out of date", file=sys.stderr)
            return 1
        invoice_expected = build_invoice_archive()
        if (
            not INVOICE_ARCHIVE_PATH.is_file()
            or INVOICE_ARCHIVE_PATH.read_bytes() != invoice_expected
        ):
            print(f"{INVOICE_ARCHIVE_PATH} is missing or out of date", file=sys.stderr)
            return 1
        if (
            not PROFILE_ARCHIVE_PATH.is_file()
            or PROFILE_ARCHIVE_PATH.read_bytes() != build_profile_archive()
        ):
            print(f"{PROFILE_ARCHIVE_PATH} is missing or out of date", file=sys.stderr)
            return 1
        if (
            not PROFILE_EXPECTED_PATH.is_file()
            or PROFILE_EXPECTED_PATH.read_bytes() != build_profile_expected()
        ):
            print(f"{PROFILE_EXPECTED_PATH} is missing or out of date", file=sys.stderr)
            return 1
        print(f"{ARCHIVE_PATH} is deterministic and up to date")
        return 0

    ARCHIVE_PATH.write_bytes(expected)
    INVOICE_ARCHIVE_PATH.write_bytes(build_invoice_archive())
    PROFILE_ARCHIVE_PATH.write_bytes(build_profile_archive())
    PROFILE_EXPECTED_PATH.write_bytes(build_profile_expected())
    print(
        f"Wrote {ARCHIVE_PATH}, {INVOICE_ARCHIVE_PATH}, "
        f"{PROFILE_ARCHIVE_PATH}, and {PROFILE_EXPECTED_PATH}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
