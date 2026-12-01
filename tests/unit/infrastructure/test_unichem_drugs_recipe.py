"""UniChem mapping projection keeps all candidate keys and current assignments."""

from __future__ import annotations

import gzip
import hashlib
import json

from ifx_registry.application.derived_build_models import MaterializedRecipeInput
from ifx_registry.application.progress import NullProgressReporter
from ifx_registry.domain.catalog import RegisteredSnapshotRef
from ifx_registry.domain.models import SnapshotKind, SnapshotRef
from ifx_registry.infrastructure.recipes.unichem_drugs import UnichemDrugsMappingsRecipe

KEYS = [f"{'A' * 13}{chr(65 + n)}-{'B' * 10}-C" for n in range(6)]


def _write_gzip(path, text):
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write(text)


def test_uncapped_projection_matches_harmonizer_file_contract(tmp_path):
    recipe = UnichemDrugsMappingsRecipe()
    dirs = {slot.name: tmp_path / slot.name for slot in recipe.descriptor.inputs}
    for path in dirs.values():
        path.mkdir()
    _write_gzip(
        dirs["chebi"] / "chebi.obo.gz",
        (
            "[Term]\nid: CHEBI:23888\n"
            "[Term]\nid: CHEBI:52217\n"
            "[Term]\nid: CHEBI:1\nis_a: CHEBI:23888 ! drug\n"
            f'property_value: chemrof:inchi_key_string "{KEYS[0]}" xsd:string\n'
        ),
    )
    _write_gzip(
        dirs["chembl"] / "chembl_clinical_molecules.tsv.gz",
        f"molecule_chembl_id\tstandard_inchi_key\nCHEMBL1\t{KEYS[1]}\n",
    )
    (dirs["iuphar"] / "ligands.csv").write_text(
        f"# GtoPdb Version: test\nLigand ID,Type,InChIKey\n7,Small molecule,{KEYS[2]}\n",
        encoding="utf-8",
    )
    (dirs["drugcentral"] / "drugcentral_structures.smiles.tsv").write_text(
        f"ID\tInChIKey\n8\t{KEYS[3]}\n", encoding="utf-8"
    )
    _write_gzip(
        dirs["gsrs"] / "dump-public-2026-11-01.gsrs",
        json.dumps({"structure": {"inchiKey": KEYS[4]}}) + "\n",
    )
    (dirs["pubchem"] / "cid_molecular_info.tsv").write_text(
        f"cid\tinchikey\n9\t{KEYS[5]}\n", encoding="utf-8"
    )
    _write_gzip(
        dirs["unichem"] / "source.tsv.gz",
        "SRC_ID\tNAME\tNAME_LONG\tDESCRIPTION\n"
        "1\tchembl\tChEMBL\t\n7\tchebi\tChEBI\t\n"
        "14\tfdasrs\tFDA SRS\t\n22\tpubchem\tPubChem\t\n"
        "34\tdrugcentral\tDrugCentral\t\n",
    )
    _write_gzip(
        dirs["unichem"] / "structure.tsv.gz",
        "UCI\tSTANDARDINCHI\tSTANDARDINCHIKEY\n"
        + "".join(f"{i}\tInChI=1S/x\t{key}\n" for i, key in enumerate(KEYS)),
    )
    _write_gzip(
        dirs["unichem"] / "reference.tsv.gz",
        "UCI\tSRC_ID\tSRC_COMPOUND_ID\tASSIGMENT\n0\t1\tCHEMBL1\t1\n0\t7\tCHEBI:1\t1\n1\t1\tCHEMBL2\t0\n5\t22\t99\t1\n",
    )
    inputs = {}
    for slot in recipe.descriptor.inputs:
        ref = (SnapshotRef.source if slot.kind == SnapshotKind.SOURCE else SnapshotRef.derived)(
            f"{slot.dataset}:test"
        )
        inputs[slot.name] = MaterializedRecipeInput(
            slot,
            RegisteredSnapshotRef(ref, f"s3://registry/{slot.name}/manifest.yaml"),
            dirs[slot.name],
        )
    product = recipe.build(inputs, tmp_path / "out", NullProgressReporter())
    with gzip.open(tmp_path / "out" / "unichem_inchikey_mappings.jsonl.gz", "rt") as handle:
        rows = [json.loads(line) for line in handle]
    assert len(rows) == 6
    assert rows[0]["inchikey"] == KEYS[0]
    assert {(x["src_name"], x["src_compound_id"]) for x in rows[0]["mappings"]} == {
        ("chembl", "CHEMBL1"),
        ("chebi", "CHEBI:1"),
    }
    assert rows[1]["status"] == "no_mappings"
    assert rows[5]["mappings"][0]["src_compound_id"] == "99"
    assert product.validation["candidate_inchikeys"] == 6
    assert (
        product.validation["sorted_inchikey_sha256"]
        == hashlib.sha256("".join(f"{key}\n" for key in sorted(KEYS)).encode("ascii")).hexdigest()
    )
    assert product.validation["mapped_keys"] == 2
    assert {file.relative_path.name for file in product.files} == {
        "unichem_inchikey_mappings.jsonl.gz",
        "unichem_sources.json",
        "unichem_candidate_universe_receipt.json",
    }
