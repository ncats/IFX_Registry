"""Public GSRS dump acquisition from the release advertised by the GSRS site."""

from __future__ import annotations

import gzip
import json
import re
from datetime import date
from urllib.parse import urljoin, urlsplit

from ifx_registry.application.contracts import VersionProbeRequest
from ifx_registry.domain.errors import SourceValidationError
from ifx_registry.domain.models import DatasetId, SourceVersion
from ifx_registry.infrastructure.http import HttpGateway
from ifx_registry.infrastructure.sources.http_snapshot import (
    DownloadedSourceFile,
    HttpFileSpec,
    HttpSnapshotSource,
    SourceValidationResult,
    require_download,
)
from ifx_registry.infrastructure.sources.version_strategies import SourceVersionStrategy

GSRS_SITE = "https://gsrs.ncats.nih.gov"
GSRS_DOWNLOADS_PAGE = f"{GSRS_SITE}/downloads/"
GSRS_DUMP_BASE = f"{GSRS_SITE}/assets/downloads"
_MAIN_SCRIPT = re.compile(r'''src=["']/?(main\.[0-9a-f]+\.js)["']''')
_DUMP_NAME = re.compile(r"dump-public-(\d{4}-\d{2}-\d{2})\.gsrs")


def gsrs_dump_name(version: str) -> str:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", version):
        raise SourceValidationError(f"Invalid GSRS dump version {version!r}")
    try:
        date.fromisoformat(version)
    except ValueError as error:
        raise SourceValidationError(f"Invalid GSRS dump date {version!r}") from error
    return f"dump-public-{version}.gsrs"


def parse_gsrs_main_script(html: str) -> str:
    scripts: set[str] = set(_MAIN_SCRIPT.findall(html))
    if len(scripts) != 1:
        raise SourceValidationError(
            "GSRS downloads page must identify exactly one versioned main JavaScript bundle"
        )
    return urljoin(GSRS_SITE + "/", scripts.pop())


def parse_gsrs_datasets(bundle: str) -> SourceVersion:
    marker = '{"Datasets":'
    start = bundle.find(marker)
    if start < 0:
        raise SourceValidationError("GSRS site bundle does not contain its Datasets listing")
    try:
        listing, end = json.JSONDecoder().raw_decode(bundle, start)
    except json.JSONDecodeError as error:
        raise SourceValidationError("Could not parse GSRS site Datasets listing") from error
    if not bundle[end:].startswith("')") or not isinstance(listing, dict):
        raise SourceValidationError("GSRS site Datasets listing has an unexpected format")
    rows = listing.get("Datasets")
    if not isinstance(rows, list) or not rows:
        raise SourceValidationError("GSRS site Datasets listing is empty or malformed")

    releases: dict[date, tuple[str, int | None]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise SourceValidationError("GSRS site contains a malformed dataset row")
        raw_date = row.get("date")
        filename = row.get("filename")
        if not isinstance(raw_date, str) or not re.fullmatch(r"\d{8}", raw_date):
            raise SourceValidationError("GSRS site contains an invalid dataset date")
        try:
            release_date = date.fromisoformat(
                f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:]}"
            )
        except ValueError as error:
            raise SourceValidationError(f"Invalid GSRS dataset date {raw_date}") from error
        if not isinstance(filename, str) or filename != gsrs_dump_name(release_date.isoformat()):
            raise SourceValidationError(f"GSRS dataset filename disagrees with {raw_date}")
        if release_date in releases:
            raise SourceValidationError(f"Duplicate GSRS dataset date {raw_date}")
        records = row.get("records")
        if records is not None and (type(records) is not int or records <= 0):
            raise SourceValidationError(f"Invalid GSRS record count for {raw_date}")
        releases[release_date] = (filename, records)

    latest = max(releases)
    filename, records = releases[latest]
    if records is None:
        raise SourceValidationError(f"GSRS latest dump {filename} has no advertised record count")
    return SourceVersion(
        latest.isoformat(),
        version_date=latest,
        evidence={"filename": filename, "advertised_records": records},
    )


