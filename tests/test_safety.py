"""Privacy, checks on the model's words, and the agent itself with a scripted model."""

import asyncio
import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from agent_framework import BaseChatClient, ChatResponse, Content, FunctionInvocationLayer, Message
from claims_agent import AgentRunError, analyze
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from claimslab import faults, telemetry
from claimslab.agent_client import FoundryAgent, StubAgent
from claimslab.contract import AgentReply, AgentRequest, Findings, Source
from claimslab.models import Claim
from claimslab.verify import AgentError, build_result, unsupported_figures
from tests.fakes import CLAIMS

LIMIT = Decimal("5000.00")
VALID = "02-professional-multi-line.json"
ABOVE = "12-professional-above-threshold.json"
SENTINELS = ("SENTINEL-NAME-7F3A", "MBR-987654", "9876543210")

_exporter = InMemorySpanExporter()
_provider = TracerProvider()
_provider.add_span_processor(SimpleSpanProcessor(_exporter))
trace.set_tracer_provider(_provider)


@pytest.fixture
def spans():
    _exporter.clear()
    return _exporter.get_finished_spans


def sentinel_claim(file=VALID):
    claim = json.loads((CLAIMS / file).read_bytes())
    claim["provider"] = {"name": SENTINELS[0], "npi": SENTINELS[2]}
    claim["member_id"] = SENTINELS[1]
    return json.dumps(claim).encode()


def everything(events, spans):
    return json.dumps(events(), default=str) + "".join(s.to_json() for s in spans())


@pytest.mark.parametrize("fault", [None, faults.AGENT_FAILURE])
def test_no_claim_content_in_telemetry(either, events, spans, fault):
    job_id = either.upload(VALID, fault=fault, body=sentinel_claim())
    either.run()
    assert either.job(job_id)["status"] == "COMPLETED"
    text = everything(events, spans)
    for private in (*SENTINELS, "CLM-", "300.75", "The total is"):
        assert private not in text


def test_rejected_values_stay_out_too(lab, events, spans):
    claim = json.loads(sentinel_claim()) | {"member_id": "SENTINEL-BAD-ID", "SENTINEL-FIELD": 1}
    job_id = lab.upload(VALID, body=json.dumps(claim).encode())
    lab.ingest()
    job = lab.job(job_id)
    assert job["status"] == "REJECTED"
    assert "SENTINEL" not in json.dumps(job) + everything(events, spans)


def test_unapproved_fields_cannot_be_logged():
    with pytest.raises(ValueError, match="not approved"):
        telemetry.emit("x", None, member_id="MBR-1")


def test_failed_spans_keep_the_type_but_not_the_text(spans):
    with pytest.raises(RuntimeError), telemetry.span("work"):
        raise RuntimeError("SECRET TEXT")
    [span] = spans()
    assert span.attributes["error.type"] == "RuntimeError"
    assert not span.events and "SECRET" not in span.to_json()


def test_traces_are_linked_across_the_queue(lab, spans):
    lab.upload(VALID)
    lab.run()
    by_name = {s.name: s for s in spans()}
    ingest, dispatch, work = (by_name[n] for n in ("ingest_claim", "dispatch_job", "process_job"))
    assert dispatch.links[0].context.span_id == ingest.context.span_id
    assert work.links[0].context.span_id == dispatch.context.span_id


def test_each_claim_of_one_timer_run_has_its_own_trace(lab, spans):
    """Azure passes the sender's trace on to the worker, so it must hold one claim only."""
    lab.upload(VALID)
    lab.upload(ABOVE)
    lab.ingest()
    with telemetry.span("timer"):
        lab.dispatch()
    [timer] = [s for s in spans() if s.name == "timer"]
    sent = [s for s in spans() if s.name == "dispatch_job"]
    traces = {s.context.trace_id for s in sent}
    assert len(traces) == 2 and timer.context.trace_id not in traces
    assert all(timer.context.span_id in {k.context.span_id for k in s.links} for s in sent)


# --- the model's words ---


def claim_and_reply(file, **findings):
    body = (CLAIMS / file).read_bytes()
    source = Source(account_url="https://x", container="claims", name="n", etag="e")
    request = AgentRequest(job_id="j", correlation_id="j", source=source, review_limit=LIMIT)
    reply = StubAgent(lambda _s: body).analyze(request)
    if findings:
        reply = reply.model_copy(update={"findings": reply.findings.model_copy(update=findings)})
    return Claim.model_validate_json(body), body, reply


def test_wrong_figure_replaces_the_explanation():
    claim, body, reply = claim_and_reply(VALID, summary="The total is $999.99.")
    result = build_result(claim, body, LIMIT, reply)
    assert result["summary_source"] == "code" and "999.99" not in result["summary"]
    assert result["total_charge_amount"] == "300.75"


def test_model_cannot_flag_or_clear_a_claim():
    claim, body, reply = claim_and_reply(VALID, investigation_items=["Looks odd"])
    assert build_result(claim, body, LIMIT, reply)["needs_review"] is False
    claim, body, reply = claim_and_reply(ABOVE, investigation_items=[])
    result = build_result(claim, body, LIMIT, reply)
    assert result["needs_review"] is True and result["investigation_items"]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"claim_id": "CLM-99999999"}, "agent_claim_mismatch"),
        ({"tool_evidence": []}, "agent_tool_evidence_missing"),
        ({"status": "error", "error_code": "model_error"}, "model_error"),
    ],
)
def test_bad_replies_are_refused(change, code):
    claim, body, reply = claim_and_reply(VALID)
    with pytest.raises(AgentError, match=code):
        build_result(claim, body, LIMIT, reply.model_copy(update=change))


