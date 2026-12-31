"""Read, ask the agent, check. Shared by the worker and the Durable activities."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from claimslab import faults, telemetry
from claimslab.blobs import BlobReader
from claimslab.contract import AgentReply, AgentRequest, Source
from claimslab.models import Claim
from claimslab.store import Job
from claimslab.verify import AgentError, build_result


class ClaimAgent(Protocol):
    def analyze(self, request: AgentRequest) -> AgentReply: ...


@dataclass(frozen=True)
class Outcome:
    result: dict[str, Any] | None
    error_code: str | None
    agent_ms: int


class Analyzer:
    def __init__(
        self, blobs: BlobReader, agent: ClaimAgent, limit: Decimal,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:  # fmt: skip
        self._blobs, self._agent, self.limit, self._sleep = blobs, agent, limit, sleep

    def load(self, job: Job, *, first: bool = True) -> tuple[Claim, bytes]:
        """`first` is False when a later step of the same job reads the claim again."""
        source = Source(**job["source"])
        with telemetry.span("load_claim", job):
            body = self._blobs.read(source)
            if first and faults.fault_for(source.name) == faults.WORKER_DELAY:
                self._sleep(faults.DELAY_SECONDS)
        return Claim.model_validate_json(body), body

    def ask(self, job: Job, claim: Claim, body: bytes, attempt: int) -> Outcome:
        """Never raises for a bad answer, so the time it took is always counted."""
        source = Source(**job["source"])
        fault = faults.fault_for(source.name)
        # A replay stands for "the cause was fixed", so it runs without the injected failure.
        if job.get("replay_of") or (fault == faults.AGENT_FAILURE and attempt > 1):
            fault = None
        request = AgentRequest(
            job_id=job["job_id"], correlation_id=job["correlation_id"], source=source,
            review_limit=self.limit,
            fault=fault if fault in (faults.AGENT_DELAY, faults.AGENT_FAILURE, faults.AGENT_OUTAGE)
            else None,
        )  # fmt: skip
        telemetry.emit("agent_started", job, attempt=attempt)
        begin, result, code = time.monotonic(), None, None
        reply: AgentReply | None = None
        with telemetry.span("invoke_agent", job):
            try:
                reply = self._agent.analyze(request)
                result = build_result(claim, body, self.limit, reply)
            except AgentError as error:
                code = str(error)
        elapsed = round((time.monotonic() - begin) * 1000)
        telemetry.emit(
            "agent_finished", job, attempt=attempt, duration_ms=elapsed,
            outcome="ok" if result else "failed", reason=code,
            model=reply.model if reply else None,
            input_tokens=reply.input_tokens if reply else None,
            output_tokens=reply.output_tokens if reply else None,
            agent_trace_id=reply.trace_id if reply else None,
            unsupported_figures=result["unsupported_figures"] if result else None,
        )  # fmt: skip
        return Outcome(result, code, elapsed)
