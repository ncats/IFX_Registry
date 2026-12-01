# UniChem bulk mapping comparison for DRUGS

## Question

Can UniChem's small whole-source mapping files replace the per-InChIKey API capture, or do we need the large table dumps to reproduce the InChIKey-to-cross-reference relation?

## Inputs examined

- Jessica's 2026-10-26 `unichem_inchikey_mappings.jsonl.gz`: 5,000 keys and 22,845 mappings in the five source families used by `UniChemTransformer` (ChEMBL, ChEBI, PubChem, DrugCentral, FDA SRS).
- The ten pairwise files among UniChem source IDs 1, 7, 14, 22, and 34, downloaded 2026-11-13 from the [wholeSourceMapping directory](http://ftp.ebi.ac.uk/pub/databases/chembl/UniChem/data/wholeSourceMapping/). Their `Last-Modified` values are all 2026-11-07; total compressed size is 26,871,526 bytes.
- Independent source ID/InChIKey anchors from pinned ChEBI 256, ChEMBL 37 clinical export, DrugCentral 56, GSRS 2026-08-06, and the saved PubChem property capture. Every one of the 5,000 test keys had a ChEMBL 37 clinical export anchor. The PubChem capture is the old 2026-10-26 capture because the replacement Registry projection was still building.
- The live [UniChem table dumps](http://ftp.ebi.ac.uk/pub/databases/chembl/UniChem/data/table_dumps/) as of 2026-11-13. The headers are `UCI,STANDARDINCHI,STANDARDINCHIKEY` for `structure.tsv.gz`; `UCI,SRC_ID,SRC_COMPOUND_ID,ASSIGMENT` for `reference.tsv.gz` (upstream spelling); and `SRC_ID,NAME,NAME_LONG,DESCRIPTION` for `source.tsv.gz`. UniChem [defines assignment `1` as current and `0` as obsolete](https://chembl.gitbook.io/unichem/definitions/what-is-an-assignment).

## Pairwise result

The ten pairwise files contain source-ID pairs but no InChIKey. Starting from the independent anchors, following all matching pairwise links, and counting only IDs present in a pairwise file produced:

| Comparison with 2026-10-26 API capture | Result |
| --- | ---: |
| Keys with identical preferred-source ID sets | 4,988 / 5,000 |
| Keys missing a captured ID | 3 (one ChEMBL-only ID each) |
| Keys with additional IDs | 9 (24 additional ID instances) |
| Captured preferred-source IDs recovered | 22,842 / 22,845 |

The three missing keys have no pairwise link to another preferred source, so whole-source mapping files cannot express their single-source UniChem assignments. The nine extra-key cases need separate interpretation because the API capture and weekly mapping files are from different dates. Live API checks on all twelve mismatched keys found three of the additional-key cases reflected in today's API; the other six had IDs absent from today's InChIKey result.

One of the latter is a concrete structural mismatch. Pinned `drugcentral_structures.smiles.tsv` assigns DrugCentral ID `197` (amphotericin B) to `APKFDSVGJQXUKY-INPOYWNPSA-N`. The UniChem 2026-11-07 pairwise file links ID `197` to `CHEMBL4785395`. Live UniChem API lookups on 2026-11-13 returned UCI `436219` for `APKFDSVGJQXUKY-INPOYWNPSA-N` (ChEMBL `CHEMBL267345`, ChEBI `CHEBI:2682`, FDA SRS `7XU7A7DROE`, and PubChem IDs, with no DrugCentral `197`) and UCI `78957048` for `APKFDSVGJQXUKY-ZNVUZQDLSA-N` (only ChEMBL `CHEMBL4785395` and DrugCentral `197` among the preferred sources). A separate live source-ID lookup for DrugCentral `197` returned UCI `78957048`. Joining the pairwise IDs to the pinned DrugCentral key would therefore add the wrong stereochemical form to that key. The pairwise file has no InChIKey column with which to reject this mismatch.

The 5,000-key sample is unusually well connected. Under the current local ChEBI selection rules, the pinned ChEBI ontology yields 186,433 distinct InChIKeys, of which 8,100 have no pair to any of the other four preferred UniChem sources. A live API check on one such key, `AAHYMNJLDQLIQL-CZPFNQSZSA-N`, returned a ChEBI-only assignment. Pairwise files cannot represent those rows.

## Uncapped pinned candidate set

Using the exact inputs selected by `pubchem:drug_cid_molecular_info:deps-1581a945682a` and its CID-set lineage, the Registry extractor produced 293,152 distinct candidate InChIKeys. The per-source distinct counts were ChEBI 186,433; ChEMBL 12,785; IUPHAR 10,737; DrugCentral 4,380; GSRS 105,903; and PubChem 132,199. The pinned GSRS 2026-08-06 `structure.hash` values passed the same 2,000-molfile and stereo-control full-key proof used by the DRUGS harmonizer. PubChem's derived TSV has 132,297 rows, all with an InChIKey. The key set is intentionally a union, so its total is less than the sum of source counts. The SHA-256 of lexicographically sorted keys, one key and newline per row, is `659dc5d9b8d6cce345c819f9178cfe04b7ff350e868e611707ff156dc0226876`. This checks candidate selection, not the full UniChem table join or final mapping parity, which awaits raw registration.

## Conclusion for the Registry design

The pairwise files are useful for cross-reference candidate discovery, but they are not a complete or safe substitute for an InChIKey lookup. The full table dumps have the fields needed for Jessica's current transformer: join `structure` to `reference` on UCI, keep `ASSIGMENT=1`, and join source names by `SRC_ID`. The current transformer does not consume the API's per-mapping URLs, so their absence from the dumps is not a loss in the cleaned output.

The compressed table dumps are large: `structure.tsv.gz` was 13,550,377,676 bytes, `reference.tsv.gz` 1,499,775,957 bytes, and `source.tsv.gz` 2,901 bytes at the 2026-11-07 publication. The chosen Registry design pins all three original compressed tables as one immutable source snapshot and builds a compact, uncapped DRUGS projection from exact UniChem, ChEBI, ChEMBL, IUPHAR, DrugCentral, GSRS, and PubChem pins. The source version combines HTTPS `Last-Modified`, `Content-Length`, and `ETag` evidence for all three files; registration downloads large files through verified HTTPS ranges and rechecks that evidence after download. The projection emits the JSONL and source lookup files consumed by Jessica's current UniChem transformer. Registration and the full-data comparison remain to be done after the source download; the unit fixtures alone do not establish parity with the older 5,000-key API capture.
