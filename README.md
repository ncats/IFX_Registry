# IFX Registry

IFX Registry is the shared source and artifact registry for IFX projects. It
provides reproducible access to pinned biomedical source and derived datasets,
plus sanitized version records for external systems.

The initial supported consumers and producers are IFX_ODIN and
IFX_harmonizers. Legacy RaMP integration is intentionally out of scope.

## Install the Client

Until the package moves to an approved package index, pin an immutable Git tag
in the consuming project's `requirements.txt`:

```text
ifx-registry @ git+https://github.com/ncats/IFX_Registry.git@v0.3.7
```

Then install that project's requirements normally. The default package contains
only the S3 client and its YAML credential support. Developers running the
Registry service itself install the server extra instead:

```bash
python -m pip install ".[server]"
```

## Use a Dataset

Connect with the team's credential file, then ask for one exact registered
version:

```python
from ifx_registry import RegistryClient

registry = RegistryClient.connect("aws_ifx_registry.yaml")
path = registry.file("reactome:pathways:97", "ReactomePathways.txt")
```

Pass no credential file when the standard AWS credential chain or a server IAM
role already supplies access:

```python
registry = RegistryClient.connect()
```

The team credential YAML uses the existing IFX assume-role shape:

```yaml
type: aws_assume_role
access_key_id: YOUR_ACCESS_KEY
secret_access_key: YOUR_SECRET_KEY
role_arn: arn:aws:iam::ACCOUNT_ID:role/ROLE_NAME
bucket: aws-ifx-registry
region: us-east-1
```

Keep that file outside version control.

For a dataset containing one file, the file name is optional:

```python
path = registry.file("hcop:human_all_sixteen_column:2026-09-09")
```

For access to a dataset's metadata or several named files:

```python
dataset = registry.materialize("reactome:pathways:97")
hierarchy = dataset.file("ReactomePathwaysRelation.txt")
```

Inspect filenames, sizes, checksums, and provenance without downloading files:

```python
description = registry.describe("reactome:pathways:97")
print(description.file_names)
print(description.total_size_bytes)
```

Consumer-facing errors are available from the package root. Callers can catch
specific recovery cases or use `RegistryError` as the common base:

```python
from ifx_registry import RegistryUnavailableError, SnapshotNotFoundError

try:
    path = registry.file("reactome:pathways:97", "ReactomePathways.txt")
except SnapshotNotFoundError:
    raise RuntimeError("The pinned Registry version has not been registered")
except RegistryUnavailableError:
    raise RuntimeError("The Registry is temporarily unavailable")
```

The client manages locking, downloads, and checksum verification. It uses
`/var/tmp/ifx-registry-cache` by default; set `IFX_REGISTRY_CACHE_DIR` or pass
`cache_dir=` when connecting to change the cache root. Files are stored below
that root as `source/dataset/version/...`; derived files use
`derived/source/dataset/version/...` to prevent collisions. The cache is
persistent, shared by processes on the same machine, and intentionally
unbounded. Every access hashes
the selected local file; a missing or mismatched file is downloaded to a
temporary path, verified, and atomically replaced. Operators may delete unused
version directories when no consumer is running because S3 remains
authoritative. The caller must provide a pinned `source:dataset:version` ID—
there is no implicit `latest` substitution.

The root `file()`, `files()`, `materialize()`, and `describe()` methods consume
registered source snapshots only. Derived datasets use the explicit
`registry.derived` namespace; the root methods never guess an artifact kind,
build recipes, or resolve `latest`.

## Audit Versions Before a Build

Install the `sources` extra when a consumer needs read-only freshness audits in
addition to exact snapshot consumption. Pin the same immutable Registry release
as the rest of the project:

```text
ifx-registry[sources] @ git+https://github.com/ncats/IFX_Registry.git@vX.Y.Z
```

The audit facade accepts exact, kind-qualified roots. It checks every reachable
source once, follows derived lineage recursively, and returns dependencies
before the artifacts that consume them:

```python
from ifx_registry import RegistryAuditClient, SnapshotRef

registry = RegistryAuditClient.connect("aws_ifx_registry.yaml")
report = registry.audit(
    [
        SnapshotRef.source("reactome:pathways:97"),
        SnapshotRef.derived("pubchem:cid_molecular_info:deps-31c7bedefb74"),
    ]
)

for item in report.entries:
    print(item.reference.snapshot_id, item.disposition.value, item.reason)
```

`report.is_current` is true only when every reachable artifact is current.
`report.actions` contains safe next steps such as updating a consumer pin,
registering a newly detected source version, or rebuilding a managed derived
dataset. Registration and rebuilding remain explicit operator actions in the
Registry; an audit never downloads, registers, builds, or changes consumer
configuration.

For sources whose version is inferred from mutable file timestamp metadata
(for example, an archive member timestamp or HTTP `Last-Modified`), audits use
a seven-day stabilization window from the newest registered download. During
that window they do not probe the upstream provider, avoiding false refreshes
from a repackaged-but-unchanged archive. An older consumer pin is still
reported with the newest already-registered replacement. Release-numbered,
checksum, and manually versioned sources continue to receive live checks.

