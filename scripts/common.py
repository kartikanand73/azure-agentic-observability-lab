"""Shared by the scripts: sign-in, Terraform outputs, clients and log queries."""

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import timedelta
from functools import cached_property, lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TERRAFORM = ROOT / "terraform"
sys.path.insert(0, str(ROOT / "src"))

from claimslab.blobs import BlobReader  # noqa: E402
from claimslab.store import JobStore  # noqa: E402


def run(*command: str, capture: bool = True, cwd: Path = ROOT) -> str:
    program = shutil.which(command[0])
    if program is None:
        sys.exit(f"{command[0]} is not installed or not on PATH.")
    done = subprocess.run(
        [program, *command[1:]], cwd=cwd, check=False, text=True, encoding="utf-8",
        stdout=subprocess.PIPE if capture else None, stderr=subprocess.PIPE if capture else None,
    )  # fmt: skip
    if done.returncode != 0:
        sys.exit(f"{' '.join(command[:4])} failed.\n{(done.stderr or '')[-3000:]}")
    return done.stdout or ""


def az(*command: str) -> Any:
    text = run("az", *command, "--output", "json")
    return json.loads(text) if text.strip() else None


def terraform(*command: str, capture: bool = False) -> str:
    return run("terraform", f"-chdir={TERRAFORM}", *command, capture=capture)


def outputs() -> dict[str, Any]:
    found = json.loads(terraform("output", "-json", capture=True) or "{}")
    return {name: item["value"] for name, item in found.items()}


@lru_cache(maxsize=1)
def lab() -> SimpleNamespace:
    found = outputs()
    if "lab" not in found:
        sys.exit("Nothing is deployed. Run: python scripts/deploy.py")
    return SimpleNamespace(**found["lab"])


def confirm(question: str, expected: str) -> None:
    if input(f"{question}\nType {expected} to continue: ").strip() != expected:
        sys.exit("Stopped. Nothing was changed.")


def wait_for(what: str, check: Callable[[], Any], minutes: float = 10, every: float = 10) -> Any:
    """Poll until `check` returns something truthy. Returns None when time runs out."""
    end = time.monotonic() + minutes * 60
    while True:
        if found := check():
            return found
        if time.monotonic() >= end:
            print(f"  gave up waiting for {what}")
            return None
        time.sleep(every)


class Azure:
    """Clients signed in as the person running the script."""

    @cached_property
    def credential(self) -> Any:
        from azure.identity import AzureCliCredential

        return AzureCliCredential(process_timeout=60)

    @cached_property
    def container(self) -> Any:
        from azure.cosmos import CosmosClient

        client = CosmosClient(lab().cosmos_endpoint, self.credential)
        return client.get_database_client(lab().cosmos_database).get_container_client("jobs")

    @cached_property
    def store(self) -> JobStore:
        return JobStore(self.container, "operator")

    @cached_property
    def blob_service(self) -> Any:
        from azure.storage.blob import BlobServiceClient

        return BlobServiceClient(lab().claims_account_url, self.credential)

    @cached_property
    def blobs(self) -> BlobReader:
        return BlobReader(self.blob_service)

    @cached_property
    def bus(self) -> Any:
        from azure.servicebus import ServiceBusClient

        return ServiceBusClient(lab().servicebus, self.credential)

    def query(self, kql: str, hours: float = 24) -> list[dict[str, Any]]:
        from azure.monitor.query import LogsQueryClient

        client = LogsQueryClient(self.credential)
        answer: Any = client.query_workspace(
            lab().workspace_id, kql, timespan=timedelta(hours=hours)
        )
        tables = getattr(answer, "tables", None) or answer.partial_data
        return [dict(zip(t.columns, row, strict=True)) for t in tables for row in t.rows]


def saved_query(name: str, correlation_id: str | None = None) -> str:
    text = (ROOT / "queries" / f"{name}.kql").read_text(encoding="utf-8")
    return text.replace("PASTE-CORRELATION-ID", correlation_id) if correlation_id else text


def use_telemetry() -> None:
    """Send this script's own events, such as a replay, to the lab's Application Insights."""
    from claimslab import telemetry

    os.environ["APPLICATIONINSIGHTS_CONNECTION_STRING"] = outputs()["telemetry_connection"]
    os.environ["COMPONENT"] = "operator"
    telemetry.configure()
