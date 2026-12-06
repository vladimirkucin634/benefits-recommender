import argparse
import hashlib
import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from benefits_recommender.parsers.pravo.cli import (
    build_filters,
    iter_days,
    main,
    parse_cli_date,
)
from benefits_recommender.parsers.pravo.client import (
    PravoApiError,
    PravoClient,
    api_date,
)
from benefits_recommender.parsers.pravo.discovery import DiscoveryService, month_ranges
from benefits_recommender.parsers.pravo.downloader import Downloader
from benefits_recommender.parsers.pravo.profile import load_profile, score_candidate
from benefits_recommender.parsers.pravo.repository import Repository

CLIENT_SETTINGS = {
    "base_url": "http://example.test",
    "timeout": 1.0,
    "retries": 0,
    "user_agent": "test/1.0",
}


class FakeClient:
    def __init__(self):
        self.download_calls = []

    def document(self, eo_number):
        raise AssertionError("details should not be requested")

    def file_url(self, kind, eo_number):
        return f"http://example.test/File/{kind}?eoNumber={eo_number}"

    def download(self, kind, eo_number, destination):
        self.download_calls.append((kind, eo_number))
        payload = b"original PDF bytes"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(payload)
        return hashlib.sha256(payload).hexdigest(), len(payload)


class StubHttpClient(PravoClient):
    def __init__(self, payload):
        super().__init__(**CLIENT_SETTINGS)
        self.payload = payload

    def _open(self, url):
        return io.BytesIO(self.payload)


class PaginatedClient(PravoClient):
    def __init__(self):
        super().__init__(**CLIENT_SETTINGS)
        self.pages = []

    def get_json(self, path, params=None):
        self.pages.append(params["Index"])
        return {
            "items": [{"id": f"id-{params['Index']}"}],
            "pagesTotalCount": 2,
        }


class DiscoveryClient:
    def signatory_authorities(self, block, category=None):
        return [
            {
                "id": "5590bec8-f8e4-43cc-b8c9-4349fbb68998",
                "name": "Московская область",
            },
            {"id": "unrelated", "name": "Другая область"},
        ]

    def search_range(self, start, end, filters, page_size):
        return iter(
            [
                {
                    "id": "15d33303-7de5-4e24-96a0-8bfc02d0d902",
                    "eoNumber": "0001202612050007",
                    "name": "О мерах социальной поддержки многодетных семей",
                    "pdfFileLength": 8,
                },
                {
                    "id": "b3cc4da0-6a05-4d86-bd36-db4dba023b90",
                    "eoNumber": "0001202612050008",
                    "name": "О внутреннем распорядке органа власти",
                    "pdfFileLength": 8,
                },
            ]
        )


