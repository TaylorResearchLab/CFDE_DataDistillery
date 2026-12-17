#!/usr/bin/env python3
"""Reconcile staged GTEx target codes with a read-only Isaac JKG export."""
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import json
import os
from pathlib import Path
import subprocess

QUERY = """
CALL {
  MATCH (c:Concept)-[r:CODE]->(:Term)
  WHERE r.codeid STARTS WITH 'ENSEMBL:ENSG'
  RETURN 'gene' AS role, r.codeid AS code, c.id AS concept_id, r.sab AS source
  UNION ALL
  MATCH (c:Concept)-[r:CODE]->(:Term)
  WHERE r.codeid STARTS WITH 'UBERON:'
  RETURN 'tissue' AS role, r.codeid AS code, c.id AS concept_id, r.sab AS source
  UNION ALL
  MATCH (:Concept)-[h:above_1kbp_band]->(c:Concept)-[r:CODE]->(:Term)
  WHERE h.sab = 'HSCLO' AND r.codeid STARTS WITH 'HSCLO:'
  RETURN 'location' AS role, r.codeid AS code, c.id AS concept_id, r.sab AS source
}
RETURN role, code, concept_id, source;
"""
AUTHORITATIVE = {"gene": "GENCODE", "tissue": "UBERON", "location": "HSCLO"}
PREFIXES = {"gene": "ENSEMBL:ENSG", "tissue": "UBERON:", "location": "HSCLO:"}


def read_targets(path):
    wanted = {}
    with Path(path).open(encoding="utf-8", newline="") as f:
        rows = csv.DictReader(f, delimiter="\t")
        if rows.fieldnames != ["role", "code"]:
            raise ValueError("Expected target_codes.tsv with role and code columns")
        for row in rows:
            role, original = row["role"], row["code"]
            if role not in PREFIXES or not original:
                raise ValueError(f"Unexpected target: {row!r}")
            code = original.replace(" ", ":", 1)
            key = (role, code)
            if not code.startswith(PREFIXES[role]) or key in wanted:
                raise ValueError(f"Invalid or duplicate normalized target: {key!r}")
            wanted[key] = original
    if set(r for r, _ in wanted) != AUTHORITATIVE.keys():
        raise ValueError("Target file must include all three roles")
    return wanted


def reconcile(wanted, lines):
    counts = Counter()
    hits = {}
    rows = csv.reader(lines, skipinitialspace=True, strict=True)
    if next(rows, None) != ["role", "code", "concept_id", "source"]:
        raise ValueError("Unexpected cypher-shell header; confirm the Isaac database and CLI")
    for role, code, concept, source in rows:
        counts[role] += 1
        key = (role, code)
        if key not in wanted:
            continue
        if not concept or concept == "NULL":
            raise ValueError(f"Concept without identifier for {key!r}")
        old, ambiguous, authority = hits.get(key, (concept, False, False))
        hits[key] = (old, ambiguous or old != concept, authority or source == AUTHORITATIVE[role])
    if set(counts) != AUTHORITATIVE.keys():
        raise ValueError(f"Isaac export did not contain all three scopes: {dict(counts)}")
    return hits, counts


def report(wanted, hits, export_counts, out, address, database):
    outcomes = defaultdict(Counter)
    examples = defaultdict(list)
    def results():
        for key, original in wanted.items():
            concept, ambiguous, authority = hits.get(key, ("", False, False))
            state = ("missing" if not concept else "ambiguous" if ambiguous else
                     "no_authoritative_code" if not authority else "matched")
            role, code = key
            outcomes[role][state] += 1
            ek = f"{role}.{state}"
            if state != "matched" and len(examples[ek]) < 8:
                examples[ek].append(code)
            yield role, original, code, concept if not ambiguous else "", state

    with gzip.open(out/"target_resolution.tsv.gz","wt",encoding="utf-8",newline="") as stream:
        writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
        writer.writerow(("role","owlnets_code","jkg_code","concept_id","status"))
        writer.writerows(results())
    fail = any(state != "matched" for ctr in outcomes.values() for state in ctr)
    result = {"status":"REVIEW_REQUIRED" if fail else "PASS_INSTALLED_ENDPOINTS",
              "address":address,"database":database,"target_count":len(wanted),
              "export_rows_by_role":dict(export_counts),
              "target_outcomes":{r:dict(c) for r,c in outcomes.items()}, "examples":dict(examples),
              "scope":"Installed JKG readback; repeat against the exact pre-GTEXEQTL checkpoint before distribution."}
    text = json.dumps(result,indent=2,sort_keys=True)+"\n"
    (out/"endpoint_audit.json").write_text(text,encoding="utf-8")
    print(text,end="")
    return 2 if fail else 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--targets",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True,help="Fresh output directory on project storage")
    p.add_argument("--address",default="bolt://localhost:7574")
    p.add_argument("--database",default="neo4j")
    a = p.parse_args()
    if a.out.exists():
        raise FileExistsError(a.out)
    if not all(os.environ.get(k) for k in ("NEO4J_USERNAME", "NEO4J_PASSWORD")):
        raise SystemExit("Set NEO4J_USERNAME and NEO4J_PASSWORD in this SSH session first.")
    wanted = read_targets(a.targets)
    print(f"Checking {len(wanted):,} target codes in one read-only JKG export", flush=True)
    cmd = ["cypher-shell","-a",a.address,"-d",a.database,"--format","plain",QUERY]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True, encoding="utf-8") as child:
        try:
            hits, counts = reconcile(wanted, child.stdout)
        except BaseException:
            child.terminate()
            raise
        code = child.wait()
        if code:
            raise SystemExit(f"cypher-shell exited with status {code}; no report published.")
    a.out.mkdir()
    return report(wanted,hits,counts,a.out,a.address,a.database)


if __name__ == "__main__":
    raise SystemExit(main())
