"""Calls the Foundry hosted agent, or a stub for tests and local runs."""

from collections.abc import Callable
from typing import Any

import requests
from opentelemetry.propagate import inject
from pydantic import ValidationError

from claimslab.contract import AgentReply, AgentRequest, Findings
from claimslab.models import Claim
from claimslab.rules import TOOL_RESULTS, policy_rules, tool_evidence
from claimslab.verify import AgentError, sha256

SCOPE = "https://ai.azure.com/.default"


class FoundryAgent:
    def __init__(
        self, project_endpoint: str, agent_name: str, token: Callable[[], str],
        timeout_seconds: float = 180, session: Any = None,
    ) -> None:  # fmt: skip
        self._url = (
            f"{project_endpoint.rstrip('/')}/agents/{agent_name}/endpoint/protocols/invocations"
        )
        self._token, self._timeout = token, timeout_seconds
        self._http = session or requests.Session()

    def analyze(self, request: AgentRequest) -> AgentReply:
        headers = {"Authorization": f"Bearer {self._token()}", "Content-Type": "application/json"}
        inject(headers)  # W3C traceparent, so the agent can join this trace
        try:
            response = self._http.post(
                self._url, params={"api-version": "v1"}, headers=headers,
                data=request.model_dump_json(), timeout=self._timeout,
            )  # fmt: skip
        except requests.Timeout as error:
            raise AgentError("agent_timeout") from error
        except requests.RequestException as error:
            raise AgentError("agent_unreachable") from error
        if response.status_code != 200:
            raise AgentError(f"agent_http_{response.status_code}")
        try:
            return AgentReply.model_validate_json(response.content)
        except ValidationError as error:
            raise AgentError("agent_invalid_reply") from error


class StubAgent:
    """Deterministic stand-in with the same contract. Makes no network call."""

    def __init__(self, read: Callable[[Any], bytes]) -> None:
        self._read = read
        self.calls: list[AgentRequest] = []

    def analyze(self, request: AgentRequest) -> AgentReply:
        self.calls.append(request)
        if request.fault in ("agent-failure", "agent-outage"):
            raise AgentError("injected_failure")
        body = self._read(request.source)
        claim, digest = Claim.model_validate_json(body), sha256(body)
        failed = [r.detail for r in policy_rules(claim, request.review_limit) if not r.passed]
        return AgentReply(
            status="ok",
            claim_id=claim.claim_id,
            findings=Findings(
                summary=f"The total is ${claim.total_charge_amount}.", investigation_items=failed
            ),
            tool_evidence=[
                tool_evidence(name, claim, digest, request.review_limit) for name in TOOL_RESULTS
            ],
            model="stub",
        )