If a live upstream check fails, an existing source pin is `unverifiable`, with
no replacement recommendation. The audit preserves the failure as a caveat;
registration order is not evidence of source version order. Retry the check
instead of changing pins based on when snapshots were registered. Derived
artifacts depending on that source are also unverifiable. A missing exact pin
remains blocked.

Manual source-version methods are retained as typed audit caveats rather than
being mistaken for automatic freshness checks. Known actions take precedence:
a managed derived dataset can require a rebuild while also carrying an HMDB or
other manual-source caveat. When the recipe and every automatically checked
input are current, `is_qualified_current` distinguishes that state from strict
`is_current`, which remains false until the manual source is confirmed. Caveats
retain their originating source reference as they propagate through derived
lineage.

The common single-pin cases are also one call:

```python
source = registry.assess_source("reactome:pathways:97")
derived = registry.assess_derived(
    "pubchem:cid_molecular_info:deps-31c7bedefb74"
)

if source.is_current:
    print("Reactome is current")
elif source.recommended_snapshot_id:
    print(f"Update the pin to {source.recommended_snapshot_id}")
elif source.registration_required:
    print(f"Register upstream version {source.latest_upstream_version} first")
else:
    print(source.reason)
```

Each result states whether the exact pin is registered, the latest registered
reference, any checked upstream version, a recommended replacement when one is
safe, and a plain-language reason. Expected per-dataset limitations appear as
`unverifiable` report entries rather than aborting a multi-source survey.

Sources that require separate credentials are catalog-only unless their
credential file is supplied to `RegistryAuditClient.connect()`. Manual sources
remain visible and auditable as exact registered inputs, but are marked
`unverifiable` when no automatic upstream checker defines freshness. This API
is consumer-neutral: IFX_ODIN can discover roots from graph-build YAML, while
IFX_Harmonizers can survey the exact inputs to its own workflows.

## Register a Caller-Supplied Source Dataset

For a manual download or provider export, the caller chooses the exact Registry
paths and records how the files were obtained:

```python
from datetime import UTC, datetime

published = registry.publish_source(
    "antibodypedia:export:2026-09-10",
    files={"antibodypedia.tsv": downloaded_file},
    captured_at=datetime.now(UTC),
    capture_method="provider_export",
    version_evidence={"provider_release": "2026-09-10"},
    validation={"rows": 12_345},
)
```

Registry reads, hashes, and uploads the files but never moves or deletes the
caller's copies. Repeating the exact publication is safe; changing files or
metadata under the same pinned ID is rejected. Caller-supplied sources receive
an explicit `manual_<capture_method>` version method by default, so freshness
audits request manual confirmation rather than treating the absence of an
installed checker as an unexplained failure. Callers may supply a more specific
`metadata.version_method` when they have a documented versioning policy.

### ChEMBL Pharos activity export

The repeatable ChEMBL query is saved in
`src/ifx_registry/infrastructure/sources/chembl_activity_export.py` as `QUERY`.
It matches the single ChEMBL activity query used by the Pharos ligand and
protein–ligand adapters at pChEMBL cutoff 5. It selects human single-protein
activities for small molecules, F/B assays, and rows with a document or the
patent compound source (38). The captured snapshot contains the compressed TSV,
the exact SQL, and a JSON contract with the release, dates, row counts, cutoff,
and file checksums. The TSV encodes SQL `NULL` as `\N`, while an empty source
string stays empty; leading backslashes in source text are escaped. Capture
executes the same query in nonoverlapping activity-ID ranges under one
consistent read-only transaction; the published SQL includes the range binds.

For a new ChEMBL database release, install `ifx-registry[sources]`, then run
the capture with read-only credentials in the ODIN-style YAML format (`url`,
`user`, optional `password` and `port`). Pass the exact schema explicitly; the
capture checks its `version` table before exporting. Use an empty output
directory. For example:

```bash
python -m ifx_registry.infrastructure.sources.chembl_activity_export \
  --credentials /path/to/chembl_credentials.yaml \
  --schema chembl37 \
  --output-dir /path/to/chembl37_activity_capture
```

Review the contract and export, then publish the same files without rerunning
the database query:

```bash
python -m ifx_registry.infrastructure.sources.chembl_activity_export \
  --output-dir /path/to/chembl37_activity_capture \
  --publish-existing \
  --registry-credentials /path/to/aws_ifx_registry.yaml
```

Publication creates the immutable
`chembl:activity_exports:chembl37-export1` source snapshot. A newer ChEMBL
release gets a new exact version; a change to query semantics requires a new
export revision. Consumers may filter to a higher pChEMBL cutoff, but cannot
recover rows below 5 from this export. They update their exact pin only after
validating the new rows and graph output. Registry cannot automatically check whether a newer
ChEMBL database exists, so freshness remains a manual check.

### ChEMBL DRUGS SQL export in the web UI

