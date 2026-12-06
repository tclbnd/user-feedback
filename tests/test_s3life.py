import json
import unittest
from pathlib import Path

from s3life import LifecycleError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicLifecycleTest(unittest.TestCase):
    def test_basic_actions(self):
        rep = load("basic_s3life.json")
        got = [(v["version_id"], v["action"], v["storage_class"], v["rule"]) for v in rep["versions"]]
        self.assertEqual(got, [
            ("a1", "transition", "GLACIER", "archive-cold"), ("a2", "none", None, None),
            ("g3", "none", None, None), ("g2", "delete", None, "trim-history"), ("g1", "delete", None, "trim-history"),
            ("l1", "add_marker", None, "expire-logs"), ("l2", "none", None, None)])
        self.assertEqual(rep["counts"], {"delete": 2, "add_marker": 1, "transition": 1, "abort": 1})

    def test_basic_uploads(self):
        rep = load("basic_s3life.json")
        self.assertEqual([(u["upload_id"], u["action"], u["rule"]) for u in rep["uploads"]],
                         [("u-1", "abort", "abort-stale"), ("u-2", "none", None)])

    def test_rejects_missing_rules(self):
        with self.assertRaises(LifecycleError):
            evaluate_case({"name": "t", "eval_day": 1, "rules": [], "objects": []})


def case(rules, objects, uploads=None, day=100, versioned=True):
    return evaluate_case({
        "name": "unit",
        "eval_day": day,
        "versioned": versioned,
        "rules": rules,
        "objects": objects,
        "uploads": uploads or [],
    })


def rule(rid, **kw):
    r = {"ID": rid, "Status": "Enabled"}
    r.update(kw)
    return r


def obj(key, vid, created, **kw):
    o = {"Key": key, "VersionId": vid, "Created": created, "Size": 2097152}
    o.update(kw)
    return o


def actions(rep):
    return {v["version_id"]: (v["action"], v["storage_class"], v["rule"]) for v in rep["versions"]}


class StrictFixtureTest(unittest.TestCase):
    def test_strict_actions(self):
        rep = load("strict_s3life.json")
        got = [(v["version_id"], v["action"], v["storage_class"], v["rule"]) for v in rep["versions"]]
        self.assertEqual(got, [
            ("p1", "transition", "GLACIER", "r2-tier"),
            ("gl1", "none", None, None),
            ("i1", "none", None, None),
            ("x1", "transition", "DEEP_ARCHIVE", "r3-deep"),
            ("y1", "transition", "GLACIER", "r2-tier"),
            ("s1", "add_marker", None, "r1-expire"),
            ("v5", "none", None, None),
            ("v4", "none", None, None),
            ("v3", "none", None, None),
            ("v2", "delete", None, "r6-history"),
            ("v1", "delete", None, "r6-history"),
            ("c1", "add_marker", None, "r8-early"),
            ("m1", "add_marker", None, "r4-size"),
            ("dm1", "none", None, None),
            ("o1", "none", None, None),
            ("dm2", "delete", None, "r7-markers"),
        ])
        self.assertEqual(rep["counts"], {"delete": 3, "add_marker": 3, "transition": 3, "abort": 1})

    def test_strict_uploads(self):
        rep = load("strict_s3life.json")
        self.assertEqual([(u["upload_id"], u["action"], u["rule"]) for u in rep["uploads"]],
                         [("mp-1", "abort", "r7-markers"), ("mp-2", "none", None)])


class FilterTest(unittest.TestCase):
    def test_tags_require_all(self):
        rules = [rule("r", Filter={"Tags": [{"Key": "a", "Value": "1"}, {"Key": "b", "Value": "2"}]},
                      Expiration={"Days": 10})]
        rep = case(rules, [obj("k", "v1", 0, Tags={"a": "1"})])
        self.assertEqual(actions(rep)["v1"], ("none", None, None))
        rep = case(rules, [obj("k", "v1", 0, Tags={"a": "1", "b": "2"})])
        self.assertEqual(actions(rep)["v1"], ("add_marker", None, "r"))

    def test_size_bounds_are_exclusive(self):
        rules = [rule("r", Filter={"ObjectSizeGreaterThan": 100, "ObjectSizeLessThan": 200},
                      Expiration={"Days": 10})]
        rep = case(rules, [obj("a", "lo", 0, Size=100), obj("b", "hi", 0, Size=200),
                           obj("c", "mid", 0, Size=150)])
        got = actions(rep)
        self.assertEqual(got["lo"], ("none", None, None))
        self.assertEqual(got["hi"], ("none", None, None))
        self.assertEqual(got["mid"], ("add_marker", None, "r"))

    def test_delete_marker_filtered_as_empty(self):
        # A delete marker is size 0 with no tags, so it must not match a
        # size/tag filter even if the input carries those fields.
        rules = [rule("r", Filter={"ObjectSizeGreaterThan": 10},
                      Expiration={"ExpiredObjectDeleteMarker": True})]
        rep = case(rules, [obj("k", "dm", 0, DeleteMarker=True, Size=999999, Tags={"a": "1"})])
        self.assertEqual(actions(rep)["dm"], ("none", None, None))

    def test_disabled_rule_ignored(self):
        rules = [rule("off", Status="Disabled", Filter={}, Expiration={"Days": 1})]
        rep = case(rules, [obj("k", "v1", 0)])
        self.assertEqual(actions(rep)["v1"], ("none", None, None))


