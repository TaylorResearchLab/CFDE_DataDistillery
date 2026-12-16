#!/usr/bin/env python3
"""Inspect all significant pair Parquet schemas without bulk extraction."""
import argparse
import base64
import hashlib
import json
import tarfile
from pathlib import Path
from collections import defaultdict
import pyarrow.parquet as pq

def main():
    p = argparse.ArgumentParser()
    p.add_argument("workspace", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    archive = a.workspace / "source/GTEx_Analysis_v11_eQTL.tar"
    manifest = json.loads((a.workspace / "reference/source_objects.json").read_text())
    obj = next(o for o in manifest["objects"] if o["name"].rsplit("/",1)[-1] == archive.name)
    if archive.stat().st_size != int(obj["size"]):
        raise ValueError("Archive size mismatch")
    md5, sha = hashlib.md5(), hashlib.sha256()
    with archive.open("rb") as f:
        for chunk in iter(lambda: f.read(8*1024*1024), b""):
            md5.update(chunk)
            sha.update(chunk)
    observed_md5 = base64.b64encode(md5.digest()).decode()
    expected = obj.get("md5Hash")
    if expected and observed_md5 != expected:
        raise ValueError("Provider MD5 mismatch")
    a.output.mkdir(parents=True, exist_ok=False)
    rows, schemas, previews, other = [], defaultdict(list), {}, []
    # The released adult bulk cis-eQTL pair files use phenotype_id for the
    # versioned Ensembl gene ID, despite gene_id in the README column list.
    required = {"phenotype_id","variant_id","pval_nominal","pval_beta","slope","slope_se","af","pval_nominal_threshold"}
    with tarfile.open(archive, "r:") as tar:
        for m in tar:
            if not m.isfile():
                continue
            if not m.name.endswith(".signif_pairs.parquet"):
                other.append({"name":m.name,"size":m.size})
                continue
            tissue = Path(m.name).name.split(".v11.")[0]
            with tar.extractfile(m) as f:
                pf = pq.ParquetFile(f)
                schema = pf.schema_arrow
                fields = [(x.name,str(x.type)) for x in schema]
                missing = sorted(required-set(schema.names))
                rows.append({"tissue":tissue,"member":m.name,"rows":pf.metadata.num_rows,
                             "row_groups":pf.metadata.num_row_groups,"missing_required":missing})
                schemas[json.dumps(fields)].append(tissue)
                if len(previews)<2:
                    batch = next(pf.iter_batches(batch_size=3),None)
                    previews[tissue] = batch.to_pylist() if batch is not None else []
            print(tissue, rows[-1]["rows"], "missing:",missing,flush=True)
    report = {"pair_gene_id_column":"phenotype_id","archive_sha256":sha.hexdigest(),"provider_md5_expected":expected,
              "provider_md5_observed":observed_md5,"provider_md5_verified":bool(expected),
              "pair_tables":len(rows),"total_rows":sum(r["rows"] for r in rows),
              "schemas":[{"fields":json.loads(s),"tissues":t} for s,t in schemas.items()],
              "tables":rows,"other_members":other,"previews":previews}
    (a.output/"parquet_inventory.json").write_text(json.dumps(report,indent=2,default=str)+"\n")
    print("Pair tables:",len(rows))
    print("Total association rows:",report["total_rows"])
    print("Distinct schemas:",len(schemas))
    for s,t in schemas.items():
        print(len(t),"tables:",s)
    print("Other members:",len(other))
    print("Preview:",json.dumps(previews,indent=2,default=str))
    print("Provider MD5 verified:",bool(expected))
    if len(rows)!=50 or len({r["tissue"] for r in rows})!=len(rows) or any(r["missing_required"] for r in rows):
        raise ValueError("Unexpected tissue count, duplicate tissue or missing required columns; inspect report")

if __name__ == "__main__":
    main()
