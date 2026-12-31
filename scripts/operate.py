"""What an operator does during an incident. See docs/runbook.md.

python scripts/operate.py job <job or correlation ID>
python scripts/operate.py trace <correlation ID>
python scripts/operate.py stuck
python scripts/operate.py dead-letters
python scripts/operate.py replay <job ID>            run a FAILED job again as a new, linked job
python scripts/operate.py replay-upload <message ID> send a dead-lettered upload event again
"""

import argparse
import json
import sys
from datetime import UTC, datetime
from typing import Any

from common import Azure, lab, saved_query, use_telemetry

from claimslab.lifecycle import STAGES, breakdown
from claimslab.operations import NotReplayable, replay


def table(rows: list[dict[str, Any]]) -> None:
    if not rows:
        print("Nothing found. New telemetry takes a few minutes to appear.")
        return
    names = list(rows[0])
    text = [[str(r[n])[:60] if r[n] is not None else "" for n in names] for r in rows]
    widths = [max(len(n), *(len(t[i]) for t in text)) for i, n in enumerate(names)]
    for line in [names, ["-" * w for w in widths], *text]:
        print("  ".join(c.ljust(w) for c, w in zip(line, widths, strict=True)))


def job(azure: Azure, job_id: str) -> None:
    found = azure.store.get(job_id)
    if found is None:
        sys.exit("There is no such job.")
    print(f"State: {found['status']}   correlation ID: {found['correlation_id']}")
    if found.get("replay_of"):
        print(f"Replay of: {found['replay_of']}")
    keys = ("at", "from", "to", "reason", "component", "trace_id")
    table([{k: step[k] for k in keys} for step in found["history"]])
    times = breakdown(found)
    slowest = max(STAGES, key=lambda s: times[s])
    print("\nSeconds:", ", ".join(f"{s[:-3]} {times[s] / 1000:.1f}" for s in STAGES))
    print(f"Slowest: {slowest[:-3]}   total: {times['total_ms'] / 1000:.1f}")


def trace(azure: Azure, correlation_id: str) -> None:
    for title, name in (("Traces", "trace_ids"), ("Timed steps", "spans")):
        print(f"\n{title}")
        table(azure.query(saved_query(name, correlation_id)))


def minutes_since(moment: str) -> float:
    age = datetime.now(UTC) - datetime.fromisoformat(moment)
    return round(age.total_seconds() / 60, 1)


def stuck(azure: Azure) -> None:
    rows = [
        {
            "job_id": j["job_id"], "state": j["status"],
            "minutes": minutes_since(j["created_at"]),
            "attempts": j["worker_attempts"],
        }
        for j in azure.store.unfinished()
    ]  # fmt: skip
    table(rows) if rows else print("Every job is finished.")


def _dead(azure: Azure, queue: str) -> Any:
    from azure.servicebus import ServiceBusSubQueue

    return azure.bus.get_queue_receiver(queue, sub_queue=ServiceBusSubQueue.DEAD_LETTER)


def dead_letters(azure: Azure) -> list[dict[str, Any]]:
    """Looks without taking anything. Never prints a message body."""
    rows = []
    for queue in (lab().ingestion_queue, lab().processing_queue):
        with _dead(azure, queue) as receiver:
            for m in receiver.peek_messages(max_message_count=50):
                properties = {
                    (k.decode() if isinstance(k, bytes) else k): v
                    for k, v in (m.application_properties or {}).items()
                }
                job_id = properties.get("job_id", "")
                rows.append({
                    "queue": queue, "message_id": m.message_id, "reason": m.dead_letter_reason,
                    "deliveries": m.delivery_count, "since": m.enqueued_time_utc,
                    "job_id": job_id.decode() if isinstance(job_id, bytes) else job_id,
                })  # fmt: skip
    return rows


def _settle(azure: Azure, queue: str, wanted: Any, before: Any = None) -> int:
    """Remove the dead letters that `wanted` accepts, and put the others back."""
    settled = 0
    with _dead(azure, queue) as receiver:
        messages = receiver.receive_messages(max_message_count=50, max_wait_time=5)
        for message in messages:
            if wanted(message):
                if before:
                    before(message)
                receiver.complete_message(message)
                settled += 1
            else:
                receiver.abandon_message(message)
    return settled


def replay_job(azure: Azure, job_id: str) -> str:
    use_telemetry()
    try:
        new_id, created = replay(azure.store, job_id)
    except NotReplayable as error:
        sys.exit(f"Not replayed: {error}.")
    print(f"{'Created' if created else 'Already replayed as'} job {new_id}")
    # The new job replaces the old message, so the old one can go.
    removed = _settle(
        azure, lab().processing_queue, lambda m: json.loads(str(m)).get("job_id") == job_id
    )
    print(f"Removed {removed} dead-lettered message{'' if removed == 1 else 's'} of the old job.")
    return new_id


def replay_upload(azure: Azure, message_id: str) -> None:
    """Safe to repeat: the same upload always leads to the same job ID."""
    from azure.servicebus import ServiceBusMessage

    def send_again(message: Any) -> None:
        with azure.bus.get_queue_sender(lab().ingestion_queue) as sender:
            sender.send_messages(ServiceBusMessage(str(message), message_id=message.message_id))

    count = _settle(azure, lab().ingestion_queue, lambda m: m.message_id == message_id, send_again)
    print("Sent again." if count else "There is no such dead-lettered message.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("job", "trace", "replay", "replay-upload"):
        actions.add_parser(name).add_argument("id")
    for name in ("stuck", "dead-letters"):
        actions.add_parser(name)
    chosen = parser.parse_args()
    clients = Azure()
    if chosen.action == "stuck":
        stuck(clients)
    elif chosen.action == "dead-letters":
        found = dead_letters(clients)
        table(found) if found else print("No dead-lettered messages.")
    else:
        {"job": job, "trace": trace, "replay": replay_job, "replay-upload": replay_upload}[
            chosen.action
        ](clients, chosen.id)
