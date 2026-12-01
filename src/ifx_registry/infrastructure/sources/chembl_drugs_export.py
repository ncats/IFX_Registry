"""Read-only ChEMBL SQL export for the DRUGS harmonizer and target mapping."""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import yaml

from ifx_registry.application.progress import ProgressReporter, ProgressUpdate

EXPORT_REVISION = "export1"
SNAPSHOT_DATASET = "chembl:drug_harmonizer_exports"
CONTRACT_FILE = "chembl_drugs_export_contract.json"
SQL_FILE = "chembl_drugs_export.sql"
ACTIVITY_CHUNK_SIZE = 500_000
NULL_TOKEN = "\\N"

MOLECULE_COLUMNS = (
    "molecule_chembl_id", "pref_name", "max_phase", "molecule_type",
    "withdrawn_flag", "canonical_smiles", "standard_inchi", "standard_inchi_key",
    "full_molformula", "structure_type",
)
SYNONYM_COLUMNS = ("molecule_chembl_id", "molecule_synonym", "syn_type")
ATC_COLUMNS = ("molecule_chembl_id", "atc_code")
ACTIVITY_COLUMNS = (
    "activity_id", "molecule_chembl_id", "molecule_pref_name", "canonical_smiles",
    "target_chembl_id", "target_pref_name", "target_organism", "target_tax_id",
    "pchembl_value", "standard_type", "assay_type", "standard_flag",
    "standard_relation", "potential_duplicate", "document_chembl_id", "document_pubmed_id",
    "src_id", "activity_comment", "data_validity_comment", "action_type",
    "action_parent_type", "action_description",
)
TARGET_COLUMNS = (
    "target_chembl_id", "target_type", "target_pref_name", "target_organism",
    "target_tax_id", "component_id", "component_type", "uniprot_accession",
    "gene_symbol",
)
TABLES = {
    "chembl_clinical_molecules.tsv.gz": MOLECULE_COLUMNS,
    "chembl_molecule_synonyms.tsv.gz": SYNONYM_COLUMNS,
    "chembl_molecule_atc.tsv.gz": ATC_COLUMNS,
    "chembl_activity_candidates.tsv.gz": ACTIVITY_COLUMNS,
    "chembl_human_targets.tsv.gz": TARGET_COLUMNS,
}

