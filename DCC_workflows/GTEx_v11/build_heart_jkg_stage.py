#!/usr/bin/env python3
"""Build an isolated JKG/readback fixture. This command never connects to Neo4j."""
import argparse
import hashlib
import json
from pathlib import Path

SAB = "GTEXEQTL.V11.PILOT"


def build(fixture):
    nodes, rels, expected = {}, [], []
    tissue, variant = fixture["tissue"], fixture["variant_id"]

    def concept(code, title, **props):
        cid = f"{SAB}:{code}"
        node = {"labels": ["Concept"], "properties": dict(id=cid, sab=SAB, pref_term=title, **props)}
        if cid in nodes and nodes[cid] != node:
            raise ValueError(f"Conflicting concept: {cid}")
        if cid not in nodes:
            nodes[cid] = node
            nodes["term", title] = {"labels": ["Term"], "properties": {"id": title}}
            rel(cid, "CODE", title, codeid=cid, tty="PT")
        return cid

    def rel(start, label, end, **props):
        rels.append({"start": {"properties": {"id": start}},
                     "end": {"properties": {"id": end}},
                     "label": label, "properties": {"sab": SAB, **props}})

    tc = concept(f"tissue.{tissue}", f"Pilot GTEx v11 tissue {tissue}")
    vc = concept(f"variant.{variant}", f"Pilot GTEx v11 variant {variant}")
    for row in sorted(fixture["expected"], key=lambda x: x["gene_id"]):
        gene = row["gene_id"]
        lo, hi, p = row["lower"], row["upper"], row["pval_nominal"]
        if not 0 <= lo < p <= hi <= 1:
            raise ValueError(f"Invalid nominal P-value bin for {gene}")
        key = [tissue, variant, gene]
        digest = hashlib.sha256(json.dumps(key, separators=(",", ":")).encode()).hexdigest()
        aid = concept("association." + digest, "Pilot GTEx v11 association " + " ".join(key))
        gc = concept("gene." + gene, f"Pilot GENCODE 47 gene {row['gene']} {gene}")
        bc = concept(f"bin.{lo}.{hi}", f"Pilot nominal P bin ({lo}, {hi}]")
        for obj in (gc, tc, vc):
            rel(aid, "located_in", obj)
        rel(aid, "p_value", bc, attribute="pval_nominal", value=p, lowerbound=lo, upperbound=hi)
        expected.append(dict(association=aid, gene=gc, tissue=tc, variant=vc, bin=bc,
                             p=p, lo=lo, hi=hi))
    if len(expected) != 5 or len({x["association"] for x in expected}) != 5:
        raise ValueError("Expected five unique variant, gene, tissue keys")
    source = {"labels": ["Source"], "properties": {"id": f"{SAB}:source", "sab": SAB,
              "name": "GTEx v11 staging fixture only"}}
    return {"nodes": [source, *nodes.values()], "rels": rels}, expected


def readback(expected):
    # JSON uses compatible string and numeric literals here; Cypher map keys are unquoted.
    rows = "[\n" + ",\n".join("  {" + ", ".join(
        f"{k}: {json.dumps(v)}" for k, v in row.items()) + "}" for row in expected) + "\n]"
    return """// READ ONLY. Run against the isolated JKG import.
WITH """ + rows + """ AS expected
UNWIND expected AS e
OPTIONAL MATCH (a:Concept {id:e.association})
WITH e, collect(a) AS aa
WITH e, aa, head(aa) AS a
OPTIONAL MATCH (a)-[:located_in {sab:'GTEXEQTL.V11.PILOT'}]->(n:Concept)
WITH e, aa, a, collect(n.id) AS anchors
OPTIONAL MATCH (a)-[r:p_value {sab:'GTEXEQTL.V11.PILOT'}]->(b:Concept)
WITH e, aa, anchors, collect(CASE WHEN r IS NOT NULL THEN
  {id:b.id, attribute:r.attribute, p:r.value, lo:r.lowerbound, hi:r.upperbound}
END) AS actual
WITH e, actual, coalesce(size(aa)=1 AND size(anchors)=3
  AND all(id IN [e.gene,e.tissue,e.variant] WHERE id IN anchors)
  AND size(actual)=1 AND actual[0].id=e.bin
  AND actual[0].attribute='pval_nominal'
  AND actual[0].p=e.p AND actual[0].lo=e.lo AND actual[0].hi=e.hi, false) AS pass
WITH collect({gene:e.gene, pass:pass, expected_p:e.p, observed:actual}) AS checks
OPTIONAL MATCH (other:Concept)
WHERE other.id STARTS WITH 'GTEXEQTL.V11.PILOT:association.'
WITH checks, count(other) AS associations
RETURN CASE WHEN associations=5 AND all(c IN checks WHERE c.pass) THEN 'PASS' ELSE 'FAIL' END AS status,
       associations, checks;
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="New directory for the staging files")
    parser.add_argument("--schema", type=Path, help="Local official JKG JSON Schema")
    args = parser.parse_args()
    fixture = json.loads((Path(__file__).parent / "fixtures/heart_eqtl_readback.json").read_text())
    graph, expected = build(fixture)
    reverse = dict(fixture, expected=list(reversed(fixture["expected"])))
    if build(reverse) != (graph, expected):
        raise RuntimeError("Output changed when fixture rows were reversed")
    if args.schema:
        from jsonschema import Draft202012Validator
        Draft202012Validator(json.loads(args.schema.read_text())).validate(graph)
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / "heart_gt_v11.jkg.json").write_text(json.dumps(graph, indent=2, allow_nan=False) + "\n")
    (args.out / "heart_gt_v11_readback.cypher").write_text(readback(expected))
    print(f"Built {len(graph['nodes'])} nodes and {len(graph['rels'])} relationships; row-order check passed.")
    print(f"Files: {args.out}")


if __name__ == "__main__":
    main()
