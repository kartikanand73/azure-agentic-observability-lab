"""Builds the real clients from app settings. Every one signs in with the managed identity."""

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from typing import Any

from azure.cosmos import CosmosClient
from azure.identity import DefaultAzureCredential
from azure.servicebus import ServiceBusClient, ServiceBusMessage
from azure.storage.blob import BlobServiceClient

from claimslab.agent_client import SCOPE, FoundryAgent, StubAgent
from claimslab.analysis import Analyzer
from claimslab.blobs import BlobReader
from claimslab.contract import WorkItem
from claimslab.store import JobStore

MODES = ("scheduled", "durable")


def mode() -> str:
    value = os.environ["WORKFLOW_MODE"]
    if value not in MODES:
        raise ValueError(f"WORKFLOW_MODE must be one of {MODES}")
    return value


@lru_cache(maxsize=1)
def credential() -> Any:
    return DefaultAzureCredential(managed_identity_client_id=os.getenv("AZURE_CLIENT_ID"))


@lru_cache(maxsize=1)
def _container() -> Any:
    client = CosmosClient(os.environ["COSMOS_ENDPOINT"], credential())
    return client.get_database_client(os.environ["COSMOS_DATABASE"]).get_container_client("jobs")


def store(component: str) -> JobStore:
    return JobStore(_container(), component)


@lru_cache(maxsize=1)
def blobs() -> BlobReader:
    return BlobReader(BlobServiceClient(os.environ["CLAIMS_ACCOUNT_URL"], credential()))


@lru_cache(maxsize=1)
def analyzer() -> Analyzer:
    limit = Decimal(os.getenv("CLAIM_REVIEW_LIMIT", "5000.00"))
    if os.getenv("AGENT_NAME"):
        agent: Any = FoundryAgent(
            os.environ["FOUNDRY_PROJECT_ENDPOINT"], os.environ["AGENT_NAME"],
            lambda: credential().get_token(SCOPE).token,
        )  # fmt: skip
    else:
        agent = StubAgent(blobs().read)
    return Analyzer(blobs(), agent, limit)


@lru_cache(maxsize=1)
def _sender() -> Any:
    namespace = os.environ["SERVICEBUS__fullyQualifiedNamespace"]  # noqa: SIM112 - set by Functions
    client = ServiceBusClient(namespace, credential())
    return client.get_queue_sender(os.environ["PROCESSING_QUEUE"])


def send(item: WorkItem, message_id: str, delay_seconds: int) -> None:
    message = ServiceBusMessage(
        item.model_dump_json(), message_id=message_id, correlation_id=item.correlation_id,
        content_type="application/json",
        application_properties={"job_id": item.job_id, "traceparent": item.traceparent or ""},
    )  # fmt: skip
    if delay_seconds:
        message.scheduled_enqueue_time_utc = datetime.now(UTC) + timedelta(seconds=delay_seconds)
    _sender().send_messages(message)
