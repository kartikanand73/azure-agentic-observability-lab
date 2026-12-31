"""Structured events and spans. The only module that talks to OpenTelemetry.

Only the fields named in SAFE_FIELDS can leave the process, so claim content can't slip into
telemetry by accident. An unknown field is a programming error and raises.
"""

import json
import logging
import os
import re
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.context import Context, attach, detach
from opentelemetry.propagate import extract
from opentelemetry.trace import Link, SpanContext, SpanKind, Status, StatusCode, TraceFlags

LOGGER_NAME = "claimslab"
_logger = logging.getLogger(LOGGER_NAME)
_CONTEXT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")

SAFE_FIELDS = frozenset(
    {
        "stage", "previous_stage", "sequence", "reason", "outcome", "attempt", "max_attempts",
        "error_type", "delivery_count", "worker_attempts", "dispatch_attempts", "model",
        "input_tokens", "output_tokens", "duration_ms", "agent_trace_id", "source_name", "count",
        "age_seconds", "recovery", "instance_id", "workflow_version", "unsupported_figures",
        "ingestion_ms", "scheduler_wait_ms", "dispatch_ms", "queue_wait_ms", "worker_ms",
        "agent_ms", "total_ms", "tool", "replay_of",
    }
)  # fmt: skip


def configure() -> None:
    """Send logs and spans to Application Insights, if a connection is configured."""
    _logger.setLevel(logging.INFO)
    # Libraries that can record prompts read these. Both must be off before they load.
    os.environ.setdefault("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "false")
    os.environ.setdefault("ENABLE_SENSITIVE_DATA", "false")
    os.environ.setdefault("OTEL_SERVICE_NAME", f"claims-{os.getenv('COMPONENT', 'functions')}")
    if not os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING"):
        return
    # The exporter keeps 5 traces a second by default. This small lab needs every trace.
    os.environ.setdefault("OTEL_TRACES_SAMPLER", "always_on")
    from azure.monitor.opentelemetry import configure_azure_monitor

    configure_azure_monitor(logger_name=LOGGER_NAME)


def emit(
    name: str, job: Mapping[str, Any] | None = None, level: int = logging.INFO, **fields: Any
) -> None:
    unknown = set(fields) - SAFE_FIELDS
    if unknown:
        raise ValueError(f"not approved for telemetry: {sorted(unknown)}")
    record: dict[str, Any] = {k: v for k, v in fields.items() if v is not None}
    if job:
        record |= {"job_id": job["job_id"], "correlation_id": job["correlation_id"]}
    record["component"] = os.getenv("COMPONENT", "functions")
    _logger.log(level, name, extra={"microsoft.custom_event.name": name, **record})
    if os.getenv("PRINT_EVENTS") == "true":
        print(json.dumps({"event": name, **record}, default=str), flush=True)


@contextmanager
def span(
    name: str, job: Mapping[str, Any] | None = None, *, link: str | None = None,
    kind: SpanKind = SpanKind.INTERNAL, new_trace: bool = False,
) -> Generator[None, None, None]:  # fmt: skip
    """Time a unit of work. Failures keep the error's type only, never its text.

    `new_trace` starts a trace of its own, linked to `link` and to the span it was started from.
    """
    attributes = {"job_id": job["job_id"], "correlation_id": job["correlation_id"]} if job else {}
    targets = [parse(link), parse(traceparent()) if new_trace else None]
    links = [Link(t) for t in targets if t]
    with trace.get_tracer(LOGGER_NAME).start_as_current_span(
        name, attributes=attributes, links=links or None, kind=kind,
        context=Context() if new_trace else None,
        record_exception=False, set_status_on_exception=False,
    ) as current:  # fmt: skip
        try:
            yield
        except BaseException as error:
            current.set_attribute("error.type", type(error).__name__)
            current.set_status(Status(StatusCode.ERROR, type(error).__name__))
            raise


@contextmanager
def continue_from(trace_context: Any) -> Generator[None, None, None]:
    """Join the trace that the Functions host started for this invocation."""
    parent = getattr(trace_context, "trace_parent", None)
    if not parent:
        yield
        return
    token = attach(extract({"traceparent": parent}))
    try:
        yield
    finally:
        detach(token)


def trace_id() -> str | None:
    context = trace.get_current_span().get_span_context()
    return f"{context.trace_id:032x}" if context.is_valid else None


def traceparent() -> str | None:
    """Where we are now, in W3C form, to send along so later work can link back."""
    context = trace.get_current_span().get_span_context()
    if not context.is_valid:
        return None
    return f"00-{context.trace_id:032x}-{context.span_id:016x}-{context.trace_flags:02x}"


def parse(value: str | None) -> SpanContext | None:
    match = _CONTEXT.match(value or "")
    if not match:
        return None
    trace_part, span_part, flags = (int(p, 16) for p in match.groups())
    if not trace_part or not span_part:
        return None
    return SpanContext(trace_part, span_part, is_remote=True, trace_flags=TraceFlags(flags))
