"""HTTP client for the public publication.pravo.gov.ru API."""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator, Mapping
from contextlib import closing, suppress
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Tuple, cast

FILE_KINDS = ("pdf", "zip")


class HttpResponse(Protocol):
    def read(self, amount: int = -1) -> bytes: ...

    def close(self) -> None: ...


class PravoApiError(RuntimeError):
    """Raised when the portal cannot be queried or returns invalid data."""


def api_date(value: date) -> str:
    """Convert a date to the format expected by the portal API."""
    return value.strftime("%d.%m.%Y")


class PravoClient:
    def __init__(
        self,
        base_url: str,
        timeout: float,
        retries: int,
        user_agent: str,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retries = retries
        self.user_agent = user_agent

    def _url(self, path: str, params: Optional[Mapping[str, Any]] = None) -> str:
        url = self.base_url + "/" + path.lstrip("/")
        if not params:
            return url

        pairs: List[Tuple[str, Any]] = []
        for key, value in params.items():
            if value is None:
                continue
            if isinstance(value, (list, tuple)):
                pairs.extend((key, item) for item in value)
            else:
                pairs.append((key, value))
        return url + "?" + urllib.parse.urlencode(pairs)

    def _open(self, url: str) -> HttpResponse:
        last_error: Optional[BaseException] = None
        for attempt in range(self.retries + 1):
            request = urllib.request.Request(
                url,
                headers={"Accept": "*/*", "User-Agent": self.user_agent},
                method="GET",
            )
            try:
                return cast(
                    HttpResponse,
                    urllib.request.urlopen(request, timeout=self.timeout),
                )
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
                last_error = exc
                if attempt == self.retries:
                    break
                time.sleep(min(2**attempt, 8))
        raise PravoApiError(f"GET failed: {url} ({last_error!r})")

    def get_json(self, path: str, params: Optional[Mapping[str, Any]] = None) -> Any:
        url = self._url(path, params)
        try:
            with closing(self._open(url)) as response:
                payload = response.read()
            return json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PravoApiError(f"invalid JSON from {url}") from exc

    def search_day(
        self,
        day: date,
        filters: Mapping[str, Any],
        page_size: int,
    ) -> Iterator[Dict[str, Any]]:
        params: Dict[str, Any] = {
            "PeriodType": "day",
            "Date": api_date(day),
        }
        params.update(filters)
        yield from self.search(params, page_size)

    def search(
        self, filters: Mapping[str, Any], page_size: int
    ) -> Iterator[Dict[str, Any]]:
        page = 1
        while True:
            params: Dict[str, Any] = {
                "PageSize": page_size,
                "Index": page,
                "SortedBy": 6,
                "SortDestination": 1,
            }
            params.update(filters)
            response = self.get_json("/api/Documents", params)
            if not isinstance(response, dict):
                raise PravoApiError("unexpected /api/Documents response")

            items = response.get("items") or []
            if not isinstance(items, list):
                raise PravoApiError("unexpected items value in /api/Documents response")
            for item in items:
                if isinstance(item, dict):
                    yield item

            total_pages = int(response.get("pagesTotalCount") or 0)
            if page >= total_pages:
                return
            page += 1

    def search_range(
        self,
        start: date,
        end: date,
        filters: Mapping[str, Any],
        page_size: int,
    ) -> Iterator[Dict[str, Any]]:
        params: Dict[str, Any] = {
            "PublishDateFrom": api_date(start),
            "PublishDateTo": api_date(end),
        }
        params.update(filters)
        yield from self.search(params, page_size)

    def signatory_authorities(
        self, block: str, category: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        params = {"Block": block, "Category": category}
        result = self.get_json("/api/SignatoryAuthorities", params)
        if not isinstance(result, list):
            raise PravoApiError("unexpected /api/SignatoryAuthorities response")
        return [item for item in result if isinstance(item, dict)]

    def document(self, eo_number: str) -> Dict[str, Any]:
        result = self.get_json("/api/Document", {"eoNumber": eo_number})
        if not isinstance(result, dict):
            raise PravoApiError("unexpected /api/Document response")
        return result

    def file_url(self, kind: str, eo_number: str) -> str:
        if kind not in FILE_KINDS:
            raise ValueError(f"unsupported file kind: {kind}")
        return self._url(f"/File/{kind.capitalize()}", {"eoNumber": eo_number})

    def download(self, kind: str, eo_number: str, destination: Path) -> Tuple[str, int]:
        """Atomically save unchanged response bytes and return SHA-256 and size."""
        url = self.file_url(kind, eo_number)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + ".part")
        digest = hashlib.sha256()
        size = 0
        try:
            with closing(self._open(url)) as response, temporary.open("wb") as target:
                while True:
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    target.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                target.flush()
                os.fsync(target.fileno())
            temporary.replace(destination)
        except BaseException:
            with suppress(FileNotFoundError):
                temporary.unlink()
            raise
        return digest.hexdigest(), size
