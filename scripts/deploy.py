"""Deploys everything: infrastructure, function code, then the agent.

    python scripts/deploy.py --plan-only     show what would change, change nothing
    python scripts/deploy.py

It stops for your approval before it changes anything, and refuses a plan that deletes resources
unless you add --allow-delete.
"""

import argparse
import json
import sys
from collections import Counter

from common import TERRAFORM, Azure, az, confirm, lab, outputs, run, terraform
from package import functions_package

import agent

PLAN = "lab.tfplan"
FIXED_PRICE = {"azurerm_servicebus_namespace": "Service Bus Standard has a monthly base charge."}


def plan_changes() -> tuple[Counter[str], list[str], str]:
    terraform("init", "-input=false")
    terraform("plan", "-input=false", f"-out={PLAN}")
    plan = json.loads(terraform("show", "-json", PLAN, capture=True))
    counts: Counter[str] = Counter()
    deleted = []
    for change in plan.get("resource_changes", []):
        actions = change["change"]["actions"]
        if actions in (["no-op"], ["read"]):
            continue
        counts["+".join(actions)] += 1
        if "delete" in actions:
            deleted.append(change["address"])
        if actions == ["create"] and change["type"] in FIXED_PRICE:
            print(f"Cost: {FIXED_PRICE[change['type']]}")
    return counts, deleted, plan["variables"]["workflow_mode"]["value"]


def check_mode_switch(new_mode: str) -> None:
    """Jobs under way belong to the old workflow, so let them finish before a switch."""
    deployed = outputs().get("lab")
    if not deployed or deployed["workflow_mode"] == new_mode:
        return
    waiting = Azure().store.unfinished()
    if waiting:
        sys.exit(
            f"{len(waiting)} jobs are still under way in {deployed['workflow_mode']} mode. "
            "Stop uploading, wait until they finish, and run this again."
        )
    print(f"Switching from {deployed['workflow_mode']} to {new_mode}. No job is under way.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--allow-delete", action="store_true")
    options = parser.parse_args()

    account = az("account", "show")
    print(f"Subscription: {account['name']}")
    counts, deleted, mode = plan_changes()
    print("Terraform changes:", dict(counts) or "none")
    if options.plan_only:
        return
    if deleted and not options.allow_delete:
        sys.exit("This plan deletes or replaces:\n  " + "\n  ".join(deleted))
    check_mode_switch(mode)
    confirm(f"Deploy to {account['name']} in {mode} mode?", "deploy")
    if counts:
        terraform("apply", "-input=false", PLAN)
    (TERRAFORM / PLAN).unlink(missing_ok=True)
    lab.cache_clear()

    print("Deploying the function code.")
    run(
        "az", "functionapp", "deployment", "source", "config-zip",
        "--resource-group", lab().resource_group, "--name", lab().function_app,
        "--src", str(functions_package()), "--build-remote", "true", "--timeout", "900",
    )  # fmt: skip
    found = az(
        "functionapp", "function", "list",
        "--resource-group", lab().resource_group, "--name", lab().function_app,
    )  # fmt: skip
    names = sorted(f["name"].rpartition("/")[2] for f in found or [])
    print(f"Functions in {mode} mode: {', '.join(names) or 'none yet, check again in a minute'}")
    agent.deploy()
    print("Done. Next: python scripts/live_tests.py")


if __name__ == "__main__":
    main()
