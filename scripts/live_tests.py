"""Tests against the real deployment. Needs fault_injection = true. About 20 agent calls.

    python scripts/live_tests.py workflows    results, duplicates, failures, traces, privacy
    python scripts/live_tests.py queries      every saved query and Workbook query runs
    python scripts/live_tests.py alerts       which alerts fired, from Azure's own alert history
    python scripts/live_tests.py received --note "email at 10:42"    a person got the alert

Each run writes a report to evidence/, which git ignores until you choose what to publish.
"""

import argparse
import json
import secrets
import sys
import uuid
from datetime import UTC, datetime
from typing import Any

import operate
import requests
from common import ROOT, Azure, lab, saved_query, wait_for

from claimslab import faults
from claimslab.identity import job_id_for, source_from_event
from claimslab.lifecycle import STAGES, TERMINAL, breakdown

CLAIMS = ROOT / "data" / "claims"
EVIDENCE = ROOT / "evidence"
BELOW = "02-professional-multi-line.json"
AT_LIMIT = "11-professional-at-threshold.json"
ABOVE = "12-professional-above-threshold.json"
INVALID = "08-invalid-missing-claim-id.json"
# AppGenAIContent is where Azure can move long prompts to.
TABLES = "AppEvents, AppTraces, AppRequests, AppDependencies, AppExceptions, AppGenAIContent"


class Report:
    def __init__(self, kind: str) -> None:
        self.kind, self.checks, self.facts = kind, [], {}  # type: ignore[var-annotated]
        self.started = datetime.now(UTC)

    def check(self, name: str, passed: bool, detail: str = "") -> bool:
        self.checks.append({"check": name, "passed": bool(passed), "detail": detail})
        print(f"{'PASS' if passed else 'FAIL'}  {name}  {detail}")
        return bool(passed)

    def save(self) -> int:
        EVIDENCE.mkdir(exist_ok=True)
        name = f"{self.kind}-{lab().workflow_mode}-{self.started:%Y%m%d-%H%M%S}.json"
        body = {
            "kind": self.kind, "workflow_mode": lab().workflow_mode, "region": lab().location,
            "command": f"python scripts/live_tests.py {self.kind}",
            "started": self.started.isoformat(), "finished": datetime.now(UTC).isoformat(),
            "checks": self.checks, "facts": self.facts,
        }  # fmt: skip
        (EVIDENCE / name).write_text(json.dumps(body, indent=2, default=str), encoding="utf-8")
        failed = sum(not c["passed"] for c in self.checks)
        print(f"\n{len(self.checks) - failed} passed, {failed} failed. Saved evidence/{name}")
        return 1 if failed else 0


class Live:
    def __init__(self) -> None:
        self.azure, self.run = Azure(), secrets.token_hex(4)

    def upload(
        self, file: str, fault: str | None = None, body: bytes | None = None
    ) -> dict[str, str]:
        folder = f"incoming/fault/{fault}" if fault else "incoming"
        name = f"{folder}/{self.run}-{uuid.uuid4().hex[:6]}-{file}"
        blob = self.azure.blob_service.get_blob_client(lab().claims_container, name)
        saved = blob.upload_blob(body if body is not None else (CLAIMS / file).read_bytes())
        source = source_from_event(blob.url, saved["etag"])
        return {"id": job_id_for(source), "url": blob.url, "etag": source.etag}

    def finish(self, job_id: str, minutes: float = 12) -> dict[str, Any]:
        def done() -> Any:
            job = self.azure.store.get(job_id)
            return job if job and job["status"] in TERMINAL else None

        return wait_for(f"job {job_id}", done, minutes) or {"status": "TIMED_OUT", "history": []}


def seconds(job: dict[str, Any], stage: str) -> float:
    return breakdown(job)[stage] / 1000 if job["history"] else 0.0


