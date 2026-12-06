import unittest

from jtdcheck import check_schema, validate_instance


def invalid(schema):
    r = check_schema(schema)
    assert r["op"] == "check_schema"
    assert r["error_code"] == "INVALID_SCHEMA"
    return not r["ok"]


def valid_schema(schema):
    return check_schema(schema)["ok"]


class CheckSchemaTests(unittest.TestCase):
    def test_non_object_schema_rejected(self):
        self.assertTrue(invalid(None))
        self.assertTrue(invalid([]))
        self.assertTrue(invalid("x"))
        self.assertTrue(invalid(42))

    def test_empty_form_accepts_common_keywords(self):
        self.assertTrue(valid_schema({}))
        self.assertTrue(valid_schema({"nullable": True}))
        self.assertTrue(valid_schema({"metadata": {"x": 1}}))
        self.assertTrue(invalid({"nullable": "yes"}))
        self.assertTrue(invalid({"metadata": []}))

    def test_unknown_keyword_rejected(self):
        self.assertTrue(invalid({"type": "string", "bogus": 1}))
        # definitions is root-only: nested occurrences must be rejected.
        self.assertTrue(invalid(
            {"properties": {"x": {"definitions": {}}}}))
        self.assertTrue(invalid(
            {"elements": {"definitions": {"a": {}}}}))
        # at the root, an empty definitions object alongside no form is fine.
        self.assertTrue(valid_schema({"definitions": {}}))

    def test_definitions_must_be_root_only_and_object(self):
        self.assertTrue(valid_schema(
            {"definitions": {"a": {"type": "string"}}, "ref": "a"}))
        self.assertTrue(invalid({"properties": {"x": {"definitions": {}}}}))
        self.assertTrue(invalid({"definitions": []}))
        self.assertTrue(invalid({"definitions": {"a": 7}}))

    def test_form_mixing_rejected(self):
        self.assertTrue(invalid({"type": "string", "enum": ["a"]}))
        self.assertTrue(invalid({"elements": {"type": "string"},
                                  "values": {"type": "string"}}))
        self.assertTrue(invalid({"type": "string",
                                  "properties": {}}))
        self.assertTrue(invalid({"ref": "a", "type": "string",
                                  "definitions": {"a": {}}}))
        # additionalProperties alone is not a standalone form.
        self.assertTrue(invalid({"additionalProperties": True}))

    def test_ref_rules(self):
        self.assertTrue(valid_schema(
            {"definitions": {"a": {}}, "ref": "a"}))
        self.assertTrue(invalid({"ref": "missing"}))
        self.assertTrue(invalid({"definitions": {"a": {}}, "ref": 7}))
        self.assertTrue(invalid({"definitions": {"a": {}}, "ref": ""}))

    def test_type_rules(self):
        for t in ("boolean", "string", "timestamp", "float32", "float64",
                  "int8", "uint8", "int16", "uint16", "int32", "uint32"):
            self.assertTrue(valid_schema({"type": t}))
        self.assertTrue(invalid({"type": "int64"}))
        self.assertTrue(invalid({"type": 1}))

    def test_enum_rules(self):
        self.assertTrue(valid_schema({"enum": ["a", "b"]}))
        self.assertTrue(invalid({"enum": []}))
        self.assertTrue(invalid({"enum": ["a", "a"]}))
        self.assertTrue(invalid({"enum": ["a", 1]}))
        self.assertTrue(invalid({"enum": "x"}))

    def test_elements_and_values_nested_schema(self):
        self.assertTrue(valid_schema({"elements": {"type": "string"}}))
        self.assertTrue(valid_schema({"values": {"type": "uint8"}}))
        self.assertTrue(invalid({"elements": {"type": "nope"}}))
        self.assertTrue(invalid({"values": 7}))

    def test_properties_key_conflict(self):
        good = {"properties": {"a": {"type": "string"}},
                "optionalProperties": {"b": {"type": "string"}}}
        self.assertTrue(valid_schema(good))
        bad = {"properties": {"a": {"type": "string"}},
               "optionalProperties": {"a": {"type": "string"}}}
        self.assertTrue(invalid(bad))
        self.assertTrue(invalid({"properties": {"a": {"type": "nope"}}}))
        self.assertTrue(invalid({"optionalProperties": "x"}))
        self.assertTrue(valid_schema({"properties": {},
                                      "additionalProperties": False}))
        self.assertTrue(valid_schema({"properties": {},
                                      "additionalProperties": True}))
        self.assertTrue(invalid({"properties": {},
                                 "additionalProperties": "yes"}))

    def test_discriminator_rules(self):
        ok = {"discriminator": "kind",
              "mapping": {"a": {"properties": {"x": {"type": "string"}}},
                          "b": {}}}
        self.assertTrue(valid_schema(ok))
        # discriminator / mapping must appear together.
        self.assertTrue(invalid({"discriminator": "kind"}))
        self.assertTrue(invalid({"mapping": {"a": {}}}))
        self.assertTrue(invalid({"discriminator": "",
                                 "mapping": {"a": {}}}))
        self.assertTrue(invalid({"discriminator": "kind",
                                 "mapping": {}}))
        self.assertTrue(invalid({"discriminator": "kind",
                                 "mapping": {"a": {"type": "string"}}}))
        self.assertTrue(invalid({"discriminator": "kind",
                                 "mapping": {"a": {"enum": ["x"]}}}))
        self.assertTrue(invalid({"discriminator": "kind",
                                 "mapping": {"a": {"ref": "b"}},
                                 "definitions": {"b": {}}}))
        # tag key must not appear in the mapping schema's property sets.
        self.assertTrue(invalid({
            "discriminator": "kind",
            "mapping": {"a": {"properties": {"kind": {"type": "string"}}}}}))
        self.assertTrue(invalid({
            "discriminator": "kind",
            "mapping": {"a": {"optionalProperties": {
                "kind": {"type": "string"}}}}}))
        # discriminator cannot be combined with another form.
        self.assertTrue(invalid({
            "discriminator": "kind", "mapping": {"a": {}},
            "type": "string"}))

    def test_recursive_ref_schema_is_accepted(self):
        schema = {
            "definitions": {
                "node": {
                    "properties": {"id": {"type": "uint8"}},
                    "optionalProperties": {"next": {"ref": "node"}},
                }
            },
            "ref": "node",
        }
        self.assertTrue(valid_schema(schema))


