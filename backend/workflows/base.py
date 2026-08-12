from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from backend.models import ProcessingMetadata, StructuredResult


@dataclass(frozen=True)
class ProfileFieldDefinition:
    key: str
    label: str
    description: str = ""
    kind: str = "text"
    required: bool = False
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class WorkflowDefinition:
    workflow_id: str
    name: str
    description: str
    supported_extensions: tuple[str, ...]
    schema_version: str
    renderer: str
    exports: tuple[str, ...]
    review_supported: bool
    result_model: type[BaseModel]
    processor: Callable[..., StructuredResult]
    business_validator: Callable[[StructuredResult], StructuredResult]
    task: str = "structured_extraction"
    profile_id: str | None = None
    fields: tuple[ProfileFieldDefinition, ...] = ()

    def process(self, chunks: list[str], *, provider: Any, input_format: str) -> StructuredResult:
        return self.processor(chunks, provider=provider, input_format=input_format)

    def validate_review(self, value: dict[str, Any]) -> StructuredResult:
        result = self.result_model.model_validate(value)
        return self.business_validator(result)


def metadata_for(result: StructuredResult) -> ProcessingMetadata:
    return result.metadata
