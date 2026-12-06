import json
import unittest
from pathlib import Path

from purlspec import BatchError, PurlError, canonicalize, evaluate_case, parse

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def row(purl):
    return evaluate_case({"name": "t", "purls": [purl]})["items"][0]


class BasicBatchTest(unittest.TestCase):
    def test_plain_coordinates(self):
        items = load("basic_purlspec.json")["items"]
        self.assertEqual(items[0]["purl"], "pkg:maven/org.apache.commons/commons-lang3@3.12.0")
        self.assertEqual(items[0]["namespace"], "org.apache.commons")
        self.assertEqual(items[1]["purl"], "pkg:pypi/requests@2.31.0")
        self.assertEqual(items[2]["version"], "4.17.21")

    def test_identical_inputs_grouped(self):
        rep = evaluate_case({"name": "t", "purls": ["pkg:npm/lodash@4.17.21", "pkg:gem/rails@7.1.2", "pkg:npm/lodash@4.17.21"]})
        self.assertEqual(rep["groups"], [{"purl": "pkg:gem/rails@7.1.2", "indexes": [1]},
                                         {"purl": "pkg:npm/lodash@4.17.21", "indexes": [0, 2]}])

    def test_missing_scheme(self):
        row = evaluate_case({"name": "t", "purls": ["npm/lodash@4.17.21"]})["items"][0]
        self.assertEqual((row["ok"], row["error"], row["purl"]), (False, "INVALID_SCHEME", None))


class SchemeAndTypeTest(unittest.TestCase):
    def test_scheme_is_case_insensitive_and_extra_slashes_ignored(self):
        parsed = parse("PKG://npm/lodash@4.17.21")
        self.assertEqual(parsed["type"], "npm")
        self.assertEqual(canonicalize("Pkg:npm/lodash@1"), "pkg:npm/lodash@1")

    def test_wrong_scheme_rejected(self):
        self.assertEqual(row("http:npm/lodash@1")["error"], "INVALID_SCHEME")

    def test_type_is_lowercased(self):
        self.assertEqual(canonicalize("pkg:NPM/lodash@1"), "pkg:npm/lodash@1")

    def test_type_must_not_start_with_a_digit(self):
        self.assertEqual(row("pkg:1dist/thing@1")["error"], "INVALID_TYPE")

    def test_type_alphabet(self):
        self.assertEqual(row("pkg:bad type/x@1")["error"], "INVALID_TYPE")
        self.assertEqual(canonicalize("pkg:my.dist-1/x@1"), "pkg:my.dist-1/x@1")

    def test_missing_name_and_type(self):
        self.assertEqual(row("pkg:npm")["error"], "MISSING_NAME")
        self.assertEqual(row("pkg:/x")["error"], "MISSING_NAME")
        self.assertEqual(row("pkg:@type/x@1")["error"], "INVALID_TYPE")


class NpmScopeTest(unittest.TestCase):
    def test_scoped_package_without_version_keeps_scope_as_namespace(self):
        parsed = parse("pkg:npm/@types/node")
        self.assertEqual(parsed["namespace"], "@types")
        self.assertEqual(parsed["name"], "node")
        self.assertIsNone(parsed["version"])
        self.assertEqual(canonicalize("pkg:npm/@types/node"), "pkg:npm/%40types/node")

    def test_scoped_package_with_version(self):
        parsed = parse("pkg:npm/@babel/core@7.23.0")
        self.assertEqual(parsed["namespace"], "@babel")
        self.assertEqual(parsed["name"], "core")
        self.assertEqual(parsed["version"], "7.23.0")
        self.assertEqual(canonicalize("pkg:npm/@babel/core@7.23.0"),
                         "pkg:npm/%40babel/core@7.23.0")

    def test_encoded_scope_decodes_and_re_encodes(self):
        self.assertEqual(canonicalize("pkg:npm/%40Angular/Core@17.0.1"),
                         "pkg:npm/%40angular/core@17.0.1")

    def test_scope_at_sign_is_not_misread_as_version(self):
        # Regression: the '@' in the scope used to fabricate a version.
        report = evaluate_case({"name": "t", "purls": [
            "pkg:npm/@types/node",
            "pkg:npm/%40types/node",
        ]})
        self.assertEqual(len(report["groups"]), 1)
        self.assertEqual(report["groups"][0]["indexes"], [0, 1])