The `chembl:drug_harmonizer_exports` source adapter reads the configured ChEMBL SQL mirror and captures clinical molecules, synonyms, ATC codes, activity candidates matching the existing API acquisition query, and human target/component mappings. The activity table retains records that the DRUGS harmonizer may reject; acceptance and rejection reasons remain in the harmonizer. SQL document PubMed IDs are included as `document_pubmed_id`; the API activity capture has no `pubmed_id` field, so ingest must not silently map the extra SQL field into that API key. Start the Registry web app with `--chembl-credentials /path/to/chembl_credentials.yaml --chembl-schema chembl37` (or the corresponding `IFX_REGISTRY_CHEMBL_CREDENTIALS` and `IFX_REGISTRY_CHEMBL_SCHEMA` environment variables). The schema is required explicitly and must not appear in the credential file. The credentials are read-only and are never included in the snapshot.

In the catalog, open **ChEMBL DRUGS SQL Export**, check its version, then choose **Download and register**. Registry runs the SQL export and publishes `chembl:drug_harmonizer_exports:chembl37-export1` with five compressed TSVs, the SQL, and a JSON contract. The check reads the configured mirror's release row; it does not discover newer EBI releases. See [the ChEMBL 37 comparison](designs/chembl_drugs_export_parity_2026-11-12.md) for the API parity results and remaining output comparisons before switching DRUGS.

### UniChem DRUGS tables and projection

The `unichem:table_dumps` source pins UniChem's original `structure.tsv.gz`, `reference.tsv.gz`, and `source.tsv.gz` together. A version check sends `HEAD` requests for all three files and compares their `Last-Modified`, `Content-Length`, and `ETag` metadata; it does not download the tables. **Download and register** then acquires the full compressed files (about 15 GB total for the 2026-11-07 publication) and records their CC BY 4.0 license. The UniChem adapter downloads the large files through verified HTTPS byte ranges and the Registry's multipart upload path publishes the large structure file. UniChem publishes these dumps weekly; the three files are checked together so a change during acquisition fails instead of creating a mixed snapshot.

The managed `unichem:drug_inchikey_mappings` recipe takes exact pins for the UniChem tables, ChEBI ontology, ChEMBL DRUGS export, IUPHAR ligands, DrugCentral export, GSRS public dump, and the derived `pubchem:drug_cid_molecular_info`. It collects every valid candidate InChIKey without a cap, joins selected UniChem `STRUCTURE` UCIs to current (`ASSIGMENT=1`) `REFERENCE` rows, and uses `SOURCE` names for the five source families consumed by the DRUGS harmonizer. It writes `unichem_inchikey_mappings.jsonl.gz`, `unichem_sources.json`, and `unichem_candidate_universe_receipt.json`. The JSONL fields match Jessica's existing UniChem transformer input; the mapping projection retains only source names it consumes. GSRS `structure.hash` keys are checked against molfile-derived InChIKeys and stereo controls before inclusion. The recipe needs RDKit in the Registry server. The raw tables remain independently pinned and reusable for other projections.

For a source that requires a license to use, pass its name as `license="OMIM"`
or `license="UMLS"`. Registry records the requirement with that exact snapshot
and marks it in the catalog. This is informational metadata; it does not grant
access or check a user's license.

## Build or Register Derived Data

IFX Registry owns reusable transformations that produce generally useful data
products. An installed recipe declares its legal inputs, lets an operator select
exact registered versions in the web application, runs in a disposable
workspace, validates the result, and registers the new immutable version. The
installed recipes build:

- `pubchem:compound_cid_set` from exact HMDB, WikiPathways, LIPID MAPS, and
  RefMet versions;
- `pubchem:compound_records` from an exact CID-set version plus live, recorded
  PubChem PUG REST observations;
- `pubchem:cid_molecular_info` from exact compound records;
- `pubchem:drug_compound_cid_set` from exact ChEBI, ChEMBL DRUGS export,
  IUPHAR, DrugCentral, and GSRS versions, using the same
  `pubchem_compound_cids.tsv` format as the general CID set;
- `pubchem:drug_compound_records` from that exact DRUGS CID set and live,
  recorded PubChem PUG REST observations, using the same record-batch and
  manifest formats as the general compound records;
- `pubchem:drug_cid_molecular_info` from those DRUGS records, using the same
  `cid_molecular_info.tsv` columns as the general molecular-information export;
- `ncbi:human_gene_identifier_mappings` from an exact NCBI Gene identifier
  mapping snapshot, filtered to human records;
- `ensembl:uniprot_isoform_xrefs` from exact Ensembl BioMart and UniProt
  release inputs;
- `uniprot:uniref100_memberships` as a deterministic projection of the
  `UniRef100` rows in an exact human UniProt ID-mapping snapshot; and
- `surechembl:protein_patent_family_mentions` from an exact SureChEMBL patent
  discovery snapshot.

The built-in Targets source catalog also includes focused human snapshots for
the UniProt reference proteome, UniProt ID mappings, UniProt isoforms, and the
Babel Gene and Protein compendia. The Babel acquisitions stream upstream
chunks through temporary storage and retain only human records, avoiding a
second permanent copy of the very large global compendia.

The reusable ChEBI preparation is the remaining legacy recipe to migrate.

