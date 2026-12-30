"""Builds workbook.json from the queries in queries/, so the two can't drift apart.

Run: python workbook/build.py
"""

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "workbook" / "workbook.json"
WORKSPACE, SERVICEBUS = "__WORKSPACE_ID__", "__SERVICEBUS_ID__"
LOGS = {"queryType": 0, "resourceType": "microsoft.operationalinsights/workspaces"}
RANGE = {"timeContext": {"durationMs": 0}, "timeContextFromParameter": "TimeRange"}
JOBS_BY_STATE = "| summarize jobs = count() by state | order by jobs desc"
ONLY_ONE = '| where "{CorrelationId}" == "" or correlation_id == "{CorrelationId}"'
STATES = {
    "COMPLETED": "green", "FAILED": "redBright", "REJECTED": "orange", "PROCESSING": "blue",
    "QUEUED": "lightBlue", "DISPATCHING": "lightBlue", "INGESTED": "gray",
}  # fmt: skip


def kql(name: str, *extra: str) -> str:
    text = (ROOT / "queries" / f"{name}.kql").read_text(encoding="utf-8").strip()
    return "\n".join([text.replace("PASTE-CORRELATION-ID", "{CorrelationId}"), *extra])


def text(body: str) -> dict[str, Any]:
    return {"type": 1, "content": {"json": body}}


def logs(
    title: str, query: str, show: str = "table", width: int = 100, **more: Any
) -> dict[str, Any]:
    content = {
        "version": "KqlItem/1.0", "query": query, "size": 0 if show == "table" else 1,
        "title": title, "visualization": show, "crossComponentResources": [WORKSPACE],
        "noDataMessage": "Nothing in this time range.", **LOGS, **RANGE, **more,
    }  # fmt: skip
    return {"type": 3, "content": content, "customWidth": str(width)}


def queue_metric(title: str, metric: str) -> dict[str, Any]:
    kind = "microsoft.servicebus/namespaces"
    content = {
        "version": "MetricsItem/2.0", "size": 1, "chartType": 2, "resourceType": kind,
        "metricScope": 0, "resourceIds": [SERVICEBUS], **RANGE,
        "metrics": [{
            "namespace": kind, "metric": f"{kind}--{metric}", "aggregation": 3,
            "splitBy": "EntityName",
        }],
        "title": title, "gridSettings": {"rowLimit": 100},
    }  # fmt: skip
    return {"type": 10, "content": content, "customWidth": "50"}


def grid(state_column: str | None = None) -> Any:
    columns: list[dict[str, Any]] = []
    if state_column:
        colors = [
            {"operator": "==", "thresholdValue": s, "representation": c, "text": "{0}"}
            for s, c in STATES.items()
        ]
        colors.append({"operator": "Default", "representation": "gray", "text": "{0}"})
        columns.append({
            "columnMatch": state_column, "formatter": 18,
            "formatOptions": {"thresholdsOptions": "colors", "thresholdsGrid": colors},
        })  # fmt: skip
    return {"gridSettings": {"formatters": columns, "filter": True, "rowLimit": 500}}


def tab(name: str, *items: dict[str, Any]) -> dict[str, Any]:
    content = {"version": "NotebookGroup/1.0", "groupType": "editable", "items": list(items)}
    condition = {"parameterName": "View", "comparison": "isEqualTo", "value": name}
    return {"type": 12, "content": content, "conditionalVisibility": condition}