class TypeSpecificNormalizationTest(unittest.TestCase):
    def test_pypi_lowercases_and_turns_underscores_into_hyphens(self):
        parsed = parse("pkg:pypi/Django_Rest_Framework@3.14.0")
        self.assertEqual(parsed["name"], "django-rest-framework")
        self.assertIsNone(parsed["namespace"])
        self.assertEqual(canonicalize("pkg:pypi/Django_Rest_Framework@3.14.0"),
                         "pkg:pypi/django-rest-framework@3.14.0")

    def test_pypi_variants_merge_into_one_group(self):
        report = evaluate_case({"name": "t", "purls": [
            "pkg:pypi/Django_Rest_Framework@3.14.0",
            "pkg:pypi/django-rest-framework@3.14.0",
        ]})
        self.assertEqual(len(report["groups"]), 1)
        self.assertEqual(report["groups"][0]["indexes"], [0, 1])

    def test_pypi_rejects_namespace(self):
        self.assertEqual(row("pkg:pypi/acme/widget@1.0")["error"], "UNEXPECTED_NAMESPACE")

    def test_maven_requires_namespace(self):
        self.assertEqual(row("pkg:maven/guava@32.1.2-jre")["error"], "MISSING_NAMESPACE")

    def test_maven_keeps_case_and_allows_colon_in_name(self):
        self.assertEqual(canonicalize("pkg:maven/org.Example.Tools/build:helper@2.0"),
                         "pkg:maven/org.Example.Tools/build:helper@2.0")

    def test_case_insensitive_types_lowercase_namespace_and_name(self):
        self.assertEqual(canonicalize("pkg:golang/GitHub.com/Gorilla/Mux@v1.8.0"),
                         "pkg:golang/github.com/gorilla/mux@v1.8.0")
        self.assertEqual(canonicalize("pkg:github/Package-URL/purl-spec@v1.0"),
                         "pkg:github/package-url/purl-spec@v1.0")
        self.assertEqual(canonicalize("pkg:composer/Laravel/Framework@v10"),
                         "pkg:composer/laravel/framework@v10")
        self.assertEqual(canonicalize("pkg:bitbucket/Birkenfeld/Pygments-Main@x"),
                         "pkg:bitbucket/birkenfeld/pygments-main@x")

    def test_other_types_keep_their_case(self):
        self.assertEqual(parse("pkg:cargo/Serde@1.0.188")["name"], "Serde")
        self.assertEqual(canonicalize("pkg:nuget/Newtonsoft.Json@13.0.3"),
                         "pkg:nuget/Newtonsoft.Json@13.0.3")


class QualifierTest(unittest.TestCase):
    def test_keys_are_lowercased_and_sorted_canonically(self):
        self.assertEqual(canonicalize("pkg:npm/x@1?Os=linux&arch=x64"),
                         "pkg:npm/x@1?arch=x64&os=linux")

    def test_qualifier_order_does_not_split_groups(self):
        report = evaluate_case({"name": "t", "purls": [
            "pkg:maven/o/g@1?type=jar&classifier=sources",
            "pkg:maven/o/g@1?classifier=sources&type=jar",
        ]})
        self.assertEqual(len(report["groups"]), 1)
        self.assertEqual(report["groups"][0]["purl"],
                         "pkg:maven/o/g@1?classifier=sources&type=jar")

    def test_empty_valued_qualifier_is_dropped(self):
        parsed = parse("pkg:npm/x@1?arch=x64&checksum=")
        self.assertEqual(parsed["qualifiers"], {"arch": "x64"})

    def test_duplicate_qualifier_is_invalid_even_across_case(self):
        self.assertEqual(row("pkg:npm/left-pad@1.3.0?arch=x64&ARCH=arm64")["error"],
                         "DUPLICATE_QUALIFIER")

    def test_qualifier_key_alphabet(self):
        self.assertEqual(row("pkg:cargo/rand@0.8.5?2arch=x")["error"], "INVALID_QUALIFIER")
        self.assertEqual(row("pkg:cargo/rand@0.8.5?bad%20key=x")["error"], "INVALID_QUALIFIER")

    def test_qualifier_values_are_decoded_and_canonically_encoded(self):
        self.assertEqual(
            canonicalize("pkg:generic/openssl@1?download_url=https://example.org/x.tar.gz"),
            "pkg:generic/openssl@1?download_url=https:%2F%2Fexample.org%2Fx.tar.gz")

    def test_malformed_qualifier_encoding_is_rejected(self):
        self.assertEqual(row("pkg:npm/x@1?arch=%zz")["error"], "INVALID_ENCODING")


