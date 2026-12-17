#!/usr/bin/env python3
"""Inventory GTEx v10 significant pairs without extracting the archive."""
import argparse
from collections import Counter
from contextlib import closing
import csv
import gzip
import json
import os
from pathlib import Path
import re
import tarfile
import tempfile

MEMBER = re.compile(r"GTEx_Analysis_v10_eQTL_updated/([A-Za-z0-9_]+)\.v10\.eQTLs\.signif_pairs\.parquet")
GENE = re.compile(r"(ENSG[0-9]{11})\.[0-9]+(_PAR_Y)?")


def stable(gene):
    match = GENE.fullmatch(gene) if isinstance(gene, str) else None
    if not match:
        raise ValueError(f"Malformed GTEx gene_id: {gene!r}")
    return match[1] + (match[2] or "")


def partition_members(tar, expected_tissues=50):
    members = {}
    for item in tar:
        m = MEMBER.fullmatch(item.name)
        if not m:
            continue
        if not item.isfile() or m[1] in members:
            raise ValueError(f"Invalid or duplicate member: {item.name}")
        members[m[1]] = item
    if len(members) != expected_tissues:
        raise ValueError(f"Found {len(members)} significant-pair tissues; expected {expected_tissues}")
    return members


def catalog(archive, out, expected_tissues=50):
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    if out.exists():
        raise FileExistsError(out)
    original = archive.stat()
    out.parent.mkdir(parents=True, exist_ok=True)
    tissues, distinct_genes = {}, set()
    with tempfile.TemporaryDirectory(prefix=".coverage-", dir=out.parent) as work:
        stage = Path(work) / "report"
        stage.mkdir()
        with tarfile.open(archive, "r:") as tar, gzip.open(
            stage / "gene_counts_by_tissue.tsv.gz", "wt", encoding="utf-8", newline=""
        ) as file:
            writer = csv.writer(file, delimiter="\t", lineterminator="\n")
            writer.writerow(("tissue", "source_gene_id", "candidate_jkg_code", "rows"))
            members = partition_members(tar, expected_tissues)
            for tissue, item in sorted(members.items(), key=lambda pair: pair[1].offset_data):
                counts = Counter()
                with tar.extractfile(item) as source, closing(pq.ParquetFile(source)) as pf:
                    required = {"variant_id", "gene_id", "pval_nominal"}
                    if not required <= set(pf.schema_arrow.names):
                        raise ValueError(f"{tissue}: missing required fields {required - set(pf.schema_arrow.names)}")
                    expected = pf.metadata.num_rows
                    for batch in pf.iter_batches(batch_size=262144, columns=["gene_id"], use_threads=False):
                        for row in pc.value_counts(batch.column(0)).to_pylist():
                            counts[row["values"]] += row["counts"]
                n = sum(counts.values())
                if not n or n != expected:
                    raise ValueError(f"{tissue}: read {n} rows; expected {expected}")
                keys = {stable(g): g for g in counts}
                if len(keys) != len(counts):
                    raise ValueError(f"{tissue}: multiple versioned source IDs share a stable ID")
                distinct_genes.update(counts)
                writer.writerows((tissue, g, "ENSEMBL:" + k, counts[g]) for k, g in sorted(keys.items()))
                tissues[tissue] = {"rows": n, "source_genes": len(counts), "archive_member": item.name,
                                   "parquet_bytes": item.size}
                print(f"{tissue}: {n:,} rows; {len(counts):,} genes", flush=True)
        final_stat = archive.stat()
        if (original.st_dev, original.st_ino, original.st_size, original.st_mtime_ns) != (
            final_stat.st_dev, final_stat.st_ino, final_stat.st_size, final_stat.st_mtime_ns
        ):
            raise ValueError("Archive changed while being read")
        total = sum(t["rows"] for t in tissues.values())
        (stage / "coverage.json").write_text(json.dumps({
            "status": "SOURCE_INVENTORY_COMPLETE",
            "scope": "All source significant pairs; destination mappings and p-values not validated here",
            "archive": str(archive), "archive_bytes": original.st_size,
            "tissue_count": len(tissues), "total_rows": total,
            "distinct_versioned_source_genes": len(distinct_genes),
            "tissues": tissues,
        }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        if out.exists():
            raise FileExistsError(out)
        os.rename(stage, out)
    print(f"SOURCE_INVENTORY_COMPLETE: {len(tissues)} tissues, {total:,} rows; {out / 'coverage.json'}", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archive", required=True, type=Path, help="Existing uncompressed official v10 .tar")
    p.add_argument("--out", required=True, type=Path, help="New report directory on project storage")
    a = p.parse_args()
    catalog(a.archive, a.out)


if __name__ == "__main__":
    main()
