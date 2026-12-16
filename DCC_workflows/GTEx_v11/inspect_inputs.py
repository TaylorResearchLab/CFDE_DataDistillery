#!/usr/bin/env python3
"""Inspect source archive without extracting or reading entire tissue tables."""
import argparse
import csv
import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path

def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def main():
    p = argparse.ArgumentParser()
    p.add_argument("source", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    archive = args.source / "GTEx_Analysis_v11_eQTL.tar"
    records = []
    with tarfile.open(archive, "r:*") as tar:
        for member in tar:
            if not member.isfile():
                continue
            rec = {"name": member.name, "size": member.size}
            if member.name.endswith((".txt.gz", ".tsv.gz")):
                with tar.extractfile(member) as f:
                    with gzip.GzipFile(fileobj=f) as gz:
                        with io.TextIOWrapper(gz, encoding="utf-8") as stream:
                            reader = csv.reader(stream, delimiter="\t")
                            rec["columns"] = next(reader, [])
                            rec["first_row"] = next(reader, [])
            elif member.name.endswith(".parquet"):
                rec["schema_status"] = "requires_parquet_metadata_inspection"
            records.append(rec)
    (args.output / "archive_inventory.json").write_text(json.dumps(records, indent=2)+"\n")
    with (args.output / "source_sha256.tsv").open("w") as out:
        out.write("filename\tbytes\tsha256\n")
        for f in sorted(args.source.iterdir()):
            if f.is_file() and not f.name.endswith(".part"):
                out.write(f"{f.name}\t{f.stat().st_size}\t{digest(f)}\n")
    pairs = [r for r in records if "signif_variant_gene_pairs" in r["name"] or "signif_pairs" in r["name"]]
    print("Archive members:", len(records))
    print("Significant pair tables:", len(pairs))
    for schema in sorted({tuple(r.get("columns", [])) for r in pairs}):
        print("Pair table columns:", schema)
    if not pairs:
        raise ValueError("No recognized significant pair tables; inspect inventory")
    for r in pairs[:2]:
        print(json.dumps(r, indent=2))
    print("Inventory:", args.output)

if __name__ == "__main__":
    main()
