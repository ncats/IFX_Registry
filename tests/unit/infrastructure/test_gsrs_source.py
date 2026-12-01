from __future__ import annotations

import gzip
import json

import pytest

from ifx_registry import FetchRequest, VersionProbeRequest
from ifx_registry.domain.errors import SourceValidationError, VersionMismatchError
from ifx_registry.domain.models import SourceVersion
from ifx_registry.infrastructure.http import DownloadedResource, HttpGateway, HttpMetadata, HttpText
from ifx_registry.infrastructure.sources.gsrs import (
    GSRS_DOWNLOADS_PAGE,
    GSRS_DUMP_BASE,
    GSRS_SITE,
    GsrsPublicDumpSource,
    parse_gsrs_datasets,
)

MAIN_URL = f"{GSRS_SITE}/main.abc123.js"
NAME = "dump-public-2026-08-06.gsrs"
DUMP_URL = f"{GSRS_DUMP_BASE}/{NAME}"
MODIFIED = "Wed, 09 Sep 2026 03:40:58 GMT"


def _bundle(*, records: int = 2, date: str = "20260806") -> str:
    dashed = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    listing = {
        "Datasets": [
            {"date": date, "filename": f"dump-public-{dashed}.gsrs", "records": records}
        ]
    }
    return "const dataset=JSON.parse('" + json.dumps(listing, separators=(",", ":")) + "');"


class GsrsGateway(HttpGateway):
    def __init__(self):
        self.bundles = [_bundle(), _bundle()]
        self.modified = [MODIFIED, MODIFIED]
        self.downloaded = []
        self.rows = [
            {
                "uuid": "one", "approvalID": "UNII1", "substanceClass": "chemical",
                "status": "approved",
            },
            {"uuid": "two", "substanceClass": "concept", "status": "non-approved"},
        ]

    def get_text(self, url, *, timeout):
        if url == GSRS_DOWNLOADS_PAGE:
            return HttpText(
                '<script src="main.abc123.js" type="module"></script>', HttpMetadata(url, {})
            )
        assert url == MAIN_URL
        return HttpText(self.bundles.pop(0), HttpMetadata(url, {}))

    def head(self, url, *, timeout):
        assert url.startswith(GSRS_DUMP_BASE + "/dump-public-")
        return HttpMetadata(url, {"Last-Modified": self.modified.pop(0), "Content-Length": "0"})

    def download(self, url, destination, *, timeout):
        assert url == DUMP_URL
        self.downloaded.append(url)
        with gzip.open(destination, "wt", encoding="utf-8") as handle:
            for row in self.rows:
                handle.write(json.dumps(row) + "\n")
        return DownloadedResource(destination, HttpMetadata(url, {"Last-Modified": MODIFIED}))


def test_discovers_dated_dump_without_downloading_it():
    gateway = GsrsGateway()
    version = GsrsPublicDumpSource(gateway).discover_latest(VersionProbeRequest())
    assert version.value == "2026-08-06"
    assert version.evidence["advertised_records"] == 2
    assert version.evidence["dump_url"] == DUMP_URL
    assert gateway.downloaded == []


def test_fetch_validates_and_preserves_original_gzip(tmp_path):
    source = GsrsPublicDumpSource(GsrsGateway())
    snapshot = source.fetch(FetchRequest(tmp_path, expected_version=SourceVersion("2026-08-06")))
    assert snapshot.snapshot_id == "gsrs:public_dump:2026-08-06"
    assert snapshot.files[0].relative_path.as_posix() == NAME
    assert snapshot.metadata["records"] == 2
    with gzip.open(snapshot.files[0].local_path, "rt") as handle:
        assert sum(1 for _ in handle) == 2


def test_rejects_unexpected_pin_before_download(tmp_path):
    gateway = GsrsGateway()
    with pytest.raises(VersionMismatchError):
        GsrsPublicDumpSource(gateway).fetch(
            FetchRequest(tmp_path, expected_version=SourceVersion("2026-02-26"))
        )
    assert gateway.downloaded == []


@pytest.mark.parametrize("change", ["listing", "modified", "records"])
def test_rejects_changed_or_incomplete_download(tmp_path, change):
    gateway = GsrsGateway()
    if change == "listing":
        gateway.bundles[-1] = _bundle(date="20260901")
    elif change == "modified":
        gateway.modified[-1] = "Thu, 10 Sep 2026 03:40:58 GMT"
    else:
        gateway.rows.pop()
    with pytest.raises((SourceValidationError, VersionMismatchError)):
        GsrsPublicDumpSource(gateway).fetch(FetchRequest(tmp_path))
    assert not (tmp_path / "gsrs" / "public_dump" / "2026-08-06").exists()


@pytest.mark.parametrize(
    "bundle",
    [
        "const x=1;",
        _bundle(date="20261301"),
        _bundle(records=0),
        "const x=JSON.parse('{\"Datasets\":[]}');",
    ],
)
def test_bad_site_listing_fails_loudly(bundle):
    with pytest.raises(SourceValidationError):
        parse_gsrs_datasets(bundle)
