"""Contract checks for the three-file UniChem source capture."""

from __future__ import annotations

import gzip

import pytest

from ifx_registry import FetchRequest, VersionProbeRequest
from ifx_registry.domain.errors import SourceValidationError, VersionMismatchError
from ifx_registry.infrastructure.http import DownloadedResource, HttpGateway, HttpMetadata
from ifx_registry.infrastructure.sources.unichem import UNICHEM_FILES, UnichemTableDumpsSource

_MODIFIED = "Sat, 07 Nov 2026 22:15:41 GMT"


class Gateway(HttpGateway):
    def __init__(self):
        self.payloads = {
            item.url: gzip.compress((item.name + "\n").encode()) for item in UNICHEM_FILES
        }
        self.downloads = []
        self.resumable_downloads = []
        self.changed = False

    def get_text(self, url, *, timeout):
        raise AssertionError(url)

    def head(self, url, *, timeout):
        headers = self._headers(url)
        if self.changed and url == UNICHEM_FILES[0].url:
            headers["ETag"] = '"changed"'
        return HttpMetadata(url, headers)

    def download(self, url, destination, *, timeout):
        self.downloads.append(url)
        destination.write_bytes(self.payloads[url])
        return DownloadedResource(destination, HttpMetadata(url, self._headers(url)))

    def download_resumable(self, url, destination, *, timeout, expected_size):
        self.resumable_downloads.append((url, expected_size))
        return self.download(url, destination, timeout=timeout)

    def _headers(self, url):
        return {
            "Last-Modified": _MODIFIED,
            "Content-Length": str(len(self.payloads[url])),
            "ETag": '"stable"',
        }


def test_version_check_uses_only_head_requests():
    gateway = Gateway()
    version = UnichemTableDumpsSource(gateway).discover_latest(VersionProbeRequest())
    assert version.value.startswith("2026-11-07-")
    assert len(version.evidence["files"]) == 3
    assert gateway.downloads == []


def test_fetch_preserves_three_gzip_files_without_restricted_license(tmp_path):
    gateway = Gateway()
    snapshot = UnichemTableDumpsSource(gateway).fetch(FetchRequest(tmp_path))
    assert snapshot.license is None
    assert {file.relative_path.name for file in snapshot.files} == {
        item.name for item in UNICHEM_FILES
    }
    assert len(gateway.downloads) == 3
    assert len(gateway.resumable_downloads) == 3
    for file in snapshot.files:
        with gzip.open(file.local_path, "rt") as handle:
            assert handle.read().strip() == file.relative_path.name


def test_changed_headers_fail_before_download(tmp_path):
    gateway = Gateway()
    source = UnichemTableDumpsSource(gateway)
    version = source.discover_latest(VersionProbeRequest())
    gateway.changed = True
    with pytest.raises(VersionMismatchError):
        source.fetch(FetchRequest(tmp_path, expected_version=version))
    assert gateway.downloads == []


def test_missing_size_fails_loudly():
    gateway = Gateway()
    gateway.payloads[UNICHEM_FILES[0].url] = b""
    with pytest.raises(SourceValidationError, match="Content-Length"):
        UnichemTableDumpsSource(gateway).discover_latest(VersionProbeRequest())
