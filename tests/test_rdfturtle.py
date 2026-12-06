import unittest

from rdfturtle import parse


class PreviewTests(unittest.TestCase):
    def test_absolute_statement(self):
        self.assertEqual(parse('<urn:s> <urn:p> "draft" .'), (['<urn:s> <urn:p> "draft" .'], []))

    def test_prefixed_statement(self):
        triples, diagnostics = parse("@prefix x: <urn:k:> .\nx:s x:p x:o .")
        self.assertEqual(diagnostics, [])
        self.assertEqual(triples, ["<urn:k:s> <urn:k:p> <urn:k:o> ."])

    def test_comment_only_document(self):
        self.assertEqual(parse("# empty\n"), ([], []))


if __name__ == "__main__":
    unittest.main()