class TypeValidationTests(unittest.TestCase):
    def test_boolean_must_not_be_integer(self):
        r = validate_instance({"type": "uint8"}, True)
        self.assertFalse(r["valid_instance"])
        self.assertEqual(r["errors"][0]["schema_path"], ["type"])
        r2 = validate_instance({"type": "boolean"}, 1)
        self.assertFalse(r2["valid_instance"])

    def test_integer_width_bounds(self):
        for t, low, high in (("int8", -128, 127), ("uint8", 0, 255),
                             ("int16", -32768, 32767),
                             ("uint16", 0, 65535),
                             ("int32", -2147483648, 2147483647),
                             ("uint32", 0, 4294967295)):
            self.assertTrue(validate_instance({"type": t}, low)["valid_instance"])
            self.assertTrue(validate_instance({"type": t}, high)["valid_instance"])
            self.assertFalse(validate_instance({"type": t}, low - 1)["valid_instance"])
            self.assertFalse(validate_instance({"type": t}, high + 1)["valid_instance"])
            self.assertFalse(validate_instance({"type": t}, "1")["valid_instance"])
            self.assertFalse(validate_instance({"type": t}, 1.0)["valid_instance"])

    def test_float_accepts_int_and_float_but_not_bool(self):
        self.assertTrue(validate_instance({"type": "float64"}, 1)["valid_instance"])
        self.assertTrue(validate_instance({"type": "float64"}, 1.5)["valid_instance"])
        self.assertFalse(validate_instance({"type": "float32"}, True)["valid_instance"])
        self.assertFalse(validate_instance({"type": "float32"}, "x")["valid_instance"])

    def test_string_and_boolean_types(self):
        self.assertTrue(validate_instance({"type": "string"}, "x")["valid_instance"])
        self.assertFalse(validate_instance({"type": "string"}, 0)["valid_instance"])
        self.assertTrue(validate_instance({"type": "boolean"}, False)["valid_instance"])


