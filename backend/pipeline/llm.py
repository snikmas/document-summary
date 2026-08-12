import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from backend.config import Settings, get_settings
from backend.models import DocumentSummary, ProcessingMetadata

log = logging.getLogger("pipeline.llm")

SYSTEM_PROMPT = """You summarize documents. Return exactly one JSON object with:
summary, key_points, people_or_organizations, dates, action_items, and language.
Use empty arrays when a category is not present. Use the document's language.
Return only the requested fields."""


class ProviderError(RuntimeError):
    """Client-safe provider failure with a stable machine-readable code."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class ProviderOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1)
    key_points: list[str] = Field(min_length=1, max_length=10)
    language: str = Field(min_length=1)
    people_or_organizations: list[str] = Field(default_factory=list, max_length=20)
    dates: list[str] = Field(default_factory=list, max_length=20)
    action_items: list[str] = Field(default_factory=list, max_length=20)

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


@dataclass(frozen=True)
class StructuredGenerationRequest:
    """Provider-neutral request used by workflow-specific structured extraction."""

    workflow_id: str
    system_prompt: str
    source_text: str
    schema: dict[str, Any]
    model: str
    max_retries: int


@dataclass(frozen=True)
class StructuredGenerationResponse:
    payload: dict[str, Any]
    routed_model: str | None
    processing_time_ms: int


class StructuredProvider(Protocol):
    def generate_structured(
        self, request: StructuredGenerationRequest
    ) -> StructuredGenerationResponse: ...


class SummaryProvider(Protocol):
    def summarize(
        self,
        text: str,
        *,
        source_word_count: int | None = None,
        input_format: str = "unknown",
        chunk_count: int = 1,
    ) -> DocumentSummary: ...


def count_words(text: str) -> int:
    """Return a provider-independent Unicode word count."""

    return len(re.findall(r"\w+(?:['’\-]\w+)*", text, flags=re.UNICODE))


def _require_source(text: str) -> str:
    normalized = " ".join(text.split())
    if not normalized:
        raise ValueError("Cannot summarize empty text")
    return normalized


def _detect_language(text: str) -> str:
    if re.search(r"[\u4e00-\u9fff]", text):
        return "Chinese"
    if re.search(r"[\u0400-\u04ff]", text):
        return "Russian"
    return "English"


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?。！？])\s+", text)
    return [part.strip() for part in parts if part.strip()]


class DemoProvider:
    """A deterministic, local provider for portfolio demos and tests."""

    model_name = "deterministic-extractive-v1"

    def summarize(
        self,
        text: str,
        *,
        source_word_count: int | None = None,
        input_format: str = "unknown",
        chunk_count: int = 1,
    ) -> DocumentSummary:
        normalized = _require_source(text)
        sentences = _sentences(normalized) or [normalized]
        selected = sentences[:3]
        summary = " ".join(selected[:2])[:800].strip()
        key_points = [sentence[:300].strip() for sentence in selected if sentence.strip()]
        entities = re.findall(r"\b[A-Z][\w&.-]*(?:\s+[A-Z][\w&.-]*){0,3}\b", normalized)
        dates = re.findall(
            r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\b",
            normalized,
        )
        action_items = [
            sentence
            for sentence in sentences
            if re.search(r"\b(?:should|must|recommend|todo|action)\b", sentence, re.I)
        ][:10]

        return DocumentSummary(
            summary=summary,
            key_points=key_points,
            language=_detect_language(normalized),
            word_count=source_word_count or count_words(normalized),
            people_or_organizations=list(dict.fromkeys(entities))[:20],
            dates=list(dict.fromkeys(dates))[:20],
            action_items=action_items,
            metadata=ProcessingMetadata(
                mode="demo",
                provider="local",
                requested_model=self.model_name,
                routed_model=self.model_name,
                input_format=input_format,
                chunk_count=chunk_count,
                # Demo output is a reproducible fixture, so wall-clock timing is
                # intentionally reserved for live providers.
                processing_time_ms=0,
            ),
        )


def _extract_json_object(content: str) -> dict[str, Any]:
    content = content.strip()
    if content.startswith("```"):
        first_newline = content.find("\n")
        closing_fence = content.rfind("```")
        if first_newline != -1 and closing_fence > first_newline:
            content = content[first_newline + 1 : closing_fence].strip()

    object_start = content.find("{")
    if object_start == -1:
        raise ValueError("response does not contain a JSON object")
    value, _ = json.JSONDecoder().raw_decode(content[object_start:])
    if not isinstance(value, dict):
        raise ValueError("response JSON must be an object")
    return value


class OpenRouterProvider:
    """An OpenAI-compatible structured provider, configured for OpenRouter by default."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        provider_name: str = "openrouter",
        api_key: Any = None,
        base_url: str | None = None,
        model_name: str | None = None,
    ) -> None:
        api_key = api_key or settings.openrouter_api_key
        if api_key is None:
            raise ProviderError(
                "provider_not_configured",
                f"{provider_name.title()} requires a configured API key.",
            )
        self.settings = settings
        self.transport = transport
        self.provider_name = provider_name
        self.api_key = api_key
        self.base_url = (base_url or str(settings.openrouter_base_url)).rstrip("/")
        self.model_name = model_name or settings.openrouter_model

    def summarize(
        self,
        text: str,
        *,
        source_word_count: int | None = None,
        input_format: str = "unknown",
        chunk_count: int = 1,
    ) -> DocumentSummary:
        started = time.monotonic()
        normalized = _require_source(text)
        word_count = source_word_count or count_words(normalized)
        attempts = self.settings.openrouter_max_retries + 1

        for attempt in range(attempts):
            try:
                data = self._request(normalized)
                output, routed_model = self._parse_response(data)
                return DocumentSummary(
                    **output.model_dump(),
                    word_count=word_count,
                    metadata=ProcessingMetadata(
                        mode=self.provider_name,
                        provider=self.provider_name,
                        requested_model=self.model_name,
                        routed_model=routed_model,
                        input_format=input_format,
                        chunk_count=chunk_count,
                        processing_time_ms=max(0, round((time.monotonic() - started) * 1_000)),
                    ),
                )
            except ProviderError as exc:
                if not exc.retryable or attempt == attempts - 1:
                    raise

        raise AssertionError("provider retry loop exited unexpectedly")

    def generate_json(
        self,
        text: str,
        *,
        system_prompt: str,
        schema: dict[str, Any],
        workflow_id: str = "general_analysis",
    ) -> tuple[dict[str, Any], str | None, int]:
        """Generate a workflow-specific JSON object through the same transport."""

        response = self.generate_structured(
            StructuredGenerationRequest(
                workflow_id=workflow_id,
                system_prompt=system_prompt,
                source_text=text,
                schema=schema,
                model=self.model_name,
                max_retries=self.settings.openrouter_max_retries,
            )
        )
        return response.payload, response.routed_model, response.processing_time_ms

    def generate_structured(
        self, request: StructuredGenerationRequest
    ) -> StructuredGenerationResponse:
        """Execute one bounded provider-neutral structured generation request."""

        started = time.monotonic()
        attempts = request.max_retries + 1
        for attempt in range(attempts):
            try:
                data = self._request(
                    _require_source(request.source_text),
                    system_prompt=f"Workflow: {request.workflow_id}\n{request.system_prompt}",
                    schema=request.schema,
                )
                content = data["choices"][0]["message"]["content"]
                if not isinstance(content, str) or not content.strip():
                    raise ValueError("empty response content")
                payload = _extract_json_object(content)
                routed_model = data.get("model")
                if routed_model is not None and not isinstance(routed_model, str):
                    raise ValueError("invalid routed model")
                elapsed = max(0, round((time.monotonic() - started) * 1_000))
                return StructuredGenerationResponse(payload, routed_model, elapsed)
            except (
                ProviderError,
                KeyError,
                IndexError,
                TypeError,
                ValueError,
                ValidationError,
            ) as exc:
                error = (
                    exc
                    if isinstance(exc, ProviderError)
                    else ProviderError(
                        "provider_malformed_response",
                        "The AI service returned an invalid structured result.",
                        retryable=True,
                    )
                )
                if not error.retryable or attempt == attempts - 1:
                    raise error from exc
        raise AssertionError("structured provider retry loop exited unexpectedly")

    def _request(
        self,
        text: str,
        *,
        system_prompt: str = SYSTEM_PROMPT,
        schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            with httpx.Client(
                timeout=self.settings.openrouter_timeout_seconds,
                transport=self.transport,
            ) as client:
                response = client.post(
                    f"{self.base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.api_key.get_secret_value()}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": self.model_name,
                        "messages": [
                            {
                                "role": "system",
                                "content": (
                                    system_prompt
                                    + (
                                        "\nJSON schema:\n" + json.dumps(schema, ensure_ascii=True)
                                        if schema is not None
                                        else ""
                                    )
                                ),
                            },
                            {"role": "user", "content": text},
                        ],
                        "response_format": {"type": "json_object"},
                    },
                )
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "provider_timeout",
                "The AI service timed out. Please try again.",
                retryable=True,
            ) from exc
        except httpx.TransportError as exc:
            raise ProviderError(
                "provider_unavailable",
                "The AI service could not be reached. Please try again.",
                retryable=True,
            ) from exc

        if response.status_code == 401:
            raise ProviderError(
                "provider_authentication",
                f"{self.provider_name.title()} authentication failed. Check its API key.",
            )
        if response.status_code in {402, 429}:
            raise ProviderError(
                "provider_rate_limited",
                f"{self.provider_name.title()} has no available quota or is rate limited.",
            )
        if response.status_code >= 500:
            raise ProviderError(
                "provider_unavailable",
                "The AI service is temporarily unavailable. Please try again later.",
                retryable=True,
            )
        if response.status_code >= 400:
            raise ProviderError(
                "provider_request_rejected",
                "The AI service rejected the summarization request.",
            )

        try:
            value = response.json()
        except json.JSONDecodeError as exc:
            raise ProviderError(
                "provider_malformed_response",
                "The AI service returned an invalid response.",
                retryable=True,
            ) from exc
        if not isinstance(value, dict):
            raise ProviderError(
                "provider_malformed_response",
                "The AI service returned an invalid response.",
                retryable=True,
            )
        return value

    def _parse_response(self, data: dict[str, Any]) -> tuple[ProviderOutput, str | None]:
        try:
            content = data["choices"][0]["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError("empty response content")
            output = ProviderOutput.model_validate(_extract_json_object(content))
            routed_model = data.get("model")
            if routed_model is not None and not isinstance(routed_model, str):
                raise ValueError("invalid routed model")
            return output, routed_model
        except (KeyError, IndexError, TypeError, ValueError, ValidationError) as exc:
            raise ProviderError(
                "provider_malformed_response",
                "The AI service returned an invalid structured summary.",
                retryable=True,
            ) from exc


def build_provider(
    settings: Settings | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    provider_name: str | None = None,
    model_name: str | None = None,
) -> SummaryProvider:
    settings = settings or get_settings()
    selected = provider_name or settings.resolved_summary_mode
    if selected == "demo":
        return DemoProvider()
    configuration = {
        "openrouter": (
            settings.openrouter_api_key,
            str(settings.openrouter_base_url),
            settings.openrouter_model,
        ),
        "deepseek": (
            settings.deepseek_api_key,
            str(settings.deepseek_base_url),
            settings.deepseek_model,
        ),
        "openai": (
            settings.openai_api_key,
            str(settings.openai_base_url),
            settings.openai_model,
        ),
    }
    if selected not in configuration:
        raise ProviderError("provider_not_configured", "The selected provider is not supported.")
    key, base_url, default_model = configuration[selected]
    return OpenRouterProvider(
        settings,
        transport=transport,
        provider_name=selected,
        api_key=key,
        base_url=base_url,
        model_name=model_name or default_model,
    )


def call_llm(
    text: str,
    *,
    provider: SummaryProvider | None = None,
    source_word_count: int | None = None,
    input_format: str = "unknown",
    chunk_count: int = 1,
) -> DocumentSummary:
    """Compatibility entrypoint backed by the selected provider."""

    provider = provider or build_provider()
    return provider.summarize(
        text,
        source_word_count=source_word_count,
        input_format=input_format,
        chunk_count=chunk_count,
    )


def get_summary_from_llm(
    text_chunks: list[str],
    *,
    provider: SummaryProvider | None = None,
    input_format: str = "unknown",
) -> DocumentSummary:
    """Summarize chunks without trusting model-generated counts or metadata."""

    if not text_chunks or any(not chunk.strip() for chunk in text_chunks):
        raise ValueError("At least one non-empty text chunk is required")

    provider = provider or build_provider()
    source_word_count = count_words("\n\n".join(text_chunks))
    chunk_count = len(text_chunks)
    if chunk_count == 1:
        return call_llm(
            text_chunks[0],
            provider=provider,
            source_word_count=source_word_count,
            input_format=input_format,
            chunk_count=1,
        )

    partials = [
        call_llm(
            chunk,
            provider=provider,
            source_word_count=count_words(chunk),
            input_format=input_format,
        )
        for chunk in text_chunks
    ]
    compact_merge_input = "\n".join(
        f"Summary: {partial.summary}\nKey points: {'; '.join(partial.key_points)}"
        for partial in partials
    )
    return call_llm(
        compact_merge_input,
        provider=provider,
        source_word_count=source_word_count,
        input_format=input_format,
        chunk_count=chunk_count,
    )
