"""Deletes the lab: first what scripts/agent.py made, then what Terraform made. Then it checks.

python scripts/destroy.py            list what would be deleted, delete nothing
python scripts/destroy.py --delete   delete it, after you type the resource group's name
"""

import argparse
import sys

from common import az, confirm, lab, run, terraform

import agent


def remaining(group: str, foundry: str) -> list[str]:
    """Look in Azure itself, not in Terraform's state."""
    left = []
    if run("az", "group", "exists", "--name", group).strip() == "true":
        left.append(f"resource group {group}")
    deleted = az("cognitiveservices", "account", "list-deleted") or []
    left += [f"soft-deleted Foundry account {foundry}" for a in deleted if a["name"] == foundry]
    identities = az("ad", "sp", "list", "--filter", f"startswith(displayName,'{foundry}')") or []
    left += [f"Entra identity {i['displayName']}" for i in identities]
    return left


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--delete", action="store_true")
    options = parser.parse_args()
    group, foundry = lab().resource_group, lab().foundry_account
    for item in az("resource", "list", "--resource-group", group):
        print(f"  {item['type']}  {item['name']}")
    agent.show()
    if not options.delete:
        print("Nothing was deleted. Add --delete to delete all of this.")
        return 0
    confirm(f"This permanently deletes everything in {group}, including its logs.", group)
    agent.delete()
    terraform("destroy", "-auto-approve", "-input=false")
    left = remaining(group, foundry)
    print("\n".join(["Still there:", *left]) if left else "Checked in Azure: nothing is left.")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