class TransitionTest(unittest.TestCase):
    def test_no_backward_or_same_class_transition(self):
        rules = [rule("r", Filter={}, Transitions=[{"Days": 10, "StorageClass": "STANDARD_IA"}])]
        rep = case(rules, [obj("k", "v1", 0, StorageClass="GLACIER", ClassSince=0)])
        self.assertEqual(actions(rep)["v1"], ("none", None, None))

    def test_minimum_stay_blocks_transition(self):
        rules = [rule("r", Filter={}, Transitions=[{"Days": 10, "StorageClass": "GLACIER"}])]
        rep = case(rules, [obj("k", "v1", 0, StorageClass="STANDARD_IA", ClassSince=80)])
        self.assertEqual(actions(rep)["v1"], ("none", None, None))
        rep = case(rules, [obj("k", "v1", 0, StorageClass="STANDARD_IA", ClassSince=70)])
        self.assertEqual(actions(rep)["v1"], ("transition", "GLACIER", "r"))

    def test_small_objects_never_transition(self):
        rules = [rule("r", Filter={}, Transitions=[{"Days": 10, "StorageClass": "GLACIER"}])]
        rep = case(rules, [obj("k", "v1", 0, Size=131071)])
        self.assertEqual(actions(rep)["v1"], ("none", None, None))
        rep = case(rules, [obj("k", "v1", 0, Size=131072)])
        self.assertEqual(actions(rep)["v1"], ("transition", "GLACIER", "r"))

    def test_cheapest_eligible_class_wins(self):
        rules = [rule("r", Filter={}, Transitions=[
            {"Days": 10, "StorageClass": "STANDARD_IA"},
            {"Days": 20, "StorageClass": "GLACIER"},
        ])]
        rep = case(rules, [obj("k", "v1", 0)])
        self.assertEqual(actions(rep)["v1"], ("transition", "GLACIER", "r"))


class ConflictTest(unittest.TestCase):
    def test_transition_beats_delete_marker_creation(self):
        rules = [rule("exp", Filter={}, Expiration={"Days": 50}),
                 rule("tr", Filter={}, Transitions=[{"Days": 10, "StorageClass": "GLACIER"}])]
        rep = case(rules, [obj("k", "v1", 0)], versioned=True)
        self.assertEqual(actions(rep)["v1"], ("transition", "GLACIER", "tr"))

    def test_permanent_delete_beats_transition(self):
        rules = [rule("exp", Filter={}, Expiration={"Days": 50}),
                 rule("tr", Filter={}, Transitions=[{"Days": 10, "StorageClass": "GLACIER"}])]
        rep = case(rules, [obj("k", "v1", 0)], versioned=False)
        self.assertEqual(actions(rep)["v1"], ("delete", None, "exp"))

    def test_same_action_earliest_day_then_smallest_id(self):
        rules = [rule("b-late", Filter={}, Expiration={"Days": 60}),
                 rule("a-late", Filter={}, Expiration={"Days": 60}),
                 rule("z-early", Filter={}, Expiration={"Days": 30})]
        rep = case(rules, [obj("k", "v1", 0)])
        self.assertEqual(actions(rep)["v1"], ("add_marker", None, "z-early"))
        rules = [rule("b-tie", Filter={}, Expiration={"Days": 30}),
                 rule("a-tie", Filter={}, Expiration={"Days": 30})]
        rep = case(rules, [obj("k", "v1", 0)])
        self.assertEqual(actions(rep)["v1"], ("add_marker", None, "a-tie"))

    def test_expiration_date(self):
        rules = [rule("r", Filter={}, Expiration={"Date": 80})]
        rep = case(rules, [obj("k", "v1", 0)], day=79)
        self.assertEqual(actions(rep)["v1"], ("none", None, None))
        rep = case(rules, [obj("k", "v1", 0)], day=80)
        self.assertEqual(actions(rep)["v1"], ("add_marker", None, "r"))


