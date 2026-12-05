import unittest
from treechunk import chunk_document


class BasicTreeChunkTest(unittest.TestCase):
    def test_single_section(self):
        md = "# Intro\nHello RAG world.\n"
        res = chunk_document(md)
        self.assertEqual(len(res["parents"]), 1)
        self.assertEqual(res["parents"][0]["heading_path"], ["Intro"])
        self.assertEqual(res["children"][0]["text"], "Hello RAG world.")

    def test_empty_doc(self):
        res = chunk_document("")
        self.assertEqual(res["parents"], [])
        self.assertEqual(res["children"], [])


if __name__ == "__main__":
    unittest.main()
