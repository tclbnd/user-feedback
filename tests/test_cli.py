import unittest

from sparqlbg import QueryError, evaluate


class BaselineTests(unittest.TestCase):
    def test_empty_graph(self):
        got = evaluate({"query": "SELECT ?s WHERE { ?s ?p ?o }", "triples": []})
        self.assertEqual(got, {"head": {"vars": ["s"]}, "results": {"bindings": []}})

    def test_bad_fixture(self):
        with self.assertRaisesRegex(QueryError, "^BAD_FIXTURE$"):
            evaluate({"query": "SELECT ?s WHERE { ?s ?p ?o }"})
