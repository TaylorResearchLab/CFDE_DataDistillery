#!/usr/bin/env python3
"""Run end-to-end tests through the CLI without connecting to Neo4j."""
import csv
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ENTRY = Path(__file__).with_name("rebuild_eqtl.py")
HEADER = "variant_id\tgene_id\ttissue\tgene_code\ttissue_code\tlocation_code\tpval_nominal\tpval_beta\n"
A = "chr17_6681545_G_A_b38\tENSG00000141510.18\tTestis\tHGNC 11998\tUBERON 0000473\tCHLO chr17.6681001-6682000\t0.00243228\t0.00024\n"
B = "chr17_6681545_G_A_b38\tENSG00000179477.10\tTestis\tHGNC 432\tUBERON 0000473\tCHLO chr17.6681001-6682000\t1e-4\t0.00243228\n"
BINS = ("node_id\tlowerbound\tupperbound\nPVALUEBINS 0.0.0001\t0\t0.0001\n"
        "PVALUEBINS 0.0001.0.001\t0.0001\t0.001\nPVALUEBINS 0.001.0.005\t0.001\t0.005\n")


class Build(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.rows = self.base / "rows.tsv"
        self.bins = self.base / "bins.tsv"
        self.out = self.base / "out"
        self.bins.write_text(BINS)

    def run_build(self, rows, p="pval_nominal", count=2, rowhash=None):
        self.rows.write_text(HEADER + rows)
        sha = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
        return subprocess.run([sys.executable, str(ENTRY),
                               "--rows", str(self.rows), "--bins", str(self.bins),
                               "--rows-sha256", rowhash or sha(self.rows),
                               "--bins-sha256", sha(self.bins), "--expected-rows", str(count),
                               "--gtex-release", "v10", "--p-column", p,
                               "--out", str(self.out)], capture_output=True, text=True)

    def read(self, filename):
        with (self.out / filename).open(newline="") as f:
            return list(csv.DictReader(f, delimiter="\t"))

    def test_order_and_same_variant_two_genes(self):
        for rows in (A + B, B + A):
            if self.out.exists():
                self.out.rename(self.base / "first")
            result = self.run_build(rows)
            self.assertEqual(result.returncode, 0, result.stderr)
            edges = self.read("OWLNETS_edgelist.txt")
            self.assertEqual(len(edges), 8)
            bins = {r["subject"].split(".")[-2]: r["object"] for r in edges if r["predicate"] == "p_value"}
            self.assertEqual(bins, {"ENSG00000141510": "PVALUEBINS 0.001.0.005",
                                    "ENSG00000179477": "PVALUEBINS 0.0.0001"})
            values = {r["node_id"].split(".")[-2]: r["value"]
                      for r in self.read("OWLNETS_node_metadata.txt") if r["value"]}
            self.assertEqual(values, {"ENSG00000141510": "0.00243228", "ENSG00000179477": "1e-4"})
            audit = json.loads((self.out / "audit.json").read_text())
            self.assertEqual(audit["source_rows"], 2)

    def test_preserves_beta_if_requested(self):
        result = self.run_build(A + B, p="pval_beta")
        self.assertEqual(result.returncode, 0, result.stderr)
        p_edge = next(r for r in self.read("OWLNETS_edgelist.txt") if r["predicate"] == "p_value")
        self.assertEqual(p_edge["object"], "PVALUEBINS 0.0001.0.001")

    def test_duplicate_count_hash_and_range_fail_without_output(self):
        for rows, opts, msg in (
            (A + A, {}, "duplicate"),
            (A, {}, "expected 2"),
            (A + B, {"rowhash": "0" * 64}, "SHA256 mismatch"),
            (A.replace("0.00243228", "0.1") + B, {}, "exceeds"),
            (A.replace("0.00243228", "NaN") + B, {}, "invalid probability"),
            (A.replace("CHLO chr17.6681001-6682000", "") + B, {}, "location code"),
        ):
            with self.subTest(msg=msg):
                result = self.run_build(rows, **opts)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(msg, result.stderr)
                self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