def workflows() -> int:
    if not lab().fault_injection:
        sys.exit("Set fault_injection = true in terraform.tfvars and deploy first.")
    live, report = Live(), Report("workflows")
    scheduled = lab().workflow_mode == "scheduled"
    print(f"Mode: {lab().workflow_mode}. Correlation IDs start appearing below.\n")

    marks = {
        "name": f"SENTINEL-{secrets.token_hex(6)}",
        "member_id": f"MBR-{secrets.randbelow(10**6):06d}",
        "npi": f"{secrets.randbelow(9 * 10**9) + 10**9}",
    }
    secret = json.loads((CLAIMS / BELOW).read_bytes())
    secret["provider"] = {"name": marks["name"], "npi": marks["npi"]}
    secret["member_id"] = marks["member_id"]

    jobs = {
        "below": live.upload(BELOW),
        "at limit": live.upload(AT_LIMIT),
        "above": live.upload(ABOVE),
        "invalid": live.upload(INVALID),
        "private": live.upload(BELOW, body=json.dumps(secret).encode()),
        "slow worker": live.upload(BELOW, faults.WORKER_DELAY),
        "slow agent": live.upload(BELOW, faults.AGENT_DELAY),
        "one failure": live.upload(BELOW, faults.AGENT_FAILURE),
        "outage": live.upload(BELOW, faults.AGENT_OUTAGE),
    }
    send_duplicate(live, jobs["above"])
    done = {name: live.finish(job["id"], 25) for name, job in jobs.items()}
    # A crash ends the whole process, along with any other claim in it, so these run alone.
    crashes = (
        {"lost handoff": faults.DISPATCH_CRASH, "lost result": faults.RESULT_CRASH}
        if scheduled else {"lost handoff": faults.START_CRASH}
    )  # fmt: skip
    for name, fault in crashes.items():
        jobs[name] = live.upload(BELOW, fault)
        done[name] = live.finish(jobs[name]["id"], 25)
    report.facts["correlation_ids"] = {name: job["id"] for name, job in jobs.items()}

    for name, review in (("below", False), ("at limit", True), ("above", True)):
        job = done[name]
        ok = job["status"] == "COMPLETED" and job["result"]["needs_review"] is review
        report.check(f"{name}: completed, needs review is {review}", ok, job["status"])
    job = done["invalid"]
    report.check(
        "invalid: rejected with a safe reason",
        job["status"] == "REJECTED"
        and job["reasons"] == [{"field": "claim_id", "code": "missing"}],
        job["status"],
    )
    for name, stage in (("slow worker", "worker_ms"), ("slow agent", "agent_ms")):
        found = done[name]
        slow = seconds(found, stage)
        report.check(f"{name}: the delay is in {stage}", slow >= 45, f"{slow:.1f} s")
    job = done["one failure"]
    report.check(
        "one failure: retried, then completed",
        job["status"] == "COMPLETED" and job["worker_attempts"] == 2, job["status"],
    )  # fmt: skip
    report.check("outage: ends in FAILED", done["outage"]["status"] == "FAILED")
    for name in ("lost handoff", "lost result"):
        if name in done:
            ends = [s["to"] for s in done[name]["history"]].count("COMPLETED")
            report.check(f"{name}: recovered, one result", ends == 1, done[name]["status"])
    report.facts["seconds"] = {
        name: {s[:-3]: seconds(j, s) for s in (*STAGES, "total_ms")}
        for name, j in done.items() if j["history"]
    }  # fmt: skip

    replay(live, report, jobs["outage"]["id"], scheduled)
    telemetry(live, report, jobs, done, marks)
    return report.save()


def send_duplicate(live: Live, job: dict[str, str]) -> None:
    """The same event again, as Event Grid would send it. Its delivery is at least once."""
    from azure.servicebus import ServiceBusMessage

    event = {
        "id": str(uuid.uuid4()), "eventType": "Microsoft.Storage.BlobCreated",
        "eventTime": datetime.now(UTC).isoformat(),
        "data": {"url": job["url"], "eTag": job["etag"], "contentLength": 1000},
    }  # fmt: skip
    with live.azure.bus.get_queue_sender(lab().ingestion_queue) as sender:
        sender.send_messages(ServiceBusMessage(json.dumps(event)))


