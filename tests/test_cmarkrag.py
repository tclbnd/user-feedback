import unittest
from pathlib import Path
from cmarkrag import chunk_markdown

ROOT = Path(__file__).resolve().parent.parent


class BasicChunkerTests(unittest.TestCase):
    def test_basic_ascii_notes_fixture(self):
        raw = (ROOT / "fixtures" / "basic_notes.md").read_bytes()
        rep = chunk_markdown(raw, max_bytes=256)
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["heading_count"], 2)
        self.assertEqual(rep["chunks"][0]["heading_path"], ["Overview"])
        for ch in rep["chunks"]:
            self.assertEqual(raw[ch["byte_start"] : ch["byte_end"]].decode("utf-8"), ch["text"])

    def test_simple_table_cells(self):
        raw = b"# Spec\n\n| key | val |\n| --- | --- |\n| alpha | 1 |\n"
        rep = chunk_markdown(raw, max_bytes=256)
        tbl = [b for b in rep["blocks"] if b["type"] == "table"][0]["table"]
        self.assertEqual(tbl["headers"], ["key", "val"])
        self.assertEqual(tbl["rows"], [["alpha", "1"]])


if __name__ == "__main__":
    unittest.main()
