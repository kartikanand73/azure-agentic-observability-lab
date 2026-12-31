# Azure Agentic Observability Lab

A small Azure system that reviews synthetic insurance claims with an AI agent, built to answer one question: **when a claim is slow or fails, where did its time go, and who was told?**

It mirrors the AWS Agentic Observability Lab, so the same failures, traces and dashboards can be compared. All data is synthetic, and the agent never makes a coverage decision. Both workflow modes have run in Azure. See [docs/evidence.md](docs/evidence.md) for the results, what went wrong on the way, and what has not been tested.

![Architecture](docs/architecture.svg)

## How it works

1. A claim file arrives in Blob Storage. Event Grid puts an event on a Service Bus queue.
2. A function reads that exact file version, validates it, and records a job in Cosmos DB as `INGESTED` or `REJECTED`.
3. The job is processed in one of two ways, chosen by the Terraform variable `workflow_mode`:
   - `scheduled` (default): a timer sends waiting jobs to a second queue, and a worker handles them.
   - `durable`: one Durable Functions orchestration runs each claim as explicit steps.
4. An agent in Microsoft Foundry reads the claim with three tools and words the findings.
5. Code calculates every total and flag, checks the agent's text for unsupported figures, and saves the result once.

One correlation ID follows the claim through the job record, messages, logs, spans and agent.

## Run it

You need Python 3.12 with [uv](https://docs.astral.sh/uv/), Terraform, the Azure CLI, and Owner on a subscription (role assignments need it).

```bash
uv sync
uv run pytest -q                                   # local, no Azure needed

az login
cp terraform/terraform.tfvars.example terraform/terraform.tfvars   # then fill it in
uv run python scripts/deploy.py --plan-only
uv run python scripts/deploy.py
uv run python scripts/live_tests.py workflows
uv run python scripts/destroy.py                   # lists what would be deleted
```

## Read next

- [Deploy and clean up](docs/deployment.md), including costs and switching modes
- [Runbook](docs/runbook.md): find a job, read a trace, answer an alert, replay safely
- [Design and known limits](docs/design.md), including the differences from AWS
- [Five-minute demo](docs/demo.md)
- [Evidence](docs/evidence.md)

## Layout

| Folder | What is in it |
| --- | --- |
| `src/claimslab` | Business rules, job states, workflows, telemetry |
| `functions` | Azure Functions entry point |
| `agent` | The Foundry hosted agent |
| `terraform` | All infrastructure except the agent |
| `queries`, `workbook` | Saved log queries, and the Workbook built from them |
| `scripts` | Deploy, operate, live tests, cleanup |
| `tests` | Local tests against a simulated Azure |
