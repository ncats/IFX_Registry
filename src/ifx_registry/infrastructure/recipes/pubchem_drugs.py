"""DRUGS PubChem CID candidates from exact Registry source snapshots."""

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
from ifx_registry.infrastructure.recipes.pubchem import _cid_row_sort_key, _required_input_file

_OUTPUT = "pubchem_compound_cids.tsv"
_DIGEST = hashlib.sha256(b"ifx-registry:pubchem-drugs-cid-set:v1").hexdigest()
_CID = re.compile(r"(?:CID)?([0-9]+)", re.IGNORECASE)
_PUBCHEM_XREF = re.compile(r"pubchem\.compound:(?:CID)?([0-9]+)", re.IGNORECASE)


def _cid(value: object) -> str | None:
    text = str(value or "").strip()
    match = _CID.fullmatch(text)
    if match is None or int(match.group(1)) <= 0:
        return None
    return str(int(match.group(1)))


def _required_columns(reader: csv.DictReader, path: Path, columns: set[str]) -> None:
    missing = columns - set(reader.fieldnames or ())
    if missing:
        raise InvalidDerivedBuildError(
            f"{path.name} is missing columns: {', '.join(sorted(missing))}"
        )


def _chebi_cids(path: Path) -> Iterator[tuple[str, str, str]]:
    terms: dict[str, tuple[bool, tuple[str, ...], tuple[str, ...]]] = {}
    identifier = ""
    in_term = False
    obsolete = False
    parents: list[str] = []
    xrefs: list[str] = []

    def save() -> None:
        if identifier:
            terms[identifier] = (obsolete, tuple(parents), tuple(xrefs))

    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as handle:
        for raw in handle:
            line = raw.rstrip("\n")
            if line == "[Term]":
                save()
                identifier, obsolete, parents, xrefs = "", False, [], []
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
        save()
    if not terms:
        raise InvalidDerivedBuildError(f"{path.name} has no ChEBI terms")

    children: dict[str, set[str]] = defaultdict(set)
    for term_id, (_obsolete, term_parents, _xrefs) in terms.items():
        for parent in term_parents:
            children[parent].add(term_id)
    roots = {"CHEBI:23888", "CHEBI:52217"}
    if not roots.issubset(terms):
        raise InvalidDerivedBuildError(f"{path.name} is missing a configured drug descendant root")
    descendants = set(roots)
    queue = deque(roots)
    while queue:
        for child in children.get(queue.popleft(), ()):
            if child not in descendants:
                descendants.add(child)
                queue.append(child)
    for term_id, (is_obsolete, _parents, term_xrefs) in terms.items():
        if is_obsolete:
            continue
        has_drug_xref = any(
            xref.split(":", 1)[0].lower() in {"drugcentral", "drugbank", "rxcui", "unii"}
            for xref in term_xrefs
        )
        if term_id not in descendants and not has_drug_xref:
            continue
        for xref in term_xrefs:
            match = _PUBCHEM_XREF.fullmatch(xref)
            if match and (cid := _cid(match.group(1))):
                yield cid, term_id, "xref:pubchem.compound"