def test_evidence_must_match_this_exact_file():
    claim, body, reply = claim_and_reply(VALID)
    with pytest.raises(AgentError, match="agent_tool_evidence_mismatch"):
        build_result(claim, body + b" ", LIMIT, reply)


def test_known_figures_are_accepted():
    claim = Claim.model_validate_json((CLAIMS / VALID).read_bytes())
    assert unsupported_figures(claim, LIMIT, "$300.75 of $5,000.00 is 6.0%, on 2 lines.") == 0
    assert unsupported_figures(claim, LIMIT, "It is 60% of the limit.") == 1


# --- the Foundry call ---


class FakeHttp:
    def __init__(self, status=200, body=b""):
        self.status, self.body, self.sent = status, body, None

    def post(self, url, **kwargs):
        self.sent = {"url": url, **kwargs}
        return type("R", (), {"status_code": self.status, "content": self.body})()


def ask(http):
    source = Source(account_url="https://x", container="claims", name="n", etag="e")
    request = AgentRequest(job_id="j", correlation_id="c1", source=source, review_limit=LIMIT)
    agent = FoundryAgent(
        "https://a.services.ai.azure.com/api/projects/p", "bot", lambda: "t", 5, http
    )
    with telemetry.span("invoke_agent"):
        return agent.analyze(request), trace.get_current_span()


def test_agent_call_carries_the_trace_and_correlation_id():
    http = FakeHttp(body=AgentReply(status="ok").model_dump_json().encode())
    ask(http)
    assert http.sent["url"].endswith("/agents/bot/endpoint/protocols/invocations")
    assert telemetry.parse(http.sent["headers"]["traceparent"])
    assert json.loads(http.sent["data"])["correlation_id"] == "c1"


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [(500, b"", "agent_http_500"), (200, b"SECRET not json", "agent_invalid_reply")],
)
def test_bad_http_answers_become_static_codes(status, body, code):
    with pytest.raises(AgentError) as error:
        ask(FakeHttp(status, body))
    assert str(error.value) == code


# --- the agent with a scripted model ---


class ScriptedModel(FunctionInvocationLayer, BaseChatClient):
    """Asks for the given tools, then answers. Uses the framework's real tool loop."""

    def __init__(self, tools, answer):
        super().__init__()
        self.plan, self.answer, self.seen = list(tools), answer, []

    def _inner_get_response(self, *, messages, stream, options, **kwargs):
        self.seen.append(str([m.to_dict() for m in messages]))

        async def reply():
            usage = {"input_token_count": 10, "output_token_count": 5}
            if self.plan:
                name = self.plan.pop(0)
                call = Content.from_function_call(call_id=name, name=name, arguments="{}")
                message = Message(role="assistant", contents=[call])
            else:
                message = Message(role="assistant", contents=[self.answer])
            return ChatResponse(
                messages=[message],
                usage_details=usage,
                response_format=options.get("response_format"),
            )

        return reply()


ALL_TOOLS = ("read_claim", "analyze_claim", "check_policy_rules")
ANSWER = Findings(summary="Fine.", investigation_items=[]).model_dump_json()


def run_agent(model, body):
    return asyncio.run(analyze(model, lambda: body, LIMIT, "test-model"))


def test_agent_uses_all_tools_and_never_shows_private_fields_to_the_model():
    model = ScriptedModel(ALL_TOOLS, ANSWER)
    body = sentinel_claim()
    reply = run_agent(model, body)
    build_result(Claim.model_validate_json(body), body, LIMIT, reply)
    assert (reply.input_tokens, reply.output_tokens) == (40, 20)
    for private in SENTINELS:
        assert private not in "".join(model.seen)


def test_skipped_tool_is_an_error():
    with pytest.raises(AgentRunError, match="tool_not_used_check_policy_rules"):
        run_agent(ScriptedModel(ALL_TOOLS[:2], ANSWER), sentinel_claim())


def test_answer_without_structure_is_an_error():
    with pytest.raises(AgentRunError, match="no_structured_output"):
        run_agent(ScriptedModel(ALL_TOOLS, "just words"), sentinel_claim())


def test_agent_host_starts_with_content_capture_off():
    root = Path(__file__).resolve().parents[1]
    code = (
        "import main, os\n"
        "from azure.ai.agentserver.core import _tracing\n"
        "from agent_framework.observability import OBSERVABILITY_SETTINGS as s\n"
        "from starlette.testclient import TestClient\n"
        "print('CAPTURE', _tracing._is_sensitive_data_enabled(), s.SENSITIVE_DATA_ENABLED)\n"
        "with TestClient(main.app) as c:\n"
        "    print('REPLY', c.post('/invocations', content=b'{}').json()['error_code'])\n"
    )
    environment = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("OTEL", "APPLICATIONINS"))},
        "APPLICATIONINSIGHTS_STATSBEAT_DISABLED_ALL": "true",
        "PYTHONPATH": os.pathsep.join([str(root / "agent"), str(root / "src")]),
        "MODEL_DEPLOYMENT": "m", "CLAIMS_ACCOUNT_URL": "https://x",
        "FOUNDRY_PROJECT_ENDPOINT": "https://x",
    }  # fmt: skip
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], env=environment, capture_output=True, text=True, check=False
    )
    assert "CAPTURE False False" in done.stdout, done.stderr[-1500:]
    assert "REPLY invalid_request" in done.stdout, done.stderr[-1500:]
