#!/usr/bin/env python3
"""Audit a multi-gene variant in GTEx v11 Heart Atrial Appendage (no graph writes)."""
import argparse
from bisect import bisect_left
import gzip
import json
import math
from pathlib import Path
import re
import tarfile

TISSUE = "Heart_Atrial_Appendage"
LEGACY_VARIANT = "chr17_8020543_A_G_b38"
PAIR_MEMBER = f"{TISSUE}.v11.eQTLs.signif_pairs.parquet"
GENE_ID = re.compile(r"ENSG[0-9]+\.[0-9]+(?:_PAR_Y)?\Z")
ATTR = re.compile(r'([A-Za-z0-9_]+)\s+"([^"]+)"')
# Pilot only: historical cut points plus a terminal bin to cover [0, 1].
UPPERS = (1e-12, 1e-11, 1e-10, 1e-9, 1e-8, 1e-7, 1e-6, 1e-5,
          1e-4, 1e-3, .005, .01, .02, .03, .04, .05, .06, 1.0)
COLUMNS = ["phenotype_id", "variant_id", "pval_nominal", "pval_beta",
           "pval_nominal_threshold", "slope", "slope_se", "af"]


def p_bin(p):
    if p is None or not math.isfinite(p) or not 0 <= p <= 1:
        raise ValueError(f"Invalid nominal p-value: {p!r}")
    i = bisect_left(UPPERS, p)
    return {"lower": UPPERS[i - 1] if i else 0.0, "upper": UPPERS[i],
            "lower_inclusive": i == 0, "upper_inclusive": True}


def map_genes(gtf, ids):
    hits = {}
    with gzip.open(gtf, "rt", encoding="utf-8") as stream:
        for line in stream:
            if line.startswith("#"):
                continue
            fields = line.rstrip("\n").split("\t", 8)
            if len(fields) != 9 or fields[2] != "gene":
                continue
            attrs = dict(ATTR.findall(fields[8]))
            gene_id = attrs.get("gene_id")
            if gene_id in ids:
                if gene_id in hits:
                    raise ValueError(f"Repeated gene ID in GTF: {gene_id}")
                hits[gene_id] = attrs.get("gene_name")
    if ids - hits.keys():
        raise ValueError(f"No exact GENCODE gene rows for: {sorted(ids - hits.keys())}")
    return hits


def choose_candidate(batches):
    legacy_ids, seen, fallback = set(), {}, None
    for batch in batches:
        genes, variants = (batch.column(batch.schema.get_field_index(field)).to_pylist()
                           for field in COLUMNS[:2])
        for gene, variant in zip(genes, variants):
            if variant == LEGACY_VARIANT:
                legacy_ids.add(gene)
            if fallback is None:
                first = seen.setdefault(variant, gene)
                if first != gene:
                    fallback = variant
                    seen.clear()
    return legacy_ids, fallback


def build_associations(rows, names):
    out, keys = [], set()
    for row in rows:
        gene = row["phenotype_id"]
        key = (TISSUE, row["variant_id"], gene)
        if key in keys:
            raise ValueError(f"Duplicate source association key {key}")
        keys.add(key)
        p = row["pval_nominal"]
        out.append({
            "association_key": key, "gene": names[gene], "pval_nominal": p,
            "pilot_nominal_p_bin": p_bin(p), "slope": row["slope"],
            "slope_se": row["slope_se"], "af": row["af"],
            "source_gene_tissue_statistics": {
                field: row[field] for field in ["pval_beta", "pval_nominal_threshold"]
            }
        })
    return sorted(out, key=lambda r: r["association_key"])


def main():
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("gencode47_gtf_gz", type=Path)
    parser.add_argument("output_json", type=Path)
    args = parser.parse_args()
    with tarfile.open(args.archive, "r:") as tar:
        members = [m for m in tar if m.isfile() and Path(m.name).name == PAIR_MEMBER]
        if len(members) != 1:
            raise ValueError(f"Expected one {PAIR_MEMBER}, found {len(members)}")
        with tar.extractfile(members[0]) as handle:
            parquet = pq.ParquetFile(handle)
            if missing := set(COLUMNS) - set(parquet.schema_arrow.names):
                raise ValueError(f"Missing required Parquet columns: {sorted(missing)}")
            legacy, fallback = choose_candidate(parquet.iter_batches(
                columns=COLUMNS[:2], batch_size=65536))
            candidate = LEGACY_VARIANT if len(legacy) >= 2 else fallback
            if candidate is None:
                raise ValueError("No variant associated with multiple distinct genes")
            rows = []
            for batch in parquet.iter_batches(columns=COLUMNS, batch_size=65536):
                variant_col = batch.column(batch.schema.get_field_index("variant_id"))
                rows.extend(batch.filter(pc.equal(variant_col, candidate)).to_pylist())
            tissue_rows = parquet.metadata.num_rows
    genes = {row["phenotype_id"] for row in rows}
    if len(genes) < 2 or any(not isinstance(g, str) or not GENE_ID.fullmatch(g) for g in genes):
        raise ValueError(f"Expected multiple versioned Ensembl genes, got {sorted(map(str, genes))}")
    legacy_names = map_genes(args.gencode47_gtf_gz, genes | legacy)
    record = {
        "tissue": TISSUE, "tissue_source_rows": tissue_rows,
        "legacy_variant": LEGACY_VARIANT,
        "legacy_variant_v11_gene_ids": sorted(legacy),
        "legacy_variant_v11_gene_names": [legacy_names[g] for g in sorted(legacy)],
        "selected_variant": candidate,
        "selection": "legacy_variant" if candidate == LEGACY_VARIANT else "first_multigene_variant_in_source_order",
        "source_records_preserved": len(rows),
        "distinct_genes": len(genes),
        "gtf_filename": args.gencode47_gtf_gz.name,
        "pair_table": members[0].name,
        "bin_convention": "Pilot only. Upper inclusive; lower exclusive except at zero.",
        "associations": build_associations(rows, legacy_names),
    }
    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    with args.output_json.open("x", encoding="utf-8") as out:
        json.dump(record, out, indent=2, allow_nan=False)
        out.write("\n")
    print(f"PASS: {candidate}; {len(genes)} genes; {len(rows)} separate records")
    print(f"Legacy variant v11 gene count: {len(legacy)}")
    print(f"Pilot: {args.output_json}")


if __name__ == "__main__":
    main()
