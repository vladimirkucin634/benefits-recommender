"""Discover benefit-related document candidates before downloading files."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from typing import Dict, Iterator, List, Set, Tuple

from benefits_recommender.parsers.pravo.client import PravoClient
from benefits_recommender.parsers.pravo.profile import (
    DiscoveryProfile,
    Jurisdiction,
    score_candidate,
)
from benefits_recommender.parsers.pravo.repository import Repository


@dataclass
class DiscoveryStats:
    scanned: int = 0
    candidates: int = 0
    duplicates: int = 0
    queries: int = 0
    unsupported_sources: int = 0


def month_ranges(start: date, end: date) -> Iterator[Tuple[date, date]]:
    current = start
    while current <= end:
        if current.month == 12:
            next_month = date(current.year + 1, 1, 1)
        else:
            next_month = date(current.year, current.month + 1, 1)
        chunk_end = min(end, next_month - timedelta(days=1))
        yield current, chunk_end
        current = chunk_end + timedelta(days=1)


class DiscoveryService:
    def __init__(
        self,
        client: PravoClient,
        repository: Repository,
        profile: DiscoveryProfile,
        page_size: int,
    ) -> None:
        self.client = client
        self.repository = repository
        self.profile = profile
        self.page_size = page_size

    def _authority_queries(self, jurisdiction: Jurisdiction) -> List[Dict[str, str]]:
        patterns = [
            re.compile(value, re.IGNORECASE)
            for value in jurisdiction.authority_name_patterns
        ]
        queries: List[Dict[str, str]] = []
        seen: Set[str] = set()
        for block in jurisdiction.blocks:
            categories = jurisdiction.categories or ("",)
            for category in categories:
                authorities = self.client.signatory_authorities(block, category or None)
                for authority in authorities:
                    authority_id = str(authority.get("id") or "")
                    name = str(authority.get("name") or "")
                    if not authority_id or authority_id in seen:
                        continue
                    if patterns and not any(
                        pattern.search(name) for pattern in patterns
                    ):
                        continue
                    seen.add(authority_id)
                    query = {"Block": block, "SignatoryAuthorityId": authority_id}
                    if category:
                        query["Category"] = category
                    queries.append(query)
        return queries

    def _queries(self, jurisdiction: Jurisdiction) -> List[Dict[str, str]]:
        if jurisdiction.authority_name_patterns:
            return self._authority_queries(jurisdiction)
        return [{"Block": block} for block in jurisdiction.blocks]

    def run(self, start: date, end: date) -> DiscoveryStats:
        stats = DiscoveryStats()
        run_id = self.repository.start_discovery_run(
            self.profile.name, start.isoformat(), end.isoformat()
        )
        seen: Set[str] = set()
        try:
            for jurisdiction in self.profile.jurisdictions:
                if not jurisdiction.enabled:
                    stats.unsupported_sources += 1
                    continue
                if jurisdiction.source != "pravo":
                    stats.unsupported_sources += 1
                    continue
                for query in self._queries(jurisdiction):
                    for chunk_start, chunk_end in month_ranges(start, end):
                        stats.queries += 1
                        for item in self.client.search_range(
                            chunk_start, chunk_end, query, self.page_size
                        ):
                            stats.scanned += 1
                            document_id = str(item.get("id") or "")
                            if document_id in seen:
                                stats.duplicates += 1
                                continue
                            seen.add(document_id)
                            score, reasons = score_candidate(item, self.profile)
                            if score < self.profile.min_score:
                                continue
                            self.repository.upsert_candidate(
                                item=item,
                                run_id=run_id,
                                profile_name=self.profile.name,
                                jurisdiction=jurisdiction.name,
                                level=jurisdiction.level,
                                source=jurisdiction.source,
                                score=score,
                                reasons=reasons,
                            )
                            stats.candidates += 1
        except BaseException:
            self.repository.finish_discovery_run(run_id, "failed", asdict(stats))
            raise
        self.repository.finish_discovery_run(run_id, "completed", asdict(stats))
        return stats
