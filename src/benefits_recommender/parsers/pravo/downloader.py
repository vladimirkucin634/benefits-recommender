"""Document ingestion orchestration for the pravo.gov.ru parser."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Dict, Tuple

from benefits_recommender.parsers.pravo.client import (
    FILE_KINDS,
    PravoApiError,
    PravoClient,
)
from benefits_recommender.parsers.pravo.repository import Repository


class Downloader:
    def __init__(self, client: PravoClient, repository: Repository) -> None:
        self.client = client
        self.repository = repository

    @staticmethod
    def _validate_item(item: Mapping[str, Any]) -> Tuple[str, str]:
        document_id = str(item.get("id") or "").strip()
        eo_number = str(item.get("eoNumber") or "").strip()
        if not document_id or not eo_number:
            raise PravoApiError("document has no id or eoNumber")
        try:
            uuid.UUID(document_id)
        except ValueError as exc:
            raise PravoApiError("document has invalid id") from exc
        if not eo_number.isdigit():
            raise PravoApiError("document has invalid eoNumber")
        return document_id, eo_number

    @staticmethod
    def _is_available(item: Mapping[str, Any], kind: str) -> bool:
        value = item.get(f"{kind}FileLength")
        try:
            return value is not None and int(value) > 0
        except (TypeError, ValueError):
            return False

    def ingest(self, item: Mapping[str, Any], kinds: Sequence[str]) -> Tuple[int, int]:
        document_id, eo_number = self._validate_item(item)
        merged: Dict[str, Any] = dict(item)

        if any(kind not in FILE_KINDS for kind in kinds):
            raise ValueError("formats must be pdf and/or zip")
        if any(f"{kind}FileLength" not in merged for kind in kinds):
            merged.update(self.client.document(eo_number))
            merged["id"] = document_id
            merged["eoNumber"] = eo_number

        self.repository.upsert_document(merged)
        self.repository.write_metadata(merged)

        downloaded = 0
        skipped = 0
        for kind in kinds:
            if not self._is_available(merged, kind):
                skipped += 1
                continue
            if self.repository.has_file(document_id, kind):
                skipped += 1
                continue

            destination = self.repository.file_path(document_id, eo_number, kind)
            sha256, size = self.client.download(kind, eo_number, destination)
            self.repository.record_file(
                document_id=document_id,
                kind=kind,
                path=destination,
                source_url=self.client.file_url(kind, eo_number),
                sha256=sha256,
                size=size,
            )
            downloaded += 1
        return downloaded, skipped
