"""Job states, the only allowed transitions, and where the time of a job went."""

from datetime import datetime
from enum import StrEnum
from typing import Any


class Status(StrEnum):
    INGESTED = "INGESTED"
    REJECTED = "REJECTED"
    DISPATCHING = "DISPATCHING"
    QUEUED = "QUEUED"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


S = Status
TERMINAL = frozenset({S.REJECTED, S.COMPLETED, S.FAILED})

ALLOWED: dict[Status, frozenset[Status]] = {
    # Durable mode goes straight from INGESTED to PROCESSING.
    S.INGESTED: frozenset({S.DISPATCHING, S.PROCESSING, S.FAILED}),
    S.DISPATCHING: frozenset({S.QUEUED, S.INGESTED, S.PROCESSING, S.DISPATCHING, S.FAILED}),
    S.QUEUED: frozenset({S.PROCESSING, S.DISPATCHING, S.FAILED}),
    S.PROCESSING: frozenset({S.COMPLETED, S.FAILED, S.QUEUED, S.PROCESSING, S.DISPATCHING}),
    S.REJECTED: frozenset(),
    S.COMPLETED: frozenset(),
    S.FAILED: frozenset(),
}


class IllegalTransition(Exception):
    """A programming error: code asked for a change the lifecycle forbids."""


def check(source: Status, target: Status) -> None:
    if target not in ALLOWED[source]:
        raise IllegalTransition(f"{source} -> {target}")


# Time spent in a state belongs to one stage.
_STAGE = {
    S.INGESTED: "scheduler_wait_ms",
    S.DISPATCHING: "dispatch_ms",
    S.QUEUED: "queue_wait_ms",
    S.PROCESSING: "worker_ms",
}
STAGES = ("ingestion_ms", *_STAGE.values(), "agent_ms")


def _ms(start: str, end: str) -> int:
    return round(
        (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() * 1000
    )


def breakdown(job: dict[str, Any]) -> dict[str, int]:
    """Split upload-to-now into stages that add up exactly to `total_ms`.

    Every moment is counted once. Agent time is taken out of worker time, and repeated visits to a
    state, such as retries, are added to that state's stage.
    """
    history = job["history"]
    result = dict.fromkeys(STAGES, 0)
    result["ingestion_ms"] = max(0, _ms(job["uploaded_at"], history[0]["at"]))
    for current, following in zip(history, history[1:], strict=False):
        result[_STAGE[Status(current["to"])]] += _ms(current["at"], following["at"])
    agent = min(int(job.get("agent_ms_total", 0)), result["worker_ms"])
    result["agent_ms"] = agent
    result["worker_ms"] -= agent
    result["total_ms"] = sum(result[s] for s in STAGES)
    return result