class NoncurrentVersionTest(unittest.TestCase):
    RULE = rule("nve", Filter={}, NoncurrentVersionExpiration={
        "NoncurrentDays": 30, "NewerNoncurrentVersions": 2})

    def versions(self):
        return [obj("k", "v5", 390), obj("k", "v4", 300), obj("k", "v3", 200),
                obj("k", "v2", 100), obj("k", "v1", 50)]

    def test_newer_noncurrent_versions_kept(self):
        rep = case([self.RULE], self.versions(), day=400)
        got = actions(rep)
        for vid in ("v5", "v4", "v3"):
            self.assertEqual(got[vid], ("none", None, None))
        for vid in ("v2", "v1"):
            self.assertEqual(got[vid], ("delete", None, "nve"))

    def test_age_starts_at_newer_version_creation(self):
        # v1 became noncurrent at day 200 (v2's Created), so at day 229 it is
        # only 29 days old and must survive; at day 230 it is due.
        keep = rule("nve", Filter={}, NoncurrentVersionExpiration={
            "NoncurrentDays": 30, "NewerNoncurrentVersions": 1})
        objs = [obj("k", "v3", 300), obj("k", "v2", 200), obj("k", "v1", 50)]
        rep = case([keep], objs, day=229)
        self.assertEqual(actions(rep)["v1"], ("none", None, None))
        rep = case([keep], objs, day=230)
        self.assertEqual(actions(rep)["v1"], ("delete", None, "nve"))

    def test_noncurrent_delete_markers_count(self):
        # The noncurrent delete marker occupies one of the two retained slots.
        objs = [obj("k", "v4", 390), obj("k", "dm", 300, DeleteMarker=True),
                obj("k", "v2", 200), obj("k", "v1", 100)]
        rep = case([self.RULE], objs, day=400)
        got = actions(rep)
        self.assertEqual(got["dm"], ("none", None, None))
        self.assertEqual(got["v2"], ("none", None, None))
        self.assertEqual(got["v1"], ("delete", None, "nve"))


class DeleteMarkerTest(unittest.TestCase):
    RULE = rule("dm", Filter={}, Expiration={"ExpiredObjectDeleteMarker": True})

    def test_only_sole_delete_marker_is_expired(self):
        rep = case([self.RULE], [obj("k", "dm", 10, DeleteMarker=True),
                                 obj("k", "v1", 5)])
        got = actions(rep)
        self.assertEqual(got["dm"], ("none", None, None))
        self.assertEqual(got["v1"], ("none", None, None))

    def test_sole_delete_marker_removed(self):
        rep = case([self.RULE], [obj("k", "dm", 10, DeleteMarker=True)])
        self.assertEqual(actions(rep)["dm"], ("delete", None, "dm"))

    def test_delete_marker_skips_other_actions(self):
        rules = [rule("exp", Filter={}, Expiration={"Days": 1}),
                 rule("tr", Filter={}, Transitions=[{"Days": 1, "StorageClass": "GLACIER"}])]
        rep = case(rules, [obj("k", "dm", 0, DeleteMarker=True)])
        self.assertEqual(actions(rep)["dm"], ("none", None, None))


class UploadTest(unittest.TestCase):
    def test_abort_threshold_is_inclusive(self):
        rules = [rule("ab", Filter={}, AbortIncompleteMultipartUpload={"DaysAfterInitiation": 3})]
        rep = case(rules, [], uploads=[{"Key": "u/a", "UploadId": "u1", "Initiated": 97}], day=100)
        self.assertEqual((rep["uploads"][0]["action"], rep["uploads"][0]["rule"]), ("abort", "ab"))
        rep = case(rules, [], uploads=[{"Key": "u/a", "UploadId": "u1", "Initiated": 98}], day=100)
        self.assertEqual(rep["uploads"][0]["action"], "none")

    def test_uploads_match_prefix_only(self):
        rules = [rule("ab", Filter={"Prefix": "u/", "ObjectSizeGreaterThan": 10,
                                    "Tags": [{"Key": "a", "Value": "1"}]},
                      AbortIncompleteMultipartUpload={"DaysAfterInitiation": 3})]
        rep = case(rules, [], uploads=[{"Key": "u/a", "UploadId": "u1", "Initiated": 0}], day=100)
        self.assertEqual(rep["uploads"][0]["action"], "abort")
        rep = case(rules, [], uploads=[{"Key": "x/a", "UploadId": "u1", "Initiated": 0}], day=100)
        self.assertEqual(rep["uploads"][0]["action"], "none")


class SchemaTest(unittest.TestCase):
    def test_duplicate_rule_ids_rejected(self):
        with self.assertRaises(LifecycleError):
            case([rule("x"), rule("x")], [])

    def test_negative_eval_day_rejected(self):
        with self.assertRaises(LifecycleError):
            case([rule("x")], [], day=-1)

    def test_duplicate_created_per_key_rejected(self):
        with self.assertRaises(LifecycleError):
            case([rule("x")], [obj("k", "v1", 5), obj("k", "v2", 5)])

    def test_conflicting_expiration_fields_rejected(self):
        bad = rule("x", Expiration={"Days": 1, "ExpiredObjectDeleteMarker": True})
        with self.assertRaises(LifecycleError):
            case([bad], [])


if __name__ == "__main__":
    unittest.main()
