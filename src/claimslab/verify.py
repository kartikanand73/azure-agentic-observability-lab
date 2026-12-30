"""Checks on the agent's reply, and the result that is saved.

Totals, flags and rules always come from code here, never from the reply. The model only words the
explanation, and an explanation with a figure that matches no fact is replaced.
"""

import hashlib
import re
from decimal import Decimal
from typing import Any

from claimslab.contract import AgentReply, PolicyRule
from claimslab.models import Claim
from claimslab.rules import NEAR_LIMIT_PERCENT, TOOL_RESULTS, claim_facts, percent, policy_rules
from claimslab.rules import tool_evidence as evidence_for


class AgentError(Exception):
    """The agent gave no usable answer. The message is always a static code."""


def sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def check_reply(reply: AgentReply, claim: Claim, body: bytes, limit: Decimal) -> None:
    if reply.status != "ok" or reply.findings is None:
        raise AgentError(reply.error_code or "agent_error")
    if reply.claim_id != claim.claim_id:
        raise AgentError("agent_claim_mismatch")
    evidence = {item.tool: item for item in reply.tool_evidence}
    if set(evidence) != set(TOOL_RESULTS):
        raise AgentError("agent_tool_evidence_missing")
    digest = sha256(body)
    if any(item != evidence_for(name, claim, digest, limit) for name, item in evidence.items()):
        raise AgentError("agent_tool_evidence_mismatch")


def rules_summary(claim: Claim, limit: Decimal) -> dict[str, Any]:
    """Everything that code decides about a claim."""
    rules = policy_rules(claim, limit)
    largest = max(claim.lines, key=lambda line: line.charge_amount)
    return {
        "claim_id": claim.claim_id,
        "claim_type": claim.claim_type.value,
        "line_count": len(claim.lines),
        "total_charge_amount": str(claim.total_charge_amount),
        "review_limit": str(limit),
        "largest_line_number": largest.line_number,
        "largest_line_amount": str(largest.charge_amount),
        "policy_rules": [rule.model_dump() for rule in rules],
        "needs_review": not all(rule.passed for rule in rules),
    }


def build_result(claim: Claim, body: bytes, limit: Decimal, reply: AgentReply) -> dict[str, Any]:
    check_reply(reply, claim, body, limit)
    assert reply.findings is not None  # noqa: S101 - check_reply made sure
    result = rules_summary(claim, limit)
    failed = [PolicyRule(**r) for r in result["policy_rules"] if not r["passed"]]
    text = " ".join([reply.findings.summary, *reply.findings.investigation_items])
    unsupported = unsupported_figures(claim, limit, text)
    items = reply.findings.investigation_items if failed else []
    if unsupported or bool(items) != bool(failed):
        summary = fallback_summary(result)
        items = [rule.detail for rule in failed]
        source = "code"
    else:
        summary, source = reply.findings.summary, "model"
    return {
        **result,
        "summary": summary,
        "summary_source": source,
        "investigation_items": items,
        "unsupported_figures": unsupported,
        "model": reply.model,
        "input_tokens": reply.input_tokens,
        "output_tokens": reply.output_tokens,
        "agent_trace_id": reply.trace_id,
        "notice": "Synthetic data. This is not an insurance coverage decision.",
    }


def fallback_summary(result: dict[str, Any]) -> str:
    verdict = "needs a person to review it" if result["needs_review"] else "passed every rule"
    return (
        f"Claim {result['claim_id']} has {result['line_count']} line(s) totaling "
        f"${result['total_charge_amount']} and {verdict}."
    )


_NUMBER = re.compile(
    r"(?<![\w.])\$?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(\s?%|\s?percent\b)?"
)


def unsupported_figures(claim: Claim, limit: Decimal, text: str) -> int:
    """How many numbers in the text match nothing in the claim or its facts."""
    names = {claim.claim_id, *(line.procedure_code for line in claim.lines)}
    for day in (claim.service_from, claim.service_to):
        for month in (f"{day:%B}", f"{day:%b}"):
            names |= {f"{month} {day.day}, {day.year}", f"{month} {day.day}"}
        names |= {day.isoformat(), f"{day.month}/{day.day}/{day.year}"}
    for known in sorted(names, key=len, reverse=True):
        text = text.replace(known, " ")
    facts, total = claim_facts(claim, limit), claim.total_charge_amount
    amounts = {total, limit, Decimal(facts["line_count"]), Decimal(facts["service_days"])}
    for line in claim.lines:
        amounts |= {line.charge_amount, Decimal(line.line_number), Decimal(line.units)}
    amounts.add(Decimal(facts.get("dollars_over_review_limit", total)))
    percents = {NEAR_LIMIT_PERCENT, percent(total, limit)}
    percents |= {percent(line.charge_amount, total) for line in claim.lines}
    return sum(
        Decimal(number.replace(",", "")) not in (percents if sign else amounts)
        for number, sign in _NUMBER.findall(text)
    )
