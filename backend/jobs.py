import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from pydantic import BaseModel, ValidationError

from backend.config import ReviewStatus, Status
from backend.models import (
    DocumentSummary,
    InvoiceResult,
    ProfileExtractionResult,
    StructuredResult,
)

SCHEMA_VERSION = 2


class JobStateError(RuntimeError):
    """Raised when a caller attempts an invalid lifecycle transition."""


class CorruptJobResultError(RuntimeError):
    """Raised when a persisted result no longer matches the trusted result schema."""


@dataclass(frozen=True)
class JobRecord:
    id: str
    filename: str
    input_format: str
    byte_size: int
    status: Status
    created_at: datetime
    updated_at: datetime
    error_code: str | None
    error_message: str | None
    result: StructuredResult | None
    mode: str
    provider: str | None
    requested_model: str | None
    routed_model: str | None
    workflow_id: str
    schema_version: str
    review_status: ReviewStatus
    reviewed_result: StructuredResult | None
    validation_json: str | None
    reviewed_at: datetime | None


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _parse_database_url(database_url: str) -> str:
    prefix = "sqlite:///"
    if not database_url.startswith(prefix):
        raise ValueError("Only sqlite:/// database URLs are supported")
    path = database_url.removeprefix(prefix)
    if not path:
        raise ValueError("SQLite database path must not be empty")
    if path == ":memory:":
        raise ValueError("In-memory SQLite is not supported; use a file-backed database")
    return path


