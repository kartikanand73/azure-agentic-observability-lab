"""Scheduled mode: a dispatcher that queues waiting jobs, and the worker that runs them."""

import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from azure.core.exceptions import AzureError

from claimslab import faults, telemetry
from claimslab.analysis import Analyzer
from claimslab.contract import WorkItem
from claimslab.lifecycle import TERMINAL, Status
from claimslab.store import Conflict, Job, JobStore

# message, message ID, seconds to hide it
Send = Callable[[WorkItem, str, int], None]


@dataclass(frozen=True)
class Limits:
    dispatch_lease_seconds: int = 120
    queued_lease_seconds: int = 900
    processing_lease_seconds: int = 300  # longer than the function's own timeout
    max_attempts: int = 5  # equal to the queue's max delivery count
    max_dispatches: int = 8
    batch: int = 50


class Dispatcher:
    def __init__(self, store: JobStore, send: Send, limits: Limits) -> None:
        self._store, self._send, self._limits = store, send, limits

    def run(self) -> dict[str, int]:
        counts: Counter[str] = Counter()
        for job in self._store.unfinished()[: self._limits.batch]:
            waiting = job["status"] == Status.INGESTED
            if not waiting and not self._store.lease_expired(job):
                continue
            try:
                counts[self._dispatch(job, recovering=not waiting)] += 1
            except Conflict:
                counts["taken"] += 1
        return dict(counts)

    def _dispatch(self, job: Job, *, recovering: bool) -> str:
        if recovering:
            telemetry.emit(
                "job_recovered", job, logging.WARNING, previous_stage=job["status"],
                recovery="lease_expired",
            )  # fmt: skip
        if job["dispatch_attempts"] >= self._limits.max_dispatches:
            self._store.move(job, Status.FAILED, reason="dispatch_attempts_exhausted")
            return "exhausted"
        attempt = job["dispatch_attempts"] + 1
        name = job["source"]["name"]
        # One timer run sends many jobs, and Azure carries the sender's trace through the queue.
        # With a trace per job, each claim can be read on its own.
        with telemetry.span("dispatch_job", job, link=job.get("traceparent"), new_trace=True):
            job = self._store.move(
                job, Status.DISPATCHING, reason="lease_expired" if recovering else None,
                lease_seconds=self._limits.dispatch_lease_seconds, dispatch_attempts=attempt,
            )  # fmt: skip
            item = WorkItem(
                job_id=job["job_id"], correlation_id=job["correlation_id"],
                dispatch_attempt=attempt, traceparent=telemetry.traceparent(),
            )  # fmt: skip
            fault = faults.fault_for(name)
            delay = faults.DELAY_SECONDS if fault == faults.QUEUE_DELAY else 0
            try:
                self._send(item, f"{job['job_id']}-{attempt}", delay)
            except AzureError as error:
                telemetry.emit(
                    "retry_scheduled", job, logging.WARNING, reason="send_failed",
                    error_type=type(error).__name__, attempt=attempt,
                )  # fmt: skip
                self._store.move(job, Status.INGESTED, reason="send_failed")
                return "send_failed"
            if fault == faults.DISPATCH_CRASH and attempt == 1:
                raise faults.InjectedCrash(faults.DISPATCH_CRASH)
            # A quick worker may already have the job. Then this is a Conflict, and that's fine.
            self._store.move(job, Status.QUEUED, lease_seconds=self._limits.queued_lease_seconds)
        return "recovered" if recovering else "dispatched"


class RetryLater(Exception):
    """Makes Service Bus deliver the message again, or dead-letter it after the last attempt."""


class Worker:
    def __init__(self, store: JobStore, analyzer: Analyzer, limits: Limits) -> None:
        self._store, self._analyzer, self._limits = store, analyzer, limits

    def handle(self, message: bytes | str, delivery_count: int) -> str:
        item = WorkItem.model_validate_json(message)
        with telemetry.span("process_job", item.model_dump(), link=item.traceparent):
            job = self._store.get(item.job_id)
            if job is None:
                raise RetryLater("job_not_found")
            if job["status"] == Status.FAILED:
                # A recovered job can fail before its newest message has used up its deliveries.
                # Refusing it takes the message to the dead-letter queue, where an operator sees it.
                raise RetryLater("job_already_failed")
            if Status(job["status"]) in TERMINAL:
                telemetry.emit("duplicate_message_ignored", job, reason="job_finished")
                return "duplicate"
            if job["status"] == Status.PROCESSING and not self._store.lease_expired(job):
                # Another worker has it. If that one dies, the dispatcher recovers the job.
                telemetry.emit("duplicate_message_ignored", job, reason="job_in_progress")
                return "duplicate"
            return self._process(job, delivery_count)

    def _process(self, job: Job, delivery_count: int) -> str:
        attempt = job["worker_attempts"] + 1
        try:
            job = self._store.move(
                job, Status.PROCESSING, lease_seconds=self._limits.processing_lease_seconds,
                worker_attempts=attempt,
            )  # fmt: skip
        except Conflict as error:
            raise RetryLater("job_changed") from error
        telemetry.emit("worker_started", job, attempt=attempt, delivery_count=delivery_count)
        try:
            claim, body = self._analyzer.load(job)
            outcome = self._analyzer.ask(job, claim, body, attempt)
            code, spent = outcome.error_code, outcome.agent_ms
        except AzureError as error:
            outcome, code, spent = None, f"dependency_{type(error).__name__}", 0
        total = job["agent_ms_total"] + spent
        if outcome and outcome.result:
            if faults.fault_for(job["source"]["name"]) == faults.RESULT_CRASH and attempt == 1:
                raise faults.InjectedCrash(faults.RESULT_CRASH)
            self._store.move(job, Status.COMPLETED, result=outcome.result, agent_ms_total=total)
            return "completed"
        last = max(attempt, delivery_count) >= self._limits.max_attempts
        if last:
            self._store.move(job, Status.FAILED, reason=code, agent_ms_total=total)
            telemetry.emit("job_failed", job, logging.ERROR, reason=code, attempt=attempt)
        else:
            telemetry.emit(
                "retry_scheduled", job, logging.WARNING, reason=code, attempt=attempt,
                max_attempts=self._limits.max_attempts,
            )  # fmt: skip
            self._store.move(
                job, Status.QUEUED, reason=code, agent_ms_total=total,
                lease_seconds=self._limits.queued_lease_seconds,
            )  # fmt: skip
        raise RetryLater(code)
