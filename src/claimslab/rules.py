"""The facts and fictional policy rules for a claim: pure functions with no I/O.

The agent's tools use them to give the model its facts. The worker runs them again on the claim it
read itself, so a changed or missing answer from the agent is found.
"""

import hashlib
import json
from collections.abc import Callable
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from claimslab.contract import PolicyRule, ToolEvidence
from claimslab.models import Claim, ClaimType

NEAR_LIMIT_PERCENT = Decimal("90")
MEDICAL = (ClaimType.PROFESSIONAL, ClaimType.INSTITUTIONAL)


def view_for_model(claim: Claim) -> dict[str, Any]:
    """The only view of a claim the model gets. No member, payer, provider or diagnosis."""
    return {
        "claim_id": claim.claim_id,
        "claim_type": claim.claim_type.value,
        "service_from": claim.service_from.isoformat(),
        "service_to": claim.service_to.isoformat(),
        "total_charge_amount": str(claim.total_charge_amount),
        "currency": claim.currency,
        "has_diagnosis_code": bool(claim.diagnosis_codes),
        "lines": [
            {
                "line_number": line.line_number,
                "procedure_code": line.procedure_code,
                "units": line.units,
                "charge_amount": str(line.charge_amount),
            }
            for line in claim.lines
        ],
    }


def percent(part: Decimal, whole: Decimal) -> Decimal:
    if whole == 0:
        return Decimal("0")
    return (part * 100 / whole).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def claim_facts(claim: Claim, review_limit: Decimal) -> dict[str, Any]:
    largest = max(claim.lines, key=lambda line: line.charge_amount)
    total = claim.total_charge_amount
    # Over the limit, give the excess in dollars. Given "421.3 percent of the limit", the model
    # wrote "exceeds the limit by a factor of 421.3".
    against_limit = (
        {"dollars_over_review_limit": str(total - review_limit)}
        if total > review_limit
        else {"percent_of_review_limit_used": str(percent(total, review_limit))}
    )
    return {
        "line_count": len(claim.lines),
        "service_days": (claim.service_to - claim.service_from).days + 1,
        "largest_line_number": largest.line_number,
        "largest_line_percent_of_total": str(
            percent(largest.charge_amount, claim.total_charge_amount)
        ),
        "review_limit": str(review_limit),
        **against_limit,
    }


def policy_rules(claim: Claim, review_limit: Decimal) -> list[PolicyRule]:
    """Fictional rules for synthetic data."""
    total = claim.total_charge_amount
    within = total <= review_limit
    # Compare exact amounts: percent() is rounded for display.
    near = total * 100 >= review_limit * NEAR_LIMIT_PERCENT
    return [
        PolicyRule(
            rule="amount_is_positive",
            passed=total > 0,
            detail="The total charge must be more than zero",
        ),
        PolicyRule(
            rule="amount_within_review_limit",
            passed=within,
            detail="The total charge must not exceed the review limit",
        ),
        PolicyRule(
            rule="amount_not_close_to_limit",
            passed=not (within and near),
            detail=f"Totals at {NEAR_LIMIT_PERCENT}% or more of the limit get a second look",
        ),
        PolicyRule(
            rule="medical_claim_has_diagnosis",
            passed=claim.claim_type not in MEDICAL or bool(claim.diagnosis_codes),
            detail="Professional and institutional claims need a diagnosis code",
        ),
    ]


def rules_result(claim: Claim, review_limit: Decimal) -> dict[str, Any]:
    return {"rules": [rule.model_dump() for rule in policy_rules(claim, review_limit)]}


# What each tool returns for a claim. The order is the order the agent must follow.
TOOL_RESULTS: dict[str, Callable[[Claim, Decimal], dict[str, Any]]] = {
    "read_claim": lambda claim, _limit: view_for_model(claim),
    "analyze_claim": claim_facts,
    "check_policy_rules": rules_result,
}


def digest(result: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()


def tool_evidence(
    name: str, claim: Claim, claim_sha256: str, review_limit: Decimal
) -> ToolEvidence:
    """Proof that a tool ran on one exact file and returned one exact result."""
    result = TOOL_RESULTS[name](claim, review_limit)
    return ToolEvidence(tool=name, claim_sha256=claim_sha256, result_sha256=digest(result))
