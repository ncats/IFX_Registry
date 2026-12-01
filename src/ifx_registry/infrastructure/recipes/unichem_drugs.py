"""Uncapped UniChem DRUGS mapping projection from exact pinned inputs."""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import re
from collections import defaultdict, deque
from collections.abc import Iterator, Mapping
from pathlib import Path, PurePosixPath

from ifx_registry.application.derived_build_models import (
    DerivedRecipeProduct,
    MaterializedRecipeInput,
)
from ifx_registry.application.ports.derived_builds import DerivedRecipe
from ifx_registry.application.progress import ProgressReporter, ProgressUpdate
from ifx_registry.domain.derived_builds import DerivedRecipeDescriptor, RecipeInputSlot
from ifx_registry.domain.errors import InvalidDerivedBuildError
from ifx_registry.domain.models import (
    DatasetId,
    DerivedSnapshotFile,
    ProducerIdentity,
    SnapshotKind,
)
from ifx_registry.infrastructure.recipes.pubchem import _required_input_file
from ifx_registry.infrastructure.recipes.pubchem_drugs import _required_gsrs_dump

_INCHIKEY = re.compile(r"[A-Z]{14}-[A-Z]{10}-[A-Z]")
_OUTPUT = "unichem_inchikey_mappings.jsonl.gz"
_SOURCES = "unichem_sources.json"
_RECEIPT = "unichem_candidate_universe_receipt.json"
_DIGEST = hashlib.sha256(b"ifx-registry:unichem-drugs-mappings:v1").hexdigest()
_PREFERRED = {"chembl", "chebi", "pubchem", "drugcentral", "fdasrs"}


def _key(value: object) -> str:
    match = _INCHIKEY.search(str(value or "").upper())
    return match.group() if match else ""


def _require_columns(path: Path, fieldnames: list[str] | None, names: set[str]) -> None:
    missing = names - set(fieldnames or ())
    if missing:
        raise InvalidDerivedBuildError(f"{path.name} lacks columns: {', '.join(sorted(missing))}")


def _chebi_keys(path: Path) -> Iterator[str]:
    terms: dict[str, tuple[bool, list[str], list[str], str]] = {}
    identifier = ""
    obsolete = False
    parents: list[str] = []
    xrefs: list[str] = []
    inchikey = ""
    in_term = False

    def save() -> None:
        if identifier:
            terms[identifier] = (obsolete, parents, xrefs, inchikey)

    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as handle:
        for raw in handle:
            line = raw.rstrip("\n")
            if line == "[Term]":
                save()
                identifier, obsolete, parents, xrefs, inchikey = "", False, [], [], ""
                in_term = True
            elif line.startswith("["):
                save()
                identifier = ""
                in_term = False
            elif in_term:
                if line.startswith("id: "):
                    identifier = line[4:].replace("_", ":")
                elif line.startswith("is_a: "):
                    parents.append(line[6:].split(" !", 1)[0].replace("_", ":"))
                elif line.startswith("relationship: "):
                    parts = line.split()
                    if len(parts) >= 3:
                        parents.append(parts[2].replace("_", ":"))
                elif line.startswith("xref: "):
                    xrefs.append(line[6:].split(" ", 1)[0])
                elif line == "is_obsolete: true":
                    obsolete = True
                elif line.startswith('property_value: chemrof:inchi_key_string "'):
                    inchikey = _key(line)
        save()
    roots = {"CHEBI:23888", "CHEBI:52217"}
    if not roots.issubset(terms):
        raise InvalidDerivedBuildError(f"{path.name} lacks DRUGS ChEBI roots")
    children: dict[str, set[str]] = defaultdict(set)
    for term_id, (_, term_parents, _, _) in terms.items():
        for parent in term_parents:
            children[parent].add(term_id)
    descendants = set(roots)
    queue = deque(roots)
    while queue:
        for child in children.get(queue.popleft(), ()):
            if child not in descendants:
                descendants.add(child)
                queue.append(child)
    for term_id, (is_obsolete, _, term_xrefs, key) in terms.items():
        has_drug_xref = any(
            xref.split(":", 1)[0].lower() in {"drugcentral", "drugbank", "rxcui", "unii"}
            for xref in term_xrefs
        )
        if not is_obsolete and key and (term_id in descendants or has_drug_xref):
            yield key


def _tsv_keys(
    path: Path, column: str, *, gzipped: bool = False, skip_header: bool = False
) -> Iterator[str]:
    opener = gzip.open if gzipped else open
    with opener(path, "rt", encoding="utf-8-sig", newline="") as handle:
        if skip_header:
            first = handle.readline()
            if not first.lstrip('"').startswith("# GtoPdb Version:"):
                raise InvalidDerivedBuildError(f"{path.name} lacks GtoPdb release header")
        reader = csv.DictReader(handle, delimiter="\t" if gzipped or path.suffix == ".tsv" else ",")
        _require_columns(path, reader.fieldnames, {column})
        seen = 0
        for row in reader:
            seen += 1
            if key := _key(row[column]):
                yield key
        if not seen:
            raise InvalidDerivedBuildError(f"{path.name} has no records")


