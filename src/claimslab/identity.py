"""Stable IDs. The same upload always gives the same job; a new version gives a new job."""

import uuid
from urllib.parse import unquote, urlsplit

from claimslab.contract import Source

_NAMESPACE = uuid.UUID("6f7d2a53-6d1f-5c0e-9a35-3f2f1d0c8a11")


def source_from_event(url: str, etag: str) -> Source:
    parts = urlsplit(url)
    container, _, name = unquote(parts.path).lstrip("/").partition("/")
    return Source(
        account_url=f"https://{parts.netloc}",
        container=container,
        name=name,
        etag=etag.strip('"'),  # events leave the quotes out, blob responses include them
    )


def job_id_for(source: Source) -> str:
    text = f"{source.account_url}/{source.container}/{source.name}#{source.etag}"
    return str(uuid.uuid5(_NAMESPACE, text))


def replay_id_for(job_id: str) -> str:
    """One replay per failed job. Asking twice gives the same ID, so it can't run twice."""
    return str(uuid.uuid5(_NAMESPACE, f"replay:{job_id}"))
