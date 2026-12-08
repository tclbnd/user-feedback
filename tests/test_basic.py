import json, subprocess, tempfile, unittest
from pathlib import Path


class BasicPackIdxTest(unittest.TestCase):
    def _build_scan(self, pairs, qkey=None):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "in.tsv").write_text("\n".join(f"{k}\t{v}" for k, v in pairs) + "\n", encoding="utf-8")
            r1 = subprocess.run(["./packidx", "build", str(d / "in.tsv"), str(d / "out.idx3")], capture_output=True, text=True)
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            cmd = ["./packidx", "scan", str(d / "out.idx3")]
            if qkey is not None:
                cmd += ["--get", qkey]
            r2 = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            return json.loads(r2.stdout)

    def test_basic_scan(self):
        j = self._build_scan([("a/1", "v1"), ("a/2", "v2"), ("b/1", "v3")])
        self.assertTrue(j["ok"])
        self.assertEqual(j["keys"], 3)

    def test_point_lookup_hit(self):
        j = self._build_scan([("k001", "alpha"), ("k002", "beta"), ("k003", "gamma")], qkey="k002")
        self.assertTrue(j["found"])
        self.assertEqual(j["value"], "beta")

    def test_point_lookup_miss(self):
        j = self._build_scan([("k001", "alpha"), ("k003", "gamma")], qkey="k002")
        self.assertFalse(j["found"])

    def test_multi_block_build(self):
        pairs = [(f"row/{i:05d}", "x" * 100) for i in range(400)]
        j = self._build_scan(pairs)
        self.assertGreaterEqual(j["blocks"], 2)
        self.assertEqual(j["keys"], 400)

    def test_bad_magic(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.idx3"
            p.write_bytes(b"NOPE0000")
            r = subprocess.run(["./packidx", "scan", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(json.loads(r.stdout)["error"], "BAD_MAGIC")


if __name__ == "__main__":
    unittest.main()
