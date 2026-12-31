"""Deploys, shows or deletes the Foundry hosted agent. Safe to repeat.

python scripts/agent.py deploy
python scripts/agent.py show
python scripts/agent.py delete
"""

import argparse
import hashlib
import json
import sys
from contextlib import suppress
from datetime import timedelta
from typing import Any

from common import Azure, az, lab, outputs, wait_for
from package import agent_package, digest

# What the agent's own identity may do: read claims and call models. Nothing else.
ROLES = (("Storage Blob Data Reader", "claims_scope"), ("Foundry User", "project_scope"))


def client() -> Any:
    from azure.ai.projects import AIProjectClient

    return AIProjectClient(endpoint=lab().project_endpoint, credential=Azure().credential)


def settings() -> dict[str, str]:
    return {
        "MODEL_DEPLOYMENT": lab().model_deployment,
        "CLAIMS_ACCOUNT_URL": lab().claims_account_url,
        "AGENT_TELEMETRY_CONNECTION": outputs()["telemetry_connection"],
        "FAULT_INJECTION": "enabled" if lab().fault_injection else "disabled",
        "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "false",
        "ENABLE_SENSITIVE_DATA": "false",
        "PYTHONNOUSERSITE": "1",
    }


def current(project: Any) -> Any:
    from azure.core.exceptions import ResourceNotFoundError

    try:
        return next(
            iter(project.agents.list_versions(lab().agent_name, order="desc", limit=1)), None
        )
    except ResourceNotFoundError:
        return None


def deploy() -> str:
    from azure.ai.projects import models

    package = agent_package()
    wanted = hashlib.sha256(
        (digest(package) + json.dumps(settings(), sort_keys=True)).encode()
    ).hexdigest()
    project = client()
    version = current(project)
    if version and version.status == "active" and (version.metadata or {}).get("content") == wanted:
        print(f"Agent version {version.version} is up to date.")
    else:
        definition = models.HostedAgentDefinition(
            cpu="0.5", memory="1Gi",
            code_configuration=models.CodeConfiguration(
                runtime="python_3_13", entry_point=["python", "main.py"],
                dependency_resolution="remote_build",
            ),
            protocol_versions=[
                models.ProtocolVersionRecord(protocol="invocations", version="2.0.0")
            ],
            environment_variables=settings(),
            # A session is billed until it is idle for this long. Two minutes is the minimum.
            session_configuration=models.SessionConfiguration(idle_timeout_seconds=timedelta(minutes=2)),
        )  # fmt: skip
        with package.open("rb") as code:
            version = project.agents.create_version_from_code(
                lab().agent_name, definition=definition, code=code,
                code_zip_sha256=digest(package), metadata={"content": wanted},
                description="Reviews synthetic claims for the observability lab",
            )  # fmt: skip
        number = version.version
        print(f"Building agent version {number}. This takes a few minutes.")

        def finished() -> Any:
            found = project.agents.get_version(lab().agent_name, number)
            return found if found.status in ("active", "failed") else None

        version = wait_for("the agent build", finished, minutes=20, every=15)
        if version is None or version.status != "active":
            sys.exit(f"The agent did not start: {getattr(version, 'error', None) or 'timed out'}")
        print(f"Agent version {number} is active.")
    grant(version.instance_identity.principal_id)
    return str(version.version)


def grant(principal: str) -> None:
    """The agent's identity only exists after deployment, so Terraform can't assign these."""
    for role, scope in ROLES:
        az(
            "role", "assignment", "create", "--assignee-object-id", principal,
            "--assignee-principal-type", "ServicePrincipal", "--role", role,
            "--scope", getattr(lab(), scope),
        )  # fmt: skip
    print("The agent's identity can read claims and call the model.")


def show() -> None:
    version = current(client())
    if version is None:
        print("No agent is deployed.")
        return
    print(f"{lab().agent_name} version {version.version}: {version.status}")


def delete() -> None:
    from azure.core.exceptions import ResourceNotFoundError

    project = client()
    version = current(project)
    if version is None:
        print("No agent is deployed.")
        return
    principal = str(version.instance_identity.principal_id) if version.instance_identity else ""
    for role, scope in ROLES if principal else ():
        az(
            "role", "assignment", "delete", "--assignee", principal, "--role", role,
            "--scope", getattr(lab(), scope),
        )  # fmt: skip
    with suppress(ResourceNotFoundError):
        project.agents.delete(lab().agent_name, force=True)
    print("The agent, its sessions and its roles are deleted.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("deploy", "show", "delete"))
    {"deploy": deploy, "show": show, "delete": delete}[parser.parse_args().action]()
