"""Immutable capture of UniChem's three weekly compressed table dumps."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

from ifx_registry.application.contracts import VersionProbeRequest
from ifx_registry.domain.errors import SourceValidationError
from ifx_registry.domain.models import DatasetId, SourceVersion
from ifx_registry.infrastructure.http import HttpGateway
from ifx_registry.infrastructure.sources.http_snapshot import (
    DownloadedSourceFile,
    HttpFileSpec,
    HttpSnapshotSource,
    SourceValidationResult,
)
from ifx_registry.infrastructure.sources.version_strategies import SourceVersionStrategy

UNICHEM_TABLES_URL = "https://ftp.ebi.ac.uk/pub/databases/chembl/UniChem/data/table_dumps/"
UNICHEM_FILES = tuple(
    HttpFileSpec(UNICHEM_TABLES_URL + name, name)
    for name in ("structure.tsv.gz", "reference.tsv.gz", "source.tsv.gz")
)


@dataclass(frozen=True, slots=True)
class UnichemTableVersionStrategy(SourceVersionStrategy):
    @property
    def evidence_urls(self) -> tuple[str, ...]:
        return tuple(item.url for item in UNICHEM_FILES)

    @property
    def description(self) -> str:
        return (
            "Checks Last-Modified and Content-Length for all three weekly UniChem "
            "table dumps, and rechecks those headers after acquisition."
        )

    def discover(self, http: HttpGateway, request: VersionProbeRequest) -> SourceVersion:
        evidence = []
        dates = []
        for item in UNICHEM_FILES:
            metadata = http.head(item.url, timeout=request.timeout.total_seconds())
            modified = metadata.header("Last-Modified")
            length = metadata.header("Content-Length")
            etag = metadata.header("ETag")
            if (
                not modified
                or not etag
                or etag.startswith("W/")
                or not length
                or not length.isdecimal()
                or int(length) <= 0
            ):
                raise SourceValidationError(
                    f"UniChem {item.name} must provide Last-Modified, a strong ETag, "
                    "and a positive Content-Length"
                )
            try:
                modified_date = parsedate_to_datetime(modified).date()
            except (ValueError, TypeError) as error:
                raise SourceValidationError(
                    f"UniChem {item.name} has invalid Last-Modified {modified!r}"
                ) from error
            dates.append(modified_date)
            evidence.append(
                {
                    "name": item.name,
                    "url": metadata.final_url,
                    "last_modified": modified,
                    "content_length": length,
                    "etag": etag,
                }
            )
        digest = hashlib.sha256(
            json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:12]
        version_date = max(dates)
        return SourceVersion(
            f"{version_date.isoformat()}-{digest}",
            version_date=version_date,
            evidence={"method": "three_file_http_headers", "files": evidence},
        )


class UnichemTableDumpsSource(HttpSnapshotSource):
    def __init__(self, http: HttpGateway):
        super().__init__(http)
        self._strategy = UnichemTableVersionStrategy()

    @property
    def dataset(self) -> DatasetId:
        return DatasetId("unichem", "table_dumps")

    @property
    def homepage(self) -> str:
        return "https://chembl.gitbook.io/unichem/downloads"

    @property
    def file_specs(self) -> tuple[HttpFileSpec, ...]:
        return UNICHEM_FILES

    @property
    def version_strategy(self) -> SourceVersionStrategy:
        return self._strategy

    def file_specs_for(self, version: SourceVersion) -> tuple[HttpFileSpec, ...]:
        sizes = {row["name"]: int(row["content_length"]) for row in version.evidence["files"]}
        return tuple(
            HttpFileSpec(item.url, item.name, expected_size=sizes[item.name])
            for item in UNICHEM_FILES
        )

    def validate_downloads(
        self, version: SourceVersion, downloads: tuple[DownloadedSourceFile, ...]
    ) -> SourceValidationResult:
        expected = {row["name"]: row for row in version.evidence["files"]}
        if len(downloads) != len(UNICHEM_FILES):
            raise SourceValidationError("UniChem table dump acquisition omitted a required file")
        for downloaded in downloads:
            name = downloaded.spec.name
            row = expected[name]
            metadata = downloaded.resource.metadata
            if (
                metadata.header("Last-Modified") != row["last_modified"]
                or metadata.header("ETag") != row["etag"]
            ):
                raise SourceValidationError(f"UniChem {name} changed during download")
            if downloaded.resource.path.stat().st_size != int(row["content_length"]):
                raise SourceValidationError(f"UniChem {name} download size differs from HEAD")
            with downloaded.resource.path.open("rb") as handle:
                if handle.read(2) != b"\x1f\x8b":
                    raise SourceValidationError(f"UniChem {name} is not a gzip file")
        return SourceValidationResult(
            version,
            metadata={
                "license_id": "CC-BY-4.0",
                "license_url": "https://ftp.ebi.ac.uk/pub/databases/chembl/UniChem/data/LICENSE"
            },
        )