class SubpathTest(unittest.TestCase):
    def test_slashes_and_empty_segments_are_removed(self):
        parsed = parse("pkg:golang/x/y@v1#/handlers//")
        self.assertEqual(parsed["subpath"], "handlers")
        self.assertEqual(canonicalize("pkg:golang/x/y@v1#/handlers//"),
                         "pkg:golang/x/y@v1#handlers")

    def test_dot_segments_are_invalid(self):
        self.assertEqual(row("pkg:npm/left-pad@1.3.0#src/../lib")["error"],
                         "INVALID_SUBPATH")
        self.assertEqual(row("pkg:npm/x@1#./here")["error"], "INVALID_SUBPATH")

    def test_encoded_dotdot_is_also_rejected(self):
        self.assertEqual(row("pkg:npm/x@1#src/%2e%2e/lib")["error"],
                         "INVALID_SUBPATH")

    def test_malformed_subpath_encoding_is_rejected(self):
        self.assertEqual(row("pkg:npm/x@1#handlers/%e4")["error"],
                         "INVALID_ENCODING")


class CanonicalEncodingTest(unittest.TestCase):
    def test_only_unreserved_characters_and_colon_stay_literal(self):
        # '+' must be percent-encoded; ':' stays literal; UTF-8 uses upper case.
        self.assertEqual(canonicalize("pkg:golang/x/y@v1.8.0%2Bincompatible"),
                         "pkg:golang/x/y@v1.8.0%2Bincompatible")
        self.assertEqual(canonicalize("pkg:npm/中文-utils@1.0.0"),
                         "pkg:npm/%E4%B8%AD%E6%96%87-utils@1.0.0")

    def test_versions_with_at_or_slash_are_encoded(self):
        self.assertEqual(canonicalize("pkg:npm/x@1.0%402"), "pkg:npm/x@1.0%402")
        self.assertEqual(parse("pkg:npm/x@1.0%2F2")["version"], "1.0/2")

    def test_strict_decoding_rejects_bad_escapes_everywhere(self):
        # Truncated UTF-8 sequence and a non-hex escape are both rejected.
        with self.assertRaises(PurlError) as ctx:
            parse("pkg:npm/%E4%B8-utils@1")
        self.assertEqual(ctx.exception.code, "INVALID_ENCODING")
        self.assertEqual(row("pkg:npm/ok@%zz")["error"], "INVALID_ENCODING")


