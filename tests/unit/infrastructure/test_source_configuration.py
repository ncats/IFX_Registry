"""Tests for the allowlisted YAML source catalog."""

from __future__ import annotations

from pathlib import Path

import pytest

from ifx_registry.domain.errors import SourceConfigurationError
from ifx_registry.domain.models import DatasetId
from ifx_registry.infrastructure.http import (
    DownloadedResource,
    HttpGateway,
    HttpMetadata,
    HttpText,
)
from ifx_registry.infrastructure.source_configuration import (
    DEFAULT_SOURCE_CONFIGURATION,
    YamlSourceCatalogLoader,
)
from ifx_registry.infrastructure.source_factory import BuiltInSourceFactory
from ifx_registry.presentation.web.app import WebSettings, build_services


class UnusedHttpGateway(HttpGateway):
    def get_text(self, url: str, *, timeout: float) -> HttpText:
        raise AssertionError(f"Unexpected GET for {url}")

    def head(self, url: str, *, timeout: float) -> HttpMetadata:
        raise AssertionError(f"Unexpected HEAD for {url}")

    def download(self, url: str, destination: Path, *, timeout: float) -> DownloadedResource:
        raise AssertionError(f"Unexpected download for {url}")


def _loader() -> YamlSourceCatalogLoader:
    return YamlSourceCatalogLoader(
        BuiltInSourceFactory(UnusedHttpGateway(), cure_api_key="test-cure-key")
    )


def test_default_configuration_installs_built_in_sources_in_display_order() -> None:
    catalog = _loader().load(DEFAULT_SOURCE_CONFIGURATION)

    descriptors = catalog.list_descriptors()

    assert [descriptor.dataset for descriptor in descriptors] == [
        DatasetId("reactome", "pathways"),
        DatasetId("uniprot", "human"),
        DatasetId("uniprot", "human_reference_proteome"),
        DatasetId("uniprot", "human_reference_proteome_gene_centric"),
        DatasetId("uniprot", "human_idmapping"),
        DatasetId("uniprot", "human_isoforms"),
        DatasetId("uniprot", "human_uniref100_sparql"),
        DatasetId("uniprot", "human_ensembl_isoform_xrefs_sparql"),
        DatasetId("ensembl", "human_ftp"),
        DatasetId("ensembl", "human_biomart"),
        DatasetId("hgnc", "complete_set"),
        DatasetId("cure", "case_reports"),
        DatasetId("glygen", "proteins"),
        DatasetId("dark_kinome", "kinases"),
        DatasetId("resolute", "genes"),
        DatasetId("linkedomics", "genes"),
        DatasetId("hcop", "human_all_sixteen_column"),
        DatasetId("mgi", "hmd_human_phenotype"),
        DatasetId("impc", "genotype_phenotype_assertions"),
        DatasetId("pubtator", "gene2pubtator3"),
        DatasetId("ncbi", "publications"),
        DatasetId("ncbi", "gene_summary"),
        DatasetId("ncbi", "mane_human_summary"),
        DatasetId("ncbi", "human_gene_info"),
        DatasetId("ncbi", "gene2go"),
        DatasetId("ncbi", "gene_identifier_mappings"),
        DatasetId("ncbi", "medgen"),
        DatasetId("ncbi", "mim2gene_medgen"),
        DatasetId("babel", "human_gene_compendium"),
        DatasetId("babel", "human_protein_compendium"),
        DatasetId("babel", "disease_compendium"),
        DatasetId("jensenlab", "tissues"),
        DatasetId("jensenlab", "diseases"),
        DatasetId("jensenlab", "protein_counts"),
        DatasetId("jensenlab", "tinx"),
        DatasetId("expasy", "enzyme"),
        DatasetId("iuphar", "ligands_interactions"),
        DatasetId("uberon", "ontology"),
        DatasetId("go", "ontology"),
        DatasetId("go", "goa_human_go"),
        DatasetId("go", "goa_human_uniprot"),
        DatasetId("mondo", "ontology"),
        DatasetId("chebi", "three_star_sdf"),
        DatasetId("chebi", "ontology_full"),
        DatasetId("chembl", "drug_harmonizer_exports"),
        DatasetId("gsrs", "public_dump"),
        DatasetId("bioplex", "ppi"),
        DatasetId("string", "protein_links_human"),
        DatasetId("panther", "protein_classes"),
        DatasetId("panther", "pathways"),
        DatasetId("pathwaycommons", "pc_hgnc"),
        DatasetId("rhea", "reaction_bundle"),
        DatasetId("wikipathways", "human_gmt"),
        DatasetId("wikipathways", "pathway_list"),
        DatasetId("wikipathways", "rdf_wp"),
        DatasetId("pfocr", "human_pathways"),
        DatasetId("gtex", "expression_v11"),
        DatasetId("hpa", "tissue_expression"),
        DatasetId("tiga", "gene_trait"),
        DatasetId("unichem", "table_dumps"),
        DatasetId("surechembl", "patent_discovery"),
        DatasetId("ctd", "curated_genes_diseases"),
        DatasetId("mp", "ontology"),
        DatasetId("disease_ontology", "ontology"),
        DatasetId("efo", "ontology"),
        DatasetId("hpo", "ontology"),
        DatasetId("ncit", "ontology"),
        DatasetId("clingen", "gene_validity"),
        DatasetId("cdc", "icd10cm"),
        DatasetId("monarch", "gene_disease_associations"),
        DatasetId("orphanet", "ordo"),
        DatasetId("orphanet", "gene_associations"),
        DatasetId("refmet", "metabolites_csv"),
        DatasetId("lipidmaps", "lmsd_sdf"),
    ]
    assert [descriptor.expected_file_count for descriptor in descriptors] == [
        7,
        2,
        1,
        4,
        1,
        2,
        4,
        4,
        12,
        5,
        1,
        1,
        1,
        1,
        1,
        1,
        1,
        1,
        1,
        1,
        2,
        1,
        1,
        1,
        1,
        3,
        4,
        1,
        1,
        1,
        1,
        1,
        3,
        1,
        2,
        2,
        2,
        1,
        2,
        1,
        1,
        1,
        1,
        1,
        7,
        1,
        2,
        1,
        3,
        2,
        1,
        6,
        1,
        1,
        1,
        2,
        3,
        2,
        2,
        3,
        5,
        1,
        1,
        1,
        1,
        1,
        1,
        1,
        1,
        1,
        1,
        1,
        1,
        1,
    ]


