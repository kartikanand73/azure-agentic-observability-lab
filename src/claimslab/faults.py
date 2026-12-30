"""Deliberate failures for demonstrations. Off unless FAULT_INJECTION is `enabled`.

They apply only to blobs under claims/incoming/fault/<name>/, so other claims are never affected.
"""

import os

DISPATCH_CRASH = "dispatch-crash"  # message sent, then a crash before the state is saved
START_CRASH = "start-crash"  # job saved, then a crash before the orchestration starts
QUEUE_DELAY = "queue-delay"  # the message is hidden for a while
WORKER_DELAY = "worker-delay"  # slow work outside the agent
AGENT_DELAY = "agent-delay"  # slow work inside the agent
AGENT_FAILURE = "agent-failure"  # the first attempt fails, the next succeeds
AGENT_OUTAGE = "agent-outage"  # every attempt fails
RESULT_CRASH = "result-crash"  # the agent answered, then a crash before the result is saved
ALL = frozenset(
    {
        DISPATCH_CRASH, START_CRASH, QUEUE_DELAY, WORKER_DELAY,
        AGENT_DELAY, AGENT_FAILURE, AGENT_OUTAGE, RESULT_CRASH,
    }
)  # fmt: skip
DELAY_SECONDS = 45
PREFIX = "incoming/fault/"


class InjectedCrash(BaseException):
    """Stands in for a killed process, so ordinary error handling must not catch it."""


def fault_for(blob_name: str) -> str | None:
    if os.getenv("FAULT_INJECTION") != "enabled" or not blob_name.startswith(PREFIX):
        return None
    name = blob_name.removeprefix(PREFIX).partition("/")[0]
    return name if name in ALL else None
