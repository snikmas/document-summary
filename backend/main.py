import json
import logging
import unicodedata
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import PurePath
from typing import Annotated
from urllib.parse import unquote

from fastapi import (
    BackgroundTasks,
    FastAPI,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError

from backend.config import ReviewStatus, Settings, Status, get_settings
from backend.exports import (
    build_general_docx,
    build_general_markdown,
    build_general_pdf,
    build_invoice_line_items_csv,
    build_invoice_summary_csv,
    build_json,
    build_profile_csv,
)
from backend.jobs import CorruptJobResultError, JobRecord, JobRepository, JobStateError
from backend.models import (
    DocumentSummary,
    ErrorDetail,
    HealthResponse,
    JobAccepted,
    JobListResponse,
    JobResultDetails,
    JobStatusResponse,
    ProfileExtractionResult,
    ReviewRequest,
    StructuredResult,
    ValidationWarning,
    WorkflowInfo,
)
from backend.pipeline.chunker import chunk_text
from backend.pipeline.cleaner import clean_text
from backend.pipeline.extractor import ExtractionError, extract_text
from backend.pipeline.llm import DemoProvider, ProviderError, build_provider
from backend.workflows import get_workflow, list_workflows

log = logging.getLogger("pipeline.api")

SUPPORTED_EXTENSIONS = {"pdf", "docx", "txt", "html", "csv"}
SAFE_PROCESSING_ERROR = "The document could not be processed. Please verify it and try again."


class IntakeError(ValueError):
    def __init__(self, code: str, message: str, *, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _http_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail=ErrorDetail(code=code, message=message).model_dump(),
    )


def _safe_filename(filename: str | None) -> tuple[str, str]:
    if not filename or not filename.strip():
        raise IntakeError("filename_missing", "A filename is required.")
    # Starlette percent-encodes a few multipart filename characters (for
    # example `"` becomes `%22`). Decode before validation so download names
    # are sanitized consistently instead of leaking encoding artifacts.
    basename = PurePath(unquote(filename.replace("\\", "/"))).name.strip()
    if (
        not basename
        or basename in {".", ".."}
        or any(unicodedata.category(character).startswith("C") for character in basename)
    ):
        raise IntakeError("filename_invalid", "The filename is invalid.")
    if "." not in basename:
        raise IntakeError(
            "unsupported_format",
            "Supported formats are PDF, DOCX, TXT, HTML, and CSV.",
            status_code=415,
        )
    extension = basename.rsplit(".", 1)[1].lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise IntakeError(
            "unsupported_format",
            "Supported formats are PDF, DOCX, TXT, HTML, and CSV.",
            status_code=415,
        )
    return basename, extension


def _safe_download_stem(filename: str) -> str:
    stem = PurePath(filename.replace("\\", "/")).stem
    cleaned = "".join(
        character if (character.isalnum() or character in {"-", "_"}) else "_" for character in stem
    )
    return cleaned.strip("._") or "document"


def _validate_and_extract(
    file_bytes: bytes,
    *,
    filename: str | None,
    max_upload_bytes: int,
) -> tuple[str, str, str]:
    safe_name, extension = _safe_filename(filename)
    if not file_bytes:
        raise IntakeError("empty_file", "The uploaded file is empty.")
    if len(file_bytes) > max_upload_bytes:
        raise IntakeError(
            "file_too_large",
            f"The file exceeds the {max_upload_bytes}-byte upload limit.",
            status_code=413,
        )
    try:
        extracted = extract_text(file_bytes, expected_format=extension)
    except ExtractionError as exc:
        raise IntakeError(exc.code, exc.message, status_code=exc.status_code) from exc
    cleaned = clean_text(extracted)
    if not cleaned:
        raise IntakeError(
            "empty_document",
            "No readable text was found. OCR for scanned documents is not supported.",
        )
    return safe_name, extension, cleaned


def _job_status(record: JobRecord) -> JobStatusResponse:
    error = None
    if record.error_code and record.error_message:
        error = ErrorDetail(code=record.error_code, message=record.error_message)
    return JobStatusResponse(
        job_id=record.id,
        status=record.status,
        filename=record.filename,
        input_format=record.input_format,
        byte_size=record.byte_size,
        created_at=record.created_at,
        updated_at=record.updated_at,
        error=error,
        workflow_id=record.workflow_id,
        schema_version=record.schema_version,
        result_schema_version=record.schema_version,
        review_status=record.review_status,
    )


async def run_pipeline(
    app: FastAPI,
    job_id: str,
    cleaned_text: str,
    input_format: str,
) -> None:
    repository: JobRepository = app.state.jobs
    try:
        repository.mark_processing(job_id)
        chunks = chunk_text(cleaned_text, max_chars=app.state.settings.max_chunk_size)
        if not chunks:
            raise ValueError("cleaning produced no chunks")
        record = repository.get(job_id)
        if record is None:
            raise ValueError("stored job was not found")
        workflow = get_workflow(record.workflow_id)
        if workflow is None:
            raise ValueError("stored workflow is not registered")
        provider = app.state.providers.get(record.mode)
        if provider is None and record.mode != "demo":
            provider = build_provider(
                app.state.settings,
                provider_name=record.mode,
                model_name=record.requested_model,
            )
        if provider is None:
            raise ProviderError(
                "provider_not_configured",
                "The selected processing mode is not available.",
            )
        result = workflow.process(chunks, provider=provider, input_format=input_format)
        validation_json = json.dumps(
            [warning.model_dump(mode="json") for warning in getattr(result, "warnings", [])]
        )
        repository.complete(job_id, result, validation_json=validation_json)
        log.info("job_completed job_id=%s", job_id)
    except ProviderError as exc:
        repository.fail(job_id, code=exc.code, message=str(exc))
        log.warning("job_failed job_id=%s code=%s", job_id, exc.code)
    except ValidationError as exc:
        repository.fail(
            job_id,
            code="result_schema_invalid",
            message="The extracted result did not match the workflow schema.",
        )
        log.error(
            "job_failed job_id=%s code=result_schema_invalid exception_type=%s",
            job_id,
            type(exc).__name__,
        )
    except Exception as exc:
        repository.fail(job_id, code="processing_failed", message=SAFE_PROCESSING_ERROR)
        log.error(
            "job_failed job_id=%s code=processing_failed exception_type=%s",
            job_id,
            type(exc).__name__,
        )


def create_app(
    settings: Settings | None = None,
    *,
    repository: JobRepository | None = None,
) -> FastAPI:
    app_settings = settings or get_settings()
    job_repository = repository or JobRepository(app_settings.database_url)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        job_repository.initialize()
        interrupted = job_repository.resolve_interrupted()
        if interrupted:
            log.warning("resolved_interrupted_jobs count=%d", interrupted)
        yield

    application = FastAPI(
        title="Document Summary & Extraction API",
        version="0.3.0",
        lifespan=lifespan,
    )
    application.state.settings = app_settings
    application.state.jobs = job_repository
    application.state.providers = {"demo": DemoProvider()}

    @application.exception_handler(RequestValidationError)
    async def stable_process_validation_error(
        request: Request,
        exc: RequestValidationError,
    ):
        missing_file = request.url.path == "/process" and any(
            error.get("type") == "missing" and tuple(error.get("loc", ())) == ("body", "file")
            for error in exc.errors()
        )
        if not missing_file:
            return await request_validation_exception_handler(request, exc)
        detail = ErrorDetail(
            code="file_missing",
            message="A file upload is required.",
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": detail.model_dump()},
        )

    @application.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        try:
            job_repository.healthcheck()
        except Exception as exc:
            log.error("healthcheck_failed exception_type=%s", type(exc).__name__)
            raise _http_error(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "database_unavailable",
                "The job database is unavailable.",
            ) from exc
        provider_labels = {
            "demo": "Demo (offline)",
            "openrouter": "OpenRouter",
            "deepseek": "DeepSeek",
            "openai": "OpenAI (GPT)",
        }
        all_providers = ("demo", "openrouter", "deepseek", "openai")
        all_model_options = [
            {"label": label, "model_id": model_id, "provider": provider}
            for provider in all_providers
            if provider != "demo"
            for label, model_id in app_settings.models_for_provider(provider)
        ]
        model_options = [
            item for item in all_model_options if item["provider"] in app_settings.available_modes
        ]
        return HealthResponse(
            status="ok",
            mode=app_settings.resolved_summary_mode,
            default_mode=app_settings.resolved_summary_mode,
            available_modes=list(app_settings.available_modes),
            default_model=(
                "deterministic-extractive-v1"
                if app_settings.resolved_summary_mode == "demo"
                else app_settings.default_model_for_provider(app_settings.resolved_summary_mode)
            ),
            model_options=model_options,
            provider_options=[
                {
                    "provider": provider,
                    "label": provider_labels[provider],
                    "configured": provider in app_settings.available_modes,
                    "default_model": (
                        "deterministic-extractive-v1"
                        if provider == "demo"
                        else app_settings.default_model_for_provider(provider)
                    ),
                    "models": [item for item in all_model_options if item["provider"] == provider],
                }
                for provider in all_providers
            ],
        )

    @application.get("/workflows", response_model=list[WorkflowInfo])
    async def workflows() -> list[WorkflowInfo]:
        return [
            WorkflowInfo(
                workflow_id=item.workflow_id,
                name=item.name,
                description=item.description,
                supported_extensions=list(item.supported_extensions),
                schema_version=item.schema_version,
                result_schema_version=item.schema_version,
                renderer=item.renderer,
                exports=list(item.exports),
                review_supported=item.review_supported,
                task=item.task,
                profile_id=item.profile_id,
                fields=[
                    {
                        "key": field.key,
                        "label": field.label,
                        "description": field.description,
                        "kind": field.kind,
                        "required": field.required,
                    }
                    for field in item.fields
                ],
            )
            for item in list_workflows()
        ]

    @application.post(
        "/process",
        response_model=JobAccepted,
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def upload_file(
        file: UploadFile,
        background_tasks: BackgroundTasks,
        workflow: str = Form("general_analysis"),
        processing_mode: str | None = Form(None),
        model: str | None = Form(None),
    ) -> JobAccepted:
        selected_workflow = get_workflow(workflow)
        if selected_workflow is None:
            raise _http_error(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "workflow_unknown",
                "The selected processing workflow is not available.",
            )
        selected_mode = processing_mode or app_settings.resolved_summary_mode
        if selected_mode not in {"demo", "openrouter", "deepseek", "openai"}:
            raise _http_error(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "processing_mode_unknown",
                "The selected processing mode is not recognized.",
            )
        if selected_mode not in app_settings.available_modes:
            raise _http_error(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "processing_mode_unavailable",
                "The selected provider requires its own configured API key.",
            )
        selected_model = model or (
            app_settings.default_model_for_provider(selected_mode)
            if selected_mode != "demo"
            else "deterministic-extractive-v1"
        )
        allowed_models = {
            model_id for _, model_id in app_settings.models_for_provider(selected_mode)
        }
        if selected_mode != "demo" and selected_model not in allowed_models:
            raise _http_error(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "model_unknown",
                "The selected model is not available for this provider.",
            )
        file_bytes = await file.read(app_settings.max_upload_bytes + 1)
        await file.close()
        try:
            safe_name, input_format, cleaned_text = _validate_and_extract(
                file_bytes,
                filename=file.filename,
                max_upload_bytes=app_settings.max_upload_bytes,
            )
        except IntakeError as exc:
            raise _http_error(exc.status_code, exc.code, exc.message) from exc
        if input_format not in selected_workflow.supported_extensions:
            raise _http_error(
                status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                "workflow_format_invalid",
                f"{selected_workflow.name} does not support {input_format.upper()} files.",
            )

        requested_model = selected_model
        record = job_repository.create(
            filename=safe_name,
            input_format=input_format,
            byte_size=len(file_bytes),
            mode=selected_mode,
            requested_model=requested_model,
            workflow_id=selected_workflow.workflow_id,
            schema_version=selected_workflow.schema_version,
        )
        background_tasks.add_task(
            run_pipeline,
            application,
            record.id,
            cleaned_text,
            input_format,
        )
        log.info(
            "job_created job_id=%s input_format=%s byte_size=%d",
            record.id,
            input_format,
            len(file_bytes),
        )
        return JobAccepted(
            job_id=record.id,
            status=record.status,
            workflow_id=selected_workflow.workflow_id,
        )

    @application.get("/jobs", response_model=JobListResponse)
    async def list_jobs(
        limit: int = 20,
        offset: int = 0,
        workflow: str | None = None,
        status_filter: Annotated[Status | None, Query(alias="status")] = None,
        review_status: ReviewStatus | None = None,
    ) -> JobListResponse:
        if not app_settings.history_enabled or app_settings.public_demo:
            raise _http_error(
                status.HTTP_404_NOT_FOUND,
                "history_disabled",
                "Job history is disabled for this application profile.",
            )
        if workflow is not None and get_workflow(workflow) is None:
            raise _http_error(422, "workflow_unknown", "The selected workflow is not available.")
        records, total = job_repository.list(
            limit=limit,
            offset=offset,
            workflow_id=workflow,
            status=status_filter,
            review_status=review_status,
        )
        return JobListResponse(
            items=[_job_status(record) for record in records],
            limit=min(max(limit, 1), 100),
            offset=max(offset, 0),
            total=total,
            workflow=workflow,
            status=status_filter,
            review_status=review_status,
        )

    @application.get("/jobs/{job_id}", response_model=JobStatusResponse)
    async def get_job(job_id: str) -> JobStatusResponse:
        try:
            record = job_repository.get(job_id)
        except CorruptJobResultError as exc:
            raise _http_error(
                500,
                "stored_result_invalid",
                "The stored job result is invalid.",
            ) from exc
        if record is None:
            raise _http_error(404, "job_not_found", "Job not found.")
        return _job_status(record)

    @application.get("/jobs/{job_id}/result", response_model=DocumentSummary)
    async def get_result_job(job_id: str) -> DocumentSummary:
        try:
            record = job_repository.get(job_id)
        except CorruptJobResultError as exc:
            raise _http_error(
                500,
                "stored_result_invalid",
                "The stored job result is invalid.",
            ) from exc
        if record is None:
            raise _http_error(404, "job_not_found", "Job not found.")
        if record.status is Status.FAILED:
            raise _http_error(
                409,
                record.error_code or "job_failed",
                record.error_message or SAFE_PROCESSING_ERROR,
            )
        if record.status is not Status.COMPLETED or record.result is None:
            raise _http_error(409, "job_not_ready", "The result is not ready.")
        if record.workflow_id != "general_analysis" or not isinstance(
            record.result, DocumentSummary
        ):
            raise _http_error(
                409,
                "structured_result_endpoint",
                "Use the structured-result endpoint for this workflow.",
            )
        return record.reviewed_result or record.result

    @application.get("/jobs/{job_id}/structured-result", response_model=StructuredResult)
    async def get_structured_result(job_id: str) -> StructuredResult:
        try:
            record = job_repository.get(job_id)
        except CorruptJobResultError as exc:
            raise _http_error(
                500, "stored_result_invalid", "The stored job result is invalid."
            ) from exc
        if record is None:
            raise _http_error(404, "job_not_found", "Job not found.")
        if record.status is Status.FAILED:
            raise _http_error(
                409,
                record.error_code or "job_failed",
                record.error_message or SAFE_PROCESSING_ERROR,
            )
        if record.status is not Status.COMPLETED or record.result is None:
            raise _http_error(409, "job_not_ready", "The result is not ready.")
        return record.reviewed_result or record.result

    @application.get("/jobs/{job_id}/provenance", response_model=JobResultDetails)
    async def get_result_provenance(job_id: str) -> JobResultDetails:
        try:
            record = job_repository.get(job_id)
        except CorruptJobResultError as exc:
            raise _http_error(
                500, "stored_result_invalid", "The stored job result is invalid."
            ) from exc
        if record is None:
            raise _http_error(404, "job_not_found", "Job not found.")
        if record.status is Status.FAILED:
            raise _http_error(
                409,
                record.error_code or "job_failed",
                record.error_message or SAFE_PROCESSING_ERROR,
            )
        if record.status is not Status.COMPLETED or record.result is None:
            raise _http_error(409, "job_not_ready", "The result is not ready.")
        warnings: list[ValidationWarning] = []
        if record.validation_json:
            try:
                warnings = [
                    ValidationWarning.model_validate(item)
                    for item in json.loads(record.validation_json)
                ]
            except (TypeError, ValueError, json.JSONDecodeError, ValidationError) as exc:
                raise _http_error(
                    500, "stored_result_invalid", "The stored job result is invalid."
                ) from exc
        return JobResultDetails(
            job_id=record.id,
            workflow_id=record.workflow_id,
            schema_version=record.schema_version,
            review_status=record.review_status,
            ai_result=record.result,
            reviewed_result=record.reviewed_result,
            effective_result=record.reviewed_result or record.result,
            validation_warnings=warnings,
        )

    @application.put("/jobs/{job_id}/review", response_model=JobStatusResponse)
    async def review_job(job_id: str, request: ReviewRequest) -> JobStatusResponse:
        try:
            record = job_repository.get(job_id)
        except CorruptJobResultError as exc:
            raise _http_error(
                500, "stored_result_invalid", "The stored job result is invalid."
            ) from exc
        if record is None:
            raise _http_error(404, "job_not_found", "Job not found.")
        workflow = get_workflow(record.workflow_id)
        if workflow is None or not workflow.review_supported:
            raise _http_error(422, "review_unsupported", "This workflow does not support review.")
        if record.status is not Status.COMPLETED or record.result is None:
            raise _http_error(409, "review_not_ready", "Only a completed job can be reviewed.")
        try:
            reviewed = workflow.validate_review(request.result)
            job_repository.review(job_id, reviewed)
        except JobStateError as exc:
            raise _http_error(
                409, "review_not_ready", "Only a completed job can be reviewed."
            ) from exc
        except (ValueError, TypeError, ValidationError) as exc:
            raise _http_error(
                422,
                "review_payload_invalid",
                "The reviewed result does not match the workflow schema.",
            ) from exc
        updated = job_repository.get(job_id)
        assert updated is not None
        return _job_status(updated)

    @application.get("/jobs/{job_id}/export/{export_format}")
    async def export_job(job_id: str, export_format: str) -> Response:
        try:
            record = job_repository.get(job_id)
        except CorruptJobResultError as exc:
            raise _http_error(
                500, "stored_result_invalid", "The stored job result is invalid."
            ) from exc
        if record is None:
            raise _http_error(404, "job_not_found", "Job not found.")
        if record.status is not Status.COMPLETED or record.result is None:
            raise _http_error(409, "job_not_ready", "The result is not ready.")
        result = record.reviewed_result or record.result
        if export_format == "json":
            content, media_type, suffix = (
                build_json(result, review_status=record.review_status.value),
                "application/json",
                "json",
            )
        elif export_format == "markdown" and record.workflow_id == "general_analysis":
            content, media_type, suffix = (
                build_general_markdown(result.model_dump()),
                "text/markdown; charset=utf-8",
                "md",
            )
        elif export_format == "docx" and record.workflow_id == "general_analysis":
            content, media_type, suffix = (
                build_general_docx(result.model_dump()),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "docx",
            )
        elif export_format == "pdf" and record.workflow_id == "general_analysis":
            try:
                content = build_general_pdf(result.model_dump())
            except ValueError as exc:
                raise _http_error(422, "export_not_supported", str(exc)) from exc
            media_type, suffix = "application/pdf", "pdf"
        elif export_format == "invoice_csv" and record.workflow_id == "invoice_extraction":
            content, media_type, suffix = (
                build_invoice_summary_csv(result, review_status=record.review_status.value),
                "text/csv; charset=utf-8",
                "csv",
            )
        elif export_format == "line_items_csv" and record.workflow_id == "invoice_extraction":
            content, media_type, suffix = (
                build_invoice_line_items_csv(result),
                "text/csv; charset=utf-8",
                "csv",
            )
        elif export_format == "csv" and isinstance(result, ProfileExtractionResult):
            content, media_type, suffix = (
                build_profile_csv(result, review_status=record.review_status.value),
                "text/csv; charset=utf-8",
                "csv",
            )
        else:
            raise _http_error(
                422, "export_not_supported", "This export is not available for the workflow."
            )
        filename = _safe_download_stem(record.filename)
        return Response(
            content=content,
            media_type=media_type,
            headers={
                "Content-Disposition": f'attachment; filename="{filename}-{export_format}.{suffix}"'
            },
        )

    return application


app = create_app()