For the DRUGS PubChem projection, `cid_molecular_info.tsv` supplies all fields
currently read by the IFX_Harmonizers PubChem transformer: `cid` maps to `CID`,
`title` to `Title`, `molecular_formula` to `MolecularFormula`, `inchi` to
`InChI`, `inchikey` to `InChIKey`, `isomeric_smiles` to the stereo-aware
`SMILES`, and `canonical_smiles` to `ConnectivitySMILES`. The transformer may
read the TSV directly instead of downloading a JSONL property capture. Its
`smiles` fallback should prefer `isomeric_smiles` and then
`canonical_smiles`. The Registry's CID-set TSV and record manifest preserve
the evidence and exact dependency chain for the final projection. A ChEMBL
export pin is required even though the current clinical export contributes no
PubChem CIDs; its columns are checked so that a future CID field cannot be
silently ignored.

PubChem requests are sent in batches of 100 and are paced at no more than four
requests per second. Transient network, HTTP 429, HTTP 5xx, invalid JSON, and
incomplete-response failures receive bounded exponential retries that honor
`Retry-After` and PubChem's dynamic throttle header. Exhausted transient batches
fail closed and are never expanded into 100 individual requests. Every
successful build records immutable request, retry, status, throttle, observation
window, endpoint-template, and stored-response digest evidence in its manifest.

Projects may also produce specialized derived data outside the Registry. For
example, IFX_Harmonizers owns scientific harmonization workflows and can hand
their completed, reusable releases to Registry for immutable storage. In that
case Registry verifies every exact input pin, records the provenance, and
registers the result:

```python
from ifx_registry import ProducerIdentity, SnapshotRef

published = registry.derived.publish(
    "ifx_harmonizers:targets:2.2.0",
    files={
        "gene_ids.tsv": gene_ids,
        "protein_ids.tsv": protein_ids,
        "uniprot_mapping.csv": uniprot_mapping,
    },
    inputs=[
        SnapshotRef.source("hgnc:complete_set:2026-09-01"),
        SnapshotRef.source("uniprot:human:2026_03"),
    ],
    producer=ProducerIdentity(
        name="ifx_harmonizers",
        release="2.2.0",
        code_repository="https://github.com/ncats/IFX_harmonizers",
        code_revision=git_commit_sha,
    ),
    transform={"name": "target_harmonization", "version": "2"},
    validation={"protein_count": 20_386, "unmapped_count": 14},
)
```

The `files` mapping explicitly chooses each path inside the registered dataset.
Registry reads but never moves or deletes the caller's files. Input kind is
also explicit, so a derived dependency uses
`SnapshotRef.derived("producer:dataset:version")`.
An external system version may be an equally explicit input with
`SnapshotRef.external("chembl:activity_database:chembl36")`.

The older `target_graph:gene_ids`, `target_graph:protein_ids`,
`target_graph:transcript_ids`, and `target_graph:uniprot_mapping` source datasets
are deprecated for new integrations. Use the matching files from an exact
`ifx_harmonizers:targets` derived release. Existing source versions and exact
pins remain available.

Consumers use the matching namespace:

```python
description = registry.derived.describe("ifx_harmonizers:targets:2.2.0")
protein_ids = registry.derived.file(
    "ifx_harmonizers:targets:2.2.0",
    "protein_ids.tsv",
)
dataset = registry.derived.materialize("ifx_harmonizers:targets:2.2.0")
```

Repeating a publication with identical files, inputs, producer identity,
transformation, validation, and metadata returns the registered description.
Any difference under the same ID raises `SnapshotAlreadyExistsError`. Files are
uploaded first and the manifest is committed last, so incomplete publication
attempts never appear in the catalog.

## Register an External Dataset Version

The legacy external datasets `drugcentral:drug_database` and
`chembl:activity_database` are deprecated for new integrations in favor of
the source snapshots `drugcentral:drug_exports` and
`chembl:activity_exports`, respectively. SQL consumers must migrate to the
relevant export file contract. The catalog and detail pages show deprecation
notices; existing external versions and exact pins remain available, and their
immutable manifests are unchanged.

External registrations describe a version that Registry does not store, such
as a database schema or service release:

```python
registered = registry.external.register(
    "chembl:activity_database:chembl36",
    interface="mysql",
    access_mode="query",
    service_name="ChEMBL activity database",
    observed_at=datetime.now(UTC),
    documentation_url="https://www.ebi.ac.uk/chembl/",
    version_check={"type": "schema_release"},
    version_evidence={"release": "chembl36"},
)

description = registry.external.describe("chembl:activity_database:chembl36")
versions = registry.external.list(source="chembl")
```

These records contain descriptive, non-secret metadata only. Registry rejects
credential-bearing fields and does not provide `file()` or `materialize()` for
external versions; the consuming application owns the live connection.

## Architecture

The repository follows Clean Architecture. Business rules do not depend on
AWS, HTTP libraries, web frameworks, command-line frameworks, or consumer
repositories.

```text
src/ifx_registry/
├── domain/              # Registry concepts and business invariants
├── application/
│   ├── ports/           # Interfaces implemented by external adapters
│   └── use_cases/       # Registry workflows
├── infrastructure/
│   ├── sources/         # Shared acquisition strategies and source declarations
│   └── source_configuration.py # Strict installed-source configuration
├── config/              # Default source catalog
└── presentation/
    ├── cli/             # Command-line delivery
    └── web/             # Web delivery
```

