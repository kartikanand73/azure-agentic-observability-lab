# Evidence

Status on 2026-12-30: **nothing has been deployed to Azure yet.** Every Azure row below is open.

## What ran locally

| Check | Command | Result |
| --- | --- | --- |
| Tests, both modes, simulated Azure | `uv run pytest -q` | 119 passed |
| Lint and types | `uv run ruff check .`, `uv run mypy ...` | Clean |
| Tests notice breakage | Six deliberate faults put in the code by hand | Five caught. The sixth led to a new test, which catches it |
| Agent package | Started from its own zip in an empty folder | Starts, with content capture off |

The local tests use a stubbed agent, a scripted model and simulated Azure services. They show that the logic is right. They don't show that Azure accepts it.

## What is blocked or open

| Check | State |
| --- | --- |
| `terraform validate` and `plan` | Not run. The Terraform registry can't be reached from the build environment. Only the syntax and references were checked |
| Log queries and Workbook | Not run against Azure. Tests only check that their fields and events exist |
| Happy path, rejection, duplicate delivery | Not run in Azure |
| Latency drill-down with a slow worker and a slow agent | Not run in Azure |
| Failure, dead letter, alert fired, notification received | Not run in Azure |
| Same claim in both modes | Same result locally. Not run in Azure |
| Trace continues into Foundry, and which model and tool spans exist | Unknown until the live test |
| Sentinel search of the log stores | Not run in Azure |
| Cleanup of a disposable deployment | Not run in Azure |

## How each Azure row gets filled

`scripts/live_tests.py` writes a dated report to `evidence/` with the command, region, correlation IDs, timings and each check. Results are copied here from those files, including failures.
