"""Reads one exact upload, never whatever the blob holds now."""

from typing import Any

from azure.core import MatchConditions
from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError

from claimslab.contract import Source


class SourceGone(Exception):
    """That upload no longer exists in any version."""


class BlobReader:
    def __init__(self, service: Any) -> None:
        self._service = service

    def read(self, source: Source) -> bytes:
        blob = self._service.get_blob_client(source.container, source.name)
        try:
            return bytes(
                blob.download_blob(
                    etag=f'"{source.etag}"', match_condition=MatchConditions.IfNotModified
                ).readall()
            )
        except (ResourceModifiedError, ResourceNotFoundError):
            return self._older_version(source)

    def _older_version(self, source: Source) -> bytes:
        """The blob was overwritten or deleted since. Versioning keeps the original."""
        container = self._service.get_container_client(source.container)
        for item in container.list_blobs(name_starts_with=source.name, include=["versions"]):
            if item.name == source.name and str(item.etag).strip('"') == source.etag:
                version = self._service.get_blob_client(
                    source.container, source.name, version_id=item.version_id
                )
                return bytes(version.download_blob().readall())
        raise SourceGone("source_version_gone")