Dependencies always point toward the domain:

```text
presentation ----\
                  > application -> domain
infrastructure --/
```

See [the architecture design](designs/ifx_registry_architecture.md) for the
cross-repository ownership and migration plan.

## Installed Source Configuration

The web application reads its source list from
`src/ifx_registry/config/sources.yaml`. Configuration decides which known
adapters are enabled and supplies their user-facing names and descriptions:

```yaml
schema_version: 1
sources:
  - adapter: reactome_pathways
    enabled: true
    display_name: Reactome Pathways
    description: Pathway definitions, mappings, and interactions.
```

`adapter` is an allowlisted key, not a Python import path. URLs, version rules,
file declarations, and validation remain in tested adapter code. Unknown
fields, invalid types, duplicate entries, and unknown adapters stop application
startup with an actionable configuration error.

Use another catalog locally with `ifx-registry-web --sources sources.yaml`, or
set `IFX_REGISTRY_SOURCES_CONFIG` in a deployment. Adding a genuinely new
adapter requires a small, reviewed factory registration before YAML may enable
it.

## Implementing a Source

An automatically refreshable source implements `SourceAdapter`, which combines
two small ports:

- `SourceVersionProbe` discovers the latest upstream version.
- `SourceFetcher` downloads one source snapshot.

```python
from datetime import timedelta
from pathlib import Path

from ifx_registry import (
    DatasetId,
    FetchRequest,
    SourceAdapter,
    SourceSnapshot,
    SourceVersion,
    VersionProbeRequest,
)


class ExampleSource(SourceAdapter):
    @property
    def dataset(self) -> DatasetId:
        return DatasetId(source="example", dataset="records")

    @property
    def homepage(self) -> str:
        return "https://example.org/records"

    @property
    def upstream_urls(self) -> tuple[str, ...]:
        return ("https://example.org/records.tsv",)

    @property
    def version_check_description(self) -> str:
        return "Reads the published release identifier from the metadata endpoint."

    @property
    def version_evidence_urls(self) -> tuple[str, ...]:
        return ("https://example.org/version",)

    def discover_latest(self, request: VersionProbeRequest) -> SourceVersion:
        # Query upstream release metadata using request.timeout.
        return SourceVersion(value="2026-09-08")

    def fetch(self, request: FetchRequest) -> SourceSnapshot:
        # Download into request.destination and describe the resulting files.
        raise NotImplementedError
```

Manual or restricted sources implement only `SourceFetcher`. They are not
forced to claim that automatic version discovery is available.

For the common case of one versioned HTTP file set, extend
`HttpSnapshotSource` and declare:

- a `DatasetId`, homepage, and ordered `HttpFileSpec` collection;
- a reusable version strategy, such as `TextEndpointVersionStrategy` or
  `HeaderVersionStrategy`; and
- only the source-specific validation hook.

The shared template performs the initial version check, expected-version guard,
staged downloads, progress reporting, validation, final version recheck, and
atomic commit. Source adapters should not reimplement that sequence.

Source adapters return domain objects. They do not create manifests, upload to
S3, choose versions for consumers, or perform downstream biomedical
transformation. Application use cases orchestrate those responsibilities.

## Built-in Sources

The initial specialized adapters exercise different upstream patterns:

- `ReactomePathwaysSource` obtains Reactome's database release number and
  downloads the five pathway, mapping, and interaction files as one snapshot.
- `UniProtHumanSource` reads UniProt release headers, streams the complete and
  reviewed human JSON files, and verifies that every reviewed accession occurs
  in the complete file.

They use the same injected HTTP gateway and transactional snapshot workspace.
A failed download or validation never exposes a partial version directory, and
an existing version directory is never replaced. Each adapter also checks the
upstream release again before publishing its local snapshot, so a release that
changes during a multi-file download is rejected rather than mislabeled.

```python
from pathlib import Path

from ifx_registry import FetchRequest, FetchSource, VersionProbeRequest
from ifx_registry.infrastructure.http import RequestsHttpGateway
from ifx_registry.infrastructure.sources import UniProtHumanSource

http = RequestsHttpGateway()
source = UniProtHumanSource(http)
version = source.discover_latest(VersionProbeRequest())

snapshot = FetchSource().execute(
    source,
    FetchRequest(
        destination=Path("registry-cache"),
        expected_version=version,
    ),
)

print(snapshot.snapshot_id)
for file in snapshot.files:
    print(file.local_path)
```

These source adapters acquire the current upstream release. If the upstream
has moved since the caller pinned `expected_version`, acquisition stops before
any large files are downloaded. Resolving older pinned versions from published
Registry storage belongs to the later materialization use case.

The acquisition workflow publishes validated files to the shared S3 bucket and
then creates the canonical manifest with no-overwrite semantics. That manifest
is the commit point: the web catalog shows only committed S3 snapshots, never
temporary server files or incomplete uploads.

## Ensembl FTP and BioMart migration

