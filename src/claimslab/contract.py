"""What the workflow sends the agent, what the agent returns, and the queue message."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class Source(BaseModel):
    """One immutable upload. The ETag changes whenever the blob's content changes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    account_url: str = Field(pattern=r"^https://[^/]+$")
    container: str = Field(min_length=3)
    name: str = Field(min_length=1)
    etag: str = Field(min_length=1)


class WorkItem(BaseModel):
    """Dispatcher to worker. Identity only, never claim content."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    job_id: str = Field(min_length=1)
    correlation_id: str = Field(min_length=1)
    dispatch_attempt: int = Field(ge=1)
    traceparent: str | None = Field(default=None, max_length=55)


class AgentRequest(BaseModel):
    """Identity and location only, never claim content."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    job_id: str = Field(min_length=1)
    correlation_id: str = Field(min_length=1)
    source: Source
    review_limit: Decimal
    fault: str | None = None


class PolicyRule(BaseModel):
    rule: str
    passed: bool
    detail: str


class ToolEvidence(BaseModel):
    """Written by the tool code when a tool runs. The workflow recomputes both hashes."""

    tool: str
    claim_sha256: str
    result_sha256: str


class Findings(BaseModel):
    """The only part the model writes."""

    summary: str = Field(min_length=1, max_length=600, description="Two or three plain sentences")
    investigation_items: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        max_length=8, description="What a person should check; empty if there is nothing"
    )


class AgentReply(BaseModel):
    status: Literal["ok", "error"]
    error_code: str | None = None
    claim_id: str | None = None
    findings: Findings | None = None
    tool_evidence: list[ToolEvidence] = []
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    trace_id: str | None = None