def _iuphar_keys(path: Path) -> Iterator[str]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        first = handle.readline()
        if not first.lstrip('"').startswith("# GtoPdb Version:"):
            raise InvalidDerivedBuildError(f"{path.name} lacks GtoPdb release header")
        reader = csv.DictReader(handle)
        _require_columns(path, reader.fieldnames, {"Ligand ID", "Type"})
        key_column = next(
            (x for x in ("InChIKey", "InChI Key", "inchikey") if x in reader.fieldnames), None
        )
        if key_column is None:
            raise InvalidDerivedBuildError(f"{path.name} lacks InChIKey")
        for row in reader:
            if (row.get("Type") or "").strip().lower() in {"peptide", "antibody"}:
                continue
            if key := _key(row[key_column]):
                yield key


def _gsrs_keys(path: Path) -> Iterator[str]:
    """Use GSRS hashes only after the same full-key proof as the DRUGS ingest."""
    keys: set[str] = set()
    sample: list[tuple[str, str]] = []
    blocks: dict[str, set[str]] = defaultdict(set)
    controls = {
        "norketamine": (
            "BEQZHFIKTBVCAU-LBPRGKRZSA-N",
            "BEQZHFIKTBVCAU-GFCCVEGCSA-N",
            "BEQZHFIKTBVCAU-UHFFFAOYSA-N",
        ),
        "ibuprofen_methyl_ester": (
            "YNZYUHPFNYBBFF-LLVKDONJSA-N",
            "YNZYUHPFNYBBFF-NSHDSACASA-N",
            "YNZYUHPFNYBBFF-UHFFFAOYSA-N",
        ),
    }
    control_keys = {key for group in controls.values() for key in group}
    control_molfiles: dict[str, str] = {}
    hash_count = 0
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        seen = 0
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                raise InvalidDerivedBuildError(f"{path.name} contains a non-object GSRS row")
            seen += 1
            structure = row.get("structure") or {}
            if not isinstance(structure, dict):
                raise InvalidDerivedBuildError(f"{path.name} contains malformed GSRS structure")
            explicit = _key(structure.get("inchiKey") or structure.get("inchikey"))
            raw_hash = str(structure.get("hash") or "").upper().replace("_", "-")
            hash_key = raw_hash if _INCHIKEY.fullmatch(raw_hash) else ""
            if raw_hash and not hash_key:
                raise InvalidDerivedBuildError(f"{path.name} contains invalid GSRS structure hash")
            if explicit and hash_key and explicit != hash_key:
                raise InvalidDerivedBuildError(
                    f"{path.name} contains conflicting GSRS structure keys"
                )
            if explicit:
                keys.add(explicit)
            if hash_key:
                hash_count += 1
                keys.add(hash_key)
                blocks[hash_key[:14]].add(hash_key)
                molfile = structure.get("molfile") or ""
                if molfile and len(sample) < 2000:
                    sample.append((hash_key, molfile))
                if hash_key in control_keys:
                    control_molfiles[hash_key] = molfile
        if not seen:
            raise InvalidDerivedBuildError(f"{path.name} has no GSRS records")
    if hash_count:
        try:
            from rdkit import Chem
            from rdkit.Chem import inchi as rdkit_inchi
        except ImportError as error:
            raise InvalidDerivedBuildError(
                "GSRS structure.hash validation requires RDKit in the Registry server"
            ) from error

        def derived_key(molfile: str) -> str:
            molecule = Chem.MolFromMolBlock(molfile, sanitize=True, removeHs=False)
            return _key(rdkit_inchi.MolToInchiKey(molecule)) if molecule else ""

        if len(sample) < 100 or not any(len(values) > 1 for values in blocks.values()):
            raise InvalidDerivedBuildError(
                "GSRS structure.hash lacks enough molfile or stereo evidence for full-key use"
            )
        for expected, molfile in sample:
            if derived_key(molfile) != expected:
                raise InvalidDerivedBuildError(
                    f"GSRS structure.hash failed molfile InChIKey validation for {expected}"
                )
        missing_controls = [
            key for key in control_keys if derived_key(control_molfiles.get(key, "")) != key
        ]
        if missing_controls:
            raise InvalidDerivedBuildError(
                "GSRS structure.hash stereo controls failed: " + ", ".join(sorted(missing_controls))
            )
    yield from keys


