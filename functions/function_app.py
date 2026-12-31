"""Azure Functions entry point. WORKFLOW_MODE decides which functions exist in this deployment."""

import asyncio
import os
from collections.abc import Generator
from contextlib import contextmanager

import azure.durable_functions as df
import azure.functions as func

from claimslab import durable, faults, settings, telemetry
from claimslab.ingestion import Ingestion
from claimslab.operations import report_stuck
from claimslab.scheduled import Dispatcher, Limits, Worker

telemetry.configure()
app = df.DFApp(http_auth_level=func.AuthLevel.FUNCTION)
STUCK_AFTER_SECONDS = int(os.getenv("STUCK_AFTER_SECONDS", "1200"))


@contextmanager
def invocation(context: func.Context) -> Generator[None, None, None]:
    """Continue the host's trace. An injected crash ends the process, as a real one would."""
    try:
        with telemetry.continue_from(context.trace_context):
            yield
    except faults.InjectedCrash:
        os._exit(1)


@app.function_name("watchdog")
@app.timer_trigger(arg_name="timer", schedule="%WATCHDOG_SCHEDULE%")
def watchdog(timer: func.TimerRequest, context: func.Context) -> None:
    with invocation(context):
        report_stuck(settings.store("watchdog"), STUCK_AFTER_SECONDS)


def register_scheduled() -> None:
    @app.function_name("ingest")
    @app.service_bus_queue_trigger(
        arg_name="message", queue_name="%INGESTION_QUEUE%", connection="SERVICEBUS"
    )
    def ingest(message: func.ServiceBusMessage, context: func.Context) -> None:
        with invocation(context):
            Ingestion(settings.store("ingestion"), settings.blobs()).handle(message.get_body())

    @app.function_name("dispatch")
    @app.timer_trigger(arg_name="timer", schedule="%DISPATCH_SCHEDULE%")
    def dispatch(timer: func.TimerRequest, context: func.Context) -> None:
        with invocation(context):
            Dispatcher(settings.store("dispatcher"), settings.send, Limits()).run()

    @app.function_name("work")
    @app.service_bus_queue_trigger(
        arg_name="message", queue_name="%PROCESSING_QUEUE%", connection="SERVICEBUS"
    )
    def work(message: func.ServiceBusMessage, context: func.Context) -> None:
        with invocation(context):
            worker = Worker(settings.store("worker"), settings.analyzer(), Limits())
            worker.handle(message.get_body(), message.delivery_count or 1)


def register_durable() -> None:
    def starter(
        client: df.DurableOrchestrationClient, loop: asyncio.AbstractEventLoop
    ) -> durable.Starter:
        """The storage code is synchronous and runs in a thread; the Durable client is not."""

        def status_of(instance_id: str) -> str | None:
            found = asyncio.run_coroutine_threadsafe(client.get_status(instance_id), loop).result()
            status = found.runtime_status if found else None
            return status.value if status else None

        def start(instance_id: str, data: dict[str, str]) -> None:
            begin = client.start_new(durable.ORCHESTRATOR, instance_id, data)
            asyncio.run_coroutine_threadsafe(begin, loop).result()

        return durable.Starter(settings.store("starter"), status_of, start)

    @app.function_name("ingest")
    @app.service_bus_queue_trigger(
        arg_name="message", queue_name="%INGESTION_QUEUE%", connection="SERVICEBUS"
    )
    @app.durable_client_input(client_name="client")
    async def ingest(
        message: func.ServiceBusMessage,
        client: df.DurableOrchestrationClient,
        context: func.Context,
    ) -> None:
        start = starter(client, asyncio.get_running_loop())
        with invocation(context):
            ingestion = Ingestion(
                settings.store("ingestion"), settings.blobs(),
                on_ingested=lambda job: _ignore(start.ensure_started(job)),
            )  # fmt: skip
            await asyncio.to_thread(ingestion.handle, message.get_body())

    @app.function_name("reconcile")
    @app.timer_trigger(arg_name="timer", schedule="%DISPATCH_SCHEDULE%")
    @app.durable_client_input(client_name="client")
    async def reconcile(
        timer: func.TimerRequest, client: df.DurableOrchestrationClient, context: func.Context
    ) -> None:
        start = starter(client, asyncio.get_running_loop())
        with invocation(context):
            await asyncio.to_thread(start.reconcile)

    @app.function_name(durable.ORCHESTRATOR)
    @app.orchestration_trigger(context_name="context")
    def claim_workflow(context: df.DurableOrchestrationContext):  # type: ignore[no-untyped-def]
        return (yield from durable.orchestrate(context))

    def activity(name: str) -> None:
        def run(claim_job: dict, context: func.Context):  # type: ignore[no-untyped-def, type-arg]
            with invocation(context):
                work = durable.Activities(settings.store("activity"), settings.analyzer())
                return getattr(work, name)(claim_job)

        run.__name__ = name
        # Not "data": the Durable extension reserves that name, and the host rejects the function.
        app.function_name(name)(app.activity_trigger(input_name="claim_job")(run))

    for name in ("prepare_claim", "apply_rules", "invoke_agent", "save_result", "save_failure"):
        activity(name)


def _ignore(_result: object) -> None:
    return None


if settings.mode() == "durable":
    register_durable()
else:
    register_scheduled()
