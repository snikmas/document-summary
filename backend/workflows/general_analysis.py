from backend.models import DocumentSummary
from backend.pipeline.llm import get_summary_from_llm


def process(chunks: list[str], *, provider, input_format: str) -> DocumentSummary:
    return get_summary_from_llm(chunks, provider=provider, input_format=input_format)


def validate(result: DocumentSummary) -> DocumentSummary:
    return result
