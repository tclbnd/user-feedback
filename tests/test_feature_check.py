import json
import subprocess
import sys
import unittest
from pathlib import Path

from sparqlbg import QueryError, evaluate

EX = "https://archive.example/"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
XSD_INT = "http://www.w3.org/2001/XMLSchema#integer"
XSD_NS = "http://www.w3.org/2001/XMLSchema#"


def uri(value):
    return {"type": "uri", "value": value}


def lit(value, datatype=None, lang=None):
    term = {"type": "literal", "value": str(value)}
    if datatype:
        term["datatype"] = datatype
    if lang:
        term["xml:lang"] = lang
    return term


def triple(s, p, o):
    return [s, p, o]


PEOPLE_GRAPH = [
    triple(uri(EX + "org1"), uri(EX + "name"), lit("档案馆", lang="zh-CN")),
    triple(uri(EX + "org2"), uri(EX + "name"), lit("图书馆")),
    triple(uri(EX + "p1"), uri(RDF_TYPE), uri(EX + "Person")),
    triple(uri(EX + "p2"), uri(RDF_TYPE), uri(EX + "Person")),
    triple(uri(EX + "p3"), uri(RDF_TYPE), uri(EX + "Person")),
    triple(uri(EX + "p4"), uri(RDF_TYPE), uri(EX + "Person")),
    triple(uri(EX + "p1"), uri(EX + "name"), lit("张三")),
    triple(uri(EX + "p2"), uri(EX + "name"), lit("李四")),
    triple(uri(EX + "p3"), uri(EX + "name"), lit("王五")),
    triple(uri(EX + "p4"), uri(EX + "name"), lit("赵六")),
    triple(uri(EX + "p1"), uri(EX + "age"), lit(42, XSD_INT)),
    triple(uri(EX + "p2"), uri(EX + "age"), lit(28, XSD_INT)),
    triple(uri(EX + "p3"), uri(EX + "age"), lit(35, XSD_INT)),
    triple(uri(EX + "p1"), uri(EX + "memberOf"), uri(EX + "org1")),
    triple(uri(EX + "p2"), uri(EX + "memberOf"), uri(EX + "org1")),
    triple(uri(EX + "p3"), uri(EX + "memberOf"), uri(EX + "org2")),
    triple(uri(EX + "a1"), uri(EX + "appointee"), uri(EX + "p1")),
    triple(uri(EX + "a1"), uri(EX + "organization"), uri(EX + "org1")),
    triple(uri(EX + "a1"), uri(EX + "role"), lit("馆长")),
    triple(uri(EX + "a2"), uri(EX + "appointee"), uri(EX + "p2")),
    triple(uri(EX + "a2"), uri(EX + "organization"), uri(EX + "org1")),
    triple(uri(EX + "a2"), uri(EX + "role"), lit("编目员")),
    triple(uri(EX + "a3"), uri(EX + "appointee"), uri(EX + "p3")),
    triple(uri(EX + "a3"), uri(EX + "organization"), uri(EX + "org2")),
    triple(uri(EX + "a3"), uri(EX + "role"), lit("馆员")),
    triple(uri(EX + "p1"), uri(EX + "email"), lit("zhang@example.test")),
]


def run(query, triples=None):
    return evaluate({"query": query, "triples": PEOPLE_GRAPH if triples is None else triples})


def codes(query, triples=None):
    try:
        run(query, triples)
    except QueryError as error:
        return str(error)
    raise AssertionError("expected QueryError")