def replay(live: Live, report: Report, failed: str, scheduled: bool) -> None:
    if scheduled:
        letters = wait_for(
            "the dead letter",
            lambda: [m for m in operate.dead_letters(live.azure) if m["job_id"] == failed], 5,
        )  # fmt: skip
        report.check("outage: its message is in the dead-letter queue", bool(letters))
    new_id = operate.replay_job(live.azure, failed)
    new = live.finish(new_id, 15)
    old = live.azure.store.get(failed)
    report.check(
        "replay: a new linked job completes, the old one stays FAILED",
        new["status"] == "COMPLETED" and new["replay_of"] == failed
        and old is not None and old["status"] == "FAILED",
    )  # fmt: skip
    again = operate.replay_job(live.azure, failed)
    report.check("replay: asking twice gives the same job", again == new_id)
    if scheduled:
        left = [m for m in operate.dead_letters(live.azure) if m["job_id"] == failed]
        report.check("replay: the dead letter is gone", not left)
    report.facts["replay"] = {"failed": failed, "replayed_as": new_id}


def telemetry(live: Live, report: Report, jobs: Any, done: Any, marks: dict[str, str]) -> None:
    print("\nWaiting for telemetry to arrive.")
    query = live.azure.query
    # Earlier deployments may have logged more, so the privacy checks only look at this run.
    since = f"where TimeGenerated > datetime({report.started.isoformat()})"
    last = jobs["private"]["id"]

    def arrived() -> Any:
        rows = query(saved_query("timeline", last), 4)
        return rows if any(r["stage"] == "COMPLETED" for r in rows) else None

    if not report.check("telemetry arrived", bool(wait_for("telemetry", arrived, 20, 30))):
        return
    states = {r["job_id"]: r["state"] for r in query(saved_query("current_state"), 4)}
    wrong = [n for n, j in jobs.items() if states.get(j["id"]) != done[n]["status"]]
    report.check("dashboard states match Cosmos DB", not wrong, ", ".join(wrong))
    duplicates = query(
        f"AppEvents | where Name == 'duplicate_event_ignored' "
        f"and tostring(Properties.job_id) == '{jobs['above']['id']}'", 4,
    )  # fmt: skip
    report.check("duplicate delivery was seen and ignored", bool(duplicates))

    calls = query(saved_query("agent_calls"), 4)
    call = next((c for c in calls if c["correlation_id"] == last and c["outcome"] == "ok"), None)
    report.check("agent latency and tokens are recorded", bool(call and call["input_tokens"]))
    timeline = query(saved_query("timeline", last), 4)
    caller = {r["trace_id"] for r in timeline if r["event"] == "agent_started"}
    # Reported, not assumed: Foundry could start a new trace at its own boundary.
    joined = call is not None and call["agent_trace_id"] in caller
    report.check("the agent continues the caller's trace", joined)
    spans = query(saved_query("spans", last), 4)
    names = sorted({s["step"] for s in spans})
    report.facts["span_names"] = names
    report.facts["trace_ids"] = query(saved_query("trace_ids", last), 4)
    # The span names of the GenAI conventions. Which of them Foundry exposes is a finding.
    for kind, prefix in (("model", "chat"), ("tool", "execute_tool")):
        report.check(f"{kind} calls have spans", any(n.startswith(prefix) for n in names))

    summary = str(done["private"].get("result", {}).get("summary", ""))
    looked_for = {**marks, "model's words": summary[:60]}
    for what, value in looked_for.items():
        if len(value) < 8:
            continue
        safe = value.replace("\\", "\\\\").replace('"', '\\"')
        hits = query(
            f'search in ({TABLES}) "{safe}" | {since} | summarize n = count() by $table', 4
        )
        report.check(f"privacy: {what} is not in telemetry", not hits, str(hits or ""))
    content = "gen_ai.input.messages", "gen_ai.output.messages", "gen_ai.system_instructions"
    keys = ", ".join(f'"{k}"' for k in content)
    hits = query(
        f"union AppDependencies, AppRequests, AppTraces, AppEvents | {since} "
        f"| mv-expand key = bag_keys(Properties) to typeof(string) | where key in ({keys}) "
        "| summarize n = count() by key, AppRoleName", 4,
    )  # fmt: skip
    report.check("privacy: no prompt or answer fields on any span", not hits, str(hits or ""))
    # This table always gets a row per model and tool span. The content columns must stay empty.
    columns = "InputMessages, OutputMessages, SystemInstructions, ToolCallArguments, ToolCallResult"
    hits = query(
        f"AppGenAIContent | {since} | extend content = strcat({columns}) "
        "| where isnotempty(content) | summarize n = count() by RoleName", 4,
    )  # fmt: skip
    report.check("privacy: Azure's table for prompts has no content", not hits, str(hits or ""))
    stored = json.dumps(live.azure.store.get(last))
    report.check(
        "privacy: private fields are not in the job", not any(v in stored for v in marks.values())
    )


