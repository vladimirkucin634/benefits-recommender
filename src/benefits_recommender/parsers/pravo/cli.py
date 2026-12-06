"""Command-line interface for the pravo.gov.ru parser."""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from collections.abc import Iterator, Sequence
from dataclasses import asdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, Optional

from benefits_recommender.parsers.pravo.client import PravoApiError, PravoClient
from benefits_recommender.parsers.pravo.config import (
    ALLOWED_PAGE_SIZES,
    ConfigError,
    Settings,
    load_settings,
)
from benefits_recommender.parsers.pravo.discovery import DiscoveryService
from benefits_recommender.parsers.pravo.downloader import Downloader
from benefits_recommender.parsers.pravo.profile import (
    ProfileError,
    default_profile_path,
    load_profile,
)
from benefits_recommender.parsers.pravo.repository import Repository


def parse_cli_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "expected YYYY-MM-DD, for example 2026-12-05"
        ) from exc


def iter_days(start: date, end: date) -> Iterator[date]:
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def build_filters(args: argparse.Namespace) -> Dict[str, Any]:
    filters: Dict[str, Any] = {}
    if args.block:
        filters["Block"] = args.block
    if args.authority_id:
        filters["SignatoryAuthorityId"] = args.authority_id
    if args.document_type_id:
        filters["DocumentTypes"] = args.document_type_id
    if args.name:
        filters["Name"] = args.name
    if args.document_text:
        filters["DocumentText"] = args.document_text
    if args.number:
        filters["Number"] = args.number
        filters["NumberSearchType"] = args.number_search_type
    return filters


def build_parser(settings: Settings) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Discover and download benefit-related publications."
    )
    parser.add_argument("--output", type=Path, default=settings.storage_path)
    parser.add_argument("--base-url", default=settings.base_url)
    parser.add_argument(
        "--page-size",
        type=int,
        choices=ALLOWED_PAGE_SIZES,
        default=settings.page_size,
    )
    parser.add_argument("--timeout", type=float, default=settings.http_timeout_seconds)
    parser.add_argument("--retries", type=int, default=settings.http_retries)

    commands = parser.add_subparsers(dest="command", required=True)
    discover = commands.add_parser(
        "discover", help="find and score candidates without downloading files"
    )
    discover.add_argument("--from-date", required=True, type=parse_cli_date)
    discover.add_argument("--to-date", type=parse_cli_date)
    discover.add_argument("--profile", type=Path, default=default_profile_path())

    candidates = commands.add_parser("candidates", help="export discovered candidates")
    candidates.add_argument("--min-score", type=int, default=5)
    candidates.add_argument("--format", choices=("json", "csv"), default="json")

    fetch = commands.add_parser("fetch", help="download discovered candidates")
    fetch.add_argument("--min-score", type=int, default=5)
    fetch.add_argument("--format", choices=("pdf", "zip", "both"), default="pdf")
    return parser


def make_client(args: argparse.Namespace, settings: Settings) -> PravoClient:
    return PravoClient(
        base_url=args.base_url,
        timeout=args.timeout,
        retries=args.retries,
        user_agent=settings.user_agent,
    )


def run_discover(
    args: argparse.Namespace, settings: Settings, repository: Repository
) -> int:
    end = args.to_date or args.from_date
    if end < args.from_date:
        raise ProfileError("--to-date must not be earlier than --from-date")
    profile = load_profile(args.profile)
    service = DiscoveryService(
        client=make_client(args, settings),
        repository=repository,
        profile=profile,
        page_size=args.page_size,
    )
    stats = service.run(args.from_date, end)
    print(json.dumps(asdict(stats), ensure_ascii=False))
    for jurisdiction in profile.jurisdictions:
        if not jurisdiction.enabled:
            print(
                f"pending source: {jurisdiction.name} ({jurisdiction.source})"
                + (f" — {jurisdiction.note}" if jurisdiction.note else ""),
                file=sys.stderr,
            )
    return 0


def run_candidates(args: argparse.Namespace, repository: Repository) -> int:
    rows = repository.candidates(args.min_score)
    records = []
    for row in rows:
        metadata = json.loads(row["metadata_json"])
        records.append(
            {
                "id": row["document_id"],
                "eo_number": row["eo_number"],
                "jurisdiction": row["jurisdiction"],
                "level": row["level"],
                "score": row["score"],
                "status": row["status"],
                "name": metadata.get("name"),
                "publish_date": metadata.get("publishDateShort"),
                "reasons": json.loads(row["reasons_json"]),
            }
        )
    if args.format == "json":
        print(json.dumps(records, ensure_ascii=False, indent=2))
    else:
        fieldnames = (
            "id",
            "eo_number",
            "jurisdiction",
            "level",
            "score",
            "status",
            "name",
            "publish_date",
            "reasons",
        )
        writer = csv.DictWriter(sys.stdout, fieldnames=fieldnames)
        writer.writeheader()
        for record in records:
            record["reasons"] = json.dumps(record["reasons"], ensure_ascii=False)
            writer.writerow(record)
    return 0


def run_fetch(
    args: argparse.Namespace, settings: Settings, repository: Repository
) -> int:
    client = make_client(args, settings)
    downloader = Downloader(client, repository)
    kinds = ("pdf", "zip") if args.format == "both" else (args.format,)
    downloaded = 0
    skipped = 0
    for row in repository.candidates(args.min_score):
        item = json.loads(row["metadata_json"])
        added, ignored = downloader.ingest(item, kinds)
        downloaded += added
        skipped += ignored
        repository.mark_candidate_fetched(row["document_id"])
    print(json.dumps({"files_downloaded": downloaded, "files_skipped": skipped}))
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    parser = build_parser(settings)
    args = parser.parse_args(argv)

    try:
        with Repository(args.output) as repository:
            if args.command == "discover":
                return run_discover(args, settings, repository)
            if args.command == "candidates":
                return run_candidates(args, repository)
            if args.command == "fetch":
                return run_fetch(args, settings, repository)
            parser.error(f"unknown command: {args.command}")
    except (PravoApiError, ProfileError, OSError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
