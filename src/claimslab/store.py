"""Job documents in Cosmos DB.

One document per job, holding its state, its complete history and its result. A change replaces
the document only if its ETag is still the one that was read, so state and history can't disagree
and two workers can't both win.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from azure.core import MatchConditions
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError,
    CosmosResourceExistsError,
    CosmosResourceNotFoundError,
)

from claimslab import telemetry
from claimslab.lifecycle import TERMINAL, Status, breakdown, check

Job = dict[str, Any]
MAX_HISTORY = 200


def utc_now() -> datetime:
    return datetime.now(UTC)


class Conflict(Exception):
    """Someone else changed the job first. The message is always a static code."""


class JobStore:
    def __init__(
        self, container: Any, component: str, now: Callable[[], datetime] = utc_now
    ) -> None:
        self._container = container
        self._component = component
        self.now = now

    def create(self, job_id: str, status: Status, reason: str | None, **fields: Any) -> bool:
        """False if the job already exists: the same upload was delivered again."""
        at = self.now().isoformat()
        job: Job = {
            "id": job_id, "job_id": job_id, "correlation_id": job_id, "status": status.value,
            "created_at": at, "updated_at": at, "worker_attempts": 0, "dispatch_attempts": 0,
            "agent_ms_total": 0, "history": [], **fields,
        }  # fmt: skip
        self._record(job, None, status, at, reason)
        try:
            self._container.create_item(job)
        except CosmosResourceExistsError:
            return False
        self._announce(job)
        return True

    def get(self, job_id: str) -> Job | None:
        try:
            return dict(self._container.read_item(job_id, partition_key=job_id))
        except CosmosResourceNotFoundError:
            return None

    def unfinished(self) -> list[Job]:
        """Jobs that are not in a final state, oldest first."""
        return [
            dict(j)
            for j in self._container.query_items(
                "SELECT * FROM c WHERE ARRAY_CONTAINS(@states, c.status) ORDER BY c.created_at",
                parameters=[
                    {"name": "@states", "value": [s.value for s in Status if s not in TERMINAL]}
                ],
                enable_cross_partition_query=True,
            )
        ]

    def move(
        self,
        job: Job,
        target: Status,
        *,
        reason: str | None = None,
        lease_seconds: int | None = None,
        **fields: Any,
    ) -> Job:
        """Change state if nobody changed the job since it was read, or raise Conflict."""
        source = Status(job["status"])
        check(source, target)
        changed = {**job, **fields, "history": list(job["history"])}
        at = self.now()
        changed["status"], changed["updated_at"] = target.value, at.isoformat()
        changed["lease_token"] = str(uuid.uuid4()) if lease_seconds else None
        changed["lease_until"] = (
            (at + timedelta(seconds=lease_seconds)).isoformat() if lease_seconds else None
        )
        self._record(changed, source, target, at.isoformat(), reason)
        saved = self.save(changed)
        self._announce(saved)
        return saved

    def save(self, job: Job) -> Job:
        """Save fields without a state change, under the same condition."""
        try:
            return dict(
                self._container.replace_item(
                    job["id"], job, etag=job["_etag"], match_condition=MatchConditions.IfNotModified
                )
            )
        except CosmosAccessConditionFailedError as error:
            raise Conflict("changed_by_someone_else") from error

    def lease_expired(self, job: Job) -> bool:
        until = job.get("lease_until")
        return until is None or self.now() >= datetime.fromisoformat(until)

    def _record(
        self, job: Job, source: Status | None, target: Status, at: str, reason: str | None
    ) -> None:
        if len(job["history"]) >= MAX_HISTORY:
            raise Conflict("history_full")
        entry = {
            "sequence": len(job["history"]) + 1, "at": at, "from": source, "to": target.value,
            "component": self._component, "reason": reason, "trace_id": telemetry.trace_id(),
        }  # fmt: skip
        job["history"].append(entry)

    def _announce(self, job: Job) -> None:
        """Dashboards count jobs from these events: the highest sequence is the current state."""
        last = job["history"][-1]
        status = Status(job["status"])
        details: dict[str, Any] = {
            "stage": last["to"], "previous_stage": last["from"], "sequence": last["sequence"],
            "reason": last["reason"], "outcome": "ok",
        }  # fmt: skip
        if status in TERMINAL:
            details["outcome"] = status.lower()
            details |= breakdown(job)
            details["worker_attempts"] = job["worker_attempts"]
        telemetry.emit("job_transition", job, **details)