def test_enabled_cure_source_requires_credentials(tmp_path: Path) -> None:
    configuration = tmp_path / "sources.yaml"
    configuration.write_text(
        """
schema_version: 1
sources:
  - adapter: cure_case_reports
    enabled: true
    display_name: CURE ID Case Reports
    description: Authorized reports.
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(SourceConfigurationError, match="credential file"):
        YamlSourceCatalogLoader(BuiltInSourceFactory(UnusedHttpGateway())).load(configuration)


def test_composition_can_explicitly_exclude_a_credentialed_adapter(tmp_path: Path) -> None:
    configuration = tmp_path / "sources.yaml"
    configuration.write_text(
        """
schema_version: 1
sources:
  - adapter: cure_case_reports
    enabled: true
    display_name: CURE ID Case Reports
    description: Authorized reports.
  - adapter: reactome_pathways
    enabled: true
    display_name: Reactome
    description: Pathways.
""".strip(),
        encoding="utf-8",
    )

    catalog = YamlSourceCatalogLoader(BuiltInSourceFactory(UnusedHttpGateway())).load(
        configuration,
        excluded_adapters=("cure_case_reports",),
    )

    assert [item.dataset for item in catalog.list_descriptors()] == [
        DatasetId("reactome", "pathways")
    ]


def test_configuration_can_disable_a_source_and_control_presentation(tmp_path: Path) -> None:
    configuration = tmp_path / "sources.yaml"
    configuration.write_text(
        """
schema_version: 1
sources:
  - adapter: reactome_pathways
    enabled: false
    display_name: Hidden Reactome
    description: Not installed here.
  - adapter: uniprot_human
    enabled: true
    display_name: Human proteins
    description: Deployment-specific catalog text.
""".strip(),
        encoding="utf-8",
    )

    descriptors = _loader().load(configuration).list_descriptors()

    assert len(descriptors) == 1
    assert descriptors[0].dataset == DatasetId("uniprot", "human")
    assert descriptors[0].display_name == "Human proteins"
    assert descriptors[0].description == "Deployment-specific catalog text."


def test_web_composition_uses_the_selected_source_configuration(tmp_path: Path) -> None:
    configuration = tmp_path / "sources.yaml"
    configuration.write_text(
        """
schema_version: 1
sources:
  - adapter: reactome_pathways
    enabled: true
    display_name: Configured Reactome
    description: Loaded by the web composition root.
""".strip(),
        encoding="utf-8",
    )
    services = build_services(
        WebSettings(
            state_directory=tmp_path / "state",
            source_configuration=configuration,
        )
    )

    try:
        overviews = services.list_sources.execute()
    finally:
        services.scheduler.shutdown()

    assert len(overviews) == 1
    assert overviews[0].descriptor.display_name == "Configured Reactome"


def test_configuration_rejects_unknown_adapter_instead_of_importing_it(
    tmp_path: Path,
) -> None:
    configuration = tmp_path / "sources.yaml"
    configuration.write_text(
        """
schema_version: 1
sources:
  - adapter: some.module.ArbitraryClass
    enabled: true
    display_name: Unsafe
    description: This must not be imported.
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(SourceConfigurationError, match="unknown adapter"):
        _loader().load(configuration)

    with pytest.raises(SourceConfigurationError, match="unknown adapter"):
        _loader().load(
            configuration,
            excluded_adapters=("some.module.ArbitraryClass",),
        )


@pytest.mark.parametrize(
    "invalid_fragment",
    [
        "unexpected: value",
        "enabled: sometimes",
    ],
)
def test_configuration_rejects_unknown_fields_and_invalid_types(
    tmp_path: Path,
    invalid_fragment: str,
) -> None:
    configuration = tmp_path / "sources.yaml"
    configuration.write_text(
        f"""
schema_version: 1
sources:
  - adapter: reactome_pathways
    display_name: Reactome
    description: Pathway data.
    {invalid_fragment}
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(SourceConfigurationError):
        _loader().load(configuration)


def test_biomart_deprecation_keeps_existing_consumers_available() -> None:
    descriptors = {item.dataset: item for item in _loader().load().list_descriptors()}
    legacy = descriptors[DatasetId("ensembl", "human_biomart")]
    assert legacy.deprecated
    assert legacy.replacement == DatasetId("ensembl", "human_ftp")
    assert "ensembl:human_ftp" in legacy.description
    assert "migration" in legacy.description
    assert DatasetId("ensembl", "human_ftp") in descriptors


@pytest.mark.parametrize("fields", [
    'deprecated: "yes"',
    'replacement: ensembl:human_ftp',
    'deprecated: true\n    replacement: invalid',
    'deprecated: true\n    replacement: ensembl:human_biomart',
    'deprecated: true\n    replacement: missing:dataset',
])
def test_invalid_deprecation_configuration_is_rejected(tmp_path: Path, fields: str) -> None:
    configuration = tmp_path / "sources.yaml"
    configuration.write_text(
        "schema_version: 1\nsources:\n  - adapter: ensembl_human_biomart\n"
        "    display_name: BioMart\n    description: Legacy source\n    " + fields + "\n"
    )
    with pytest.raises(SourceConfigurationError):
        _loader().load(configuration)


def test_human_isoforms_is_deprecated_with_ftp_replacement() -> None:
    catalog = _loader().load(DEFAULT_SOURCE_CONFIGURATION)
    descriptors = {item.dataset: item for item in catalog.list_descriptors()}
    legacy = descriptors[DatasetId("uniprot", "human_isoforms")]
    assert legacy.deprecated
    assert legacy.replacement == DatasetId("uniprot", "human_reference_proteome_gene_centric")
    assert not descriptors[legacy.replacement].deprecated


def test_string_release_keeps_a_stable_snapshot_filename() -> None:
    from ifx_registry.domain.models import SourceVersion
    from ifx_registry.infrastructure.sources.release_sources import _string_files

    for version in ("12.5", "13.0"):
        (spec,) = _string_files(SourceVersion(version))
        assert spec.url == (
            f"https://stringdb-downloads.org/download/protein.links.v{version}/"
            f"9606.protein.links.v{version}.txt.gz"
        )
        assert spec.name == "9606.protein.links.txt.gz"