MOLECULE_QUERY = """SELECT md.chembl_id AS molecule_chembl_id, md.pref_name,
    md.max_phase, md.molecule_type, md.withdrawn_flag,
    cs.canonical_smiles, cs.standard_inchi, cs.standard_inchi_key,
    cp.full_molformula, md.structure_type
FROM molecule_dictionary md
LEFT JOIN compound_structures cs ON md.molregno=cs.molregno
LEFT JOIN compound_properties cp ON md.molregno=cp.molregno
WHERE md.max_phase>=1
ORDER BY md.chembl_id"""
SYNONYM_QUERY = """SELECT md.chembl_id AS molecule_chembl_id,
    ms.synonyms AS molecule_synonym, ms.syn_type
FROM molecule_dictionary md
JOIN molecule_synonyms ms ON md.molregno=ms.molregno
WHERE md.max_phase>=1
ORDER BY md.chembl_id, ms.molsyn_id"""
ATC_QUERY = """SELECT md.chembl_id AS molecule_chembl_id, mac.level5 AS atc_code
FROM molecule_dictionary md
JOIN molecule_atc_classification mac ON md.molregno=mac.molregno
WHERE md.max_phase>=1
ORDER BY md.chembl_id, mac.level5"""
TARGET_QUERY = """SELECT td.chembl_id AS target_chembl_id, td.target_type,
    td.pref_name AS target_pref_name, td.organism AS target_organism,
    td.tax_id AS target_tax_id, cs.component_id, cs.component_type,
    cs.accession AS uniprot_accession, s.component_synonym AS gene_symbol
FROM target_dictionary td
LEFT JOIN target_components tc ON td.tid=tc.tid
LEFT JOIN component_sequences cs ON tc.component_id=cs.component_id
LEFT JOIN component_synonyms s ON s.component_id=cs.component_id AND s.syn_type='GENE_SYMBOL'
WHERE td.organism='Homo sapiens'
ORDER BY td.chembl_id, cs.accession, cs.component_id, s.component_synonym"""
ACTIVITY_QUERY = """SELECT a.activity_id, md.chembl_id AS molecule_chembl_id,
    md.pref_name AS molecule_pref_name, st.canonical_smiles,
    td.chembl_id AS target_chembl_id, td.pref_name AS target_pref_name,
    td.organism AS target_organism, td.tax_id AS target_tax_id,
    a.pchembl_value, a.standard_type, ass.assay_type, a.standard_flag,
    a.standard_relation, a.potential_duplicate,
    d.chembl_id AS document_chembl_id, d.pubmed_id AS document_pubmed_id, a.src_id,
    a.activity_comment, a.data_validity_comment, a.action_type,
    act.parent_type AS action_parent_type, act.description AS action_description
FROM activities a
JOIN molecule_dictionary md ON a.molregno=md.molregno
LEFT JOIN compound_structures st ON a.molregno=st.molregno
JOIN assays ass ON a.assay_id=ass.assay_id
JOIN target_dictionary td ON ass.tid=td.tid
LEFT JOIN docs d ON a.doc_id=d.doc_id
LEFT JOIN action_type act ON a.action_type=act.action_type
WHERE a.activity_id >= %(start)s AND a.activity_id < %(end)s
  AND a.standard_flag=1 AND a.standard_relation='='
  AND ass.assay_type IN ('B','F') AND a.pchembl_value>=5
  AND td.organism='Homo sapiens'
ORDER BY a.activity_id"""
QUERIES = {
    "chembl_clinical_molecules.tsv.gz": MOLECULE_QUERY,
    "chembl_molecule_synonyms.tsv.gz": SYNONYM_QUERY,
    "chembl_molecule_atc.tsv.gz": ATC_QUERY,
    "chembl_activity_candidates.tsv.gz": ACTIVITY_QUERY,
    "chembl_human_targets.tsv.gz": TARGET_QUERY,
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _cell(value: object) -> object:
    if value is None:
        return NULL_TOKEN
    if isinstance(value, str) and value.startswith("\\"):
        return "\\" + value
    return value


@contextmanager
def _writer(path: Path, columns: tuple[str, ...]) -> Iterator[csv.writer]:
    # Reproducible gzip header; a rerun of identical rows has identical bytes.
    with path.open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as compressed:
            with io.TextIOWrapper(compressed, encoding="utf-8", newline="") as text:
                writer = csv.writer(text, delimiter="\t", lineterminator="\n")
                writer.writerow(columns)
                yield writer


def _write_query(cursor, query: str, path: Path, columns: tuple[str, ...]) -> int:
    with _writer(path, columns) as writer:
        cursor.execute(query)
        if tuple(item[0] for item in cursor.description or ()) != columns:
            raise ValueError(f"SQL columns differ from contract for {path.name}")
        count = 0
        for row in cursor:
            writer.writerow([_cell(value) for value in row])
            count += 1
    if count == 0:
        raise ValueError(f"ChEMBL export query returned no rows: {path.name}")
    return count


def _load_credentials(credentials_file: Path) -> dict:
    credentials = yaml.safe_load(credentials_file.read_text(encoding="utf-8"))
    if not isinstance(credentials, dict):
        raise ValueError("ChEMBL credentials must be a YAML mapping")
    if "schema" in credentials:
        raise ValueError("ChEMBL credentials must not contain schema; specify the export schema separately")
    return credentials



def probe_release(*, credentials_file: Path, schema: str) -> tuple[str, str]:
    """Read the exact ChEMBL release row without fetching source data."""
    import pymysql
    if not isinstance(schema, str) or not schema.startswith("chembl") or not schema[6:].isdigit():
        raise ValueError("ChEMBL schema must have the form chembl<N>")
    credentials = _load_credentials(credentials_file)
    connection = pymysql.connect(
        host=credentials["url"], user=credentials["user"],
        password=credentials.get("password"), port=credentials.get("port") or 3306,
        database=schema, charset="utf8mb4", autocommit=False, read_timeout=60,
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
            expected = f"ChEMBL_{schema[6:]}"
            cursor.execute("SELECT name, creation_date FROM version WHERE name = %s", (expected,))
            rows = cursor.fetchall()
            if len(rows) != 1 or rows[0][1] is None:
                raise ValueError(f"{schema} must have one version row named {expected}")
        connection.rollback()
        return expected, rows[0][1].date().isoformat()
    finally:
        connection.close()


def capture(
    *, credentials_file: Path, schema: str, output_dir: Path,
    progress: ProgressReporter | None = None,
) -> dict:
    """Capture ChEMBL 37 under one consistent read-only transaction."""
    import pymysql
    from pymysql.cursors import SSCursor

    if not isinstance(schema, str) or not schema.startswith("chembl") or not schema[6:].isdigit():
        raise ValueError("ChEMBL schema must have the form chembl<N>")
    if output_dir.exists() and any(output_dir.iterdir()):
        raise FileExistsError(f"Capture directory must be empty: {output_dir}")
    credentials = _load_credentials(credentials_file)
    output_dir.mkdir(parents=True, exist_ok=True)
    connection = pymysql.connect(
        host=credentials["url"], user=credentials["user"],
        password=credentials.get("password"), port=credentials.get("port") or 3306,
        database=schema, charset="utf8mb4", autocommit=False,
        read_timeout=3600, cursorclass=SSCursor,
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
            expected_release = f"ChEMBL_{schema[6:]}"
            cursor.execute("SELECT name, creation_date FROM version WHERE name = %s", (expected_release,))
            versions = cursor.fetchall()
            if len(versions) != 1 or versions[0][0] != expected_release or versions[0][1] is None:
                raise ValueError(f"{schema} version row differs from {expected_release}: {[row[0] for row in versions]}")
            version_date = versions[0][1].date().isoformat()
            sql_body = "\n\n".join(f"-- {name}\n{query}" for name, query in QUERIES.items()) + "\n"
            (output_dir / SQL_FILE).write_text(sql_body, encoding="utf-8")
            counts = {}
            for name in ("chembl_clinical_molecules.tsv.gz", "chembl_molecule_synonyms.tsv.gz", "chembl_molecule_atc.tsv.gz", "chembl_human_targets.tsv.gz"):
                counts[name] = _write_query(cursor, QUERIES[name], output_dir / name, TABLES[name])
                print(f"Captured {name}: {counts[name]} rows", flush=True)
                if progress is not None:
                    progress.report(ProgressUpdate("downloading", f"Captured {name}: {counts[name]:,} rows"))
            cursor.execute("SELECT MIN(activity_id), MAX(activity_id) FROM activities")
            bound_rows = cursor.fetchall()
            bounds = bound_rows[0] if len(bound_rows) == 1 else None
            if not bounds or bounds[0] is None or bounds[1] is None:
                raise ValueError("ChEMBL activities table is empty")
            name = "chembl_activity_candidates.tsv.gz"
            with _writer(output_dir / name, TABLES[name]) as writer:
                count = 0
                for start in range(int(bounds[0]), int(bounds[1]) + 1, ACTIVITY_CHUNK_SIZE):
                    cursor.execute(ACTIVITY_QUERY, {"start": start, "end": start + ACTIVITY_CHUNK_SIZE})
                    if tuple(item[0] for item in cursor.description or ()) != TABLES[name]:
                        raise ValueError("SQL activity columns differ from contract")
                    chunk = 0
                    for row in cursor:
                        writer.writerow([_cell(value) for value in row])
                        count += 1
                        chunk += 1
                    print(f"Captured activity IDs [{start},{start + ACTIVITY_CHUNK_SIZE}): {chunk} rows", flush=True)
                    if progress is not None:
                        progress.report(ProgressUpdate(
                            "downloading", f"Captured {count:,} ChEMBL activity rows",
                            completed=min(start + ACTIVITY_CHUNK_SIZE, int(bounds[1]) + 1) - int(bounds[0]),
                            total=int(bounds[1]) + 1 - int(bounds[0]),
                        ))
            if count == 0:
                raise ValueError("ChEMBL activity candidate query returned no rows")
            counts[name] = count
        connection.rollback()
    except BaseException:
        try:
            connection.rollback()
        except Exception:
            pass
        for name in (*TABLES, SQL_FILE, CONTRACT_FILE):
            (output_dir / name).unlink(missing_ok=True)
        raise
    finally:
        connection.close()
    contract = {
        "snapshot_id": f"{SNAPSHOT_DATASET}:{schema}-{EXPORT_REVISION}",
        "database_release": expected_release,
        "version_date": version_date,
        "activity_id_bounds": [int(bounds[0]), int(bounds[1])],
        "activity_id_chunk_size": ACTIVITY_CHUNK_SIZE,
        "scope": "ChEMBL API acquisition-equivalent activity candidates and all human target components; harmonizer acceptance filters not applied",
        "null_encoding": "backslash_N_with_leading_backslash_escape",
        "api_molecule_cross_references_exactly_reproducible_from_sql": False,
        "files": {name: {"columns": list(TABLES[name]), "row_count": counts[name], "sha256": _sha256(output_dir / name)} for name in TABLES},
        "sql_sha256": _sha256(output_dir / SQL_FILE),
    }
    (output_dir / CONTRACT_FILE).write_text(json.dumps(contract, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return contract


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials", type=Path, required=True)
    parser.add_argument("--schema", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    contract = capture(credentials_file=args.credentials, schema=args.schema, output_dir=args.output_dir)
    print(f"Captured {contract['snapshot_id']}")


if __name__ == "__main__":
    main()