class TimestampValidationTests(unittest.TestCase):
    VALID = [
        "2024-02-29T23:59:59Z",
        "2000-02-29T00:00:00Z",       # leap year (divisible by 400)
        "2023-12-31t10:00:00z",       # lowercase t/z allowed
        "2023-01-01T00:00:00+08:00",
        "2023-01-01T00:00:00-05:30",
        "2023-06-15T12:30:45.123Z",
        "2023-06-15T12:30:60Z",       # leap second
        "0000-01-01T00:00:00Z",
    ]
    INVALID = [
        "2023-02-29T00:00:00Z",       # not a leap year
        "1900-02-29T00:00:00Z",       # divisible by 100, not 400
        "2024-02-30T00:00:00Z",       # day beyond month length
        "2024-13-01T00:00:00Z",       # bad month
        "2024-00-01T00:00:00Z",
        "2024-04-31T00:00:00Z",       # April has 30 days
        "2024-01-01T24:00:00Z",       # bad hour
        "2024-01-01T23:60:00Z",       # bad minute
        "2024-01-01T23:59:61Z",       # bad second
        "2024-01-01T23:59:59+24:00",  # bad offset hour
        "2024-01-01T23:59:59+12:60",  # bad offset minute
        "2024-01-01T23:59:59",        # offset mandatory
        "2024-01-01",                 # date only
        "not-a-timestamp",
        "2024/01/01T00:00:00Z",
        20240101,
    ]

    def test_valid_timestamps(self):
        for value in self.VALID:
            r = validate_instance({"type": "timestamp"}, value)
            self.assertTrue(r["valid_instance"], value)

    def test_invalid_timestamps(self):
        for value in self.INVALID:
            r = validate_instance({"type": "timestamp"}, value)
            self.assertFalse(r["valid_instance"], value)


class EnumElementsValuesTests(unittest.TestCase):
    def test_enum_validation(self):
        schema = {"enum": ["a", "b"]}
        self.assertTrue(validate_instance(schema, "a")["valid_instance"])
        r = validate_instance(schema, "c")
        self.assertFalse(r["valid_instance"])
        self.assertEqual(r["errors"][0]["schema_path"], ["enum"])

    def test_elements_validation(self):
        schema = {"elements": {"type": "uint8"}}
        self.assertTrue(validate_instance(schema, [1, 2, 3])["valid_instance"])
        r = validate_instance(schema, [1, True, 300])
        self.assertFalse(r["valid_instance"])
        paths = [(e["instance_path"], e["schema_path"]) for e in r["errors"]]
        self.assertIn((["1"], ["elements", "type"]), paths)
        self.assertIn((["2"], ["elements", "type"]), paths)
        r2 = validate_instance(schema, "nope")
        self.assertEqual(r2["errors"][0]["schema_path"], ["elements"])

    def test_values_validation(self):
        schema = {"values": {"type": "string"}}
        self.assertTrue(validate_instance(schema, {"a": "x"})["valid_instance"])
        r = validate_instance(schema, {"a": "x", "b": 1})
        self.assertFalse(r["valid_instance"])
        self.assertEqual(r["errors"][0],
                         {"instance_path": ["b"],
                          "schema_path": ["values", "type"]})
        r2 = validate_instance(schema, [])
        self.assertEqual(r2["errors"][0]["schema_path"], ["values"])


class PropertiesTests(unittest.TestCase):
    def test_missing_required_property(self):
        schema = {"properties": {"title": {"type": "string"}}}
        r = validate_instance(schema, {})
        self.assertFalse(r["valid_instance"])
        self.assertEqual(r["errors"], [
            {"instance_path": [],
             "schema_path": ["properties", "title"]}])

    def test_optional_properties_and_nested_errors(self):
        schema = {
            "properties": {"title": {"type": "string"}},
            "optionalProperties": {"note": {"type": "string"}},
        }
        self.assertTrue(validate_instance(schema, {"title": "ok"})["valid_instance"])
        self.assertTrue(
            validate_instance(schema, {"title": "ok", "note": "n"})["valid_instance"])
        r = validate_instance(schema, {"title": 1})
        self.assertEqual(r["errors"][0]["schema_path"],
                         ["properties", "title", "type"])

    def test_additional_properties_rejected_by_default(self):
        schema = {"properties": {"a": {"type": "string"}}}
        r = validate_instance(schema, {"a": "x", "b": 1})
        self.assertFalse(r["valid_instance"])
        self.assertEqual(r["errors"], [
            {"instance_path": ["b"], "schema_path": ["properties"]}])
        self.assertTrue(validate_instance(
            {"properties": {"a": {"type": "string"}},
             "additionalProperties": True},
            {"a": "x", "b": 1})["valid_instance"])

    def test_optional_only_form_extra_path(self):
        schema = {"optionalProperties": {"a": {"type": "string"}}}
        r = validate_instance(schema, {"b": 1})
        self.assertEqual(r["errors"], [
            {"instance_path": ["b"], "schema_path": ["optionalProperties"]}])

    def test_non_object_instance(self):
        schema = {"properties": {"a": {"type": "string"}}}
        r = validate_instance(schema, [])
        self.assertEqual(r["errors"], [
            {"instance_path": [], "schema_path": ["properties"]}])

    def test_nullable(self):
        schema = {"type": "string", "nullable": True}
        self.assertTrue(validate_instance(schema, None)["valid_instance"])
        self.assertTrue(validate_instance(schema, "x")["valid_instance"])
        self.assertFalse(validate_instance(schema, 1)["valid_instance"])
        # nullable without form (empty form) still accepts anything.
        self.assertTrue(validate_instance({"nullable": True}, 1)["valid_instance"])