Use `ensembl:human_ftp:<release>` for new human Ensembl integrations. The
fetcher preserves nine GRCh38 files from one numbered FTP release, served over
HTTPS: the complete `chr_patch_hapl_scaff` GFF3, Entrez/RefSeq/UniProt mapping
TSVs, four core MySQL tables, and the core schema. Three upstream `CHECKSUMS`
manifests are retained alongside the data. Acquisition verifies publisher BSD
checksums, gzip integrity, file schemas, minimum coverage, assembly, and release
consistency before committing the snapshot. NCBI MANE is a separate source and
is not bundled here.

Stable snapshot member names match Harmonizers' current raw-file names:
`ensembl_homo_sapiens.gff3.gz`, `ensembl_{entrez,refseq,uniprot}.tsv.gz`,
`ensembl_mysql_{gene,object_xref,xref,external_synonym}.txt.gz`, and
`ensembl_mysql_schema.sql.gz`. Checksum files are named
`{gff3,tsv,mysql}_CHECKSUMS`; source URLs retain upstream filenames and release.

`ensembl:human_biomart` is deprecated for new integrations but remains enabled.
FTP files are not drop-in replacements for its CSVs. ODIN's Pounce
`EnsemblGeneResolver` and the Registry `ensembl:uniprot_isoform_xrefs` recipe
still consume BioMart. Migrate and validate these consumers before retiring
acquisition; existing immutable BioMart snapshots remain valid pinned inputs.

The FTP contract was checked against IFX_Harmonizers `main` at `1f472b9`,
`config/targets_config.yaml` and
`src/code/publicdata/target_data/ensembl_download.py`. The consumer inventory
was checked against IFX_ODIN `246aec4` and Registry `405483e`.

## NCBI MANE human summary

`ncbi:mane_human_summary:<release>` provides the independent NCBI MANE release
used alongside Ensembl FTP. It contains one byte-faithful gzip file,
`mane_summary.tsv.gz`, acquired from
`release_<release>/MANE.GRCh38.v<release>.summary.txt.gz` under the
[NCBI MANE human directory](https://ftp.ncbi.nlm.nih.gov/refseq/MANE/MANE_human/).
The configured source appears as **NCBI MANE Human Summary** in the website.

The source discovers the MANE version from `current/README_versions.txt` and
records its Ensembl and RefSeq annotation release references as provenance.
These are companion release identifiers, not additional bundled datasets.
Validation checks gzip integrity, all summary columns, accession formats,
GRCh38 chromosome/patch/scaffold coordinates, MANE statuses, and minimum
coverage. Missing HGNC or protein IDs are retained and counted as optional
fields. File size and
Last-Modified are checked across acquisition; the packaging timestamp is not
reported as the MANE release date. Registry publication adds SHA-256 checksums;
no publisher checksum file was present in the inspected release directory.

MANE 1.5 is the release requested by Harmonizers at `1f472b9`. Implementing or
publishing this Registry source does not change that consumer's existing pin.

## Development

Create a Python 3.11 or newer environment, then install the development tools:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Run the initial quality checks:

```bash
pytest
ruff check .
mypy src
```

## Run the Web Application

The normal deployment path is Docker Compose:

```bash
docker compose up --build
```

The web application does not implement team identity itself. Deploy it only on
the private team network and behind the team's authenticated reverse proxy; do
not expose port 8000 directly to the public internet. Unsafe web requests also
require a same-origin browser header to prevent cross-site form submissions.

Open <http://localhost:8000>. The service reads and publishes the existing
`aws-ifx-registry` bucket by default. SQLite job history is retained in the
`registry-state` named volume; temporary downloads are removed when each job
finishes. To use a different host port or bucket:

```bash
IFX_REGISTRY_WEB_PORT=8080 docker compose up --build
IFX_REGISTRY_BUCKET=my-registry docker compose up --build
```

Successful upstream version checks are retained in SQLite for seven days, so a
page reload reuses a recent “Up to date” or “Version available” result instead
of querying the provider again. Override the window when needed:

```bash
IFX_REGISTRY_VERSION_CHECK_TTL_SECONDS=604800 docker compose up --build
```

Registry timestamps are stored in UTC and displayed in US Eastern time by default.
Set another IANA timezone for the web interface when needed:

```bash
IFX_REGISTRY_DISPLAY_TIMEZONE=America/Chicago docker compose up --build
```

When the reverse proxy publishes the application beneath a URL prefix, configure
that ASGI root path so generated links, static assets, form actions, and redirects
retain the prefix:

```bash
IFX_REGISTRY_ROOT_PATH=/registry docker compose up --build
```

The Compose deployment trusts reverse-proxy forwarding headers so FastAPI sees
the browser-facing scheme and client address across Docker's bridge network.
Keep the published Registry port behind the trusted reverse proxy, as required
above; do not expose it directly to untrusted clients.

This first implementation uses a local SQLite job database and a serialized
background download worker, so deploy it as one application replica. Docker
Compose reads `secrets/aws_ifx_registry.yaml`, using the same
`aws_assume_role` shape as IFX_ODIN. Copy the team credential file there before
starting the service; the directory is ignored by Git, the file is mounted
read-only, and credentials are never entered through the web page or stored in
artifact manifests.

The ChEMBL DRUGS SQL export also needs `secrets/chembl_credentials.yaml` in
Compose. It is mounted read-only and exposed to the app through
`IFX_REGISTRY_CHEMBL_CREDENTIALS`. Compose sets the separate required
`IFX_REGISTRY_CHEMBL_SCHEMA=chembl37`.

For local Python development without containers:

```bash
ifx-registry-web --state-dir registry-state
```

For a native local run, pass the YAML path explicitly:

```bash
ifx-registry-web --aws-credentials secrets/aws_ifx_registry.yaml
```

The standard AWS credential chain remains available when no YAML file is
configured, which allows a future server IAM role without an application
change.

Optionally select another installed-source catalog:

```bash
ifx-registry-web --state-dir registry-state --sources sources.yaml
```

## Direct UniProt SPARQL sources

Two independent sources replace the deprecated UniRef100 ID-mapping projection
and Ensembl BioMart-dependent isoform recipe:

| New source | Consumer CSV | Deprecated recipe |
| --- | --- | --- |
| `uniprot:human_uniref100_sparql` | `uniprot_uniref100_xref.csv` | `uniprot:uniref100_memberships` |
| `uniprot:human_ensembl_isoform_xrefs_sparql` | `ensembl_uniprot_isoform_xref.csv` | `ensembl:uniprot_isoform_xrefs` |

Each source appears in the website's available sources and acquires directly
from UniProt. Versions are `<UniProt release>-export1`. SPARQL's declared release
must agree with UniProt's REST release before and after acquisition. Each
snapshot includes `response.json`, `count.json`, and `query.rq` alongside its
CSV. An independent `COUNT` of the same distinct query results must match the
validated export; malformed, duplicate, implausibly small, or incomplete results
are rejected before the shared acquisition workflow commits its staging area.
Queries have a five-minute timeout and at most three acquisition attempts.
Published artifacts remain immutable.

UniRef100 includes all human UniProt entries and their annotated sequence
accessions, including isoforms, that have UniRef100 memberships. Columns match
Harmonizers: `uniprot_id`, `uniref100_cluster_id`, `uniref100_identity`,
`uniref100_is_seed`, and `uniref100_is_representative`. Identity is the upstream
fraction (`1.0`); booleans are `True`/`False`. Missing memberships are not
invented as blank rows. A consumer can join against its own protein scope to
record missing mappings. The flags use UniProt's actual `seedFor` (matching
sequence member) and `representativeFor` (matching accession) predicates.
Harmonizers' earlier query used `seed`/`representative` and did not constrain
its flag-bearing member to the requested accession; the corrected flags may
differ from historical caches.

