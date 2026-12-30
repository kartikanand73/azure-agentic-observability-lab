"""Upload event to one job, INGESTED or REJECTED."""

from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from claimslab import faults, telemetry
from claimslab.blobs import BlobReader, SourceGone
from claimslab.identity import job_id_for, source_from_event
from claimslab.lifecycle import Status
from claimslab.models import BlobCreatedEvent, Claim, safe_errors
from claimslab.store import Job, JobStore

MAX_BYTES = 1_048_576


class Ingestion:
    def __init__(
        self, store: JobStore, blobs: BlobReader, on_ingested: Callable[[Job], None] | None = None
    ) -> None:
        self._store = store
        self._blobs = blobs
        self._on_ingested = on_ingested  # Durable mode starts the orchestration here

    def handle(self, message: bytes | str) -> str:
        """Raises for anything worth a retry. Service Bus dead-letters it after the last one."""
        event = BlobCreatedEvent.model_validate_json(message)
        source = source_from_event(event.data.url, event.data.e_tag)
        job_id = job_id_for(source)
        ids = {"job_id": job_id, "correlation_id": job_id}
        with telemetry.span("ingest_claim", ids):
            fields: dict[str, Any] = {
                "source": source.model_dump(),
                "uploaded_at": event.event_time.isoformat(),
                "traceparent": telemetry.traceparent(),
            }
            status, reasons = self._validate(source, event.data.content_length)
            fields["reasons"] = reasons
            reason = reasons[0]["code"] if reasons else None
            created = self._store.create(job_id, status, reason, **fields)
            if not created:
                telemetry.emit("duplicate_event_ignored", ids)
            job = self._store.get(job_id)
            if job and job["status"] == Status.INGESTED and self._on_ingested:
                if created and faults.fault_for(source.name) == faults.START_CRASH:
                    raise faults.InjectedCrash(faults.START_CRASH)
                self._on_ingested(job)  # safe to repeat, so a redelivered event also gets here
        return job_id

    def _validate(self, source: Any, size: int) -> tuple[Status, list[dict[str, str]]]:
        def rejected(code: str) -> tuple[Status, list[dict[str, str]]]:
            return Status.REJECTED, [{"field": "<document>", "code": code}]

        if size > MAX_BYTES:
            return rejected("file_too_large")
        try:
            body = self._blobs.read(source)
        except SourceGone:
            return rejected("source_version_gone")
        if len(body) > MAX_BYTES:
            return rejected("file_too_large")
        try:
            Claim.model_validate_json(body)
        except ValidationError as error:
            return Status.REJECTED, safe_errors(error)
        return Status.INGESTED, []