class DiscriminatorTests(unittest.TestCase):
    SCHEMA = {
        "discriminator": "kind",
        "mapping": {
            "a": {"properties": {"x": {"type": "string"}}},
            "b": {"optionalProperties": {"y": {"type": "uint8"}}},
        },
    }

    def test_valid_branches(self):
        self.assertTrue(validate_instance(
            self.SCHEMA, {"kind": "a", "x": "hi"})["valid_instance"])
        self.assertTrue(validate_instance(
            self.SCHEMA, {"kind": "b"})["valid_instance"])

    def test_unknown_or_bad_tag(self):
        r = validate_instance(self.SCHEMA, {"kind": "c"})
        self.assertEqual(r["errors"][0]["schema_path"], ["discriminator"])
        r = validate_instance(self.SCHEMA, {"kind": 1})
        self.assertEqual(r["errors"][0]["schema_path"], ["discriminator"])
        r = validate_instance(self.SCHEMA, [])
        self.assertEqual(r["errors"][0]["schema_path"], ["discriminator"])

    def test_mapping_property_and_extra_checks(self):
        r = validate_instance(self.SCHEMA, {"kind": "a", "x": 1})
        self.assertEqual(r["errors"][0]["schema_path"],
                         ["mapping", "a", "properties", "x", "type"])
        r = validate_instance(self.SCHEMA, {"kind": "a", "x": "ok", "extra": 1})
        self.assertEqual(r["errors"][0],
                         {"instance_path": ["extra"],
                          "schema_path": ["mapping", "a", "properties"]})
        # the tag key itself is never reported as an extra property.
        self.assertTrue(validate_instance(
            self.SCHEMA, {"kind": "b", "y": 1})["valid_instance"])


class RefAndCyclicTests(unittest.TestCase):
    TREE = {
        "definitions": {
            "node": {
                "properties": {"v": {"type": "uint8"}},
                "optionalProperties": {"child": {"ref": "node"}},
            }
        },
        "ref": "node",
    }

    def test_recursive_ref_valid_instance(self):
        inst = {"v": 1, "child": {"v": 2, "child": {"v": 3}}}
        r = validate_instance(self.TREE, inst)
        self.assertTrue(r["valid_instance"], r["errors"])

    def test_recursive_ref_nested_error_path(self):
        inst = {"v": 1, "child": {"v": 256}}
        r = validate_instance(self.TREE, inst)
        self.assertFalse(r["valid_instance"])
        self.assertEqual(r["errors"][0], {
            "instance_path": ["child", "v"],
            "schema_path": ["definitions", "node", "properties", "v", "type"]})

    def test_direct_cyclic_ref_returns_cyclic_ref(self):
        cyclic = {
            "definitions": {"loop": {"ref": "loop"}},
            "ref": "loop",
        }
        # The schema itself parses, but instance descent must be protected.
        self.assertTrue(check_schema(cyclic)["ok"])
        r = validate_instance(cyclic, {"anything": 1})
        self.assertEqual(r["error_code"], "CYCLIC_REF")
        self.assertFalse(r["valid_instance"])

    def test_indirect_cycle_protected(self):
        # Pure mutual-ref loop: neither definition introduces a property
        # boundary, so descent against any instance would never terminate.
        cyclic = {
            "definitions": {
                "a": {"ref": "b"},
                "b": {"ref": "a"},
            },
            "ref": "a",
        }
        self.assertTrue(check_schema(cyclic)["ok"])
        r = validate_instance(cyclic, {"anything": 1})
        self.assertEqual(r["error_code"], "CYCLIC_REF")


class ErrorOrderingTests(unittest.TestCase):
    def test_errors_sorted_lexicographically(self):
        schema = {
            "properties": {
                "a": {"elements": {"type": "uint8"}},
                "b": {"type": "string"},
            }
        }
        r = validate_instance(schema, {"a": [True], "b": 1})
        self.assertFalse(r["valid_instance"])
        keys = [(e["instance_path"], e["schema_path"]) for e in r["errors"]]
        self.assertEqual(keys, sorted(keys))

    def test_validate_with_invalid_schema(self):
        r = validate_instance({"type": "nope"}, 1)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "INVALID_SCHEMA")
        self.assertIsNone(r["valid_instance"])
        self.assertIsNone(r["errors"])


if __name__ == "__main__":
    unittest.main()
