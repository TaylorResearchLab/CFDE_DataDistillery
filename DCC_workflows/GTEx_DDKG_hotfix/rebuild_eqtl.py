#!/usr/bin/env python3
"""Rebuild the GTEXEQTL edge/node inputs from release-pinned association rows."""
import argparse
import csv
import gzip
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path

FIELDS = ("variant_id", "gene_id", "tissue", "gene_code", "tissue_code", "location_code")
NODE = "OWLNETS_node_metadata.txt"
EDGE = "OWLNETS_edgelist.txt"
NODE_FIELDS = ("node_id", "node_label", "node_definition", "node_synonyms",
               "node_dbxrefs", "value", "lowerbound", "upperbound", "unit")
GENE = re.compile(r"ENSG[0-9]{11}\.[0-9]+(?:_PAR_Y)?")
VARIANT = re.compile(r"chr(?:[1-9]|1[0-9]|2[0-2]|X|Y|M|MT)_[1-9][0-9]*_[ACGTN]+_[ACGTN]+_b38")
TISSUE = re.compile(r"[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*")
TARGETS = (
    re.compile(r"(?:HGNC[: ][0-9]+|ENSEMBL[: ]ENSG[0-9]{11}(?:\.[0-9]+)?(?:_PAR_Y)?)"),
    re.compile(r"UBERON[: _][0-9]+"),
    re.compile(r"(?:HSCLO|CHLO)[: ][A-Za-z0-9_.:-]+"),
)
BIN_CODE = re.compile(r"PVALUEBINS[: ][0-9.eE+-]+")
SHA = re.compile(r"[0-9a-f]{64}")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def input_rows(path, required):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t", strict=True)
        fields = reader.fieldnames or []
        if len(fields) != len(set(fields)) or not set(required) <= set(fields):
            raise ValueError(f"{path}: missing required columns or duplicate header: {required}")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"{path}:{reader.line_num}: ragged TSV row")
            yield reader.line_num, row


def probability(value):
    try:
        p = Decimal(value)
    except InvalidOperation as e:
        raise ValueError(f"invalid probability {value!r}") from e
    if not p.is_finite() or not 0 <= p <= 1:
        raise ValueError(f"invalid probability {value!r}")
    return p


def load_bins(path):
    rows = []
    codes = set()
    for line, row in input_rows(path, ("node_id", "lowerbound", "upperbound")):
        code = row["node_id"]
        lo, hi = probability(row["lowerbound"]), probability(row["upperbound"])
        if code in codes or not BIN_CODE.fullmatch(code) or lo >= hi:
            raise ValueError(f"{path}:{line}: invalid or duplicate bin")
        codes.add(code)
        rows.append((lo, hi, code, row["lowerbound"], row["upperbound"]))
    rows.sort()
    if not rows or rows[0][0] != 0 or any(a[1] != b[0] for a, b in zip(rows, rows[1:])):
        raise ValueError("bins must be contiguous and start at zero")
    return rows