class FeatureTests(unittest.TestCase):
    def test_prefix_multihop_alias_and_order(self):
        report = run(
            "PREFIX ex: <" + EX + "> "
            "SELECT ?orgName AS ?organization ?personName AS ?person ?role AS ?title "
            "WHERE { "
            "?appt ex:appointee ?person ; ex:organization ?org ; ex:role ?role . "
            "?org ex:name ?orgName . ?person ex:name ?personName "
            "} ORDER BY ?org ?personName"
        )
        self.assertEqual(report["head"]["vars"], ["organization", "person", "title"])
        self.assertEqual(
            report["results"]["bindings"],
            [
                {
                    "organization": lit("档案馆", lang="zh-cn"),
                    "person": lit("张三"),
                    "title": lit("馆长"),
                },
                {
                    "organization": lit("档案馆", lang="zh-cn"),
                    "person": lit("李四"),
                    "title": lit("编目员"),
                },
                {
                    "organization": lit("图书馆"),
                    "person": lit("王五"),
                    "title": lit("馆员"),
                },
            ],
        )

    def test_distinct_and_union_multiplicity(self):
        report = run(
            "PREFIX ex: <" + EX + "> SELECT DISTINCT ?p WHERE { "
            "?p a ex:Person ; ex:name ?n } ORDER BY ?p"
        )
        self.assertEqual([b["p"]["value"] for b in report["results"]["bindings"]],
                         [EX + "p1", EX + "p2", EX + "p3", EX + "p4"])

        union_query = (
            "PREFIX ex: <" + EX + "> SELECT ?x WHERE { "
            "{ <" + EX + "p1> ex:name ?x } UNION { <" + EX + "p1> ex:name ?x } }"
        )
        report = run(union_query, [triple(uri(EX + "p1"), uri(EX + "name"), lit("Ada"))])
        self.assertEqual(len(report["results"]["bindings"]), 2)
        self.assertEqual(report["results"]["bindings"][0]["x"], lit("Ada"))

    def test_optional_minus_and_not_exists(self):
        optional = run(
            "PREFIX ex: <" + EX + "> SELECT ?p ?age WHERE { "
            "?p ex:name ?name OPTIONAL { ?p ex:age ?age } } ORDER BY ?p"
        )
        by_p = {b["p"]["value"]: b for b in optional["results"]["bindings"]}
        self.assertIn("age", by_p[EX + "p1"])
        self.assertNotIn("age", by_p[EX + "p4"])

        minus = run(
            "PREFIX ex: <" + EX + "> SELECT ?p WHERE { "
            "?p a ex:Person MINUS { ?p ex:email ?email } } ORDER BY ?p"
        )
        self.assertEqual([b["p"]["value"] for b in minus["results"]["bindings"]],
                         [EX + "p2", EX + "p3", EX + "p4"])

        not_exists = run(
            "PREFIX ex: <" + EX + "> SELECT ?p WHERE { "
            "?p a ex:Person FILTER NOT EXISTS { ?p ex:email ?email } } ORDER BY ?p"
        )
        self.assertEqual([b["p"]["value"] for b in not_exists["results"]["bindings"]],
                         [EX + "p2", EX + "p3", EX + "p4"])

        exists = run(
            "PREFIX ex: <" + EX + "> SELECT ?p WHERE { "
            "?p a ex:Person FILTER EXISTS { ?p ex:email ?email } }"
        )
        self.assertEqual([b["p"]["value"] for b in exists["results"]["bindings"]], [EX + "p1"])

    def test_filters_assignment_and_functions(self):
        report = run(
            "PREFIX ex: <" + EX + "> SELECT ?p ?text ?code ?lang "
            "WHERE { "
            "?p ex:name ?name OPTIONAL { ?p ex:age ?age } "
            "BIND(IF(BOUND(?age) && ?age >= 30, STR(?age), \"unknown\") AS ?text) "
            "BIND(CONCAT(UCASE(?name), \"!\") AS ?code) "
            "BIND(LANG(?name) AS ?lang) "
            "FILTER(REGEX(?name, \"^张\")) "
            "}"
        )
        self.assertEqual(len(report["results"]["bindings"]), 1)
        row = report["results"]["bindings"][0]
        self.assertEqual(row["p"]["value"], EX + "p1")
        self.assertEqual(row["text"], lit("42"))
        self.assertEqual(row["code"], lit("张三!"))
        self.assertEqual(row["lang"], lit(""))

        safe = run(
            "PREFIX ex: <" + EX + "> SELECT ?p WHERE { "
            "?p ex:name ?name OPTIONAL { ?p ex:age ?age } "
            "FILTER(BOUND(?age) && ?age > 100) }"
        )
        self.assertEqual(safe["results"]["bindings"], [])

        coalesce = run(
            "PREFIX ex: <" + EX + "> SELECT ?label WHERE { "
            "<" + EX + "p4> ex:name ?name OPTIONAL { <" + EX + "p4> ex:age ?age } "
            "BIND(COALESCE(?age, \"none\") AS ?label) }",
            PEOPLE_GRAPH,
        )
        self.assertEqual(coalesce["results"]["bindings"][0]["label"], lit("none"))

    def test_group_having_order_pagination(self):
        query = (
            "PREFIX ex: <" + EX + "> "
            "SELECT ?org (COUNT(?p) AS ?members) (AVG(?age) AS ?avg) "
            "(MIN(?age) AS ?minAge) (MAX(?age) AS ?maxAge) "
            "WHERE { ?p ex:memberOf ?org . ?p ex:age ?age } "
            "GROUP BY ?org HAVING COUNT(?p) >= 2 "
            "ORDER BY ?members DESC ?org ASC LIMIT 1 OFFSET 0"
        )
        report = run(query)
        self.assertEqual(report["head"]["vars"], ["org", "members", "avg", "minAge", "maxAge"])
        self.assertEqual(len(report["results"]["bindings"]), 1)
        row = report["results"]["bindings"][0]
        self.assertEqual(row["org"], uri(EX + "org1"))
        self.assertEqual(row["members"], lit("2", XSD_INT))
        self.assertEqual(row["avg"], lit("35", XSD_NS + "decimal"))
        self.assertEqual(row["minAge"], lit("28", XSD_INT))
        self.assertEqual(row["maxAge"], lit("42", XSD_INT))

        page = run(
            "PREFIX ex: <" + EX + "> SELECT ?org WHERE { ?p ex:memberOf ?org } "
            "GROUP BY ?org ORDER BY ?org ASC LIMIT 1 OFFSET 1"
        )
        self.assertEqual([b["org"]["value"] for b in page["results"]["bindings"]], [EX + "org2"])

    def test_error_codes(self):
        self.assertEqual(codes("SELECT ?s WHERE { ?s ?p"), "SYNTAX")
        self.assertEqual(codes("SELECT ?s WHERE { ?s nosuch:name ?o }"), "UNDEFINED_PREFIX")
        self.assertEqual(codes("SELECT ?s ?s WHERE { ?s ?p ?o }"), "BIND_REBIND")
        self.assertEqual(
            codes("SELECT ?x WHERE { BIND(1 AS ?x) BIND(2 AS ?x) }"),
            "BIND_REBIND",
        )
        self.assertEqual(
            codes(
                "PREFIX ex: <" + EX + "> SELECT ?p ?n WHERE { "
                "?p ex:name ?n } GROUP BY ?p"
            ),
            "UNGROUPED_VARIABLE",
        )
        self.assertEqual(
            codes("SELECT ?p (COUNT(*) AS ?c) WHERE { ?p ?p ?o }"),
            "UNGROUPED_VARIABLE",
        )

    def test_cli_entrypoint_error_json(self):
        fixture = {
            "query": "SELECT ?s WHERE { ?s nosuch:p ?o }",
            "triples": [],
        }
        path = Path("tests/_tmp_cli_fixture.json")
        path.write_text(json.dumps(fixture), encoding="utf-8")
        try:
            proc = subprocess.run(
                [sys.executable, "sparqlbg_check.py", str(path), "--json"],
                text=True, capture_output=True,
                env={"PATH": "/usr/bin:/bin", "TMPDIR": "/private/tmp/zq-single-pilot-pxwpmmhw/D131/tmp"},
            )
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(json.loads(proc.stdout), {"error": {"code": "UNDEFINED_PREFIX"}})
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
