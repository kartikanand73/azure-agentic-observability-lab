# Runbook

Run these from the repository after `az login`.

## Find a job

Open the **Claims lab** Workbook, stay on *Business operations*, and click a claim. Or, with an ID:

```bash
uv run python scripts/operate.py job <job or correlation ID>
```

This reads Cosmos DB, so it is right even when logs are late. It prints every state change and how long each stage took.

| Stage | Slow here means |
| --- | --- |
| `ingestion` | Events or the first queue are behind |
| `scheduler_wait` | Normal, up to one timer period |
| `dispatch`, `queue_wait` | The queue is behind, or workers aren't running |
| `worker` | Slow storage or function start, retries, or waiting between them |
| `agent` | The model, a tool, or the agent starting up |

## Read a trace

```bash
uv run python scripts/operate.py trace <correlation ID>
```

It lists the traces of that claim, then their timed steps. Copy a trace ID into Application Insights > Search for the picture. Several traces for one claim is normal in scheduled mode.

## Answer an alert

**Dead letters** (`alert-dead-letters`)

1. `uv run python scripts/operate.py dead-letters` shows the queue, reason and job ID.
2. `uv run python scripts/operate.py job <job ID>` shows why it failed.
3. Fix the cause, then replay.

**Failed jobs** (`alert-failed-jobs`): open *Platform health* and read the reason. `agent_http_403` is a missing role. `agent_http_429` is the model's rate limit. `agent_timeout` is a slow agent. Many jobs with the same reason point to one cause.

**Stuck jobs** (`alert-stuck-jobs`): `uv run python scripts/operate.py stuck` lists them. All in `INGESTED`: the timer isn't running. All in `QUEUED`: the worker isn't. If the stuck-job check itself has no recent row in the Workbook, the function app is down.

**Undelivered events** (`alert-undelivered-events`): Event Grid couldn't reach the queue. The event is a file in the `undelivered-events` container of the `stdead...` storage account. Fix the queue or its role, then upload the claim again.

## Replay safely

```bash
uv run python scripts/operate.py replay <job ID>                  # a FAILED job
uv run python scripts/operate.py replay-upload <message ID>       # an upload event that never became a job
```

- A replay makes a **new** job linked to the old one. The old job stays `FAILED`, so history isn't rewritten.
- Asking twice is safe. The new ID comes from the old one, so the second request finds the first.
- Don't replay `REJECTED` claims. The file is wrong, so correct it and upload it again.
- Don't move dead-lettered job messages back by hand. The worker ignores messages of finished jobs.