def alerts() -> int:
    """Asks Azure for its alert history. A fired alert is not yet a received one."""
    report = Report("alerts")
    token = Azure().credential.get_token("https://management.azure.com/.default").token
    subscription = lab().claims_scope.split("/resourceGroups")[0]
    answer = requests.get(
        f"https://management.azure.com{subscription}/providers/Microsoft.AlertsManagement/alerts",
        params={
            "api-version": "2019-03-01", "timeRange": "1d",
            "targetResourceGroup": lab().resource_group,
        },
        headers={"Authorization": f"Bearer {token}"}, timeout=60,
    )  # fmt: skip
    answer.raise_for_status()
    found = answer.json()["value"]
    rows = [
        {
            "rule": a["properties"]["essentials"]["alertRule"].rpartition("/")[2],
            "fired": a["properties"]["essentials"]["startDateTime"],
            "condition": a["properties"]["essentials"]["monitorCondition"],
        }
        for a in found
    ]
    report.facts["alerts"] = rows
    operate.table(rows) if rows else print("No alerts yet.")
    for rule in ("alert-failed-jobs", "alert-dead-letters"):
        report.check(f"{rule} fired", any(r["rule"].startswith(rule) for r in rows))
    print("Fired is not received. Check the inbox, then record it with: live_tests.py received")
    return report.save()


def queries() -> int:
    """Run every saved query, and every query inside the Workbook, against the real logs."""
    report, azure = Report("queries"), Azure()
    latest = azure.query(saved_query("current_state"), 24)
    if not latest:
        sys.exit("There are no jobs in the logs yet. Run the workflows action first.")
    chosen = next((r for r in latest if r["state"] == "COMPLETED"), latest[0])["correlation_id"]
    found = {
        path.stem: saved_query(path.stem, chosen)
        for path in sorted((ROOT / "queries").glob("*.kql"))
    }
    workbook = json.loads((ROOT / "workbook" / "workbook.json").read_text(encoding="utf-8"))
    for view in (i for i in workbook["items"] if i["type"] == 12):
        for item in (i for i in view["content"]["items"] if i["type"] == 3):
            name = f"{view['conditionalVisibility']['value']}: {item['content']['title']}"
            found[name] = item["content"]["query"].replace("{CorrelationId}", chosen)
    for name, text in found.items():
        try:
            rows = azure.query(text, 24)
            report.check(name, True, f"{len(rows)} rows")
        except Exception as error:  # noqa: BLE001 - every broken query should be listed
            report.check(name, False, str(error).replace("\n", " ")[:600])
    return report.save()


def received(note: str) -> int:
    report = Report("received")
    report.check("a person confirmed the notification", bool(note.strip()), note)
    return report.save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("action", choices=("workflows", "queries", "alerts", "received"))
    parser.add_argument("--note", default="")
    chosen = parser.parse_args()
    if chosen.action == "received":
        sys.exit(received(chosen.note))
    sys.exit({"workflows": workflows, "queries": queries, "alerts": alerts}[chosen.action]())
