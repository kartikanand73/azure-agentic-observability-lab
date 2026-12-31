"""Packages, Workbook, queries, Terraform and repository hygiene."""

import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "workbook")]

import build  # noqa: E402
import operate  # noqa: E402
import package  # noqa: E402

from claimslab import telemetry  # noqa: E402

TERRAFORM = {p.name: p.read_text(encoding="utf-8") for p in (ROOT / "terraform").glob("*.tf")}


def test_packages_are_repeatable_and_minimal():
    first = package.digest(package.agent_package())
    assert package.digest(package.agent_package()) == first
    names = set(zipfile.ZipFile(package.agent_package()).namelist())
    assert {"main.py", "requirements.txt", "claimslab/telemetry.py"} <= names
    assert not names & {"claimslab/store.py", "claimslab/settings.py"}
    names = set(zipfile.ZipFile(package.functions_package()).namelist())
    assert {"function_app.py", "host.json", "requirements.txt", "claimslab/durable.py"} <= names


def test_agent_package_starts_on_its_own(tmp_path):
    zipfile.ZipFile(package.agent_package()).extractall(tmp_path)  # noqa: S202
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", "import main; print('STARTED')"], cwd=tmp_path,
        check=False,
        capture_output=True, text=True,
        env={"MODEL_DEPLOYMENT": "m", "CLAIMS_ACCOUNT_URL": "https://x", "PATH": "",
             "APPLICATIONINSIGHTS_STATSBEAT_DISABLED_ALL": "true"},
    )  # fmt: skip
    assert "STARTED" in done.stdout, done.stderr[-1500:]


def test_workbook_is_current_and_has_three_views():
    assert (ROOT / "workbook" / "workbook.json").read_text(encoding="utf-8") == build.render()
    groups = [i for i in build.build()["items"] if i["type"] == 12]
    views = [g["conditionalVisibility"]["value"] for g in groups]
    assert views == ["Business operations", "Platform health", "Agent operations"]


@pytest.mark.parametrize("path", sorted((ROOT / "queries").glob("*.kql")), ids=lambda p: p.stem)
def test_queries_use_only_fields_that_exist(path):
    text = path.read_text(encoding="utf-8")
    known = telemetry.SAFE_FIELDS | {"job_id", "correlation_id", "component"}
    used = set(re.findall(r"\b(?:p|Properties)\.(\w+)", text))
    assert used <= known, used - known
    sources = {p.read_text(encoding="utf-8") for p in (ROOT / "src").rglob("*.py")}
    sources.add((ROOT / "agent" / "claims_agent.py").read_text(encoding="utf-8"))
    for event in re.findall(r'Name == "(\w+)"', text):
        assert any(f'"{event}"' in s for s in sources), event


def test_terraform_uses_no_keys_or_broad_roles():
    text = "\n".join(TERRAFORM.values())
    assert not re.search(r"primary_(access_)?key|primary_connection_string|account_key", text)
    roles = set(re.findall(r'\.id, "([^"]+)"\]', TERRAFORM["roles.tf"]))
    assert roles and not roles & {"Owner", "Contributor", "User Access Administrator"}
    assert "azurerm_resource_group" not in re.findall(r"\[(azurerm_\w+)", TERRAFORM["roles.tf"])
    assert text.count("shared_access_key_enabled       = false") == 3


def test_app_settings_cover_what_the_code_reads():
    code = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "src").rglob("*.py"))
    code += (ROOT / "functions" / "function_app.py").read_text(encoding="utf-8")
    needed = set(re.findall(r'os\.environ\["(\w+)"\]', code)) | set(re.findall(r"%(\w+)%", code))
    needed |= set(re.findall(r"%(\w+)%", (ROOT / "functions" / "host.json").read_text()))
    given = set(re.findall(r"^\s+(\w+)\s+=", TERRAFORM["functions.tf"], re.M))
    assert needed <= given, needed - given


def test_requirements_match_the_project():
    pinned = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for folder in ("functions", "agent"):
        for line in (ROOT / folder / "requirements.txt").read_text().split():
            assert line in pinned, f"{folder}: {line}"


def test_repository_has_no_personal_or_secret_data():
    listed = subprocess.run(  # noqa: S603
        ["git", "ls-files", "-co", "--exclude-standard"],  # noqa: S607
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.split("\n")  # fmt: skip
    emails = re.compile(r"[\w.+-]+@(?!example\.com|v\d|[0-9])[\w-]+\.(?:com|net|org)\b")
    secret = re.compile(r"InstrumentationKey=[0-9a-f]|AccountKey=\w|SharedAccessKey=\w")
    for name in filter(None, listed):
        path = ROOT / name
        if path.suffix == ".lock" or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        assert not emails.search(text), name
        assert not secret.search(text), name


class FakeReceiver:
    def __init__(self, messages):
        self.messages, self.done, self.back = messages, [], []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def receive_messages(self, **_):
        return self.messages

    def complete_message(self, message):
        self.done.append(message)

    def abandon_message(self, message):
        self.back.append(message)


def test_replay_removes_only_the_matching_dead_letter(monkeypatch):
    receiver = FakeReceiver([json.dumps({"job_id": "a"}), json.dumps({"job_id": "b"})])
    monkeypatch.setattr(operate, "_dead", lambda *_: receiver)
    count = operate._settle(None, "q", lambda m: json.loads(m)["job_id"] == "a")
    assert (count, len(receiver.done), len(receiver.back)) == (1, 1, 1)


def test_dead_letter_is_kept_when_sending_again_fails(monkeypatch):
    receiver = FakeReceiver(["x"])
    monkeypatch.setattr(operate, "_dead", lambda *_: receiver)

    def broken(_message):
        raise ConnectionError

    with pytest.raises(ConnectionError):
        operate._settle(None, "q", lambda _m: True, broken)
    assert receiver.done == []


def test_agent_definition_is_valid():
    """Builds the real SDK objects, which check their types."""
    from datetime import timedelta

    from azure.ai.projects import models

    session = models.SessionConfiguration(idle_timeout_seconds=timedelta(minutes=2))
    assert session.as_dict() == {"idle_timeout_seconds": 120}


@pytest.mark.parametrize("name", ["agent", "deploy", "destroy", "live_tests", "operate"])
def test_each_script_starts_outside_pytest(name, tmp_path):
    done = subprocess.run(  # noqa: S603
        [sys.executable, str(ROOT / "scripts" / f"{name}.py"), "--help"],
        cwd=tmp_path, capture_output=True, text=True, check=False,
        env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
    )  # fmt: skip
    assert done.returncode == 0, done.stderr[-800:]
