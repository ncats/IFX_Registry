"""Version and content checks for Orphadata's two independent sources."""

import hashlib
from pathlib import Path
from unittest.mock import Mock

import pytest

from ifx_registry.application.contracts import FetchRequest, VersionProbeRequest
from ifx_registry.domain.errors import SourceValidationError, VersionMismatchError
from ifx_registry.infrastructure.http import DownloadedResource, HttpGateway, HttpMetadata
from ifx_registry.infrastructure.sources.inspected_files import (
    INSPECTED_FILE_SOURCES,
    InspectedFileSource,
    _orphanet_gene_associations_version,
)
from ifx_registry.infrastructure.sources.orphanet import (
    ORDO_BASE,
    ordo_file_url,
    parse_ordo_listing,
    validate_ordo_file,
)


def test_ordo_page_identifies_english_release_and_owl_confirms_it(tmp_path: Path) -> None:
    listing = (
        f'<a href="{ORDO_BASE}/ORDO_en_4.8.owl">old</a>'
        f'<a href="{ORDO_BASE}/ORDO_fr_4.9.owl">French</a>'
        f'<a href="{ORDO_BASE}/ORDO_en_4.9.owl">English</a>'
    )
    assert parse_ordo_listing(listing).value == "4.9"
    assert ordo_file_url("4.9").endswith("/ORDO_en_4.9.owl")
    owl = tmp_path / "ORDO_en_4.9.owl"
    owl.write_text(
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
        'xmlns="http://www.w3.org/2002/07/owl#">'
        '<Ontology><versionInfo>4.9</versionInfo></Ontology>'
        '<Class rdf:about="http://www.orpha.net/ORDO/Orphanet_1"/>'
        '</rdf:RDF>', encoding="utf-8",
    )
    assert validate_ordo_file(owl, "4.9") == 1
    with pytest.raises(SourceValidationError, match="does not match"):
        validate_ordo_file(owl, "5.0")


@pytest.mark.parametrize(
    ("root", "exported_at"),
    [("JDBOR", "2026-06-23 07:57:31"), ("NJDBOR", "2026-12-14 08:14:04")],
)
def test_orphadata_xml_uses_export_date_and_hash_and_checks_completeness(
    tmp_path: Path, root: str, exported_at: str
) -> None:
    definition = INSPECTED_FILE_SOURCES["orphanet_gene_associations"]
    assert definition.dataset.source == "orphanet"
    assert definition.dataset.dataset == "gene_associations"
    assert definition.file.name == "orphanet_gene_associations.xml"
    xml = tmp_path / "orphanet_gene_associations.xml"
    xml.write_text(
        f'<{root} date="{exported_at}"><DisorderList count="1">'
        f'<Disorder id="1"/></DisorderList></{root}>', encoding="utf-8",
    )
    resource = DownloadedResource(xml, HttpMetadata("https://example.org", {}))
    version = _orphanet_gene_associations_version(resource)
    digest = hashlib.sha256(xml.read_bytes()).hexdigest()
    assert version.value == f"{exported_at[:10]}-{digest[:16]}"
    assert version.evidence["type"] == "xml_export_date_sha256"
    assert version.evidence["sha256"] == digest
    assert version.evidence["disorders"] == 1
    xml.write_text(xml.read_text().replace('id="1"', 'id="2"'), encoding="utf-8")
    changed = _orphanet_gene_associations_version(resource)
    assert changed.version_date == version.version_date
    assert changed.value != version.value
    xml.write_text(xml.read_text().replace('count="1"', 'count="2"'), encoding="utf-8")
    with pytest.raises(SourceValidationError, match="declared 2"):
        _orphanet_gene_associations_version(resource)
    xml.write_text(xml.read_text().replace(f"</{root}>", ""), encoding="utf-8")
    with pytest.raises(SourceValidationError, match="Could not parse"):
        _orphanet_gene_associations_version(resource)


def test_orphadata_fetch_rejects_changed_bytes_with_same_export_date(tmp_path: Path) -> None:
    definition = INSPECTED_FILE_SOURCES["orphanet_gene_associations"]
    payload = (
        b'<NJDBOR date="2026-12-14 08:14:04"><DisorderList count="1">'
        b'<Disorder id="1"/></DisorderList></NJDBOR>'
    )
    http = Mock(spec=HttpGateway)

    def download(url: str, destination: Path, *, timeout: float) -> DownloadedResource:
        destination.write_bytes(payload)
        return DownloadedResource(destination, HttpMetadata(url, {}))

    http.download.side_effect = download
    source = InspectedFileSource(http, definition)
    expected = source.discover_latest(VersionProbeRequest())
    payload = payload.replace(b'id="1"', b'id="2"')
    with pytest.raises(VersionMismatchError, match="Expected orphanet:gene_associations"):
        source.fetch(FetchRequest(tmp_path, expected_version=expected))


def test_ordo_listing_requires_a_release() -> None:
    with pytest.raises(SourceValidationError, match="no English OWL release"):
        parse_ordo_listing("<html>No ORDO files</html>")
