"""Contract tests for API-backed and generated source snapshots."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from ifx_registry.application.contracts import FetchRequest, VersionProbeRequest
from ifx_registry.domain.errors import SourceAcquisitionError, SourceValidationError
from ifx_registry.domain.models import SourceVersion
from ifx_registry.infrastructure.http import (
    DownloadedResource,
    HttpGateway,
    HttpJson,
    HttpMetadata,
    HttpText,
)
from ifx_registry.infrastructure.sources.api_exports import (
    CURE_FIRST_PAGE,
    CURE_REPORTS_URL,
    GLYGEN_DOWNLOAD_URL,
    GLYGEN_LIST_URL,
    GLYGEN_SEARCH_URL,
    RESOLUTE_URL,
    CureCaseReportsSource,
    DarkKinomeSource,
    GlyGenProteinsSource,
    LinkedOmicsGenesSource,
    ResoluteGenesSource,
)

FIXED_NOW = datetime(2026, 9, 9, 14, 15, 16, tzinfo=UTC)


class FakeApiGateway(HttpGateway):
    def __init__(self) -> None:
        self.json_gets: dict[str, Any] = {}
        self.text_gets: dict[str, str] = {}
        self.json_posts: dict[str, Any] = {}
        self.download_body = b"accession,name\nP12345,Example\n"
        self.post_downloads: list[tuple[str, Mapping[str, Any]]] = []
        self.json_get_headers: list[Mapping[str, str]] = []

    @staticmethod
    def _metadata(url: str, content_type: str = "application/json") -> HttpMetadata:
        return HttpMetadata(url, {"Content-Type": content_type})

    def get_text(self, url: str, *, timeout: float) -> HttpText:
        return HttpText(self.text_gets[url], self._metadata(url, "text/html"))

    def head(self, url: str, *, timeout: float) -> HttpMetadata:
        raise AssertionError(f"Unexpected HEAD {url}")

    def download(self, url: str, destination: Path, *, timeout: float) -> DownloadedResource:
        raise AssertionError(f"Unexpected download {url}")

    def get_json(
        self,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
    ) -> HttpJson:
        self.json_get_headers.append(dict(headers or {}))
        return HttpJson(self.json_gets[url], self._metadata(url))

    def post_json(
        self,
        url: str,
        payload: Mapping[str, Any],
        *,
        timeout: float,
    ) -> HttpJson:
        return HttpJson(self.json_posts[url], self._metadata(url))

    def post_download(
        self,
        url: str,
        payload: Mapping[str, Any],
        destination: Path,
        *,
        timeout: float,
        accept: str | None = None,
    ) -> DownloadedResource:
        self.post_downloads.append((url, payload))
        destination.write_bytes(self.download_body)
        return DownloadedResource(destination, self._metadata(url, accept or "text/csv"))


def test_cure_exports_every_page_under_reserved_capture_version(tmp_path: Path) -> None:
    gateway = FakeApiGateway()
    delays: list[float] = []
    second_page = f"{CURE_REPORTS_URL}?page=2"
    gateway.json_gets = {
        CURE_FIRST_PAGE: {"count": 2, "results": [{"id": 1}], "next": second_page},
        second_page: {"count": 2, "results": [{"id": 2}], "next": None},
    }
    source = CureCaseReportsSource(
        gateway,
        "test-cure-key",
        clock=lambda: FIXED_NOW,
        sleeper=delays.append,
    )

    version = source.discover_latest(VersionProbeRequest())
    snapshot = source.fetch(
        FetchRequest(tmp_path, expected_version=SourceVersion(version.value))
    )

    assert version.value == "reports_20260909T141516Z"
    assert snapshot.version == version
    assert snapshot.version.version_date == FIXED_NOW.date()
    assert snapshot.metadata["record_count"] == 2
    assert snapshot.metadata["page_count"] == 2
    assert snapshot.files[0].local_path.read_text().splitlines() == [
        '{"id": 1}',
        '{"id": 2}',
    ]
    assert gateway.json_get_headers == [
        {"X-API-Key": "test-cure-key"},
        {"X-API-Key": "test-cure-key"},
        {"X-API-Key": "test-cure-key"},
    ]
    assert delays == [0.5]


def test_cure_isolates_poison_record_and_reports_incomplete_capture(tmp_path: Path) -> None:
    class PoisonGateway(FakeApiGateway):
        def get_json(self, url: str, *, timeout: float, headers=None) -> HttpJson:
            self.json_get_headers.append(dict(headers or {}))
            query = parse_qs(urlsplit(url).query)
            offset = int(query.get("offset", ["0"])[0])
            limit = int(query["limit"][0])
            if offset <= 2 < offset + limit:
                response = requests.Response()
                response.status_code = 500
                error = requests.HTTPError("500 Server Error", response=response)
                raise SourceAcquisitionError(f"Could not read JSON from {url}") from error
            end = min(offset + limit, 20)
            return HttpJson(
                {
                    "count": 20,
                    "results": [{"id": index} for index in range(offset, end)],
                    "next": (
                        f"{CURE_REPORTS_URL}?limit=16&offset={end}&sort=latest"
                        if end < 20 else None
                    ),
                },
                self._metadata(url),
            )

    gateway = PoisonGateway()
    updates = []

    class Progress:
        def report(self, update):
            updates.append(update)

    source = CureCaseReportsSource(
        gateway, "test-cure-key", clock=lambda: FIXED_NOW, sleeper=lambda _: None
    )
    snapshot = source.fetch(
        FetchRequest(
            tmp_path,
            expected_version=SourceVersion("reports_20260909T141516Z"),
            progress=Progress(),
        )
    )

    assert snapshot.metadata["record_count"] == 19
    assert snapshot.metadata["expected_count"] == 20
    assert snapshot.metadata["capture_complete"] is False
    assert snapshot.metadata["skipped_record_count"] == 1
    assert snapshot.metadata["skipped_record_offsets"] == [2]
    assert [
        json.loads(line)["id"]
        for line in snapshot.files[0].local_path.read_text().splitlines()
    ] == [index for index in range(20) if index != 2]
    assert "offsets [2]" in updates[-1].message
    assert len(gateway.json_get_headers) > 3
    assert all(headers == {"X-API-Key": "test-cure-key"} for headers in gateway.json_get_headers)


def test_cure_retry_recovers_transient_http_500(tmp_path: Path) -> None:
    class FlakyGateway(FakeApiGateway):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        def get_json(self, url: str, *, timeout: float, headers=None) -> HttpJson:
            self.calls += 1
            if self.calls < 3:
                response = requests.Response()
                response.status_code = 500
                raise SourceAcquisitionError("CURE API returned HTTP 500") from requests.HTTPError(
                    "500 Server Error", response=response
                )
            return HttpJson(
                {"count": 1, "results": [{"id": 1}], "next": None}, self._metadata(url)
            )

    gateway = FlakyGateway()
    source = CureCaseReportsSource(
        gateway, "test-cure-key", clock=lambda: FIXED_NOW, sleeper=lambda _: None
    )
    snapshot = source.fetch(
        FetchRequest(
            tmp_path,
            expected_version=SourceVersion("reports_20260909T141516Z"),
        )
    )
    assert gateway.calls == 3
    assert snapshot.metadata["capture_complete"] is True
    assert snapshot.metadata["skipped_record_offsets"] == []


def test_cure_does_not_skip_other_http_failures(tmp_path: Path) -> None:
    class UnavailableGateway(FakeApiGateway):
        def get_json(self, url: str, *, timeout: float, headers=None) -> HttpJson:
            response = requests.Response()
            response.status_code = 503
            raise SourceAcquisitionError("CURE API unavailable") from requests.HTTPError(
                "503 Service Unavailable", response=response
            )

    source = CureCaseReportsSource(
        UnavailableGateway(), "test-cure-key", clock=lambda: FIXED_NOW
    )
    with pytest.raises(SourceAcquisitionError, match="unavailable"):
        source.fetch(
            FetchRequest(
                tmp_path,
                expected_version=SourceVersion("reports_20260909T141516Z"),
            )
        )


def test_cure_does_not_publish_when_entire_page_fails(tmp_path: Path) -> None:
    class BrokenGateway(FakeApiGateway):
        def get_json(self, url: str, *, timeout: float, headers=None) -> HttpJson:
            response = requests.Response()
            response.status_code = 500
            raise SourceAcquisitionError("CURE API returned HTTP 500") from requests.HTTPError(
                "500 Server Error", response=response
            )

    source = CureCaseReportsSource(
        BrokenGateway(),
        "test-cure-key",
        clock=lambda: FIXED_NOW,
        sleeper=lambda _: None,
    )
    with pytest.raises(SourceValidationError, match="could not isolate an HTTP 500"):
        source.fetch(
            FetchRequest(
                tmp_path,
                expected_version=SourceVersion("reports_20260909T141516Z"),
            )
        )
    assert not list(tmp_path.rglob("case_reports.jsonl"))


def test_glygen_uses_listcache_id_for_check_and_download(tmp_path: Path) -> None:
    gateway = FakeApiGateway()
    gateway.json_posts = {
        GLYGEN_SEARCH_URL: {"list_id": "search-1", "resultcount": 1},
        GLYGEN_LIST_URL: {"cache_info": {"listcache_id": "cache-42"}},
    }
    source = GlyGenProteinsSource(gateway, clock=lambda: FIXED_NOW)

    version = source.discover_latest(VersionProbeRequest())
    snapshot = source.fetch(FetchRequest(tmp_path, expected_version=version))

    assert version.value == "cache-42"
    assert snapshot.metadata["record_count"] == 1
    assert gateway.post_downloads == [
        (
            GLYGEN_DOWNLOAD_URL,
            {
                "id": "cache-42",
                "download_type": "protein_list",
                "format": "csv",
                "compressed": False,
            },
        )
    ]


def test_dark_kinome_capture_deduplicates_links(tmp_path: Path) -> None:
    gateway = FakeApiGateway()
    gateway.text_gets["https://darkkinome.org/data"] = (
        '<a href="/kinase/AAK1">AAK1</a><a href="/kinase/AAK1">duplicate</a>'
        '<a href="/kinase/BMP2K">BMP2K</a>'
    )
    source = DarkKinomeSource(gateway, clock=lambda: FIXED_NOW)
    version = source.discover_latest(VersionProbeRequest())

    snapshot = source.fetch(FetchRequest(tmp_path, expected_version=version))

    assert version.value == "sha256-" + hashlib.sha256(
        snapshot.files[0].local_path.read_bytes()
    ).hexdigest()
    assert snapshot.version.evidence["sha256"] == version.evidence["sha256"]
    assert snapshot.version.version_date == FIXED_NOW.date()
    assert snapshot.metadata["record_count"] == 2
    assert snapshot.files[0].local_path.read_text().splitlines() == [
        "symbol\turl",
        "AAK1\thttps://darkkinome.org/kinase/AAK1",
        "BMP2K\thttps://darkkinome.org/kinase/BMP2K",
    ]


def test_content_checked_capture_rejects_changed_data_after_check(tmp_path: Path) -> None:
    gateway = FakeApiGateway()
    gateway.text_gets["https://darkkinome.org/data"] = '<a href="/kinase/AAK1">AAK1</a>'
    source = DarkKinomeSource(gateway, clock=lambda: FIXED_NOW)
    version = source.discover_latest(VersionProbeRequest())
    gateway.text_gets["https://darkkinome.org/data"] = '<a href="/kinase/BMP2K">BMP2K</a>'

    with pytest.raises(
        SourceValidationError, match="content changed between version check and fetch"
    ):
        source.fetch(FetchRequest(tmp_path, expected_version=SourceVersion(version.value)))
    assert not list(tmp_path.rglob("dark_kinome_kinases.tsv"))


def test_content_checked_capture_version_is_stable_across_checks() -> None:
    gateway = FakeApiGateway()
    gateway.json_gets["https://kb.linkedomics.org/data/list/gene"] = ["TP53"]
    first = LinkedOmicsGenesSource(gateway, clock=lambda: FIXED_NOW)
    later = LinkedOmicsGenesSource(
        gateway, clock=lambda: datetime(2026, 9, 10, 14, 15, 16, tzinfo=UTC)
    )

    assert first.discover_latest(VersionProbeRequest()).value == (
        later.discover_latest(VersionProbeRequest()).value
    )


def test_resolute_capture_flattens_gene_identifiers(tmp_path: Path) -> None:
    gateway = FakeApiGateway()
    gateway.json_posts[RESOLUTE_URL] = {
        "data": {
            "genesList": [
                {
                    "symbol": "SLC1A1",
                    "proteinsList": [
                        {
                            "nextprotac": "NX_P43005",
                            "identifiersList": [{"identifier": "ENSP00000262352"}],
                        }
                    ],
                }
            ]
        }
    }
    source = ResoluteGenesSource(gateway, clock=lambda: FIXED_NOW)
    version = source.discover_latest(VersionProbeRequest())

    snapshot = source.fetch(FetchRequest(tmp_path, expected_version=version))

    assert snapshot.metadata["record_count"] == 1
    assert "NX_P43005\tENSP00000262352" in snapshot.files[0].local_path.read_text()


def test_linkedomics_capture_writes_unique_gene_rows(tmp_path: Path) -> None:
    gateway = FakeApiGateway()
    url = "https://kb.linkedomics.org/data/list/gene"
    gateway.json_gets[url] = ["TP53", "BRCA1", "TP53", ""]
    source = LinkedOmicsGenesSource(gateway, clock=lambda: FIXED_NOW)
    version = source.discover_latest(VersionProbeRequest())

    snapshot = source.fetch(FetchRequest(tmp_path, expected_version=version))

    assert snapshot.metadata["record_count"] == 2
    assert snapshot.files[0].local_path.read_text().splitlines() == [
        "symbol\turl",
        "TP53\thttps://kb.linkedomics.org/gene/TP53",
        "BRCA1\thttps://kb.linkedomics.org/gene/BRCA1",
    ]


def test_linkedomics_rejects_non_string_gene_symbols() -> None:
    gateway = FakeApiGateway()
    gateway.json_gets["https://kb.linkedomics.org/data/list/gene"] = ["TP53", None]
    source = LinkedOmicsGenesSource(gateway, clock=lambda: FIXED_NOW)

    with pytest.raises(SourceValidationError, match="non-string"):
        source.discover_latest(VersionProbeRequest())


def test_cure_rejects_cross_origin_pagination(tmp_path: Path) -> None:
    gateway = FakeApiGateway()
    gateway.json_gets[CURE_FIRST_PAGE] = {
        "count": 1,
        "results": [{"id": 1}],
        "next": "https://attacker.example/reports?page=2",
    }
    source = CureCaseReportsSource(gateway, "test-cure-key", clock=lambda: FIXED_NOW)
    version = source.discover_latest(VersionProbeRequest())

    with pytest.raises(SourceValidationError, match="unsafe next URL"):
        source.fetch(FetchRequest(tmp_path, expected_version=version))


def test_resolute_rejects_changed_nested_collection_shape(tmp_path: Path) -> None:
    gateway = FakeApiGateway()
    gateway.json_posts[RESOLUTE_URL] = {
        "data": {"genesList": [{"symbol": "SLC1A1", "proteinsList": {}}]}
    }
    source = ResoluteGenesSource(gateway, clock=lambda: FIXED_NOW)
    with pytest.raises(SourceValidationError, match="proteinsList was not a list"):
        source.discover_latest(VersionProbeRequest())