def build(args, parser):
    if args.out.exists():
        parser.error(f"output exists: {args.out}")
    if args.rows.resolve() == args.bins.resolve():
        parser.error("rows and bin files must differ")
    hashes = {}
    for name in ("rows", "bins"):
        expected = getattr(args, name + "_sha256")
        actual = digest(getattr(args, name))
        if not SHA.fullmatch(expected) or actual != expected:
            raise ValueError(f"{name} SHA256 mismatch: {actual}")
        hashes[name] = actual
    bins = load_bins(args.bins)
    from bisect import bisect_left
    upper = [b[1] for b in bins]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.out.parent, prefix=".gtexeqtl-hotfix-") as work:
        work = Path(work)
        stage = work / "artifact"
        stage.mkdir()
        counts = Counter()
        by_tissue = Counter()
        with sqlite3.connect(work / "seen.sqlite") as db, \
                (stage / NODE).open("w", encoding="utf-8", newline="") as nf, \
                (stage / EDGE).open("w", encoding="utf-8", newline="") as ef:
            db.execute("CREATE TABLE seen (id TEXT PRIMARY KEY) WITHOUT ROWID")
            nw = csv.writer(nf, delimiter="\t", lineterminator="\n")
            ew = csv.writer(ef, delimiter="\t", lineterminator="\n")
            nw.writerow(NODE_FIELDS)
            ew.writerow(("subject", "predicate", "object"))
            for lo, hi, code, lo_text, hi_text in bins:
                nw.writerow((code, "", "", "", "", "", lo_text, hi_text, ""))
            for line, row in input_rows(args.rows, (*FIELDS, args.p_column)):
                variant, gene, tissue, *targets = (row[k] for k in FIELDS)
                if not (VARIANT.fullmatch(variant) and GENE.fullmatch(gene)
                        and TISSUE.fullmatch(tissue)):
                    raise ValueError(f"row {line}: malformed variant, versioned gene, or tissue")
                if any(not fmt.fullmatch(val) for fmt, val in zip(TARGETS, targets)):
                    raise ValueError(f"row {line}: missing or malformed gene/tissue/location code")
                if targets[0].startswith("ENSEMBL"):
                    target_gene = re.split(r"[: ]", targets[0], maxsplit=1)[1]
                    if target_gene not in {gene, re.sub(r"\.[0-9]+", "", gene)}:
                        raise ValueError(f"row {line}: Ensembl target is not the source gene")
                key = f"GTEXEQTL eQTL.{variant.replace('_', '.')}.{tissue.replace('_', '.')}.{gene.replace('_', '.')}"
                try:
                    db.execute("INSERT INTO seen VALUES (?)", (key,))
                except sqlite3.IntegrityError as e:
                    raise ValueError(f"row {line}: duplicate source association {key}") from e
                ptext = row[args.p_column]
                ip = bisect_left(upper, probability(ptext))
                if ip == len(bins):
                    raise ValueError(f"row {line}: probability exceeds approved bin range")
                lo, hi, code, lo_text, hi_text = bins[ip]
                nw.writerow((key, "", "", "", "", ptext, "", "", ""))
                for target in targets:
                    ew.writerow((key, "located in", target))
                ew.writerow((key, "p_value", code))
                counts[code] += 1
                by_tissue[tissue] += 1
                if line % 100000 == 0:
                    db.commit()
        total = sum(counts.values())
        if total != args.expected_rows:
            raise ValueError(f"expected {args.expected_rows} source associations, got {total}")
        for name, expected in hashes.items():
            if digest(getattr(args, name)) != expected:
                raise ValueError(f"{name} changed during build")
        audit = {
            "status": "BUILT_NOT_IMPORTED",
            "gtex_release": args.gtex_release,
            "gencode_release": "41",
            "p_column": args.p_column,
            "bin_rule": "right closed; zero included in first bin",
            "source_rows": total, "association_nodes": total, "bin_nodes": len(bins),
            "edge_rows": 4 * total, "by_tissue": by_tissue, "by_bin": counts,
            "source_sha256": hashes, "outputs_sha256": {
                filename: digest(stage / filename) for filename in (NODE, EDGE)
            },
        }
        (stage / "audit.json").write_text(json.dumps(audit, indent=2, sort_keys=True) + "\n",
                                          encoding="utf-8")
        if args.out.exists():
            raise ValueError(f"output appeared during build: {args.out}")
        os.rename(stage, args.out)
    print(f"BUILT_NOT_IMPORTED: {total:,} associations; audit: {args.out / 'audit.json'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=Path, required=True)
    parser.add_argument("--bins", type=Path, required=True)
    parser.add_argument("--rows-sha256", required=True)
    parser.add_argument("--bins-sha256", required=True)
    parser.add_argument("--expected-rows", type=int, required=True)
    parser.add_argument("--gtex-release", choices=("v8", "v10"), required=True)
    parser.add_argument("--p-column", choices=("pval_nominal", "pval_beta"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.expected_rows < 1:
        parser.error("--expected-rows must be positive")
    try:
        build(args, parser)
    except (ValueError, OSError, csv.Error) as e:
        parser.exit(1, f"FAIL: {e}\n")


if __name__ == "__main__":
    main()
