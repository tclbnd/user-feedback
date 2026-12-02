import unittest
from pathlib import Path
from onnxgraph import audit_model

ROOT = Path(__file__).resolve().parents[1]


class TestOnnxGraphBasic(unittest.TestCase):
    def test_basic_linear_model(self):
        rep = audit_model(ROOT / "fixtures" / "basic_linear.onnx")
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["ir_version"], 8)
        self.assertEqual(rep["graph_name"], "basic_linear")
        self.assertEqual(rep["node_count"], 2)
        self.assertEqual([x["name"] for x in rep["initializers"]], ["W", "B"])

    def test_truncated_binary_raises(self):
        bad = ROOT / "fixtures" / "_tmp_bad.onnx"
        bad.write_bytes(b"\x08\x08\x3a\x7f")
        try:
            with self.assertRaises(Exception):
                audit_model(bad)
        finally:
            bad.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
