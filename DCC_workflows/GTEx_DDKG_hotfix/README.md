# December DDKG hotfix: GTEXEQTL only

This rebuilds the two OWLNETS files consumed by the existing GTEXEQTL translator. It keeps the installed GENCODE 41 graph and does not edit Neo4j, the published JKG, or the v11 migration.

## Pin the release inputs first

1. Recover the production GTEXEQTL source bundle, producer commit, exact GTEx release, native p-value column, eligibility rules, and archived pre-JKG node/edge files. Archive their checksums. The public historical notebook used **v8 and pval_beta**; August 2025 UBKG release notes mention **v10**. Neither establishes the input to the December JKG package. Do not pick the source release from either document alone.
2. From the confirmed producer, export a TSV or gzipped TSV with one eligible, pre-deduplication record per association after the existing tissue and gene mapping stage. Do this **before** the variant+tissue code construction, row-position joins, or node/edge collapse. Land the row count independently from the producer. Retain source-release selection rules; do not silently switch the eligible set or re-derive HSCLO intervals. If the old p-value branches used inconsistent eligibility, document and approve one shared selection before the run.
3. Required columns: **variant_id** (GTEx GRCh38 underscore form), **gene_id** (exact versioned ENSG from the source), **tissue** (native underscore-delimited tissue slug), **gene_code**, **tissue_code**, **location_code** (verified release target codes), and the selected p-value field. Use the existing HGNC or Ensembl target, UBERON code and CHLO/HSCLO code; verify targets in the frozen release. Do not silently drop unmapped rows. The script deliberately stops for missing or unsupported coordinates/IDs; investigate rather than guessing or dropping affected rows.
4. Export a second TSV with **node_id, lowerbound, upperbound** for the release's PVALUEBINS inventory. Preserve exact published IDs (legacy SAB-space format or corresponding CURIE). Intervals are (lower, upper], with zero included in the first interval. Do not infer bounds by splitting on periods in a code. Confirm closure against the production bin definitions. Supply both SHA256 digests from the pinned manifest.

Pick the p-value field explicitly. For a compatibility hotfix, preserve the metric verified in the release. If it is **pval_beta**, document it as a gene-by-tissue permutation significance measure, not an association-level nominal p-value. For an intentionally changed per-association metric, use **pval_nominal**, regenerate the eligible bins if needed, and disclose the change in the release notes. The script never silently substitutes one metric for the other.

## Generate and test

Run from this directory with Python 3.11 or newer. Set the shell variables below to the actual build values first.

```bash
cd DCC_workflows/GTEx_DDKG_hotfix
python3 -m unittest -v &&
python3 -u rebuild_eqtl.py \
  --rows "$PINNED_ASSOCIATIONS" --rows-sha256 "$ASSOCIATIONS_SHA256" \
  --bins "$PINNED_BINS" --bins-sha256 "$BINS_SHA256" \
  --expected-rows "$VERIFIED_ROW_COUNT" \
  --gtex-release "$VERIFIED_GTEX_RELEASE" --p-column "$VERIFIED_P_COLUMN" \
  --out "$NEW_GTEXEQTL_STAGE"
```

Give the build sufficient local scratch for the disk-backed uniqueness check and release-sized outputs. A failed run leaves no published output directory. The success marker is BUILT_NOT_IMPORTED, not release approval. Save audit.json next to the release manifest, **outside** the translator input directory; give the translator only the two generated OWLNETS files.

Each association gets its own code with source gene version in the identifier. Preserve any old-to-new key mapping as a separate one-to-many table, not a graph equivalence cross-reference. Historical keys can refer to multiple genes and should not be exposed as unambiguous pointers.

## Integration and release checks

- Use a **clean isolated** staging path for the production [GTEXEQTL edge/node translator](https://github.com/x-atlas-consortia/ubkg-jkg-generation/blob/65a45a33f9b3a7e67b781a3515418ebd13a736b0/generation_framework/sources.json#L236-L242). Confirm the pinned translator version, the GTEXEQTL path in its active ini, and the selected node/edge filenames. Do not overwrite published or Globus source files during staging. Reuse the unchanged JKGEN components from the pinned release. The [package importer](https://github.com/x-atlas-consortia/ubkg-jkg-generation/blob/65a45a33f9b3a7e67b781a3515418ebd13a736b0/generation_framework/utilities/classes/sab_jkg_import.py#L71-L78) refuses to append an already-present SAB. Start from the saved checkpoint **before** GTEXEQTL plus the original later components, or reassemble from pristine inputs in the original order. Do not append to the published aggregate.
- At every stage verify one unique normalized GTEXEQTL identifier and one p_value edge per accepted source row. Verify unchanged gene, tissue, and genomic location mappings; each new association should resolve to exactly one of each. Reconcile dropped edges and counts before packaging. Check that existing shared bin terms resolve correctly, do not change another source's bins, and that no retired shared association key remains as an equivalence alias.
- Import the rebuilt package into a disposable graph via the [official build workflow](https://github.com/x-atlas-consortia/jkg-neo4j/blob/main/docs/BUILD_INSTRUCTIONS.md). Read back the source scalar and target bin for Ben's Testis discrepancy and a real same-variant, same-tissue, multi-gene case from the **confirmed** source release. Check inside/on-boundary values and same-bin/different-p examples, and compare all GTEXEQTL edges against the source manifest or a source-to-staging reconciliation. Verify non-GTEXEQTL components match the pinned release, accounting for documented shared-node changes if any.
- Publish a separately labeled December hotfix only after the clean import passes. Ship corrected JSON and regenerate the turnkey Neo4j distribution with checksums and notes on association identifier changes. Keep the previous release available and leave the v11/GENCODE 47 work on its own branch.

Historical references: [v8 producer notebook](https://github.com/TaylorResearchLab/CFDE_DataDistillery/blob/1ebdad7c3fb02e460f897a9e6e250dd1ecd29837/DCC_workflows/GTEx/GTEx_JS_polars.ipynb), [August 2025 v10 release note](https://github.com/x-atlas-consortia/ubkg-etl/blob/f395e70f4f472ee0c25a8fe11807a38de49a1c16/generation_framework/release%20notes/Data%20Distillery/Data%20Distillery%202025-08-15.txt), [GTEx methods](https://gtexportal.org/home/methods). Synthetic tests exercise the CLI; production inputs and the downloadable rebuild require release-builder access.