def _iuphar_cids(path: Path) -> Iterator[tuple[str, str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        first = handle.readline()
        if not first.lstrip('"').startswith("# GtoPdb Version:"):
            raise InvalidDerivedBuildError(f"{path.name} is missing the GtoPdb release header")
        reader = csv.DictReader(handle)
        _required_columns(reader, path, {"Ligand ID", "Type", "PubChem CID"})
        for row in reader:
            if (row.get("Type") or "").strip().lower() in {"peptide", "antibody"}:
                continue
            first_token = re.split(r"[|;,]", row.get("PubChem CID") or "", maxsplit=1)[0]
            if cid := _cid(first_token):
                yield cid, f"IUPHAR.LIGAND:{row['Ligand ID']}", "PubChem CID"


def _drugcentral_cids(structures: Path, identifiers: Path) -> Iterator[tuple[str, str, str]]:
    with structures.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        _required_columns(reader, structures, {"ID"})
        structure_ids = {row["ID"] for row in reader}
    if not structure_ids:
        raise InvalidDerivedBuildError(f"{structures.name} has no structure IDs")
    with identifiers.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        _required_columns(reader, identifiers, {"STRUCT_ID", "ID_TYPE", "IDENTIFIER"})
        for row in reader:
            if row["STRUCT_ID"] not in structure_ids:
                continue
            if row["ID_TYPE"].strip().lower() not in {
                "pubchem",
                "pubchem cid",
                "pubchem_cid",
                "pubchem compound id",
                "pubchem.compound",
            }:
                continue
            if cid := _cid(row["IDENTIFIER"]):
                yield cid, f"DrugCentral:{row['STRUCT_ID']}", "IDENTIFIER:PUBCHEM_CID"


def _gsrs_cids(path: Path) -> Iterator[tuple[str, str, str]]:
    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as handle:
        seen = 0
        for line in handle:
            if not line.strip():
                continue
            record = json.loads(line)
            if not isinstance(record, dict):
                raise InvalidDerivedBuildError(f"{path.name} contains a non-object GSRS record")
            seen += 1
            source_id = record.get("approvalID") or record.get("uuid") or record.get("id")
            for code in record.get("codes") or []:
                if (
                    not isinstance(code, dict)
                    or str(code.get("codeSystem") or "").strip().lower() != "pubchem"
                ):
                    continue
                if cid := _cid(code.get("code")):
                    yield cid, f"GSRS:{source_id}", "codes:PUBCHEM"
        if seen == 0:
            raise InvalidDerivedBuildError(f"{path.name} has no GSRS records")


def _validate_chembl(path: Path) -> None:
    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        _required_columns(reader, path, {"molecule_chembl_id"})
        if any("pubchem" in name.lower() for name in reader.fieldnames or ()):
            raise InvalidDerivedBuildError(
                "ChEMBL clinical export gained a PubChem field; update the DRUGS CID recipe"
            )
        if next(reader, None) is None:
            raise InvalidDerivedBuildError(f"{path.name} has no clinical molecules")


def _required_gsrs_dump(item: MaterializedRecipeInput) -> Path:
    if item.local_directory is None:
        raise InvalidDerivedBuildError("GSRS public dump must contain registered files")
    matches = sorted(item.local_directory.glob("dump-public-*.gsrs"))
    if len(matches) != 1 or not matches[0].is_file():
        raise InvalidDerivedBuildError(
            "GSRS public dump must contain exactly one dump-public-*.gsrs file; "
            f"found {len(matches)} in {item.local_directory}"
        )
    return matches[0]


class PubchemDrugCidSetRecipe(DerivedRecipe):
    @property
    def descriptor(self) -> DerivedRecipeDescriptor:
        return DerivedRecipeDescriptor(
            dataset=DatasetId("pubchem", "drug_compound_cid_set"),
            display_name="PubChem DRUGS compound CID set",
            description=(
                "Collects DRUGS PubChem CIDs from exact ChEBI, ChEMBL, IUPHAR, "
                "DrugCentral, and GSRS pins."
            ),
            revision="1",
            inputs=(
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
            ),
            producer=ProducerIdentity(
                "ifx_registry",
                "0.2.0",
                "https://github.com/ncats/IFX_Registry",
                f"sha256:{_DIGEST}",
            ),
            transform={"name": "pubchem_drug_compound_cid_set", "version": 1},
        )

    def build(
        self,
        inputs: Mapping[str, MaterializedRecipeInput],
        destination: Path,
        progress: ProgressReporter,
    ) -> DerivedRecipeProduct:
        progress.report(
            ProgressUpdate("building", "Collecting DRUGS PubChem CIDs from exact inputs")
        )
        chebi = _required_input_file(inputs["chebi"], "chebi.obo.gz")
        chembl = _required_input_file(inputs["chembl"], "chembl_clinical_molecules.tsv.gz")
        iuphar = _required_input_file(inputs["iuphar"], "ligands.csv")
        structures = _required_input_file(
            inputs["drugcentral"], "drugcentral_structures.smiles.tsv"
        )
        identifiers = _required_input_file(inputs["drugcentral"], "drugcentral_identifiers.tsv")
        gsrs = _required_gsrs_dump(inputs["gsrs"])
        _validate_chembl(chembl)
        providers = (
            ("chebi", _chebi_cids(chebi)),
            ("iuphar", _iuphar_cids(iuphar)),
            ("drugcentral", _drugcentral_cids(structures, identifiers)),
            ("gsrs", _gsrs_cids(gsrs)),
        )
        evidence: set[tuple[str, str, str, str, str]] = set()
        seen: set[str] = set()
        source_counts: dict[str, int] = {
            "chebi": 0,
            "chembl": 0,
            "iuphar": 0,
            "drugcentral": 0,
            "gsrs": 0,
        }
        for source, candidates in providers:
            for cid, source_id, field in candidates:
                evidence.add((f"PUBCHEM.COMPOUND:{cid}", cid, source, source_id, field))
                source_counts[source] += 1
                if cid not in seen:
                    seen.add(cid)
            progress.report(
                ProgressUpdate("building", f"Collected {len(seen):,} CIDs through {source}")
            )
        if not evidence:
            raise InvalidDerivedBuildError(
                "Pinned DRUGS sources contain no valid PubChem compound CIDs"
            )
        destination.mkdir(parents=True, exist_ok=True)
        output = destination / _OUTPUT
        with output.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, delimiter="\t")
            writer.writerow(
                ("pubchem_id", "cid", "reported_by_source", "reported_by_source_id", "source_field")
            )
            writer.writerows(sorted(evidence, key=_cid_row_sort_key))
        checksum = hashlib.sha256(
            "".join(f"{cid}\n" for cid in sorted(seen, key=int)).encode("ascii")
        ).hexdigest()
        return DerivedRecipeProduct(
            files=(
                DerivedSnapshotFile(output, PurePosixPath(_OUTPUT), "text/tab-separated-values"),
            ),
            validation={
                "row_count": len(evidence),
                "distinct_cid_count": len(seen),
                "source_counts": source_counts,
                "sorted_cid_sha256": checksum,
            },
        )