class JobRepository:
    """Small SQLite repository that owns all job lifecycle transitions."""

    def __init__(self, database_url: str) -> None:
        self.database_path = _parse_database_url(database_url)
        self._write_lock = Lock()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    def initialize(self) -> None:
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    input_format TEXT NOT NULL,
                    byte_size INTEGER NOT NULL CHECK (byte_size > 0),
                    status TEXT NOT NULL CHECK (
                        status IN ('pending', 'processing', 'done', 'failed')
                    ),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    error_code TEXT,
                    error_message TEXT,
                    result_json TEXT,
                    mode TEXT NOT NULL,
                    provider TEXT,
                    requested_model TEXT,
                    routed_model TEXT
                )
                """
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                )
                """
            )
            applied_versions = {
                int(row[0]) for row in connection.execute("SELECT version FROM schema_migrations")
            }
            if 1 not in applied_versions:
                connection.execute(
                    "INSERT OR IGNORE INTO schema_migrations"
                    "(version, name, applied_at) VALUES (?, ?, ?)",
                    (1, "initial_jobs_table", _utc_now()),
                )
            existing = {row[1] for row in connection.execute("PRAGMA table_info(jobs)")}
            additions = {
                "workflow_id": "TEXT NOT NULL DEFAULT 'general_analysis'",
                "schema_version": "TEXT NOT NULL DEFAULT '1'",
                "review_status": "TEXT NOT NULL DEFAULT 'unreviewed'",
                "ai_result_json": "TEXT",
                "reviewed_result_json": "TEXT",
                "validation_json": "TEXT",
                "reviewed_at": "TEXT",
            }
            for name, definition in additions.items():
                if name not in existing:
                    try:
                        connection.execute(f"ALTER TABLE jobs ADD COLUMN {name} {definition}")
                    except sqlite3.OperationalError as exc:
                        # Another repository instance may have applied this
                        # additive migration between our PRAGMA read and the
                        # ALTER statement. Treat that race as success.
                        if "duplicate column name" not in str(exc).lower():
                            raise
            connection.execute(
                "UPDATE jobs SET ai_result_json = result_json WHERE ai_result_json IS NULL"
            )
            if 2 not in applied_versions:
                connection.execute(
                    "INSERT OR IGNORE INTO schema_migrations"
                    "(version, name, applied_at) VALUES (?, ?, ?)",
                    (2, "workflow_review_provenance", _utc_now()),
                )
            connection.execute(
                "INSERT INTO schema_meta(key, value) VALUES('jobs', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(SCHEMA_VERSION),),
            )

    def healthcheck(self) -> None:
        with self._connect() as connection:
            connection.execute("SELECT 1").fetchone()

    def create(
        self,
        *,
        filename: str,
        input_format: str,
        byte_size: int,
        mode: str,
        requested_model: str,
        workflow_id: str = "general_analysis",
        schema_version: str = "1",
    ) -> JobRecord:
        job_id = str(uuid.uuid4())
        now = _utc_now()
        with self._write_lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO jobs (
                    id, filename, input_format, byte_size, status, created_at, updated_at,
                    mode, requested_model, workflow_id, schema_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    filename,
                    input_format,
                    byte_size,
                    Status.PENDING.value,
                    now,
                    now,
                    mode,
                    requested_model,
                    workflow_id,
                    schema_version,
                ),
            )
        record = self.get(job_id)
        assert record is not None
        return record

    def get(self, job_id: str) -> JobRecord | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._to_record(row) if row is not None else None

    def count(self) -> int:
        with self._connect() as connection:
            row = connection.execute("SELECT COUNT(*) AS total FROM jobs").fetchone()
        assert row is not None
        return int(row["total"])

    def mark_processing(self, job_id: str) -> JobRecord:
        return self._transition(
            job_id,
            expected=Status.PENDING,
            target=Status.PROCESSING,
        )

    def complete(
        self, job_id: str, result: BaseModel, *, validation_json: str | None = None
    ) -> JobRecord:
        metadata = result.metadata
        workflow_id = getattr(result, "workflow_id", "general_analysis")
        schema_version = getattr(result, "schema_version", "1")
        return self._transition(
            job_id,
            expected=Status.PROCESSING,
            target=Status.COMPLETED,
            result_json=result.model_dump_json(),
            ai_result_json=result.model_dump_json(),
            provider=metadata.provider,
            requested_model=metadata.requested_model,
            routed_model=metadata.routed_model,
            workflow_id=workflow_id,
            schema_version=schema_version,
            validation_json=validation_json,
        )

    def fail(self, job_id: str, *, code: str, message: str) -> JobRecord:
        with self._write_lock, self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE jobs
                SET status = ?, updated_at = ?, error_code = ?, error_message = ?,
                    result_json = NULL
                WHERE id = ? AND status IN (?, ?)
                """,
                (
                    Status.FAILED.value,
                    _utc_now(),
                    code,
                    message,
                    job_id,
                    Status.PENDING.value,
                    Status.PROCESSING.value,
                ),
            )
            if cursor.rowcount != 1:
                raise JobStateError(f"Job {job_id} cannot transition to failed")
        record = self.get(job_id)
        assert record is not None
        return record

    def resolve_interrupted(self) -> int:
        """Fail processing jobs left behind by a previous application process."""

        with self._write_lock, self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE jobs
                SET status = ?, updated_at = ?, error_code = ?, error_message = ?,
                    result_json = NULL
                WHERE status = ?
                """,
                (
                    Status.FAILED.value,
                    _utc_now(),
                    "processing_interrupted",
                    "Processing was interrupted by an application restart. Please upload again.",
                    Status.PROCESSING.value,
                ),
            )
            return cursor.rowcount

    def delete_finished_before(self, cutoff: datetime) -> int:
        """Provide an explicit local retention cleanup operation."""

        with self._write_lock, self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM jobs WHERE status IN (?, ?) AND updated_at < ?",
                (
                    Status.COMPLETED.value,
                    Status.FAILED.value,
                    cutoff.astimezone(UTC).isoformat(),
                ),
            )
            return cursor.rowcount

    def list(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        workflow_id: str | None = None,
        status: Status | None = None,
        review_status: ReviewStatus | None = None,
    ) -> tuple[list[JobRecord], int]:
        bounded_limit = min(max(limit, 1), 100)
        bounded_offset = max(offset, 0)
        where: list[str] = []
        parameters: list[str | int] = []
        if workflow_id:
            where.append("workflow_id = ?")
            parameters.append(workflow_id)
        if status is not None:
            where.append("status = ?")
            parameters.append(status.value)
        if review_status is not None:
            where.append("review_status = ?")
            parameters.append(review_status.value)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM jobs {clause} ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (*parameters, bounded_limit, bounded_offset),
            ).fetchall()
            total = connection.execute(
                f"SELECT COUNT(*) FROM jobs {clause}", parameters
            ).fetchone()[0]
        return [self._to_record(row) for row in rows], int(total)

    def review(self, job_id: str, result: BaseModel) -> JobRecord:
        payload = result.model_dump_json()
        with self._write_lock, self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE jobs
                SET reviewed_result_json = ?, review_status = ?, reviewed_at = ?, updated_at = ?
                WHERE id = ? AND status = ?
                """,
                (
                    payload,
                    ReviewStatus.REVIEWED.value,
                    _utc_now(),
                    _utc_now(),
                    job_id,
                    Status.COMPLETED.value,
                ),
            )
            if cursor.rowcount != 1:
                raise JobStateError(f"Job {job_id} is not ready for review")
        record = self.get(job_id)
        assert record is not None
        return record

    def _transition(
        self,
        job_id: str,
        *,
        expected: Status,
        target: Status,
        result_json: str | None = None,
        ai_result_json: str | None = None,
        provider: str | None = None,
        requested_model: str | None = None,
        routed_model: str | None = None,
        workflow_id: str | None = None,
        schema_version: str | None = None,
        validation_json: str | None = None,
    ) -> JobRecord:
        with self._write_lock, self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE jobs
                SET status = ?, updated_at = ?, error_code = NULL, error_message = NULL,
                    result_json = ?, ai_result_json = COALESCE(?, ai_result_json),
                    provider = COALESCE(?, provider),
                    requested_model = COALESCE(?, requested_model), routed_model = ?,
                    workflow_id = COALESCE(?, workflow_id),
                    schema_version = COALESCE(?, schema_version),
                    validation_json = ?
                WHERE id = ? AND status = ?
                """,
                (
                    target.value,
                    _utc_now(),
                    result_json,
                    ai_result_json,
                    provider,
                    requested_model,
                    routed_model,
                    workflow_id,
                    schema_version,
                    validation_json,
                    job_id,
                    expected.value,
                ),
            )
            if cursor.rowcount != 1:
                raise JobStateError(
                    f"Job {job_id} cannot transition from {expected.value} to {target.value}"
                )
        record = self.get(job_id)
        assert record is not None
        return record

    @staticmethod
    def _to_record(row: sqlite3.Row) -> JobRecord:
        try:
            workflow_id = row["workflow_id"] or "general_analysis"
            if workflow_id == "invoice_extraction":
                result_model: Any = InvoiceResult
            elif workflow_id == "general_analysis":
                result_model = DocumentSummary
            else:
                result_model = ProfileExtractionResult

            def parse_payload(payload: str | None) -> StructuredResult | None:
                if payload is None:
                    return None
                return result_model.model_validate(json.loads(payload))

            # Parse both provenance columns. During the compatibility window the
            # legacy result_json remains the selected AI result, but a damaged
            # duplicate ai_result_json must still be detected rather than hidden.
            ai_result = parse_payload(row["ai_result_json"])
            legacy_result = parse_payload(row["result_json"])
            result = legacy_result or ai_result
            reviewed = parse_payload(row["reviewed_result_json"])
        except (json.JSONDecodeError, TypeError, ValidationError) as exc:
            raise CorruptJobResultError("The stored job result is invalid") from exc
        return JobRecord(
            id=row["id"],
            filename=row["filename"],
            input_format=row["input_format"],
            byte_size=row["byte_size"],
            status=Status(row["status"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            error_code=row["error_code"],
            error_message=row["error_message"],
            result=result,
            mode=row["mode"],
            provider=row["provider"],
            requested_model=row["requested_model"],
            routed_model=row["routed_model"],
            workflow_id=workflow_id,
            schema_version=row["schema_version"] or "1",
            review_status=ReviewStatus(row["review_status"] or ReviewStatus.UNREVIEWED.value),
            reviewed_result=reviewed,
            validation_json=row["validation_json"],
            reviewed_at=(
                datetime.fromisoformat(row["reviewed_at"]) if row["reviewed_at"] else None
            ),
        )