class GsrsSiteVersionStrategy(SourceVersionStrategy):
    @property
    def evidence_urls(self) -> tuple[str, ...]:
        return (GSRS_DOWNLOADS_PAGE,)

    @property
    def description(self) -> str:
        return (
            "Reads the dated public dump listing embedded in GSRS's current site bundle, "
            "checks that the advertised file exists, and rechecks the release after download."
        )

    def discover(self, http: HttpGateway, request: VersionProbeRequest) -> SourceVersion:
        timeout = request.timeout.total_seconds()
        page = http.get_text(GSRS_DOWNLOADS_PAGE, timeout=timeout)
        bundle_url = parse_gsrs_main_script(page.text)
        bundle = http.get_text(bundle_url, timeout=timeout)
        version = parse_gsrs_datasets(bundle.text)
        dump_url = f"{GSRS_DUMP_BASE}/{version.evidence['filename']}"
        metadata = http.head(dump_url, timeout=timeout)
        if urlsplit(metadata.final_url).hostname != urlsplit(GSRS_SITE).hostname:
            raise SourceValidationError("GSRS dump redirected outside the GSRS site")
        modified = metadata.header("Last-Modified")
        if not modified:
            raise SourceValidationError(f"GSRS dump {dump_url} lacks Last-Modified metadata")
        return SourceVersion(
            version.value,
            version_date=version.version_date,
            evidence={
                **version.evidence,
                "method": "gsrs_site_dataset_listing",
                "listing_url": page.metadata.final_url,
                "bundle_url": bundle.metadata.final_url,
                "dump_url": metadata.final_url,
                "last_modified": modified,
            },
        )


class GsrsPublicDumpSource(HttpSnapshotSource):
    def __init__(self, http: HttpGateway):
        super().__init__(http)
        self._strategy = GsrsSiteVersionStrategy()

    @property
    def dataset(self) -> DatasetId:
        return DatasetId("gsrs", "public_dump")

    @property
    def homepage(self) -> str:
        return GSRS_DOWNLOADS_PAGE

    @property
    def file_specs(self) -> tuple[HttpFileSpec, ...]:
        return ()

    @property
    def expected_file_count(self) -> int:
        return 1

    @property
    def upstream_urls(self) -> tuple[str, ...]:
        return (GSRS_DOWNLOADS_PAGE,)

    @property
    def version_strategy(self) -> SourceVersionStrategy:
        return self._strategy

    def file_specs_for(self, version: SourceVersion) -> tuple[HttpFileSpec, ...]:
        name = gsrs_dump_name(version.value)
        if version.evidence.get("filename") != name:
            raise SourceValidationError("GSRS discovered filename disagrees with release date")
        return (HttpFileSpec(f"{GSRS_DUMP_BASE}/{name}", name),)

    def validate_downloads(
        self, version: SourceVersion, downloads: tuple[DownloadedSourceFile, ...]
    ) -> SourceValidationResult:
        name = gsrs_dump_name(version.value)
        downloaded = require_download(downloads, name)
        if (
            downloaded.resource.metadata.header("Last-Modified")
            != version.evidence["last_modified"]
        ):
            raise SourceValidationError("GSRS dump changed after the release probe")
        count = 0
        try:
            with gzip.open(downloaded.resource.path, "rt", encoding="utf-8") as handle:
                for count, line in enumerate(handle, 1):
                    record = json.loads(line)
                    if (
                        not isinstance(record, dict)
                        or not isinstance(record.get("uuid"), str)
                        or not isinstance(record.get("substanceClass"), str)
                        or not isinstance(record.get("status"), str)
                        or (
                            "approvalID" in record
                            and not isinstance(record["approvalID"], str)
                        )
                    ):
                        raise SourceValidationError(f"Malformed GSRS substance at row {count}")
        except (OSError, EOFError, UnicodeError, json.JSONDecodeError) as error:
            raise SourceValidationError(
                f"Could not validate GSRS dump at row {count}: {error}"
            ) from error
        if count != version.evidence["advertised_records"]:
            raise SourceValidationError(
                f"GSRS dump has {count} records; site advertises "
                f"{version.evidence['advertised_records']}"
            )
        return SourceValidationResult(version, {"records": count})

    def validate_confirmation(self, version: SourceVersion, confirmed: SourceVersion) -> None:
        super().validate_confirmation(version, confirmed)
        for key in ("filename", "advertised_records", "last_modified"):
            if version.evidence[key] != confirmed.evidence[key]:
                raise SourceValidationError(f"GSRS {key} changed during acquisition")
