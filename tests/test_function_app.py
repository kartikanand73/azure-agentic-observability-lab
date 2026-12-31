"""The function app loads in both modes and declares the right triggers."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHARED = {"watchdog", "ingest"}
EXPECTED = {
    "scheduled": SHARED | {"dispatch", "work"},
    "durable": SHARED
    | {"reconcile", "claim_workflow", "prepare_claim", "apply_rules", "invoke_agent"}
    | {"save_result", "save_failure"},
}


@pytest.mark.parametrize("mode", EXPECTED)
def test_functions_of_each_mode(mode):
    code = (
        "import json, function_app\n"
        "print(json.dumps({f.get_function_name(): [[b.type, b.name] for b in f.get_bindings()]\n"
        "                  for f in function_app.app.get_functions()}))"
    )
    environment = {
        **os.environ,
        "WORKFLOW_MODE": mode,
        "PYTHONPATH": os.pathsep.join([str(ROOT / "functions"), str(ROOT / "src")]),
    }
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], env=environment, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
    found = json.loads(done.stdout.splitlines()[-1])
    assert set(found) == EXPECTED[mode]
    bindings = [tuple(b) for each in found.values() for b in each]
    assert "serviceBusTrigger" in {kind for kind, _ in bindings}
    # Found live: the Durable extension reserves these names for its own binding data.
    names = {name.lower() for kind, name in bindings if kind == "activityTrigger"}
    assert not names & {"data", "instanceid"}


def test_host_settings_support_versioned_workflows():
    host = json.loads((ROOT / "functions" / "host.json").read_text())
    task = host["extensions"]["durableTask"]
    from claimslab.durable import WORKFLOWS

    assert task["defaultVersion"] in WORKFLOWS
    assert task["versionMatchStrategy"] == "CurrentOrOlder"
