"""Durable mode: the workflow as deterministic code, and the activities that do the work.

The orchestrators below may only decide and wait. Clocks, random values, Azure calls and logging
belong in activities, because Durable Functions runs the orchestrator again from the top after every
step.
"""

import logging
from collections.abc import Callable, Generator
from datetime import datetime, timedelta
from typing import Any

from claimslab import telemetry
from claimslab.analysis import Analyzer
from claimslab.lifecycle import TERMINAL, Status
from claimslab.store import Conflict, Job, JobStore
from claimslab.verify import rules_summary

ORCHESTRATOR = "claim_workflow"
MAX_AGENT_ATTEMPTS = 3
RETRY_SECONDS = 10

# --- orchestrators: one function per workflow version ---


def _claim_v1(context: Any, job: dict[str, str]) -> Generator[Any, Any, str]:
    ready = yield context.call_activity("prepare_claim", job)
    if not ready["continue"]:
        return str(ready["status"])
    rules = yield context.call_activity("apply_rules", job)
    context.set_custom_status({"stage": "agent", "needs_review": rules["needs_review"]})
    spent, code = 0, "agent_error"
    for attempt in range(1, MAX_AGENT_ATTEMPTS + 1):
        try:
            answer = yield context.call_activity("invoke_agent", {**job, "attempt": attempt})
        except Exception:  # noqa: BLE001 - an activity's failure arrives as a plain Exception
            answer = {"ok": False, "code": "activity_failed", "agent_ms": 0}
        spent += answer["agent_ms"]
        if answer["ok"]:
            done = {**job, "result": answer["result"], "agent_ms": spent, "attempts": attempt}
            return str((yield context.call_activity("save_result", done)))
        code = answer["code"]
        if attempt < MAX_AGENT_ATTEMPTS:
            wait = timedelta(seconds=RETRY_SECONDS * 2 ** (attempt - 1))
            yield context.create_timer(context.current_utc_datetime + wait)
    failed = {**job, "code": code, "agent_ms": spent, "attempts": MAX_AGENT_ATTEMPTS}
    return str((yield context.call_activity("save_failure", failed)))


# An instance keeps the version it started with. To change the order or number of steps, add a
# function and a version here, and raise `defaultVersion` in host.json. Remove an old entry only
# when no instance of that version is running.
WORKFLOWS: dict[str, Callable[[Any, dict[str, str]], Generator[Any, Any, str]]] = {
    "1.0": _claim_v1,
}


def orchestrate(context: Any) -> Generator[Any, Any, str]:
    version = context.version or "1.0"
    if version not in WORKFLOWS:
        raise ValueError("unknown_workflow_version")
    return (yield from WORKFLOWS[version](context, context.get_input()))


# --- activities: each can run more than once, so each must be safe to repeat ---


class Activities:
    def __init__(self, store: JobStore, analyzer: Analyzer) -> None:
        self._store, self._analyzer = store, analyzer

    def _job(self, data: dict[str, Any]) -> Job:
        job = self._store.get(data["job_id"])
        if job is None:
            raise LookupError("job_not_found")
        return job

    def prepare_claim(self, data: dict[str, Any]) -> dict[str, Any]:
        job = self._job(data)
        with telemetry.span("prepare_claim", job, link=job.get("traceparent")):
            if Status(job["status"]) in TERMINAL:
                return {"continue": False, "status": job["status"]}
            if job["status"] == Status.INGESTED:
                job = self._store.move(job, Status.PROCESSING)
                telemetry.emit("worker_started", job, attempt=1)
            self._analyzer.load(job)
        return {"continue": True, "status": job["status"]}

    def apply_rules(self, data: dict[str, Any]) -> dict[str, Any]:
        """Decide the flag before the agent runs. Only the flag is returned."""
        job = self._job(data)
        with telemetry.span("apply_rules", job):
            claim, _ = self._analyzer.load(job, first=False)
            return {"needs_review": rules_summary(claim, self._analyzer.limit)["needs_review"]}

    def invoke_agent(self, data: dict[str, Any]) -> dict[str, Any]:
        job = self._job(data)
        with telemetry.span("process_job", job):
            claim, body = self._analyzer.load(job, first=False)
            outcome = self._analyzer.ask(job, claim, body, data["attempt"])
            if outcome.error_code:
                telemetry.emit(
                    "retry_scheduled" if data["attempt"] < MAX_AGENT_ATTEMPTS else "agent_gave_up",
                    job, logging.WARNING, reason=outcome.error_code, attempt=data["attempt"],
                    max_attempts=MAX_AGENT_ATTEMPTS,
                )  # fmt: skip
        return {
            "ok": outcome.result is not None, "result": outcome.result,
            "code": outcome.error_code, "agent_ms": outcome.agent_ms,
        }  # fmt: skip

    def save_result(self, data: dict[str, Any]) -> str:
        return self._finish(data, Status.COMPLETED, result=data["result"])

    def save_failure(self, data: dict[str, Any]) -> str:
        return self._finish(data, Status.FAILED, reason=data["code"])

    def _finish(self, data: dict[str, Any], target: Status, **fields: Any) -> str:
        job = self._job(data)
        with telemetry.span("save_result", job):
            if Status(job["status"]) in TERMINAL:  # this activity already ran
                telemetry.emit("duplicate_message_ignored", job, reason="job_finished")
                return str(job["status"])
            job = self._store.move(
                job, target, agent_ms_total=data["agent_ms"], worker_attempts=data["attempts"],
                **fields,
            )  # fmt: skip
            if target is Status.FAILED:
                telemetry.emit("job_failed", job, logging.ERROR, reason=data["code"])
        return str(job["status"])


class Starter:
    """Starts exactly one orchestration per job. The job ID is the instance ID."""

    def __init__(
        self, store: JobStore, status_of: Callable[[str], str | None],
        start: Callable[[str, dict[str, str]], None], grace_seconds: int = 60,
    ) -> None:  # fmt: skip
        self._store, self._status_of, self._start = store, status_of, start
        self._grace = grace_seconds

    def ensure_started(self, job: Job) -> bool:
        if self._status_of(job["job_id"]) is not None:
            return False
        self._start(
            job["job_id"], {"job_id": job["job_id"], "correlation_id": job["correlation_id"]}
        )
        telemetry.emit("orchestration_started", job, instance_id=job["job_id"])
        return True

    def reconcile(self) -> dict[str, int]:
        """Repair a lost start, and close jobs whose orchestration died."""
        counts = {"started": 0, "closed": 0}
        for job in self._store.unfinished():
            state = self._status_of(job["job_id"])
            age = (self._store.now() - datetime.fromisoformat(job["updated_at"])).total_seconds()
            if state is None and age >= self._grace:
                telemetry.emit("job_recovered", job, logging.WARNING, recovery="start_missing")
                counts["started"] += self.ensure_started(job)
            elif state in ("Failed", "Terminated"):
                try:
                    self._store.move(job, Status.FAILED, reason="orchestration_failed")
                    counts["closed"] += 1
                except Conflict:
                    continue
        return counts