class FixtureContractTest(unittest.TestCase):
    def test_basic_batch_contract(self):
        report = load("basic_purlspec.json")
        self.assertTrue(report["valid"])
        items = report["items"]
        purls = {i["index"]: i["purl"] for i in items if i["ok"]}
        self.assertEqual(purls[3], "pkg:npm/%40babel/core@7.23.0")
        self.assertEqual(purls[4], "pkg:pypi/django-rest-framework@3.14.0")
        self.assertEqual(purls[5], "pkg:pypi/django-rest-framework@3.14.0")
        self.assertEqual(purls[8], purls[9])
        self.assertEqual(purls[10], "pkg:github/package-url/purl-spec@v1.0")
        self.assertFalse(items[11]["ok"])
        self.assertEqual(items[11]["error"], "MISSING_NAMESPACE")
        grouped = {g["purl"]: g["indexes"] for g in report["groups"]}
        self.assertEqual(grouped["pkg:pypi/django-rest-framework@3.14.0"], [4, 5])
        self.assertEqual(
            grouped["pkg:maven/org.apache.commons/commons-lang3@3.12.0?classifier=sources&type=jar"],
            [8, 9])
        # Groups are sorted by purl code point; single items still form groups.
        self.assertEqual([g["purl"] for g in report["groups"]],
                         sorted(grouped))
        self.assertEqual(len(report["groups"]), 9)

    def test_strict_batch_contract(self):
        report = load("strict_purlspec.json")
        self.assertTrue(report["valid"])
        items = report["items"]
        purls = {i["index"]: i["purl"] for i in items if i["ok"]}
        self.assertEqual(purls[0], purls[1])
        self.assertEqual(purls[0],
                         "pkg:npm/%40angular/core@17.0.1?arch=x64&os=linux")
        self.assertEqual(purls[2], "pkg:npm/%40types/node")
        self.assertEqual(purls[3], purls[4])
        self.assertEqual(purls[3],
                         "pkg:golang/github.com/gorilla/mux@v1.8.0%2Bincompatible#handlers")
        self.assertEqual(purls[5], "pkg:maven/org.Example.Tools/build:helper@2.0")
        self.assertEqual(purls[13],
                         "pkg:generic/openssl@1.1.10g?"
                         "download_url=https:%2F%2Fexample.org%2Fopenssl-1.1.10g.tar.gz")
        errors = {i["index"]: i["error"] for i in items if not i["ok"]}
        self.assertEqual(errors, {
            8: "UNEXPECTED_NAMESPACE",
            9: "DUPLICATE_QUALIFIER",
            10: "INVALID_SUBPATH",
            11: "INVALID_TYPE",
            15: "INVALID_QUALIFIER",
        })
        # Every failed row carries null component fields.
        for item in items:
            if not item["ok"]:
                self.assertIsNone(item["purl"])
                self.assertIsNone(item["qualifiers"])
        self.assertEqual(len(report["groups"]), 9)
        merged = {g["purl"]: g["indexes"] for g in report["groups"]}
        self.assertEqual(merged[purls[0]], [0, 1])
        self.assertEqual(merged[purls[3]], [3, 4])


class BatchStructureTest(unittest.TestCase):
    def test_rejects_unknown_top_level_keys(self):
        with self.assertRaises(BatchError):
            evaluate_case({"name": "t", "purls": [], "extra": 1})

    def test_rejects_bad_name(self):
        with self.assertRaises(BatchError):
            evaluate_case({"name": "", "purls": []})

    def test_rejects_non_string_or_empty_purls(self):
        with self.assertRaises(BatchError):
            evaluate_case({"name": "t", "purls": [1]})
        with self.assertRaises(BatchError):
            evaluate_case({"name": "t", "purls": [""]})

    def test_rejects_more_than_5000_entries(self):
        with self.assertRaises(BatchError):
            evaluate_case({"name": "t", "purls": ["pkg:npm/x"] * 5001})

    def test_empty_batch_is_valid_but_groupless(self):
        report = evaluate_case({"name": "t", "purls": []})
        self.assertEqual((report["items"], report["groups"]), ([], []))

    def test_item_failures_do_not_abort_the_batch(self):
        report = evaluate_case({"name": "t", "purls": [
            "not-a-purl",
            "pkg:npm/ok@1",
            "pkg:1bad/x@1",
        ]})
        self.assertEqual([i["ok"] for i in report["items"]], [False, True, False])
        self.assertEqual([i["error"] for i in report["items"]],
                         ["INVALID_SCHEME", None, "INVALID_TYPE"])
        self.assertEqual(len(report["groups"]), 1)


if __name__ == "__main__":
    unittest.main()
