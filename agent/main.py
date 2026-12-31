"""Foundry hosted agent entry point, using the Invocations protocol: JSON in, JSON out."""

import asyncio
import logging
import os

# The host records message content in telemetry by default. This must run before the imports.
os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "false"
os.environ["ENABLE_SENSITIVE_DATA"] = "false"

from agent_framework.foundry import FoundryChatClient
from azure.ai.agentserver.invocations import InvocationAgentServerHost
from azure.identity import DefaultAzureCredential
from azure.storage.blob import BlobServiceClient
from claims_agent import AgentRunError, analyze
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from claimslab import faults, telemetry
from claimslab.blobs import BlobReader
from claimslab.contract import AgentReply, AgentRequest

os.environ.setdefault("COMPONENT", "agent")
logging.getLogger(telemetry.LOGGER_NAME).setLevel(logging.INFO)
MODEL = os.environ["MODEL_DEPLOYMENT"]
ALLOWED_ACCOUNT = os.environ["CLAIMS_ACCOUNT_URL"]
# Not the standard variable, on purpose. If the Foundry project itself is connected to Application
# Insights, Foundry's own service records every prompt and answer there. That has no off switch.
app = InvocationAgentServerHost(
    applicationinsights_connection_string=os.getenv("AGENT_TELEMETRY_CONNECTION")
)
_credential = DefaultAzureCredential()


def reply(body: AgentReply) -> Response:
    return JSONResponse(body.model_dump(mode="json"))


@app.invoke_handler
async def invoke(request: Request) -> Response:
    """Errors come back as static codes, so the caller decides about retries."""
    try:
        work = AgentRequest.model_validate_json(await request.body())
    except ValidationError:
        return reply(AgentReply(status="error", error_code="invalid_request"))
    if work.source.account_url != ALLOWED_ACCOUNT:
        return reply(AgentReply(status="error", error_code="source_not_allowed"))
    ids = {"job_id": work.job_id, "correlation_id": work.correlation_id}
    with telemetry.span("claims_agent", ids):
        trace_id = telemetry.trace_id()
        if os.getenv("FAULT_INJECTION") == "enabled":
            if work.fault in (faults.AGENT_FAILURE, faults.AGENT_OUTAGE):
                code = "injected_failure"
                return reply(AgentReply(status="error", error_code=code, trace_id=trace_id))
            if work.fault == faults.AGENT_DELAY:
                await asyncio.sleep(faults.DELAY_SECONDS)
        blobs = BlobReader(BlobServiceClient(ALLOWED_ACCOUNT, _credential))
        client = FoundryChatClient(
            project_endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"], model=MODEL,
            credential=_credential,
        )  # fmt: skip
        try:
            answer = await analyze(
                client, lambda: blobs.read(work.source), work.review_limit, MODEL,
                lambda name, **fields: telemetry.emit(name, ids, **fields),
            )  # fmt: skip
        except AgentRunError as error:
            return reply(AgentReply(status="error", error_code=str(error), trace_id=trace_id))
        except Exception as error:  # noqa: BLE001 - its text could quote the claim
            telemetry.emit("agent_error", ids, logging.ERROR, error_type=type(error).__name__)
            return reply(AgentReply(status="error", error_code="model_error", trace_id=trace_id))
        return reply(answer.model_copy(update={"trace_id": trace_id}))


if __name__ == "__main__":
    app.run()
