# Deploy and clean up

## Settings

Copy `terraform/terraform.tfvars.example` to `terraform/terraform.tfvars`. Git ignores it, so your subscription ID and alert address stay out of the repository.

| Setting | Meaning | Default |
| --- | --- | --- |
| `workflow_mode` | `scheduled` or `durable` | `scheduled` |
| `schedule_minutes` | How often waiting jobs are picked up | 5 (use 1 for a demo) |
| `location`, `model` | Region and model. The region must offer both | `eastus2`, `gpt-5.4-mini` |
| `retention_days`, `daily_log_cap_gb` | How long logs stay, and the daily limit | 30, 1 |
| `alerts_enabled`, `alert_email`, `alert_thresholds` | Alerting | on, nobody, above 0 |
| `fault_injection` | Allows deliberate failures under `incoming/fault/` | off |

Terraform state is kept on your machine and contains the Application Insights connection string. Git ignores it. Use a remote state store before a second person deploys.

**Confirm the alert address.** Azure emails the recipient a link when `alert_email` is first set. Until they click it, alerts fire but no email is sent. The link expires quickly. To get a new one, remove the address, deploy, then set it again.

## Deploy

`uv run python scripts/deploy.py` plans, asks for approval, applies, uploads the function code, then deploys the agent. It refuses a plan that deletes or replaces anything unless you add `--allow-delete`. Repeating it is safe: an unchanged agent is not rebuilt.

Terraform doesn't manage the agent. `scripts/agent.py` does, because each deployment is a new version of code, and the agent's identity doesn't exist until then. The script gives that identity read access to the claims container and permission to call the model.

## Switch between modes

1. Stop uploading claims.
2. Wait until `uv run python scripts/operate.py stuck` says every job is finished.
3. Change `workflow_mode` and run `uv run python scripts/deploy.py`. It refuses to switch while jobs are under way.

Both queues exist in both modes, so a switch never deletes messages.

## Change a Durable workflow

An orchestration replays its history from the start, so changing the order or number of steps breaks the ones that are running.

1. Leave the existing function in `durable.py` as it is. Add a new one, such as `_claim_v2`.
2. Add it to `WORKFLOWS` under a new version.
3. Raise `defaultVersion` in `functions/host.json`.

New claims use the new version. Running ones finish on the version they started with. Remove an old version only when nothing runs on it. Changing what an activity does inside is safe, as long as its input and output stay compatible.

## Costs

Main cost drivers, from most to least likely to surprise you:

- **Service Bus Standard** has a base charge even when idle. It is the only fixed cost of note. Basic is cheaper but lacks duplicate detection.
- **Alert rules** are charged per rule. Turn them off with `alerts_enabled = false`.
- **The agent** is billed for CPU and memory while a session is alive, including two idle minutes after each call. That is the shortest idle time allowed.
- **Logs** are charged by volume. The daily cap limits this.
- **Model tokens** are small per claim, but every retry is another call.
- Functions, Cosmos DB, Event Grid and storage charge by use.

Prices change, so check the Azure pricing calculator before leaving the lab running.

## Clean up

```bash
uv run python scripts/destroy.py            # list only
uv run python scripts/destroy.py --delete   # asks you to type the resource group's name
```

This deletes the agent with its sessions and roles, then everything Terraform made, including logs. Then it asks Azure itself whether anything is left: the resource group, a soft-deleted Foundry account, or an Entra identity made for the agent. **Save your evidence first.**
