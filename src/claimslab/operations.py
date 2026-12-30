"""Used by both modes: report stuck jobs, and replay a failed one safely."""

import logging
from datetime import datetime

from claimslab import telemetry
from claimslab.identity import replay_id_for
from claimslab.lifecycle import Status
from claimslab.store import JobStore

MAX_REPORTED = 50


def report_stuck(store: JobStore, stuck_after_seconds: int) -> int:
    """One event per stuck job, plus a count on every run, so silence is a problem in itself."""
    stuck = []
    for job in store.unfinished():
        age = (store.now() - datetime.fromisoformat(job["created_at"])).total_seconds()
        if age >= stuck_after_seconds:
            stuck.append((job, round(age)))
    for job, age in stuck[:MAX_REPORTED]:
        telemetry.emit("job_stuck", job, logging.WARNING, stage=job["status"], age_seconds=age)
    telemetry.emit("stuck_jobs_checked", count=len(stuck))
    return len(stuck)


class NotReplayable(Exception):
    pass


def replay(store: JobStore, job_id: str) -> tuple[str, bool]:
    """Run a FAILED job's claim again as a new job, linked to the old one, which stays FAILED.

    The new ID comes from the old one, so a second replay finds the first instead of repeating it.
    """
    job = store.get(job_id)
    if job is None or job["status"] != Status.FAILED:
        raise NotReplayable("only a FAILED job can be replayed")
    new_id = replay_id_for(job_id)
    created = store.create(
        new_id, Status.INGESTED, "replay", source=job["source"], replay_of=job_id,
        uploaded_at=store.now().isoformat(), traceparent=None, reasons=[],
    )  # fmt: skip
    if created:
        telemetry.emit(
            "job_replayed", {"job_id": new_id, "correlation_id": new_id}, replay_of=job_id
        )
    return new_id, created
