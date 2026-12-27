"""The contracts shared by the harness, API, UIs and eval runner."""

from typing import Any, Literal

from pydantic import BaseModel


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class Citation(BaseModel):
    page: str  # printed page label, not the PDF page index
    section: str | None = None
    snippet: str


class QueryResult(BaseModel):
    sql: str
    columns: list[str]
    rows: list[list[Any]]
    row_count: int  # rows returned, after the cap
    truncated: bool  # hit the row cap


class ValidationReport(BaseModel):
    passed: bool
    checks: dict[str, bool]
    error: str | None


class Answer(BaseModel):
    text: str  # plain-English answer or clarifying question
    kind: Literal["answer", "clarify", "refuse"]
    result: QueryResult | None
    validation: ValidationReport | None
    explanation: str | None
    citations: list[Citation] = []
    retries: int
    trace_id: str | None