The Ensembl export preserves versioned transcript IDs and explicit isoform IDs
in `ensembl_transcript_id_version` and `SPARQL_uniprot_isoform`. Only explicit
transcript-to-isoform assertions are exported; transcripts without an explicit
link are not expanded to all isoforms of their parent protein. It has no BioMart,
Ensembl FTP, or Harmonizers dependency. Its version identifies UniProt's
annotations, not the current Ensembl FTP release. Consumers retain responsibility
for joining these annotations to their pinned Ensembl release and applying
scientific filtering.

Harmonizers must still switch its acquisition/cache handling and select its
own desired subset. Its UniRef workflow currently uses `noncanonical_with_parents`,
and its Ensembl SPARQL enrichment is disabled by default. Adding these sources
does not enable that step or change consumer pins. Deprecated recipes and their
existing snapshots remain available. `uniprot:human_isoforms` is also deprecated:
Harmonizers now uses the gene-centric reference-proteome FTP bundle for those
inputs. The replacement has a different file contract and requires consumer
migration. Its remaining Registry dependency is the deprecated Ensembl isoform
recipe, which uses its version as a release pin.

Deprecated sources and recipes are omitted from the catalog's **Sources
available to register** and **Derived datasets available to build** lists.
Already registered datasets remain visible with their deprecation notices,
version history, files, and lineage. Adapters and recipes remain installed for
existing pinned workflows and direct access.

Contracts inspected: IFX_Harmonizers `origin/main` at `1f472b9`,
`src/code/publicdata/target_data/{uniprot_uniref100_xref,ensembl_uniprot_isoform_xref}.py`
and `config/targets_config.yaml`; Registry baseline `b1b357c`. Live predicates
and sample results were checked against UniProt SPARQL release `2026_03`.

Full local acquisitions checked on October 5, 2026, against release `2026_03`:
UniRef100 returned **232,837** distinct memberships, including **22,131** isoform
accessions; Ensembl returned **63,200** distinct transcript/isoform pairs. Both
matched independent SPARQL counts and passed final release checks. The UniRef
result contained 180,431 representative flags and no seed flags; an independent
human seed-membership query also returned no rows. These flags report the
current RDF assertions, not inferred seed assignments. Streaming validation
reproduced the consumer CSVs byte-for-byte. These were local validation runs,
not S3 publications; deployment and publication are separate operator steps.

