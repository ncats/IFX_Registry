"""Registry source adapter for the read-only ChEMBL DRUGS SQL export."""
from __future__ import annotations

from datetime import date
from pathlib import Path, PurePosixPath

from ifx_registry.application.contracts import FetchRequest, VersionProbeRequest
from ifx_registry.application.ports.source import SourceAdapter
from ifx_registry.domain.errors import SourceConfigurationError, SourceValidationError
from ifx_registry.domain.models import DatasetId, SnapshotFile, SourceSnapshot, SourceVersion
from ifx_registry.infrastructure.sources.chembl_drugs_export import (
    CONTRACT_FILE, EXPORT_REVISION, SQL_FILE, TABLES, capture, probe_release,
)


class ChemblDrugsSqlSource(SourceAdapter):
    def __init__(self, credentials_file: Path | None, schema: str | None = None):
        self._credentials_file = Path(credentials_file) if credentials_file else None
        self._schema = schema

    @property
    def dataset(self) -> DatasetId:
        return DatasetId("chembl", "drug_harmonizer_exports")

    @property
    def homepage(self) -> str:
        return "https://www.ebi.ac.uk/chembl/"

    @property
    def upstream_urls(self) -> tuple[str, ...]:
        return (self.homepage,)

    @property
    def version_evidence_urls(self) -> tuple[str, ...]:
        return ()

    @property
    def version_check_description(self) -> str:
        return (
            "Checks the ChEMBL release row in the configured read-only SQL mirror. "
            "This verifies the mirror's release, not whether EBI has a newer release."
        )

    def _credentials(self) -> Path:
        path = self._credentials_file
        if path is None or not path.is_file():
            raise SourceConfigurationError(
                "ChEMBL SQL export requires an existing --chembl-credentials YAML file "
                "or IFX_REGISTRY_CHEMBL_CREDENTIALS"
            )
        return path

    def _required_schema(self) -> str:
        if not self._schema:
            raise SourceConfigurationError(
                "ChEMBL SQL export requires explicit --chembl-schema or IFX_REGISTRY_CHEMBL_SCHEMA"
            )
        return self._schema

    def discover_latest(self, request: VersionProbeRequest) -> SourceVersion:
        schema = self._required_schema()
        release, version_date = probe_release(
            credentials_file=self._credentials(), schema=schema,
        )
        return SourceVersion(
            f"{schema}-{EXPORT_REVISION}",
            version_date=date.fromisoformat(version_date),
            evidence={
                "method": "read_only_chembl_sql_version_table",
                "database_release": release,
                "export_revision": EXPORT_REVISION,
            },
        )

    def fetch(self, request: FetchRequest) -> SourceSnapshot:
        version = self.discover_latest(VersionProbeRequest(timeout=request.timeout))
        if request.expected_version is not None and request.expected_version.value != version.value:
            raise SourceValidationError(
                f"Expected ChEMBL SQL release {request.expected_version.value}, found {version.value}"
            )
        contract = capture(
            credentials_file=self._credentials(), schema=self._required_schema(),
            output_dir=request.destination, progress=request.progress,
        )
        if contract["snapshot_id"] != f"{self.dataset}:{version.value}":
            raise SourceValidationError("ChEMBL SQL release changed during capture")
        if contract["version_date"] != version.version_date.isoformat():
            raise SourceValidationError("ChEMBL SQL release date changed during capture")
        names = (*TABLES, SQL_FILE, CONTRACT_FILE)
        files = tuple(
            SnapshotFile(
                local_path=request.destination / name,
                relative_path=PurePosixPath(name),
                source_url=None,
                content_type=(
                    "application/gzip" if name.endswith(".gz")
                    else "application/json" if name.endswith(".json")
                    else "text/plain"
                ),
            ) for name in names
        )
        return SourceSnapshot(
            dataset=self.dataset,
            version=version,
            files=files,
            homepage=self.homepage,
            upstream_urls=self.upstream_urls,
            metadata={
                "validation": {
                    "row_counts": {name: details["row_count"] for name, details in contract["files"].items()},
                    "sha256": {name: details["sha256"] for name, details in contract["files"].items()},
                    "api_molecule_cross_references_exactly_reproducible_from_sql": False,
                },
                "capture_method": "read_only_sql_export",
            },
        )