def build() -> dict[str, Any]:
    parameters = {
        "type": 9,
        "content": {
            "version": "KqlParameterItem/1.0", "style": "pills", **LOGS,
            "parameters": [
                {
                    "id": "4f1d7f0e-0f43-4c55-9d1d-000000000001", "version": "KqlParameterItem/1.0",
                    "name": "TimeRange", "label": "Time range", "type": 4, "isRequired": True,
                    "value": {"durationMs": 3_600_000},
                    "typeSettings": {
                        "selectableValues": [
                            {"durationMs": h * 3_600_000} for h in (1, 4, 24, 72, 168)
                        ],
                        "allowCustom": True,
                    },
                },
                {
                    "id": "4f1d7f0e-0f43-4c55-9d1d-000000000002", "version": "KqlParameterItem/1.0",
                    "name": "CorrelationId", "label": "Correlation ID", "type": 1, "value": "",
                    "description": "Click a claim in the list, or paste an ID. Empty shows all.",
                },
            ],
        },
    }  # fmt: skip
    views = ["Business operations", "Platform health", "Agent operations"]
    tabs = {
        "type": 11,
        "content": {
            "version": "LinkItem/1.0", "style": "tabs",
            "links": [
                {
                    "id": f"tab-{i}", "cellValue": "View", "linkTarget": "parameter",
                    "linkLabel": view, "subTarget": view, "preText": "", "style": "link",
                }
                for i, view in enumerate(views)
            ],
        },
    }  # fmt: skip
    pick: Any = {"exportFieldName": "correlation_id", "exportParameterName": "CorrelationId"}
    one = {
        "conditionalVisibility": {
            "parameterName": "CorrelationId", "comparison": "isNotEqualTo", "value": "",
        }
    }  # fmt: skip

    def for_one(item: dict[str, Any]) -> dict[str, Any]:
        return {**item, **one}

    state = kql("current_state")
    tiles: Any = {
        "tileSettings": {
            "titleContent": {"columnMatch": "state", "formatter": 1},
            "leftContent": {"columnMatch": "jobs", "formatter": 12},
            "showBorder": True,
        }
    }
    business = tab(
        views[0],
        logs("Claims by current state", f"{state}\n{ONLY_ONE}\n{JOBS_BY_STATE}", "tiles", **tiles),
        logs("Claims. Click one to see where its time went.", f"{state}\n{ONLY_ONE}", **pick, **grid("state")),
        for_one(logs("Where its time went (seconds)", kql("where_time_went"), "barchart", 50)),
        for_one(logs("What happened to it", kql("timeline"), width=50)),
        for_one(logs("Its traces", kql("trace_ids"))),
        for_one(logs("Its timed steps", kql("spans"))),
        logs("Why claims were rejected", f"{state}\n| where state == 'REJECTED'\n| summarize claims = count() by reason", "piechart", 50),
        logs("Claims waiting longest", f"{state}\n| where state !in ('COMPLETED', 'FAILED', 'REJECTED')\n| extend waiting_minutes = round((now() - first_seen) / 1m, 1)\n| top 10 by waiting_minutes", width=50, **pick),
    )  # fmt: skip
    platform = tab(
        views[1],
        queue_metric("Dead-lettered messages", "DeadletteredMessages"),
        queue_metric("Waiting messages", "ActiveMessages"),
        logs("Time by stage (seconds)", kql("slowest_stage"), width=50),
        logs("Waiting and working time (seconds)", kql("waiting_vs_working"), "linechart", 50),
        logs("Failures, retries and recoveries", kql("failures_and_retries", ONLY_ONE), **pick),
        logs("Function runs", "AppRequests\n| summarize runs = count(), failed = countif(Success == false), p95_seconds = round(percentile(DurationMs, 95) / 1000, 2) by function = Name, service = AppRoleName\n| order by runs desc", width=50),
        logs("Stuck-job check. No recent row means the check itself is down.", "AppEvents\n| where Name == 'stuck_jobs_checked'\n| project TimeGenerated, stuck_jobs = toint(Properties['count'])\n| top 10 by TimeGenerated", width=50),
    )  # fmt: skip
    agent = tab(
        views[2],
        logs("Agent calls", kql("agent_calls", ONLY_ONE), **pick),
        logs("Response time (seconds)", kql("agent_calls", "| summarize median = percentile(seconds, 50), p95 = percentile(seconds, 95) by bin(TimeGenerated, 5m)"), "linechart", 50),
        logs("Tokens", kql("agent_calls", "| summarize input = sum(input_tokens), output = sum(output_tokens) by bin(TimeGenerated, 5m)"), "barchart", 50),
        logs("Tool calls", "AppEvents\n| where Name == 'agent_tool_called'\n| extend p = Properties, correlation_id = tostring(Properties.correlation_id)\n" + ONLY_ONE + "\n| summarize calls = count(), failed = countif(tostring(p.outcome) != 'ok') by tool = tostring(p.tool)", width=50),
        logs("Answers refused or corrected by code", kql("agent_calls", ONLY_ONE, "| where outcome != 'ok' or unsupported_figures > 0"), width=50, **pick),
    )  # fmt: skip
    intro = text(
        "## Claims lab\nSynthetic claims only. Pick a claim to follow it through every view."
    )
    return {
        "version": "Notebook/1.0",
        "items": [
            {**item, "name": f"item-{i}"}
            for i, item in enumerate([intro, parameters, tabs, business, platform, agent])
        ],
        "fallbackResourceIds": [WORKSPACE],
        "$schema": "https://github.com/Microsoft/Application-Insights-Workbooks/blob/master/schema/workbook.json",
    }


def render() -> str:
    return json.dumps(build(), indent=2) + "\n"


if __name__ == "__main__":
    OUTPUT.write_text(render(), encoding="utf-8", newline="\n")
    print(f"Wrote {OUTPUT.name}")
