"""Contract tests for the ChEMBL DRUGS SQL source adapter."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from ifx_registry.application.contracts import FetchRequest, VersionProbeRequest
from ifx_registry.domain.errors import SourceConfigurationError, SourceValidationError
from ifx_registry.domain.models import DatasetId, SourceVersion
from ifx_registry.infrastructure.sources import chembl_drugs_source as source_module
from ifx_registry.infrastructure.sources.chembl_drugs_export import ACTIVITY_QUERY, TARGET_QUERY, _cell, _load_credentials, _writer, TABLES


def test_source_probes_and_captures_exact_sql_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    credentials = tmp_path / "chembl.yaml"
    credentials.write_text("url: localhost\nuser: reader\n")
    calls = []

    def probe_release(*, credentials_file: Path, schema: str):
        calls.append(("probe", credentials_file, schema))
        return "ChEMBL_37", "2026-05-01"

    def capture(*, credentials_file: Path, schema: str, output_dir: Path, progress):
        calls.append(("capture", credentials_file, schema))
        output_dir.mkdir(parents=True, exist_ok=True)
        for name in (*TABLES, source_module.SQL_FILE, source_module.CONTRACT_FILE):
            (output_dir / name).write_text("fixture")
        return {
            "snapshot_id": "chembl:drug_harmonizer_exports:chembl37-export1",
            "version_date": "2026-05-01",
            "files": {name: {"row_count": 1, "sha256": "a" * 64} for name in TABLES},
        }

    monkeypatch.setattr(source_module, "probe_release", probe_release)
    monkeypatch.setattr(source_module, "capture", capture)
    source = source_module.ChemblDrugsSqlSource(credentials, "chembl37")
    version = source.discover_latest(VersionProbeRequest())
    assert version.value == "chembl37-export1"
    assert version.version_date == date(2026, 5, 1)
    snapshot = source.fetch(FetchRequest(tmp_path / "capture", expected_version=version))
    assert snapshot.dataset == DatasetId("chembl", "drug_harmonizer_exports")
    assert len(snapshot.files) == len(TABLES) + 2
    assert snapshot.metadata["validation"]["api_molecule_cross_references_exactly_reproducible_from_sql"] is False
    assert [call[0] for call in calls] == ["probe", "probe", "capture"]


def test_source_fails_without_credentials() -> None:
    source = source_module.ChemblDrugsSqlSource(None, "chembl37")
    with pytest.raises(SourceConfigurationError, match="chembl-credentials"):
        source.discover_latest(VersionProbeRequest())


def test_source_fails_without_explicit_schema(tmp_path: Path) -> None:
    credentials = tmp_path / "chembl.yaml"
    credentials.write_text("url: localhost\nuser: reader\n")
    source = source_module.ChemblDrugsSqlSource(credentials)
    with pytest.raises(SourceConfigurationError, match="chembl-schema"):
        source.discover_latest(VersionProbeRequest())


def test_source_rejects_wrong_approved_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    credentials = tmp_path / "chembl.yaml"
    credentials.write_text("url: localhost\nuser: reader\n")
    monkeypatch.setattr(source_module, "probe_release", lambda **_: ("ChEMBL_37", "2026-05-01"))
    source = source_module.ChemblDrugsSqlSource(credentials, "chembl37")
    with pytest.raises(SourceValidationError, match="Expected ChEMBL SQL release"):
        source.fetch(FetchRequest(tmp_path / "capture", expected_version=SourceVersion("chembl36-export1")))


def test_tsv_writer_preserves_null_and_reproducible_gzip(tmp_path: Path) -> None:
    first = tmp_path / "first.gz"
    second = tmp_path / "second.gz"
    for path in (first, second):
        with _writer(path, ("a", "b")) as writer:
            writer.writerow((_cell(None), _cell("\\N")))
    assert first.read_bytes() == second.read_bytes()


def test_credentials_must_not_embed_release_schema(tmp_path: Path) -> None:
    credentials = tmp_path / "chembl.yaml"
    credentials.write_text("schema: chembl36\nurl: localhost\nuser: reader\n")
    with pytest.raises(ValueError, match="must not contain schema"):
        _load_credentials(credentials)
    credentials.write_text("url: localhost\nuser: reader\n")
    assert "schema" not in _load_credentials(credentials)


def test_activity_export_preserves_harmonizer_rejection_candidates() -> None:
    assert "chembl_activity_candidates.tsv.gz" in TABLES
    assert "LEFT JOIN compound_structures" in ACTIVITY_QUERY
    assert "a.standard_flag=1" in ACTIVITY_QUERY
    assert "a.standard_relation='='" in ACTIVITY_QUERY
    assert "ass.assay_type IN ('B','F')" in ACTIVITY_QUERY
    assert "a.pchembl_value>=5" in ACTIVITY_QUERY
    assert "td.organism='Homo sapiens'" in ACTIVITY_QUERY
    assert "td.target_type='SINGLE PROTEIN'" not in ACTIVITY_QUERY
    assert "COALESCE(a.potential_duplicate" not in ACTIVITY_QUERY
    assert "st.canonical_smiles IS NOT NULL" not in ACTIVITY_QUERY
    assert "d.chembl_id IS NOT NULL OR a.src_id" not in ACTIVITY_QUERY
    assert "EXISTS (SELECT 1 FROM target_components" not in ACTIVITY_QUERY
    assert "document_pubmed_id" in TABLES["chembl_activity_candidates.tsv.gz"]
    assert "pubmed_id" not in TABLES["chembl_activity_candidates.tsv.gz"]
    assert "d.pubmed_id AS document_pubmed_id" in ACTIVITY_QUERY
    assert "chembl_human_targets.tsv.gz" in TABLES
    assert "LEFT JOIN target_components" in TARGET_QUERY
    assert "LEFT JOIN component_synonyms" in TARGET_QUERY
    assert "MIN(s.component_synonym)" not in TARGET_QUERY