def _candidate_keys(
    inputs: Mapping[str, MaterializedRecipeInput], progress: ProgressReporter
) -> tuple[set[str], dict[str, int]]:
    providers = (
        ("chebi", _chebi_keys(_required_input_file(inputs["chebi"], "chebi.obo.gz"))),
        (
            "chembl",
            _tsv_keys(
                _required_input_file(inputs["chembl"], "chembl_clinical_molecules.tsv.gz"),
                "standard_inchi_key",
                gzipped=True,
            ),
        ),
        ("iuphar", _iuphar_keys(_required_input_file(inputs["iuphar"], "ligands.csv"))),
        (
            "drugcentral",
            _tsv_keys(
                _required_input_file(inputs["drugcentral"], "drugcentral_structures.smiles.tsv"),
                "InChIKey",
            ),
        ),
        ("gsrs", _gsrs_keys(_required_gsrs_dump(inputs["gsrs"]))),
        (
            "pubchem",
            _tsv_keys(
                _required_input_file(inputs["pubchem"], "cid_molecular_info.tsv"), "inchikey"
            ),
        ),
    )
    keys: set[str] = set()
    counts = {}
    for name, provider in providers:
        source_keys = set(provider)
        counts[name] = len(source_keys)
        keys.update(source_keys)
        progress.report(
            ProgressUpdate(
                "building", f"Collected {len(keys):,} UniChem candidate keys through {name}"
            )
        )
    if not keys:
        raise InvalidDerivedBuildError("Pinned DRUGS inputs contain no valid InChIKeys")
    return keys, counts


def _source_names(path: Path) -> tuple[dict[str, str], list[dict[str, str]]]:
    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        _require_columns(path, reader.fieldnames, {"SRC_ID", "NAME", "NAME_LONG", "DESCRIPTION"})
        rows = list(reader)
    if not rows:
        raise InvalidDerivedBuildError("UniChem source table is empty")
    names = {row["SRC_ID"]: row["NAME"].lower() for row in rows}
    if not _PREFERRED.issubset(set(names.values())):
        raise InvalidDerivedBuildError("UniChem source table lacks a required DRUGS source")
    return names, rows


def _uci_index(path: Path, keys: set[str], progress: ProgressReporter) -> dict[str, str]:
    result = {}
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        if handle.readline().rstrip("\r\n") != "UCI\tSTANDARDINCHI\tSTANDARDINCHIKEY":
            raise InvalidDerivedBuildError("UniChem structure table has unexpected columns")
        for count, line in enumerate(handle, 1):
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) != 3:
                raise InvalidDerivedBuildError(f"UniChem structure table malformed at row {count}")
            uci, _, key = parts
            if key in keys:
                old = result.setdefault(uci, key)
                if old != key:
                    raise InvalidDerivedBuildError(
                        f"UniChem UCI {uci} maps to conflicting InChIKeys"
                    )
            if count % 10_000_000 == 0:
                progress.report(ProgressUpdate("building", f"Scanned {count:,} UniChem structures"))
    return result


def _reference_mappings(
    path: Path, uci_to_key: Mapping[str, str], names: Mapping[str, str], progress: ProgressReporter
) -> dict[str, set[tuple[str, str, str]]]:
    mappings: dict[str, set[tuple[str, str, str]]] = defaultdict(set)
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        if handle.readline().rstrip("\r\n") != "UCI\tSRC_ID\tSRC_COMPOUND_ID\tASSIGMENT":
            raise InvalidDerivedBuildError("UniChem reference table has unexpected columns")
        for count, line in enumerate(handle, 1):
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) != 4:
                raise InvalidDerivedBuildError(f"UniChem reference table malformed at row {count}")
            uci, src_id, compound_id, assignment = parts
            if assignment not in {"0", "1"}:
                raise InvalidDerivedBuildError(
                    f"UniChem reference row {count} has invalid ASSIGMENT"
                )
            if assignment == "1" and uci in uci_to_key:
                if src_id not in names:
                    raise InvalidDerivedBuildError(
                        f"UniChem reference row {count} has unknown SRC_ID {src_id}"
                    )
                source_name = names[src_id]
                if source_name in _PREFERRED and compound_id:
                    mappings[uci_to_key[uci]].add((src_id, source_name, compound_id))
            if count % 10_000_000 == 0:
                progress.report(ProgressUpdate("building", f"Scanned {count:,} UniChem references"))
    return mappings


