#!/usr/bin/env python3
"""Discover public v11 objects without guessing storage paths."""
import argparse
import json
from pathlib import Path
from urllib.parse import urlencode, quote
from urllib.request import urlopen

BUCKET = "adult-gtex"
NAMES = {
    "GTEx_Analysis_v11_eQTL.tar",
    "README_eQTL_v11.txt",
    "GTEx_Analysis_2025-08-22_v11_RNASeQCv2.4.3_gene_median_tpm.gct.gz",
    "gencode.v47.genes.gtf",
}

def list_objects(prefix):
    token = None
    while True:
        params = {"prefix": prefix, "fields": "nextPageToken,items(name,size,generation,md5Hash,crc32c)"}
        if token:
            params["pageToken"] = token
        with urlopen("https://storage.googleapis.com/storage/v1/b/" + BUCKET + "/o?" + urlencode(params), timeout=60) as response:
            data = json.load(response)
        yield from data.get("items", [])
        token = data.get("nextPageToken")
        if not token:
            break

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("output", type=Path)
    args = ap.parse_args()
    hits = {}
    for prefix in ("bulk-qtl/v11/", "bulk-gex/v11/", "bulk-gex/", "annotations/", "reference/"):
        for obj in list_objects(prefix):
            if obj["name"].rsplit("/", 1)[-1] in NAMES:
                obj["url"] = "https://storage.googleapis.com/" + BUCKET + "/" + quote(obj["name"], safe="/")
                hits[obj["name"]] = obj
    result = {"release": "v11", "bucket": BUCKET, "objects": sorted(hits.values(), key=lambda x: x["name"])}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    for obj in result["objects"]:
        print(obj["size"], obj["url"])
    missing = NAMES - {p.rsplit("/", 1)[-1] for p in hits}
    print("Unresolved filenames:", sorted(missing))

if __name__ == "__main__":
    main()
