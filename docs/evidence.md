# Evidence

Everything here ran on 30 December 2026 (times in UTC, so 31 December) in East US 2, with synthetic claims. Live results come from the reports that `scripts/live_tests.py` writes to `evidence/`, which stay on the operator's machine.

## Summary

| Check | Command | Result |
| --- | --- | --- |
| Local tests, both modes, simulated Azure | `uv run pytest -q` | 128 passed |
| Live, scheduled mode | `live_tests.py workflows` | 28 of 28 passed (03:53) |
| Live, Durable mode | `live_tests.py workflows` | 25 of 25 passed (03:35) |
| Every saved query and Workbook query | `live_tests.py queries` | 29 of 29 ran |
| Alerts fired | `live_tests.py alerts` | Failed jobs and dead letters both fired |
| Alerts received | Checked in the inbox | Both arrived |
| Fresh install from nothing | `deploy.py` in an empty clone | Worked in one run, one claim completed |
| Cleanup of that install | `destroy.py --delete` | 48 resources deleted. Afterwards Azure listed no resource group, soft-deleted account or Entra identity from it |

Durable mode has fewer checks because it has no second queue, so no dead letter and no worker crash to test.

## Correlation IDs

| Scenario | Scheduled | Durable |
| --- | --- | --- |
| Below the limit: completed | `d92c651b-4c72-5ad7-be2c-6df0c47ccd59` | `7416725b-6e14-52d4-bf15-37ff3a402d0d` |
| Exactly $5,000.00: flagged | `53487d20-2f80-5afe-b4e0-ef33637dcc1b` | `10744de3-d065-5ad8-9b99-98b491ed2bb7` |
| $5,000.01, delivered twice: one job, flagged | `bc97b081-6b2a-5e77-9979-7ce08b1f9ec1` | `5de74c2d-e345-5bd5-89ea-5ccff7c63ef0` |
| No claim ID: rejected | `0467849c-a92a-5cc4-aad6-07d0df8afc31` | `39868cfb-5c2c-5867-aec2-8651530d93bc` |
| Slow worker | `5720a309-8f84-586e-93f6-ef6342b2fb2b` | `2b75b41e-601f-591d-bc72-f04084213d62` |
| Slow agent | `f5946072-53d8-5bc2-84fa-e43eaf634a24` | `b8928dcd-e00a-5300-b544-8df5849ab5ec` |
| One failed try, then completed | `3cce2835-477d-51be-b298-cc3c616b72b0` | `fecdc403-288c-54bc-a38a-ed281e9cb2cb` |
| Every try failed | `2cc8e2c6-2062-5c01-9c5e-4ccf05f115c2` | `632f10a1-95f0-5fd2-91cf-100b17b9a71b` |
| Its replay: completed | `2597ba42-eaa9-51cd-a8d3-a0a8e8c781d6` | `1fec375d-8674-5865-80a8-da41f0140b12` |
| Crash during the handoff: recovered | `9ea402da-5694-5fc0-bc3d-71f762b183c2` | `f8f5eb23-4e4d-59c4-aed7-dbd30837e8b9` |
| Crash after the agent answered: recovered, one result | `71e64df3-e5ef-5c31-a05a-cc696eec64e0` | Tested locally only |

## Where the time went (seconds)

| Claim | Ingestion | Waiting for timer or start | Queue | Worker | Agent | Total |
| --- | --- | --- | --- | --- | --- | --- |
| Normal, scheduled | 12.6 | 26.4 | 13.7 | 0.2 | 12.7 | 65.7 |
| Normal, Durable | 6.8 | 3.9 | 0 | 0.9 | 9.2 | 20.8 |
| Slow agent, scheduled | 12.3 | 25.7 | 13.8 | 0.1 | **53.5** | 106.1 |
| Slow agent, Durable | 6.9 | 2.7 | 0 | 1.9 | **54.0** | 65.4 |
| Slow worker, scheduled | 12.4 | 26.4 | 13.8 | **45.1** | 7.7 | 105.5 |
| Slow worker, Durable | 6.8 | 2.9 | 0 | **135.8** | 8.3 | 153.9 |

- The same claim gave the same result in both modes. Durable was faster because it doesn't wait for a timer, which ran every minute here and runs every five by default.
- Ingestion and queue times include the app starting up after being idle.
- In the Durable run, the 45-second delay ran in three activities instead of one. That was a flaw in the fault, not in the workflow. It is fixed and tested locally, and has not been rerun live in Durable mode.
- These are single runs. They say nothing about performance under load.

## Alerts

| Alert | Fired | Email received |
| --- | --- | --- |
| Failed jobs | 03:23:09 | 03:23:12 |
| Dead letters | 03:58:12 | 03:58:19 |
| Dead letters, resolved after the replay | 04:13:06 | 04:13:10 |

Two earlier alerts fired at 02:23 and 02:43, but **no email came**: Azure sends nothing until the recipient has confirmed the address. This is why "fired" and "received" are separate checks.

## Privacy

Each run uploads a claim with random marker values in the provider name, member ID and provider number, then searches all telemetry tables for them and for the start of the model's answer. Nothing was found. The job in Cosmos DB doesn't contain the markers either.

**The first run failed this requirement.** Foundry's own service wrote full prompts, tool results and answers to Application Insights, although every setting of the agent said not to. Of the rows in Azure's table for prompts, 80 held content before the project was disconnected from Application Insights, and none after. Those old rows contain synthetic data only and expire with the workspace's 30-day retention.

Not checked: what Foundry stores inside its own service.

## What the live runs found that local tests could not

| Found | Fix |
| --- | --- |
| Terraform waited for an alert rule that Azure no longer creates | Removed the setting |
| Event Grid needs write access to a whole account for undelivered events | Gave them their own account |
| The Terraform provider added a key-based storage connection, which the app then used | Set it to empty |
| All claims of one timer run shared one trace | Each dispatch starts its own trace |
| Foundry's service recorded prompts and answers | Left the project unconnected |
| After a crash recovery, a failed job's message never reached the dead-letter queue | The worker now refuses it until it does |
| The last cleanup check failed on Windows, because of quoting | Changed the query. The same check does list the main lab, so it can see leftovers |
| Durable Functions reserves the parameter name `data`, so no activity loaded | Renamed it |

## Not done

- **Screenshots of the Workbook.** Its queries all ran, but nobody has yet looked at the rendered page.
- The stuck-jobs and undelivered-events alerts exist but were not forced to fire.
- An upgrade from one Durable workflow version to the next, with work in progress, was tested locally only.
- `terraform plan` always shows one change to the function app, for the setting that is kept empty. Applying it is harmless.