class UnichemDrugsMappingsRecipe(DerivedRecipe):
    @property
    def descriptor(self) -> DerivedRecipeDescriptor:
        return DerivedRecipeDescriptor(
            dataset=DatasetId("unichem", "drug_inchikey_mappings"),
            display_name="UniChem DRUGS InChIKey mappings",
            description=(
                "Projects current UniChem assignments for every DRUGS InChIKey "
                "from exact pinned sources, with no key cap."
            ),
            revision="1",
            inputs=(
                RecipeInputSlot(
                    "unichem",
                    "UniChem table dumps",
                    SnapshotKind.SOURCE,
                    DatasetId("unichem", "table_dumps"),
                ),
                RecipeInputSlot(
                    "chebi",
                    "ChEBI ontology",
                    SnapshotKind.SOURCE,
                    DatasetId("chebi", "ontology_full"),
                ),
                RecipeInputSlot(
                    "chembl",
                    "ChEMBL DRUGS export",
                    SnapshotKind.SOURCE,
                    DatasetId("chembl", "drug_harmonizer_exports"),
                ),
                RecipeInputSlot(
                    "iuphar",
                    "IUPHAR ligands",
                    SnapshotKind.SOURCE,
                    DatasetId("iuphar", "ligands_interactions"),
                ),
                RecipeInputSlot(
                    "drugcentral",
                    "DrugCentral export",
                    SnapshotKind.SOURCE,
                    DatasetId("drugcentral", "drug_exports"),
                ),
                RecipeInputSlot(
                    "gsrs",
                    "GSRS public dump",
                    SnapshotKind.SOURCE,
                    DatasetId("gsrs", "public_dump"),
                ),
                RecipeInputSlot(
                    "pubchem",
                    "PubChem DRUGS molecular info",
                    SnapshotKind.DERIVED,
                    DatasetId("pubchem", "drug_cid_molecular_info"),
                ),
            ),
            producer=ProducerIdentity(
                "ifx_registry",
                "0.2.0",
                "https://github.com/ncats/IFX_Registry",
                f"sha256:{_DIGEST}",
            ),
            transform={"name": "unichem_drug_inchikey_mappings", "version": 1},
        )

    def build(
        self,
        inputs: Mapping[str, MaterializedRecipeInput],
        destination: Path,
        progress: ProgressReporter,
    ) -> DerivedRecipeProduct:
        keys, source_counts = _candidate_keys(inputs, progress)
        ordered_keys = sorted(keys)
        key_digest = hashlib.sha256(
            "".join(f"{key}\n" for key in ordered_keys).encode("ascii")
        ).hexdigest()
        sources_path = _required_input_file(inputs["unichem"], "source.tsv.gz")
        structure_path = _required_input_file(inputs["unichem"], "structure.tsv.gz")
        reference_path = _required_input_file(inputs["unichem"], "reference.tsv.gz")
        names, source_rows = _source_names(sources_path)
        uci_to_key = _uci_index(structure_path, keys, progress)
        mappings = _reference_mappings(reference_path, uci_to_key, names, progress)
        destination.mkdir(parents=True, exist_ok=True)
        output = destination / _OUTPUT
        with output.open("wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as handle:
                for key in ordered_keys:
                    items = [
                        {"src_id": src_id, "src_name": src_name, "src_compound_id": compound_id}
                        for src_id, src_name, compound_id in sorted(
                            mappings.get(key, ()), key=lambda x: (int(x[0]), x[2])
                        )
                    ]
                    row = {
                        "inchikey": key,
                        "mappings": items,
                        "status": "mapped" if items else "no_mappings",
                    }
                    handle.write((json.dumps(row, separators=(",", ":")) + "\n").encode("utf-8"))
        sources_output = destination / _SOURCES
        sources_output.write_text(
            json.dumps(
                {
                    "sources": [
                        {
                            "src_id": row["SRC_ID"],
                            "name": row["NAME"],
                            "name_long": row["NAME_LONG"],
                        }
                        for row in source_rows
                    ]
                },
                sort_keys=True,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        receipt = destination / _RECEIPT
        receipt.write_text(
            json.dumps(
                {
                    "candidate_inchikeys": len(keys),
                    "sorted_inchikey_sha256": key_digest,
                    "canonicalization": (
                        "lexicographically sorted normalized full InChIKeys, one key per line"
                    ),
                    "source_key_counts": source_counts,
                    "unichem_structure_matched_keys": len(set(uci_to_key.values())),
                    "mapped_keys": len(mappings),
                    "no_mapping_keys": len(keys) - len(mappings),
                    "preferred_source_names": sorted(_PREFERRED),
                },
                sort_keys=True,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        return DerivedRecipeProduct(
            files=(
                DerivedSnapshotFile(output, PurePosixPath(_OUTPUT), "application/gzip"),
                DerivedSnapshotFile(sources_output, PurePosixPath(_SOURCES), "application/json"),
                DerivedSnapshotFile(receipt, PurePosixPath(_RECEIPT), "application/json"),
            ),
            validation={
                "candidate_inchikeys": len(keys),
                "sorted_inchikey_sha256": key_digest,
                "mapped_keys": len(mappings),
                "no_mapping_keys": len(keys) - len(mappings),
                "source_key_counts": source_counts,
            },
        )
