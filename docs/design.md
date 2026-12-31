# Design and known limits

## Rules

| Total | Result |
| --- | --- |
| Below 90% of the limit | Completed, no review |
| 90% to 100% of the limit | Completed, needs review: close to the limit |
| Exactly $5,000.00 | Within the limit, but needs review because it is close to it |
| Above the limit | Completed, needs review |
| Missing or malformed fields, or lines that don't add up | `REJECTED` with field names and codes only |

These are the AWS rules, unchanged. Amounts are decimals calculated by code. The model never decides a total or a flag. If its text contains a figure that the claim doesn't support, code replaces the text.

## Where a crash can happen

| Crash | What repairs it | What can repeat |
| --- | --- | --- |
| Queue message sent, state not saved | The worker accepts a job in `DISPATCHING` | Nothing |
| State saved, message lost | The dispatcher sends again after a two-minute lease | A message. The second copy is ignored |
| Agent answered, result not saved | The dispatcher or Durable Functions runs the step again | **The model call.** Only one result is saved |
| Job saved, orchestration not started | The event is delivered again, or the reconciler starts it | Nothing. The job ID is the orchestration ID |
| Orchestration dies | The reconciler marks the job `FAILED` | Nothing |

A model call can't be made exactly once, because no transaction covers both the model and the database. Saving can: Cosmos DB accepts a change only if nobody changed the job since it was read.

## Traces

In scheduled mode a claim normally has two traces, **linked** but not joined: the upload, and everything from dispatch to the agent. Joining them would make the timer's wait look like work. A claim that was recovered or sent again has one more trace per dispatch. `queries/trace_ids.kql` lists every trace of a correlation ID.

Azure carries the sender's trace through Service Bus by itself, so the worker continues the dispatcher's trace. The first live run showed the catch: all claims of one timer run shared one trace. Each dispatch now starts its own, linked to the timer and to the upload.

The worker sends a W3C `traceparent` header to the agent, and Foundry keeps it. The agent's model and tool calls appear as `chat` and `execute_tool` spans.

## Privacy

- Only fields on the allow-list in `telemetry.py` can be logged. Any other field raises an error.
- Failed spans keep the type of an error, never its text.
- The model sees totals, codes and counts. It doesn't see the member ID, provider name or provider number.
- **The Foundry agent host records prompts and answers by default.** This lab turns that off in three places: `agent/main.py`, the agent's settings and the function app's settings.
- **Foundry's own service records them too, and has no switch.** If the Foundry project is connected to Application Insights, spans with the role name `responsesapi` contain the full prompts, tool results and answers, whatever the agent's settings are. The first live run found this. The lab therefore leaves the project unconnected, and the agent sends its own telemetry through `AGENT_TELEMETRY_CONNECTION`. The price is that Foundry's portal shows no traces for this project.
- Not under this lab's control: what Foundry keeps for abuse monitoring and in its own session storage. Check Microsoft's data policy before using real data.

## Differences from the AWS lab

| | AWS | Azure |
| --- | --- | --- |
| Upload event | EventBridge to SQS | Event Grid to Service Bus |
| File version | S3 version ID | ETag, because the event has no version ID |
| Jobs and history | Two DynamoDB tables | One Cosmos DB document per job, so state and history can't disagree |
| Compute identity | One role per function | One identity for the function app, because functions in an app share it |
| Agent | AgentCore and Strands | Foundry hosted agent and Agent Framework |
| Model | Claude | GPT |
| Dashboard numbers | Metrics and logs | Log events, plus queue metrics |
| Second workflow | None | Durable Functions |

The shared identity is a real step down in isolation: the ingestion code could call the agent. Splitting it takes one function app per role.

## Not production-ready

One region, public endpoints protected by Entra ID, local Terraform state, no load tests, and no private networking. Nothing here shows how it performs at scale.
