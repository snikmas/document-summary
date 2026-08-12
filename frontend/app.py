"""Streamlit buyer journey for Document Summary & Extraction."""

from __future__ import annotations

import mimetypes
import os
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlencode, urlsplit

import requests
import streamlit as st

from frontend.exports import (
    PdfCharacterError,
    build_docx,
    build_markdown,
    build_pdf,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_ARCHIVE = PROJECT_ROOT / "samples"
INVOICE_SAMPLE_ARCHIVE = PROJECT_ROOT / "samples-invoices.zip"
PROFILE_SAMPLE_ARCHIVE = PROJECT_ROOT / "samples-profiles.zip"
SUPPORTED_TYPES = ("pdf", "docx", "txt", "html", "csv")
INVOICE_TYPES = ("pdf", "docx", "txt", "html")
POLL_TIMEOUT_SECONDS = 300.0
POLL_INTERVAL_SECONDS = 1.0
REQUEST_TIMEOUT_SECONDS = 10.0
PROVIDER_IDS = ("demo", "openrouter", "deepseek", "openai")
PROVIDER_LABELS = {
    "demo": "Demo (offline)",
    "openrouter": "OpenRouter",
    "deepseek": "DeepSeek",
    "openai": "OpenAI (GPT)",
}


@dataclass(frozen=True)
class SelectedDocument:
    name: str
    content: bytes
    content_type: str
    source: str


class ApiProblem(RuntimeError):
    """A client-safe API or connection error."""

    def __init__(self, message: str, *, code: str = "request_failed", status: int = 0):
        super().__init__(message)
        self.code = code
        self.status = status


def request_session(api_url: str) -> requests.Session:
    """Ignore machine-wide proxies for loopback and Compose-internal API traffic."""

    session = requests.Session()
    hostname = (urlsplit(api_url).hostname or "").casefold()
    if hostname in {"127.0.0.1", "localhost", "::1", "api"}:
        session.trust_env = False
    return session


def get_api_url(environ: dict[str, str] | None = None) -> str:
    """Return a separately configurable UI-to-API URL."""

    values = os.environ if environ is None else environ
    value = values.get("BACKEND_API_URL", "http://127.0.0.1:8000").strip().rstrip("/")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return "http://127.0.0.1:8000"
    return value


def format_bytes(value: int) -> str:
    if value < 1024:
        return f"{value} B"
    if value < 1024**2:
        return f"{value / 1024:.1f} KB"
    return f"{value / 1024**2:.1f} MB"


def load_bundled_samples(archive: Path = SAMPLE_ARCHIVE) -> dict[str, SelectedDocument]:
    """Read only safe, supported regular files from the generated sample ZIP."""

    samples: dict[str, SelectedDocument] = {}
    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            path = PurePosixPath(info.filename)
            extension = path.suffix.lower().lstrip(".")
            if (
                info.is_dir()
                or path.is_absolute()
                or ".." in path.parts
                or len(path.parts) != 1
                or extension not in SUPPORTED_TYPES
            ):
                continue
            content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            samples[extension] = SelectedDocument(
                name=path.name,
                content=bundle.read(info),
                content_type=content_type,
                source="Bundled sample",
            )
    return samples


def load_invoice_samples(
    archive: Path = INVOICE_SAMPLE_ARCHIVE,
) -> dict[str, SelectedDocument]:
    samples: dict[str, SelectedDocument] = {}
    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            path = PurePosixPath(info.filename)
            if (
                info.is_dir()
                or path.is_absolute()
                or ".." in path.parts
                or len(path.parts) != 1
                or path.suffix.lower().lstrip(".") not in INVOICE_TYPES
            ):
                continue
            samples[path.name] = SelectedDocument(
                name=path.name,
                content=bundle.read(info),
                content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                source="Bundled invoice sample",
            )
    return samples


def load_profile_samples(
    workflow_id: str,
    archive: Path = PROFILE_SAMPLE_ARCHIVE,
) -> dict[str, SelectedDocument]:
    samples: dict[str, SelectedDocument] = {}
    prefix = f"{workflow_id}."
    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            path = PurePosixPath(info.filename)
            extension = path.suffix.lower().lstrip(".")
            if (
                info.is_dir()
                or path.is_absolute()
                or ".." in path.parts
                or len(path.parts) != 1
                or not path.name.startswith(prefix)
                or extension not in SUPPORTED_TYPES
            ):
                continue
            samples[path.name] = SelectedDocument(
                name=path.name,
                content=bundle.read(info),
                content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                source="Bundled profile sample",
            )
    return samples


def api_error(response: requests.Response, fallback: str) -> ApiProblem:
    code = "request_failed"
    message = fallback
    try:
        body = response.json()
        detail = body.get("detail", body) if isinstance(body, dict) else {}
        if isinstance(detail, dict):
            code = str(detail.get("code") or code)
            message = str(detail.get("message") or message)
    except (ValueError, TypeError):
        pass
    return ApiProblem(message, code=code, status=response.status_code)


def api_get(api_url: str, path: str) -> Any:
    try:
        response = request_session(api_url).get(
            f"{api_url}{path}",
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except (requests.ConnectionError, requests.Timeout) as exc:
        raise ApiProblem(
            "The API is unavailable. Start the backend, then try again.",
            code="backend_unavailable",
        ) from exc
    if not response.ok:
        raise api_error(response, "The API could not complete the request.")
    return response.json()


def api_upload(
    api_url: str,
    document: SelectedDocument,
    workflow: str = "general_analysis",
    processing_mode: str = "demo",
    model: str | None = None,
) -> dict[str, Any]:
    form_data = {"workflow": workflow, "processing_mode": processing_mode}
    if model:
        form_data["model"] = model
    try:
        response = request_session(api_url).post(
            f"{api_url}/process",
            data=form_data,
            files={"file": (document.name, document.content, document.content_type)},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except (requests.ConnectionError, requests.Timeout) as exc:
        raise ApiProblem(
            "The API is unavailable. Your document was not submitted.",
            code="backend_unavailable",
        ) from exc
    if not response.ok:
        raise api_error(response, "The document could not be submitted.")
    return response.json()


def api_review(api_url: str, job_id: str, result: dict[str, Any]) -> dict[str, Any]:
    try:
        response = request_session(api_url).put(
            f"{api_url}/jobs/{job_id}/review",
            json={"result": result},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except (requests.ConnectionError, requests.Timeout) as exc:
        raise ApiProblem("The API is unavailable. Your corrections were not saved.") from exc
    if not response.ok:
        raise api_error(response, "The reviewed result could not be saved.")
    return response.json()


def api_export(api_url: str, job_id: str, export_format: str) -> tuple[bytes, str]:
    try:
        response = request_session(api_url).get(
            f"{api_url}/jobs/{job_id}/export/{export_format}",
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except (requests.ConnectionError, requests.Timeout) as exc:
        raise ApiProblem("The API is unavailable. The export could not be prepared.") from exc
    if not response.ok:
        raise api_error(response, "The export could not be prepared.")
    return response.content, response.headers.get("content-type", "application/octet-stream")


def reset_job() -> None:
    st.session_state.job_id = None
    st.session_state.poll_started_at = None
    st.session_state.last_result = None
    st.session_state.job_filename = None
    st.session_state.workflow_id = "general_analysis"


def initialize_state() -> None:
    defaults = {
        "job_id": None,
        "poll_started_at": None,
        "last_result": None,
        "job_filename": None,
        "workflow_id": "general_analysis",
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def render_guidance(mode: str | None, workflow: str = "general_analysis") -> None:
    mode_label = (
        "DEMO — deterministic, offline summarizer"
        if mode == "demo"
        else (
            f"LIVE — {mode.title()} inference"
            if mode in {"openrouter", "deepseek", "openai"}
            else "UNKNOWN — API offline"
        )
    )
    formats = (
        "PDF, DOCX, TXT, and HTML"
        if workflow == "invoice_extraction"
        else "PDF, DOCX, TXT, HTML, and CSV"
    )
    with st.expander("Supported files and privacy", expanded=False):
        st.caption(f"Current mode: {mode_label}")
        st.markdown(
            f"""
            - Text-based **{formats}** are supported, up to the server limit.
            - Uploaded bytes are held only while processing. Results and safe file
              metadata are stored in SQLite.
            - **OCR is not included.** Scanned or image-only PDFs need OCR first.
            """
        )


def select_document(workflow: str = "general_analysis") -> SelectedDocument | None:
    method = st.radio(
        "Document source",
        ("Upload my document", "Try a bundled sample"),
        horizontal=True,
    )
    if method == "Try a bundled sample":
        try:
            if workflow == "invoice_extraction":
                samples = load_invoice_samples()
            elif workflow == "general_analysis":
                samples = load_bundled_samples()
            else:
                samples = load_profile_samples(workflow)
        except (OSError, zipfile.BadZipFile):
            st.error("Bundled samples are unavailable. Upload a document instead.")
            return None
        if not samples:
            st.error("No safe supported files were found in the sample bundle.")
            return None
        if workflow == "invoice_extraction":
            sample_name = st.selectbox("Invoice sample", tuple(sorted(samples)))
            return samples[sample_name]
        if workflow != "general_analysis":
            sample_name = st.selectbox("Profile sample", tuple(sorted(samples)))
            return samples[sample_name]
        extension = st.selectbox(
            "Sample format",
            tuple(sorted(samples)),
            format_func=lambda value: value.upper(),
        )
        return samples[extension]

    allowed_types = INVOICE_TYPES if workflow == "invoice_extraction" else SUPPORTED_TYPES
    uploaded = st.file_uploader("Upload a document", type=allowed_types)
    if uploaded is None:
        return None
    return SelectedDocument(
        name=uploaded.name,
        content=uploaded.getvalue(),
        content_type=uploaded.type or "application/octet-stream",
        source="Your upload",
    )


def render_document_metadata(document: SelectedDocument) -> None:
    extension = Path(document.name).suffix.lstrip(".").upper() or "Unknown"
    first, second, third = st.columns(3)
    first.metric("Format", extension)
    second.metric("Size", format_bytes(len(document.content)))
    third.metric("Source", document.source)
    st.caption(f"Selected file: `{document.name}`")


def render_metadata(metadata: dict[str, Any]) -> None:
    st.subheader("Processing details")
    fields = (
        ("Mode", metadata.get("mode")),
        ("Provider", metadata.get("provider")),
        ("Requested model", metadata.get("requested_model")),
        ("Routed model", metadata.get("routed_model") or "Not applicable"),
        ("Input format", str(metadata.get("input_format", "")).upper()),
        ("Chunks", metadata.get("chunk_count")),
        ("Processing time", f"{metadata.get('processing_time_ms', 0)} ms"),
    )
    for row in range(0, len(fields), 3):
        columns = st.columns(3)
        for column, (label, value) in zip(columns, fields[row : row + 3], strict=False):
            column.metric(label, value if value is not None else "N/A")


def render_downloads(result: dict[str, Any], stem: str) -> None:
    safe_name = PurePosixPath(stem.replace("\\", "/")).name
    safe_stem = Path(safe_name).stem or "document"
    st.subheader("Download the result")
    markdown = build_markdown(result)
    docx = build_docx(result)
    columns = st.columns(3)
    columns[0].download_button(
        "Markdown",
        markdown,
        file_name=f"{safe_stem}-summary.md",
        mime="text/markdown; charset=utf-8",
        use_container_width=True,
    )
    columns[1].download_button(
        "Word (.docx)",
        docx,
        file_name=f"{safe_stem}-summary.docx",
        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        use_container_width=True,
    )
    try:
        pdf = build_pdf(result)
    except PdfCharacterError:
        columns[2].button("PDF unavailable", disabled=True, use_container_width=True)
        st.caption(
            "PDF export supports Latin-1 text only in this lightweight build. "
            "Use Markdown or Word for Unicode results."
        )
    else:
        columns[2].download_button(
            "PDF",
            pdf,
            file_name=f"{safe_stem}-summary.pdf",
            mime="application/pdf",
            use_container_width=True,
        )


def render_result(result: dict[str, Any], filename: str) -> None:
    if result.get("workflow_id") == "invoice_extraction":
        render_invoice_result(result, filename, st.session_state.get("job_id"))
        return
    if result.get("profile_id"):
        render_profile_result(result, filename, st.session_state.get("job_id"))
        return
    st.success("Document analysis complete.")
    first, second = st.columns(2)
    first.metric("Language", result.get("language", "N/A"))
    second.metric("Source word count", result.get("word_count", "N/A"))
    st.subheader("Summary")
    st.write(result.get("summary", ""))
    st.subheader("Key points")
    for point in result.get("key_points", []):
        st.markdown(f"- {point}")
    for title, key in (
        ("People and organizations", "people_or_organizations"),
        ("Dates", "dates"),
        ("Action items", "action_items"),
    ):
        values = result.get(key) or []
        if values:
            st.subheader(title)
            for value in values:
                st.markdown(f"- {value}")
    render_metadata(result.get("metadata", {}))
    render_downloads(result, filename)


def workflow_details(workflow_id: str) -> dict[str, Any]:
    try:
        catalog = api_get(get_api_url(), "/workflows")
    except ApiProblem:
        return {}
    if not isinstance(catalog, list):
        return {}
    return next(
        (item for item in catalog if item.get("workflow_id") == workflow_id),
        {},
    )


def render_profile_result(
    result: dict[str, Any],
    filename: str,
    job_id: str | None,
) -> None:
    document_type = result.get("document_type") or "Document"
    st.success(f"{document_type} extraction complete. Review the result before exporting.")
    warnings = result.get("warnings") or []
    if warnings:
        st.warning(f"{len(warnings)} validation warning(s) require human review.")
        for warning in warnings:
            st.caption(
                f"{warning.get('field_path') or 'document'}: "
                f"{warning.get('message', 'Review this value.')}"
            )

    details = workflow_details(str(result.get("workflow_id") or ""))
    definitions = details.get("fields") or []
    fields = result.get("fields") or {}
    warning_paths = {warning.get("field_path") for warning in warnings if warning.get("field_path")}

    st.subheader("Summary and extracted fields")
    with st.form("profile-review"):
        summary = st.text_area("Summary", value=result.get("summary") or "", height=120)
        key_points = st.text_area(
            "Key points (one per line)",
            value="\n".join(result.get("key_points") or []),
            height=120,
        )
        edited_fields: dict[str, str | list[str] | None] = {}
        for definition in definitions:
            key = str(definition.get("key") or "")
            if not key:
                continue
            label = str(definition.get("label") or key.replace("_", " ").title())
            if f"fields.{key}" in warning_paths:
                label += " ⚠️"
            value = fields.get(key)
            if definition.get("kind") == "list":
                raw = st.text_area(
                    f"{label} (one per line)",
                    value="\n".join(
                        value if isinstance(value, list) else ([value] if value else [])
                    ),
                    key=f"profile-field-{key}",
                )
                edited_fields[key] = [item.strip() for item in raw.splitlines() if item.strip()]
            elif definition.get("kind") == "long_text":
                edited_fields[key] = (
                    st.text_area(
                        label,
                        value=str(value or ""),
                        key=f"profile-field-{key}",
                    )
                    or None
                )
            else:
                edited_fields[key] = (
                    st.text_input(
                        label,
                        value=str(value or ""),
                        key=f"profile-field-{key}",
                    )
                    or None
                )
        save_review = st.form_submit_button("Save corrections and mark reviewed")

    if save_review and job_id:
        reviewed = {
            **result,
            "summary": summary.strip(),
            "key_points": [item.strip() for item in key_points.splitlines() if item.strip()],
            "fields": edited_fields,
        }
        try:
            api_review(get_api_url(), job_id, reviewed)
            st.session_state.last_result = api_get(
                get_api_url(), f"/jobs/{job_id}/structured-result"
            )
            st.rerun()
        except ApiProblem as exc:
            st.error(str(exc))

    for title, key in (
        ("People and organizations", "people_or_organizations"),
        ("Dates", "dates"),
        ("Action items", "action_items"),
    ):
        values = result.get(key) or []
        if values:
            with st.expander(title, expanded=False):
                for value in values:
                    st.markdown(f"- {value}")

    evidence = result.get("evidence") or []
    if evidence:
        with st.expander("Source evidence", expanded=False):
            for item in evidence:
                st.caption(f"{item.get('field_path', 'field')}: {item.get('snippet', '')}")

    render_provenance(job_id)
    render_profile_downloads(filename, job_id)
    render_metadata(result.get("metadata", {}))


def render_profile_downloads(stem: str, job_id: str | None) -> None:
    safe_stem = Path(PurePosixPath(stem.replace("\\", "/")).name).stem or "document"
    st.subheader("Download reviewed result")
    if not job_id:
        st.caption("Save the job first to enable exports.")
        return
    columns = st.columns(2)
    for column, (label, export_format, mime) in zip(
        columns,
        (("JSON", "json", "application/json"), ("CSV", "csv", "text/csv")),
        strict=False,
    ):
        try:
            content, content_type = api_export(get_api_url(), job_id, export_format)
        except ApiProblem:
            column.button(f"{label} unavailable", disabled=True, use_container_width=True)
        else:
            column.download_button(
                label,
                content,
                file_name=f"{safe_stem}-{export_format}.{export_format}",
                mime=content_type or mime,
                use_container_width=True,
            )


def render_invoice_result(
    result: dict[str, Any],
    filename: str,
    job_id: str | None,
) -> None:
    invoice = result.get("invoice") or {}
    st.success("Invoice extraction complete. Review the fields before exporting.")
    warnings = result.get("warnings") or []
    if warnings:
        st.warning(f"{len(warnings)} validation warning(s) require human review.")
        for warning in warnings:
            st.caption(
                f"{warning.get('field_path') or 'invoice'}: "
                f"{warning.get('message', 'Review this value.')}"
            )
    warning_paths = {warning.get("field_path") for warning in warnings if warning.get("field_path")}

    def label(text: str, path: str) -> str:
        return f"{text} ⚠️" if path in warning_paths else text

    st.subheader("Invoice fields")
    with st.form("invoice-review"):
        first, second = st.columns(2)
        invoice_number = first.text_input(
            label("Invoice number", "invoice.invoice_number"),
            value=invoice.get("invoice_number") or "",
        )
        currency = second.text_input(
            label("Currency", "invoice.currency"), value=invoice.get("currency") or ""
        )
        issue_date = first.text_input(
            label("Issue date", "invoice.issue_date"), value=invoice.get("issue_date") or ""
        )
        due_date = second.text_input(
            label("Due date", "invoice.due_date"), value=invoice.get("due_date") or ""
        )
        supplier = first.text_input(
            label("Supplier", "invoice.supplier.name"),
            value=(invoice.get("supplier") or {}).get("name") or "",
        )
        customer = second.text_input(
            label("Customer", "invoice.customer.name"),
            value=(invoice.get("customer") or {}).get("name") or "",
        )
        supplier_address = first.text_input(
            "Supplier address", value=(invoice.get("supplier") or {}).get("address") or ""
        )
        customer_address = second.text_input(
            "Customer address", value=(invoice.get("customer") or {}).get("address") or ""
        )
        supplier_tax_id = first.text_input(
            "Supplier tax/VAT ID", value=(invoice.get("supplier") or {}).get("tax_id") or ""
        )
        customer_tax_id = second.text_input(
            "Customer tax/VAT ID", value=(invoice.get("customer") or {}).get("tax_id") or ""
        )
        st.subheader("Amounts")
        amount_columns = st.columns(4)
        subtotal = amount_columns[0].text_input(
            "Subtotal", value=str(invoice.get("subtotal") or "")
        )
        discount = amount_columns[1].text_input(
            "Discount", value=str(invoice.get("discount") or "")
        )
        tax = amount_columns[2].text_input("Tax", value=str(invoice.get("tax") or ""))
        total = amount_columns[3].text_input("Total", value=str(invoice.get("total") or ""))
        payment_terms = st.text_input("Payment terms", value=invoice.get("payment_terms") or "")
        purchase_reference = st.text_input(
            "Purchase reference", value=invoice.get("purchase_reference") or ""
        )
        notes = st.text_area("Notes", value=invoice.get("notes") or "")
        st.subheader("Line items")
        line_items = invoice.get("line_items") or []
        edited_items = st.data_editor(
            line_items,
            num_rows="dynamic",
            use_container_width=True,
            key="invoice_line_items",
        )
        save_review = st.form_submit_button("Save corrections and mark reviewed")
    if save_review and job_id:
        # Streamlit returns a pandas DataFrame for some data_editor versions;
        # normalize it before sending JSON to the API.
        if hasattr(edited_items, "to_dict"):
            edited_items = edited_items.to_dict(orient="records")
        reviewed = {
            **result,
            "invoice": {
                **invoice,
                "invoice_number": invoice_number or None,
                "currency": currency or None,
                "issue_date": issue_date or None,
                "due_date": due_date or None,
                "supplier": {
                    **(invoice.get("supplier") or {}),
                    "name": supplier or None,
                    "address": supplier_address or None,
                    "tax_id": supplier_tax_id or None,
                },
                "customer": {
                    **(invoice.get("customer") or {}),
                    "name": customer or None,
                    "address": customer_address or None,
                    "tax_id": customer_tax_id or None,
                },
                "subtotal": subtotal or None,
                "discount": discount or None,
                "tax": tax or None,
                "total": total or None,
                "payment_terms": payment_terms or None,
                "purchase_reference": purchase_reference or None,
                "notes": notes or None,
                "line_items": edited_items,
            },
        }
        try:
            api_review(get_api_url(), job_id, reviewed)
            st.session_state.last_result = api_get(
                get_api_url(), f"/jobs/{job_id}/structured-result"
            )
            st.rerun()
        except ApiProblem as exc:
            st.error(str(exc))
    render_provenance(job_id)
    render_invoice_downloads(result, filename, job_id)
    render_metadata(result.get("metadata", {}))


def render_invoice_downloads(result: dict[str, Any], stem: str, job_id: str | None) -> None:
    safe_stem = Path(PurePosixPath(stem.replace("\\", "/")).name).stem or "invoice"
    st.subheader("Download reviewed result")
    if not job_id:
        st.caption("Save the job first to enable invoice exports.")
        return
    buttons = (
        ("JSON", "json", "application/json"),
        ("Invoice CSV", "invoice_csv", "text/csv"),
        ("Line items CSV", "line_items_csv", "text/csv"),
    )
    columns = st.columns(3)
    for column, (label, export_format, mime) in zip(columns, buttons, strict=False):
        try:
            content, content_type = api_export(get_api_url(), job_id, export_format)
        except ApiProblem:
            column.button(f"{label} unavailable", disabled=True, use_container_width=True)
        else:
            suffix = "json" if export_format == "json" else "csv"
            column.download_button(
                label,
                content,
                file_name=f"{safe_stem}-{export_format}.{suffix}",
                mime=content_type or mime,
                use_container_width=True,
            )


def render_provenance(job_id: str | None) -> None:
    if not job_id:
        return
    try:
        details = api_get(get_api_url(), f"/jobs/{job_id}/provenance")
    except ApiProblem:
        return
    review_status = details.get("review_status", "unreviewed")
    if review_status == "reviewed":
        st.success("Review state: human-reviewed result is the effective export.")
    else:
        st.info("Review state: AI-extracted result is effective until corrections are saved.")
    with st.expander("AI provenance and validation", expanded=False):
        st.caption(
            f"Workflow: {details.get('workflow_id', 'unknown')} · "
            f"Schema: {details.get('schema_version', 'unknown')}"
        )
        warnings = details.get("validation_warnings") or []
        if warnings:
            for warning in warnings:
                st.write(
                    f"{warning.get('field_path') or 'document'}: "
                    f"{warning.get('message', 'Review this value.')}"
                )


def render_history(api_url: str, catalog: list[dict[str, Any]] | None = None) -> None:
    if "history_page" not in st.session_state:
        st.session_state.history_page = 0
    initial_path = f"/jobs?limit=10&offset={st.session_state.history_page * 10}"
    try:
        initial_history = api_get(api_url, initial_path)
    except ApiProblem as exc:
        if exc.code == "history_disabled":
            st.info("Local history is disabled for this public-demo profile.")
        return
    if not isinstance(initial_history, dict) or not initial_history.get("items"):
        return
    with st.expander("Recent processed documents", expanded=False):
        filter_columns = st.columns(3)
        workflow_names = [
            str(item.get("name") or item.get("workflow_id")) for item in (catalog or [])
        ]
        workflow_label = filter_columns[0].selectbox(
            "Workflow",
            ("All", *workflow_names),
            key="history_workflow_filter",
        )
        status_label = filter_columns[1].selectbox(
            "Status",
            ("All", "Done", "Failed", "Processing", "Pending"),
            key="history_status_filter",
        )
        review_label = filter_columns[2].selectbox(
            "Review",
            ("All", "Reviewed", "Unreviewed"),
            key="history_review_filter",
        )
        params: dict[str, str | int] = {"limit": 10, "offset": st.session_state.history_page * 10}
        workflow_value = next(
            (
                str(item.get("workflow_id"))
                for item in (catalog or [])
                if str(item.get("name") or item.get("workflow_id")) == workflow_label
            ),
            None,
        )
        status_value = {
            "Done": "done",
            "Failed": "failed",
            "Processing": "processing",
            "Pending": "pending",
        }.get(status_label)
        review_value = {"Reviewed": "reviewed", "Unreviewed": "unreviewed"}.get(review_label)
        if workflow_value:
            params["workflow"] = workflow_value
        if status_value:
            params["status"] = status_value
        if review_value:
            params["review_status"] = review_value
        path = "/jobs?" + urlencode(params)
        try:
            history = api_get(api_url, path)
        except ApiProblem as exc:
            if exc.code == "history_disabled":
                st.info("Local history is disabled for this public-demo profile.")
            else:
                st.caption("Local history is temporarily unavailable.")
            return
        items = history.get("items") if isinstance(history, dict) else None
        if not items:
            st.caption("No jobs match the selected filters.")
            return
        st.caption(f"{history.get('total', len(items))} saved job(s)")
        for item in items:
            job_id = item.get("job_id")
            label = (
                f"{item.get('filename', 'document')} · "
                f"{item.get('workflow_id', 'general_analysis')} · "
                f"{item.get('review_status', 'unreviewed')}"
            )
            if job_id and st.button(f"Open {label}", key=f"history-open-{job_id}"):
                st.session_state.job_id = job_id
                st.session_state.job_filename = item.get("filename", "document")
                st.session_state.workflow_id = item.get("workflow_id", "general_analysis")
                st.session_state.poll_started_at = None
                st.session_state.last_result = None
                st.rerun()
        total = int(history.get("total", len(items)))
        page_size = int(history.get("limit", 10)) or 10
        page_columns = st.columns(2)
        page_columns[0].button(
            "Newer",
            disabled=st.session_state.history_page <= 0,
            on_click=lambda: st.session_state.__setitem__(
                "history_page", max(0, st.session_state.history_page - 1)
            ),
        )
        page_columns[1].button(
            "Older",
            disabled=(st.session_state.history_page + 1) * page_size >= total,
            on_click=lambda: st.session_state.__setitem__(
                "history_page", st.session_state.history_page + 1
            ),
        )


def render_recovery(message: str, *, stale: bool = False) -> None:
    st.error(message)
    if stale:
        st.caption("This job no longer exists on the backend. Start a new analysis.")
    if st.button("Start over"):
        reset_job()
        st.rerun()


def render_active_job(api_url: str) -> None:
    job_id = st.session_state.job_id
    if not job_id:
        return
    if st.session_state.last_result is not None:
        render_result(
            st.session_state.last_result,
            st.session_state.job_filename or "document",
        )
        return

    try:
        status_data = api_get(api_url, f"/jobs/{job_id}")
    except ApiProblem as exc:
        render_recovery(str(exc), stale=exc.code == "job_not_found" or exc.status == 404)
        return

    status = status_data.get("status")
    st.caption(f"Job ID: `{job_id}`")
    if status in {"pending", "processing"}:
        started = st.session_state.poll_started_at or time.monotonic()
        st.session_state.poll_started_at = started
        if time.monotonic() - started > POLL_TIMEOUT_SECONDS:
            render_recovery("Processing timed out in this browser. The job may still be running.")
            return
        label = (
            "Queued — waiting for the worker to start."
            if status == "pending"
            else "Processing — extracting and summarizing the document."
        )
        st.status(label, state="running")
        time.sleep(POLL_INTERVAL_SECONDS)
        st.rerun()
        return

    if status == "failed":
        detail = status_data.get("error") or {}
        render_recovery(
            str(detail.get("message") or "Processing failed. Please try another document.")
        )
        return

    if status != "done":
        render_recovery("The API returned an unknown job state. Start a new analysis.")
        return

    try:
        result_path = (
            f"/jobs/{job_id}/result"
            if status_data.get("workflow_id") == "general_analysis"
            else f"/jobs/{job_id}/structured-result"
        )
        result = api_get(api_url, result_path)
    except ApiProblem as exc:
        render_recovery(str(exc), stale=exc.code == "job_not_found" or exc.status == 404)
        return
    st.session_state.last_result = result
    st.rerun()


def main() -> None:
    st.set_page_config(
        page_title="Document Summary & Extraction",
        page_icon="📄",
        layout="centered",
    )
    initialize_state()
    api_url = get_api_url()

    st.markdown(
        """
        <style>
        :root {
          --surface: #171b24;
          --line: #2c3442;
          --accent: #d6f45f;
          --muted: #9aa3b5;
        }
        .block-container { max-width: 820px; padding: 2.25rem 1rem 4rem; }
        h1, h2, h3 { letter-spacing: -0.035em; }
        [data-testid="stFileUploader"] {
          background: var(--surface);
          border: 1px solid var(--line);
          border-radius: .7rem;
          padding: .35rem .8rem .8rem;
        }
        [data-testid="stCaptionContainer"] { color: var(--muted); }
        @media (max-width: 560px) {
          .block-container { padding-left: .75rem; padding-right: .75rem; }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    st.title("Document Summary & Extraction")
    st.caption(
        "Upload a business document, choose the result you need, and review it on this page."
    )
    try:
        health = api_get(api_url, "/health")
        mode = str(health.get("default_mode") or health.get("mode") or "demo")
        available_modes = [
            value
            for value in health.get("available_modes", [mode])
            if value in {"demo", "openrouter", "deepseek", "openai"}
        ]
        if not available_modes:
            available_modes = ["demo"]
        default_model = str(health.get("default_model") or "")
        model_options = health.get("model_options") or []
        provider_options = health.get("provider_options") or []
        for provider in provider_options:
            for model_option in provider.get("models") or []:
                if model_option not in model_options:
                    model_options.append(model_option)
        catalog = api_get(api_url, "/workflows")
        if not isinstance(catalog, list):
            catalog = []
        backend_ready = True
    except ApiProblem:
        mode = None
        catalog = []
        backend_ready = False
        available_modes = ["demo"]
        default_model = ""
        model_options = []
        provider_options = []

    configured_by_provider = {provider: provider in available_modes for provider in PROVIDER_IDS}
    default_models_by_provider: dict[str, str] = {}
    for item in provider_options:
        provider = str(item.get("provider") or "")
        if provider in PROVIDER_IDS:
            configured_by_provider[provider] = bool(item.get("configured"))
            default_models_by_provider[provider] = str(item.get("default_model") or "")

    st.subheader("1. Add your document")
    document = select_document("general_analysis")
    if document is not None:
        render_document_metadata(document)

    st.subheader("2. Choose what to create")
    task_choice = st.radio(
        "Task",
        ("Summarize the document", "Extract structured information"),
        horizontal=True,
        index=0,
        label_visibility="collapsed",
    )
    if task_choice == "Summarize the document":
        workflow = "general_analysis"
        selected_details = next(
            (item for item in catalog if item.get("workflow_id") == workflow),
            {},
        )
    else:
        extraction_profiles = [
            item for item in catalog if item.get("task") == "structured_extraction"
        ]
        if extraction_profiles:
            default_index = next(
                (
                    index
                    for index, item in enumerate(extraction_profiles)
                    if item.get("profile_id") == "general_document"
                ),
                0,
            )
            selected_name = st.selectbox(
                "Document profile",
                [str(item.get("name") or item.get("workflow_id")) for item in extraction_profiles],
                index=default_index,
            )
            selected_details = next(
                item
                for item in extraction_profiles
                if str(item.get("name") or item.get("workflow_id")) == selected_name
            )
            workflow = str(selected_details.get("workflow_id"))
        else:
            selected_details = {}
            workflow = "general_document_extraction"
    st.caption(
        selected_details.get("description")
        or "Create a general summary or extract fields using a document profile."
    )

    st.subheader("3. Choose AI provider")
    processing_mode = st.radio(
        "Provider",
        PROVIDER_IDS,
        index=PROVIDER_IDS.index(mode) if mode in PROVIDER_IDS else 0,
        horizontal=True,
        format_func=lambda value: PROVIDER_LABELS[value],
    )
    selected_model: str | None = None
    if processing_mode != "demo":
        provider_models = [
            item for item in model_options if item.get("provider") == processing_mode
        ]
        model_ids = [str(item.get("model_id")) for item in provider_models if item.get("model_id")]
        labels = {
            str(item.get("model_id")): str(item.get("label") or item.get("model_id"))
            for item in provider_models
            if item.get("model_id")
        }
        if model_ids:
            provider_default = default_models_by_provider.get(processing_mode) or (
                default_model if processing_mode == mode else ""
            )
            selected_model = st.selectbox(
                "AI model",
                model_ids,
                index=model_ids.index(provider_default) if provider_default in model_ids else 0,
                format_func=lambda value: labels.get(value, value),
            )
        if not configured_by_provider[processing_mode]:
            env_name = {
                "openrouter": "OPENROUTER_API_KEY",
                "deepseek": "DEEPSEEK_API_KEY",
                "openai": "OPENAI_API_KEY",
            }[processing_mode]
            st.warning(
                f"{PROVIDER_LABELS[processing_mode]} is available but not configured. "
                f"Add `{env_name}` to `.env`, then restart the backend."
            )
        else:
            st.caption(
                "The backend loads this provider's key from `.env`. "
                "The key is never sent to the browser."
            )
    else:
        st.caption("Runs locally without an API key or provider cost.")

    render_guidance(processing_mode if backend_ready else None, workflow)

    if not backend_ready:
        st.warning(f"The backend at `{api_url}` is unavailable. Start it, then refresh this page.")
    if st.button(
        "Analyze document",
        type="primary",
        disabled=(
            not backend_ready
            or document is None
            or not configured_by_provider.get(processing_mode, False)
        ),
        use_container_width=True,
    ):
        try:
            accepted = api_upload(
                api_url,
                document,
                workflow,
                processing_mode,
                selected_model,
            )
        except ApiProblem as exc:
            st.error(str(exc))
            return
        st.session_state.job_id = accepted["job_id"]
        st.session_state.job_filename = document.name
        st.session_state.workflow_id = workflow
        st.session_state.poll_started_at = time.monotonic()
        st.session_state.last_result = None
        st.rerun()

    if st.session_state.job_id:
        st.divider()
        st.subheader("Result")
        render_active_job(api_url)
        if st.button("Clear result", use_container_width=True):
            reset_job()
            st.rerun()

    render_history(api_url, catalog)


if __name__ == "__main__":
    main()
