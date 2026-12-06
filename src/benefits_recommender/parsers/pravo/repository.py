"""SQLite registry and filesystem storage for original publications."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType
from typing import Any, Optional, Type


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Repository:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.originals = self.root / "originals"
        self.root.mkdir(parents=True, exist_ok=True)
        self.originals.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(self.root / "registry.sqlite3"))
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA journal_mode = WAL")
        self._create_schema()

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> Repository:
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc_value: Optional[BaseException],
        traceback: Optional[TracebackType],
    ) -> None:
        self.close()

    def _create_schema(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY,
                eo_number TEXT NOT NULL UNIQUE,
                metadata_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS files (
                document_id TEXT NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('pdf', 'zip')),
                relative_path TEXT NOT NULL,
                source_url TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                downloaded_at TEXT NOT NULL,
                PRIMARY KEY (document_id, kind),
                FOREIGN KEY (document_id) REFERENCES documents(id)
            );

            CREATE TABLE IF NOT EXISTS discovery_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_name TEXT NOT NULL,
                date_from TEXT NOT NULL,
                date_to TEXT NOT NULL,
                status TEXT NOT NULL,
                stats_json TEXT,
                started_at TEXT NOT NULL,
                completed_at TEXT
            );

            CREATE TABLE IF NOT EXISTS candidates (
                document_id TEXT PRIMARY KEY,
                discovery_run_id INTEGER NOT NULL,
                profile_name TEXT NOT NULL,
                jurisdiction TEXT NOT NULL,
                level TEXT NOT NULL,
                source TEXT NOT NULL,
                score INTEGER NOT NULL,
                reasons_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'discovered',
                discovered_at TEXT NOT NULL,
                FOREIGN KEY (document_id) REFERENCES documents(id),
                FOREIGN KEY (discovery_run_id) REFERENCES discovery_runs(id)
            );

            CREATE INDEX IF NOT EXISTS candidates_score_idx
                ON candidates(score DESC);
            """
        )
        self.connection.commit()

    def start_discovery_run(
        self, profile_name: str, date_from: str, date_to: str
    ) -> int:
        cursor = self.connection.execute(
            """
            INSERT INTO discovery_runs (
                profile_name, date_from, date_to, status, started_at
            ) VALUES (?, ?, ?, 'running', ?)
            """,
            (profile_name, date_from, date_to, utc_now()),
        )
        self.connection.commit()
        if cursor.lastrowid is None:
            raise sqlite3.DatabaseError("failed to create discovery run")
        return cursor.lastrowid

    def finish_discovery_run(
        self, run_id: int, status: str, stats: Mapping[str, Any]
    ) -> None:
        self.connection.execute(
            """
            UPDATE discovery_runs
            SET status = ?, stats_json = ?, completed_at = ?
            WHERE id = ?
            """,
            (status, json.dumps(stats, ensure_ascii=False), utc_now(), run_id),
        )
        self.connection.commit()

    def upsert_candidate(
        self,
        item: Mapping[str, Any],
        run_id: int,
        profile_name: str,
        jurisdiction: str,
        level: str,
        source: str,
        score: int,
        reasons: Any,
    ) -> None:
        self.upsert_document(item)
        self.connection.execute(
            """
            INSERT INTO candidates (
                document_id, discovery_run_id, profile_name, jurisdiction,
                level, source, score, reasons_json, discovered_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(document_id) DO UPDATE SET
                discovery_run_id = excluded.discovery_run_id,
                profile_name = excluded.profile_name,
                jurisdiction = excluded.jurisdiction,
                level = excluded.level,
                source = excluded.source,
                score = MAX(candidates.score, excluded.score),
                reasons_json = excluded.reasons_json,
                discovered_at = excluded.discovered_at
            """,
            (
                str(item["id"]),
                run_id,
                profile_name,
                jurisdiction,
                level,
                source,
                score,
                json.dumps(reasons, ensure_ascii=False),
                utc_now(),
            ),
        )
        self.connection.commit()

    def candidates(self, min_score: int) -> list[sqlite3.Row]:
        return list(
            self.connection.execute(
                """
                SELECT c.*, d.eo_number, d.metadata_json
                FROM candidates c
                JOIN documents d ON d.id = c.document_id
                WHERE c.score >= ?
                ORDER BY c.score DESC, d.eo_number
                """,
                (min_score,),
            )
        )

    def mark_candidate_fetched(self, document_id: str) -> None:
        self.connection.execute(
            "UPDATE candidates SET status = 'fetched' WHERE document_id = ?",
            (document_id,),
        )
        self.connection.commit()

    def upsert_document(self, item: Mapping[str, Any]) -> None:
        document_id = str(item["id"])
        eo_number = str(item["eoNumber"])
        timestamp = utc_now()
        metadata = json.dumps(item, ensure_ascii=False, sort_keys=True)
        self.connection.execute(
            """
            INSERT INTO documents (
                id, eo_number, metadata_json, first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                eo_number = excluded.eo_number,
                metadata_json = excluded.metadata_json,
                last_seen_at = excluded.last_seen_at
            """,
            (document_id, eo_number, metadata, timestamp, timestamp),
        )
        self.connection.commit()

    def document_directory(self, document_id: str) -> Path:
        try:
            uuid.UUID(document_id)
        except (ValueError, AttributeError) as exc:
            raise ValueError("invalid document id") from exc
        return self.originals / document_id

    def write_metadata(self, item: Mapping[str, Any]) -> None:
        path = self.document_directory(str(item["id"])) / "metadata.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".part")
        temporary.write_text(
            json.dumps(item, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)

    def file_path(self, document_id: str, eo_number: str, kind: str) -> Path:
        return self.document_directory(document_id) / f"{eo_number}.{kind}"

    def has_file(self, document_id: str, kind: str) -> bool:
        row = self.connection.execute(
            "SELECT relative_path FROM files WHERE document_id = ? AND kind = ?",
            (document_id, kind),
        ).fetchone()
        return bool(row and (self.root / row["relative_path"]).is_file())

    def record_file(
        self,
        document_id: str,
        kind: str,
        path: Path,
        source_url: str,
        sha256: str,
        size: int,
    ) -> None:
        relative_path = str(path.resolve().relative_to(self.root))
        self.connection.execute(
            """
            INSERT INTO files (
                document_id, kind, relative_path, source_url,
                sha256, size_bytes, downloaded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(document_id, kind) DO UPDATE SET
                relative_path = excluded.relative_path,
                source_url = excluded.source_url,
                sha256 = excluded.sha256,
                size_bytes = excluded.size_bytes,
                downloaded_at = excluded.downloaded_at
            """,
            (document_id, kind, relative_path, source_url, sha256, size, utc_now()),
        )
        self.connection.commit()