## GO ontology bundle

New `go:ontology:<ontology-date>-bundle1` snapshots include both `go-basic.json`
and the publisher's `go.obo`, unchanged. Existing JSON-only date pins remain
immutable. The adapter discovers the ontology date from the OBO `data-version`
header, validates it against the basic JSON graph version, and repeats the
release probe before committing the bundle. File timestamps and GO's overall
release metadata can differ from the ontology's declared version and are not
used as substitutes. Version probes read only a bounded prefix of the OBO.

Validation checks JSON structure, OBO term IDs, duplicate terms, minimum term
coverage, and all three GO roots. On October 5, a full local acquisition of
`go:ontology:2026-07-26-bundle1` passed with 48,340 OBO terms, 51,986 basic JSON
GO classes, and 71,498 JSON edges. Both files declare ontology release July 26;
their HTTP modification timestamps were August 8. This local validation does
not publish a Registry snapshot.

Harmonizers can consume `go.obo` directly. ODIN still consumes `go-basic.json`;
notes in its Pharos and Target Graph configurations request evaluating an OBO
migration. GO core and GO basic differ in relationships, so compare term fields
and the existing `is_a` edge output before considering removal of JSON from
future bundles. Do not expand ODIN's relationship selection implicitly.

## ChEBI build versions

New `chebi:ontology_full` snapshots use `<release>-<README-update-date>`
(for example, `255-2026-09-09`) so upstream rebuilds under the same release
number get distinct immutable identities. Discovery reads only the small
ontology README. Full acquisition validates the OBO release against the
original release number and rechecks the README before committing. Existing
release-only snapshots remain available for materialization; new acquisition
requires the dated version. This detects changes advertised by the README,
not silent content changes that preserve both its release and update date.

## GSRS public substance dump

`gsrs:public_dump:<YYYY-MM-DD>` snapshots retain the original dated `.gsrs`
gzip file from the [GSRS downloads page](https://gsrs.ncats.nih.gov/downloads/).
The GSRS site embeds its dated dump listing in its current JavaScript bundle;
Registry reads that listing to discover the newest advertised date and record
count, then checks the corresponding download URL. Acquisition checks an
operator-supplied expected version before downloading, validates every JSON
substance row and the advertised record count, and rechecks the listing and
file modification time before publishing. A malformed site listing or changed
file stops acquisition.

The current GSRS server reports `Content-Length: 0` to `HEAD` requests even
though the download contains data, so Registry validates the downloaded gzip
instead of using that header as a file-size check. A silent replacement under
the same dated filename will not become a new version; if the site's release
date is unchanged, operators must compare file checksums before treating a
same-date replacement as an immutable snapshot.

## Pathway acquisition contracts

- `panther:pathways` preserves the two raw, all-species files
  `SequenceAssociationPathway<pathway-release>.txt` and
  `PANTHER<hmm-release>_HMM_classifications`. Its composite version, currently
  `19.0-pathway3.6.8`, records both independent upstream releases. These files
  are not both called release 19.0 by upstream. The existing
  `panther:protein_classes` dataset remains separate. Validation checks schemas,
  human association coverage, and file timestamps before/after acquisition.
- New `reactome:pathways:<release>-bundle1` snapshots retain the five original
  members and add `ReactomePathways.txt` and `NCBI2Reactome_All_Levels.txt`.
  Existing release-only snapshots remain immutable and materializable. New
  acquisitions use the suffixed version, with the upstream release checked
  before and after download. Raw mapping rows with accession strings in the
  first column are preserved and counted; do not assume every value is a
  numeric NCBI Gene ID.
- `wikipathways:pathway_list` preserves the complete upstream `listPathways.json`
  (all organisms). Its version combines the HTTP update date and a content-hash
  prefix, with the full SHA-256 retained in version evidence. Discovery checks
  the small JSON payload; acquisition verifies its hash and schema and rechecks
  upstream before committing. The live JSON is updated independently of the
  monthly `wikipathways:human_gmt` release. Pin both independently; this adapter
  does not claim they represent the same release or synthesize a historical JSON.

Live validation on October 5, 2026 found 148,970 PANTHER association rows
(18,660 human) and 143,695 HMM rows. Reactome 97 contained 23,603 pathway rows
(2,883 human) and 788,194 NCBI mapping rows (159,571 human); 232 mapping rows
had nonnumeric source identifiers. The WikiPathways live list contained 2,215
pathways across 41 organisms, including 1,131 human pathways.

## NCBI gene2go

`ncbi:gene2go` preserves the complete upstream `gene2go.gz` file, including all
species, evidence codes, qualifiers, citations, and repeated assertions. It
performs no human filtering or ID remapping. Versions use NCBI's HTTP
Last-Modified date; full timestamps are retained and compared during download
and the final upstream recheck. Version discovery uses HEAD only.

Validation streams the entire gzip to check integrity, the eight-column header,
row shape, taxon/Gene/GO identifiers, categories, and minimum total/human
coverage. Counts are recorded in the manifest. Human association overlap with
GOA does not establish that two particular releases are interchangeable or
independent corroborating evidence; consumers choose and pin their input.
