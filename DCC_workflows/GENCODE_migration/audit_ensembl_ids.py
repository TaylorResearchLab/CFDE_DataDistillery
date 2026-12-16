#!/usr/bin/env python3
"""Inventory all human Ensembl ID classes in local GENCODE v41 and v47 GTFs."""
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
import json
from pathlib import Path
import re

KINDS = {"gene_id": "ENSG", "transcript_id": "ENST",
         "exon_id": "ENSE", "protein_id": "ENSP"}
ATTR = re.compile(r'(?:^|;\s*)(gene_id|transcript_id|exon_id|protein_id)\s+"([^"]+)"')
IDENT = re.compile(r"(ENS[GTEP][0-9]{11})(?:\.([0-9]+))?(_PAR_Y)?")
CANON = {f"chr{i}" for i in range(1, 23)} | {"chrX", "chrY", "chrM"}
SCOPES = {1: "canonical", 2: "other", 3: "both"}


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(2**20), b""):
            h.update(block)
    return h.hexdigest()


def parse(path, release):
    headers, unknown = [], Counter()
    records = {k: {} for k in KINDS.values()}
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            if line.startswith("#"):
                headers.append(line.rstrip())
                continue
            cols = line.rstrip("\n").split("\t", 8)
            if len(cols) != 9:
                raise ValueError(f"Invalid GTF row {lineno} in {path.name}")
            scope = 1 if cols[0] in CANON else 2
            for attr, ident in ATTR.findall(cols[8]):
                kind = KINDS[attr]
                dest = records[kind]
                dest[ident] = dest.get(ident, 0) | scope
    if not any(re.search(rf"\bversion\s+{release}\b", h, re.I) for h in headers):
        raise ValueError(f"Release {release} header not found in {path.name}")
    indexed = {k: defaultdict(dict) for k in KINDS.values()}
    for kind, ids in records.items():
        for ident, scope in ids.items():
            m = IDENT.fullmatch(ident)
            if not m or not m[1].startswith(kind):
                unknown[kind, ident] = scope
                continue
            # Preserve PAR identity while separating the version.
            indexed[kind][m[1] + (m[3] or "")][ident] = SCOPES[scope]
    if not indexed["ENSG"] or not indexed["ENST"]:
        raise ValueError(f"No recognizable gene or transcript IDs in {path.name}")
    return indexed, unknown, headers


def output_tsv(path, header, rows):
    with path.open("x", newline="", encoding="utf-8") as out:
        w = csv.writer(out, delimiter="\t", lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def summarize(ids):
    canonical = sum(any(x in {"canonical", "both"} for x in v.values()) for v in ids.values())
    return {"stable": len(ids), "literal": sum(map(len, ids.values())),
            "canonical_stable": canonical, "other_only_stable": len(ids) - canonical,
            "par_y_stable": sum(x.endswith("_PAR_Y") for x in ids),
            "multi_literal_stable": sum(len(v) > 1 for v in ids.values())}


def legacy_par_collisions(ids):
    # Only real dotted strings are fed to the published splitter.
    # Undotted literals are reported but do not pass that loader's version parser.
    keys = defaultdict(set)
    for stable, variants in ids.items():
        for ident in variants:
            if "." in ident:
                keys[ident.split(".", 1)[0]].add(stable)
    return {base: sorted(stable) for base, stable in keys.items()
            if len(stable) > 1 and any(x.endswith("_PAR_Y") for x in stable)}


def compare(old, new, path):
    def rows():
        for stable in sorted(old.keys() | new.keys()):
            a, b = old.get(stable, {}), new.get(stable, {})
            status = ("added" if not a else "absent_in_47" if not b else
                      "literal_set_changed" if a.keys() != b.keys() else
                      "scope_changed" if a != b else "same")
            yield stable, status, json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True)
    output_tsv(path, ["stable_id", "status", "v41_literals_and_scope", "v47_literals_and_scope"], rows())
    shared = old.keys() & new.keys()
    return {"added": len(new.keys() - old.keys()), "absent_in_47": len(old.keys() - new.keys()),
            "shared": len(shared),
            "shared_literal_set_changes": sum(old[k].keys() != new[k].keys() for k in shared)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--v41", required=True, type=Path)
    p.add_argument("--v47", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    inputs, parsed, bad = {}, {}, {}
    for label, release, path in (("v41", 41, args.v41), ("v47", 47, args.v47)):
        parsed[label], bad[label], headers = parse(path, release)
        inputs[label] = {"name": path.name, "sha256": sha256(path), "headers": headers}
    summary = {"scope": "All GTF sequence regions; canonical chr1-22, chrX, chrY, chrM flagged separately",
               "units": "distinct GTF IDs, not feature rows or installed graph codes",
               "inputs": inputs, "id_types": {},
               "unrecognized_literal_counts": {v: len(x) for v, x in bad.items()}}
    collisions = []
    for kind in KINDS.values():
        a, b = (parsed[v][kind] for v in ("v41", "v47"))
        c = {v: legacy_par_collisions(x) for v, x in (("v41", a), ("v47", b))}
        summary["id_types"][kind] = dict(v41=summarize(a), v47=summarize(b),
                comparison=compare(a, b, args.out / f"{kind}_identity.tsv"),
                legacy_par_collision_keys={v: len(x) for v, x in c.items()})
        for v, groups in c.items():
            collisions.extend((v, kind, key, json.dumps(ids)) for key, ids in sorted(groups.items()))
    output_tsv(args.out / "par_legacy_collisions.tsv",
               ["release", "id_type", "legacy_key", "distinct_stable_ids"], collisions)
    output_tsv(args.out / "unrecognized_literals.tsv", ["release", "id_type", "literal", "scope"],
               ((v, k, i, SCOPES[s]) for v, x in bad.items() for (k, i), s in sorted(x.items())))
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print("ID type  v41 stable  v47 stable  v41 PAR_Y  v47 PAR_Y  legacy collision keys (41/47)")
    for k, d in summary["id_types"].items():
        a, b, c = d["v41"], d["v47"], d["legacy_par_collision_keys"]
        print(k, a["stable"], b["stable"], a["par_y_stable"], b["par_y_stable"], f"{c['v41']}/{c['v47']}")
    print("Unrecognized literals:", summary["unrecognized_literal_counts"])
    print(f"Audit: {args.out / 'summary.json'}")


if __name__ == "__main__":
    main()
