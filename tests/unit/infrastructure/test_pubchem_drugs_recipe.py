"""Contract checks for the DRUGS-specific PubChem recipe chain."""

import csv
import gzip
import hashlib
import json

from ifx_registry.application.derived_build_models import MaterializedRecipeInput
from ifx_registry.application.progress import NullProgressReporter
from ifx_registry.domain.catalog import RegisteredSnapshotRef
from ifx_registry.domain.models import DatasetId, SnapshotRef
from ifx_registry.infrastructure.recipes import built_in_recipes
from ifx_registry.infrastructure.recipes.pubchem import _molecular_info_row
from ifx_registry.infrastructure.recipes.pubchem_drugs import PubchemDrugCidSetRecipe


def test_drug_cid_set_uses_five_pins_and_existing_pubchem_tsv_contract(tmp_path) -> None:
    recipe = PubchemDrugCidSetRecipe()
    directories = {slot.name: tmp_path / slot.name for slot in recipe.descriptor.inputs}
    for directory in directories.values():
        directory.mkdir()
    with gzip.open(directories["chebi"] / "chebi.obo.gz", "wt") as handle:
        handle.write(
            "[Term]\nid: CHEBI:23888\nname: drug\n"
            "[Term]\nid: CHEBI:52217\nname: pharmaceutical\n"
            "[Term]\nid: CHEBI:1\nis_a: CHEBI:23888 ! drug\n"
            "xref: pubchem.compound:11\n"
            "[Typedef]\nid: CHEBI:NOT_A_TERM\nxref: pubchem.compound:99\n"
        )
    with gzip.open(directories["chembl"] / "chembl_clinical_molecules.tsv.gz", "wt") as handle:
        handle.write("molecule_chembl_id\tpref_name\nCHEMBL1\tExample\n")
    (directories["iuphar"] / "ligands.csv").write_text(
        "# GtoPdb Version: test\nLigand ID,Type,PubChem CID\n42,Small molecule,12\n43,Peptide,98\n",
        encoding="utf-8",
    )
    (directories["drugcentral"] / "drugcentral_structures.smiles.tsv").write_text(
        "ID\tSMILES\n7\tC\n", encoding="utf-8"
    )
    (directories["drugcentral"] / "drugcentral_identifiers.tsv").write_text(
        "STRUCT_ID\tID_TYPE\tIDENTIFIER\n7\tPUBCHEM_CID\t13\n8\tPUBCHEM_CID\t97\n",
        encoding="utf-8",
    )
    with gzip.open(directories["gsrs"] / "dump-public-2026-10-01.gsrs", "wt") as handle:
        handle.write(
            json.dumps(
                {
                    "approvalID": "U1",
                    "codes": [
                        {"codeSystem": "PUBCHEM", "code": "14"},
                        {"codeSystem": "PUBCHEM", "code": "11"},
                    ],
                }
            )
            + "\n"
        )
    inputs = {}
    for slot in recipe.descriptor.inputs:
        ref = SnapshotRef.source(f"{slot.dataset}:test")
        inputs[slot.name] = MaterializedRecipeInput(
            slot,
            RegisteredSnapshotRef(ref, f"s3://registry/{slot.name}/manifest.yaml"),
            directories[slot.name],
        )

    product = recipe.build(inputs, tmp_path / "output", NullProgressReporter())
    with product.files[0].local_path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle, delimiter="\t"))
    assert rows[0].keys() == {
        "pubchem_id",
        "cid",
        "reported_by_source",
        "reported_by_source_id",
        "source_field",
    }
    assert {row["cid"] for row in rows} == {"11", "12", "13", "14"}
    assert [row["reported_by_source"] for row in rows if row["cid"] == "11"] == ["chebi", "gsrs"]
    assert product.validation["distinct_cid_count"] == 4
    assert (
        product.validation["sorted_cid_sha256"] == hashlib.sha256(b"11\n12\n13\n14\n").hexdigest()
    )


def test_drug_chain_reuses_existing_record_and_projection_formats() -> None:
    descriptors = {
        str(recipe.descriptor.dataset): recipe.descriptor for recipe in built_in_recipes()
    }
    assert descriptors["pubchem:drug_compound_records"].inputs[0].dataset == DatasetId(
        "pubchem", "drug_compound_cid_set"
    )
    assert descriptors["pubchem:drug_cid_molecular_info"].inputs[0].dataset == DatasetId(
        "pubchem", "drug_compound_records"
    )


def test_projection_retains_every_field_used_by_harmonizer_pubchem_ingest() -> None:
    row = _molecular_info_row(
        {
            "id": {"id": {"cid": 42}},
            "props": [
                {"urn": {"label": "Molecular Formula"}, "value": {"sval": "C2H6O"}},
                {"urn": {"label": "InChI"}, "value": {"sval": "InChI=1S/C2H6O"}},
                {"urn": {"label": "InChIKey"}, "value": {"sval": "KEY-PART"}},
                {"urn": {"label": "SMILES", "name": "Connectivity"}, "value": {"sval": "CCO"}},
                {"urn": {"label": "SMILES", "name": "Absolute"}, "value": {"sval": "C[C@H]O"}},
            ],
        }
    )
    row["title"] = "Example"
    assert {
        key: row[key]
        for key in (
            "cid",
            "title",
            "molecular_formula",
            "inchi",
            "inchikey",
            "canonical_smiles",
            "isomeric_smiles",
        )
    } == {
        "cid": "42",
        "title": "Example",
        "molecular_formula": "C2H6O",
        "inchi": "InChI=1S/C2H6O",
        "inchikey": "KEY-PART",
        "canonical_smiles": "CCO",
        "isomeric_smiles": "C[C@H]O",
    }