class DownloaderTests(unittest.TestCase):
    def test_api_dates_and_inclusive_range(self):
        self.assertEqual(api_date(date(2026, 12, 5)), "05.12.2026")
        self.assertEqual(
            list(iter_days(date(2026, 12, 5), date(2026, 12, 6))),
            [date(2026, 12, 5), date(2026, 12, 6)],
        )

    def test_second_ingest_is_deduplicated_by_document_id(self):
        item = {
            "id": "15d33303-7de5-4e24-96a0-8bfc02d0d902",
            "eoNumber": "0001202612050007",
            "pdfFileLength": 18,
            "zipFileLength": None,
            "name": "Test act",
        }
        client = FakeClient()
        with tempfile.TemporaryDirectory() as temporary:
            with Repository(Path(temporary)) as repository:
                downloader = Downloader(client, repository)
                self.assertEqual(downloader.ingest(item, ("pdf",)), (1, 0))
                self.assertEqual(downloader.ingest(item, ("pdf",)), (0, 1))

                stored = repository.file_path(item["id"], item["eoNumber"], "pdf")
                self.assertEqual(stored.read_bytes(), b"original PDF bytes")
                count = repository.connection.execute(
                    "SELECT COUNT(*) FROM documents"
                ).fetchone()[0]
                self.assertEqual(count, 1)

        self.assertEqual(client.download_calls, [("pdf", "0001202612050007")])

    def test_missing_file_is_downloaded_again(self):
        item = {
            "id": "15d33303-7de5-4e24-96a0-8bfc02d0d902",
            "eoNumber": "0001202612050007",
            "pdfFileLength": 18,
        }
        client = FakeClient()
        with tempfile.TemporaryDirectory() as temporary:
            with Repository(Path(temporary)) as repository:
                downloader = Downloader(client, repository)
                downloader.ingest(item, ("pdf",))
                repository.file_path(item["id"], item["eoNumber"], "pdf").unlink()
                self.assertEqual(downloader.ingest(item, ("pdf",)), (1, 0))

        self.assertEqual(len(client.download_calls), 2)

    def test_api_identifiers_cannot_escape_storage_directory(self):
        client = FakeClient()
        item = {
            "id": "..",
            "eoNumber": "../../outside",
            "pdfFileLength": 18,
        }
        with tempfile.TemporaryDirectory() as temporary:
            with Repository(Path(temporary)) as repository:
                downloader = Downloader(client, repository)
                with self.assertRaises(PravoApiError):
                    downloader.ingest(item, ("pdf",))

    def test_ingest_fetches_details_for_unknown_format(self):
        item = {
            "id": "15d33303-7de5-4e24-96a0-8bfc02d0d902",
            "eoNumber": "0001202612050007",
        }
        client = FakeClient()
        client.document = lambda eo_number: {"pdfFileLength": 18}
        with (
            tempfile.TemporaryDirectory() as temporary,
            Repository(Path(temporary)) as repository,
        ):
            downloader = Downloader(client, repository)
            self.assertEqual(downloader.ingest(item, ("pdf",)), (1, 0))

    def test_unavailable_format_is_skipped(self):
        item = {
            "id": "15d33303-7de5-4e24-96a0-8bfc02d0d902",
            "eoNumber": "0001202612050007",
            "zipFileLength": None,
        }
        client = FakeClient()
        with (
            tempfile.TemporaryDirectory() as temporary,
            Repository(Path(temporary)) as repository,
        ):
            downloader = Downloader(client, repository)
            self.assertEqual(downloader.ingest(item, ("zip",)), (0, 1))


class ClientTests(unittest.TestCase):
    def test_url_encodes_repeated_parameters(self):
        client = PravoClient(**{**CLIENT_SETTINGS, "base_url": "http://example.test/"})
        url = client._url("/api/Documents", {"DocumentTypes": ["a", "b"]})
        self.assertEqual(
            url,
            "http://example.test/api/Documents?DocumentTypes=a&DocumentTypes=b",
        )
        with self.assertRaises(ValueError):
            client.file_url("txt", "123")

    def test_json_response_and_invalid_json(self):
        client = StubHttpClient(json.dumps({"ok": True}).encode())
        self.assertEqual(client.get_json("/api/test"), {"ok": True})

        client.payload = b"not json"
        with self.assertRaises(PravoApiError):
            client.get_json("/api/test")

    def test_search_day_paginates(self):
        client = PaginatedClient()
        items = list(client.search_day(date(2026, 12, 5), {}, page_size=10))
        self.assertEqual(items, [{"id": "id-1"}, {"id": "id-2"}])
        self.assertEqual(client.pages, [1, 2])

    def test_document_validates_response_shape(self):
        client = StubHttpClient(b"[]")
        with self.assertRaises(PravoApiError):
            client.document("123")

    def test_download_preserves_bytes_and_returns_digest(self):
        payload = b"source document"
        client = StubHttpClient(payload)
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "document.pdf"
            digest, size = client.download("pdf", "123", destination)
            self.assertEqual(destination.read_bytes(), payload)
            self.assertEqual(digest, hashlib.sha256(payload).hexdigest())
            self.assertEqual(size, len(payload))


class CliTests(unittest.TestCase):
    def test_date_parser(self):
        self.assertEqual(parse_cli_date("2026-12-05"), date(2026, 12, 5))
        with self.assertRaises(argparse.ArgumentTypeError):
            parse_cli_date("05.12.2026")

    def test_build_filters(self):
        args = argparse.Namespace(
            block="government",
            authority_id="authority",
            document_type_id=["type"],
            name="support",
            document_text="benefit",
            number="123",
            number_search_type=0,
        )
        self.assertEqual(
            build_filters(args),
            {
                "Block": "government",
                "SignatoryAuthorityId": "authority",
                "DocumentTypes": ["type"],
                "Name": "support",
                "DocumentText": "benefit",
                "Number": "123",
                "NumberSearchType": 0,
            },
        )

    def test_main_fetches_discovered_candidate_and_then_deduplicates(self):
        item = {
            "id": "15d33303-7de5-4e24-96a0-8bfc02d0d902",
            "eoNumber": "0001202612050007",
            "pdfFileLength": 8,
        }

        def fake_download(client, kind, eo_number, destination):
            payload = b"document"
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(payload)
            return hashlib.sha256(payload).hexdigest(), len(payload)

        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(PravoClient, "download", fake_download),
        ):
            with Repository(Path(temporary)) as repository:
                run_id = repository.start_discovery_run(
                    "test", "2026-12-05", "2026-12-05"
                )
                repository.upsert_candidate(
                    item=item,
                    run_id=run_id,
                    profile_name="test",
                    jurisdiction="federal",
                    level="federal",
                    source="pravo",
                    score=5,
                    reasons=[],
                )
            arguments = [
                "--output",
                temporary,
                "fetch",
            ]
            self.assertEqual(main(arguments), 0)
            self.assertEqual(main(arguments), 0)

            with Repository(Path(temporary)) as repository:
                count = repository.connection.execute(
                    "SELECT COUNT(*) FROM documents"
                ).fetchone()[0]
                self.assertEqual(count, 1)

    def test_candidates_command_exports_json(self):
        item = {
            "id": "15d33303-7de5-4e24-96a0-8bfc02d0d902",
            "eoNumber": "0001202612050007",
            "name": "О мерах социальной поддержки",
        }
        with tempfile.TemporaryDirectory() as temporary:
            with Repository(Path(temporary)) as repository:
                run_id = repository.start_discovery_run(
                    "test", "2026-01-01", "2026-01-01"
                )
                repository.upsert_candidate(
                    item, run_id, "test", "federal", "federal", "pravo", 5, []
                )
            with patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(main(["--output", temporary, "candidates"]), 0)
                self.assertIn("О мерах социальной поддержки", output.getvalue())


class DiscoveryTests(unittest.TestCase):
    def test_month_ranges_split_at_calendar_boundary(self):
        self.assertEqual(
            list(month_ranges(date(2026, 1, 30), date(2026, 2, 2))),
            [
                (date(2026, 1, 30), date(2026, 1, 31)),
                (date(2026, 2, 1), date(2026, 2, 2)),
            ],
        )

    def test_profile_scores_benefit_and_negative_phrases(self):
        profile = load_profile()
        score, reasons = score_candidate(
            {
                "name": "О мерах социальной поддержки многодетных семей, "
                "не являющихся юридическими лицами"
            },
            profile,
        )
        self.assertGreaterEqual(score, profile.min_score)
        self.assertTrue(any(reason["type"] == "benefit_phrase" for reason in reasons))
        self.assertTrue(any(reason["type"] == "negative_phrase" for reason in reasons))

    def test_discovery_saves_only_scored_candidates(self):
        profile = load_profile()
        with (
            tempfile.TemporaryDirectory() as temporary,
            Repository(Path(temporary)) as repository,
        ):
            service = DiscoveryService(
                client=DiscoveryClient(),
                repository=repository,
                profile=profile,
                page_size=200,
            )
            stats = service.run(date(2026, 1, 1), date(2026, 1, 2))
            candidates = repository.candidates(profile.min_score)

        self.assertEqual(stats.candidates, 1)
        self.assertGreater(stats.duplicates, 0)
        self.assertEqual(stats.unsupported_sources, 3)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["jurisdiction"], "federal")


if __name__ == "__main__":
    unittest.main()
