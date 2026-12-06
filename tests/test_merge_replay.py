"""Regression tests for the D40 alias-withdrawal deviation.

Story (see fixtures/customer_channels.json): one customer uses different
accounts on the App / Web / hotline channels.  Daily verified merges chain
the accounts into one profile; one erroneous association (the hotline account
of another customer) is withdrawn by the on-call duty officer via ``split``.

The old engine kept a mutable one-level ``aliases[right] = left`` pointer
map, never handled ``split``, and therefore:

* left the withdrawn merge active;
* fragmented the transitive ``owl:sameAs`` closure into several profiles
  (the customer's web account became its own "profile" carrying the stray
  customer's phone and organization);
* made the agent's post-withdrawal contact/org lookup disagree with the
  manual ledger (re-importing the batch masked the query but lost the day's
  confirmed merges).

These tests replay the append-only merge journal with the fixed engine and
pin the before/after audit plus the ledger-equivalent result.  They fail
against the pre-fix engine (see the D40 root-cause replay).
"""

import json
import unittest
from pathlib import Path

from entgraph.engine import evaluate_case
from entgraph.replay import ledger_checks, replay_timeline, split_audits

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
STORY = "customer_channels.json"


def load_story():
    return json.loads((FIXTURES / STORY).read_text(encoding="utf-8"))


class CustomerChannelsWithdrawalTest(unittest.TestCase):
    """The exact deviation reported in the task narrative."""

    def setUp(self):
        self.doc = load_story()
        self.ledger = self.doc["manual_ledger"]
        self.report = evaluate_case(self.doc)
        self.entities = {e["entity_id"]: e for e in self.report["entities"]}
        self.edges = {
            (e["src"], e["rel"], e["dst"]) for e in self.report["edges"]
        }

    def test_document_is_valid_and_no_op_was_rejected(self):
        self.assertTrue(self.report["valid"])
        self.assertEqual(self.report["op_errors"], [])

    def test_after_withdrawal_profile_matches_manual_ledger(self):
        canonical = self.ledger["canonical_profile"]
        profile = self.entities[canonical]
        # The day's two confirmed merges survive the withdrawal of m-bad.
        self.assertEqual(profile["members"], sorted(self.ledger["verified_accounts"]))
        contact = profile["attributes"][self.ledger["contact"]["key"]]
        self.assertEqual(contact["value"], self.ledger["contact"]["value"])
        self.assertEqual(contact["source"], self.ledger["contact"]["source"])

        # The erroneously linked hotline account is restored to its own file,
        # keeping its own (wrong-for-this-customer) contact data.
        stray = self.entities[self.ledger["stray_account"]]
        self.assertEqual(stray["members"], [self.ledger["stray_account"]])
        self.assertEqual(stray["attributes"]["phone"]["value"], "139-0000-9999")

    def test_after_withdrawal_relations_match_ledger_organization(self):
        canonical = self.ledger["canonical_profile"]
        self.assertIn((canonical, "works_at", self.ledger["organization"]), self.edges)
        self.assertIn(
            (self.ledger["stray_account"], "works_at",
             self.ledger["stray_organization"]),
            self.edges,
        )
        # The stray organization must no longer be reachable from the
        # customer's canonical profile.
        self.assertNotIn(
            (canonical, "works_at", self.ledger["stray_organization"]),
            self.edges,
        )
        # Only the two confirmed daily merge records remain active.
        self.assertEqual(self.report["stats"]["active_merges"], ["m-app", "m-web"])
        # Three verified works_at triples collapse to one canonical edge.
        self.assertEqual(self.report["stats"]["duplicate_edges_dropped"], 2)
        self.assertEqual(self.report["stats"]["self_loops_dropped"], 0)

    def test_agent_queries_before_and_after_withdrawal(self):
        queries = {q["index"]: q for q in self.report["queries"]}
        self.assertEqual(sorted(queries), [3, 5])

        before = queries[3]
        self.assertEqual(before["start"], "person:linlan")
        # While the bad merge is active, transitive equivalence leaks the
        # stray customer's organization into the agent's result.
        self.assertEqual(
            [(n["entity_id"], n["depth"]) for n in before["nodes"]],
            [("org:hengyu", 1), ("org:yunqi", 1)],
        )

        after = queries[5]
        self.assertEqual(after["start"], "person:linlan")
        # After replaying the journal without m-bad-hotline, only the
        # ledger organization is returned.
        self.assertEqual(
            [n["entity_id"] for n in after["nodes"]], ["org:yunqi"]
        )

    def test_split_audit_shows_profiles_and_relations_before_and_after(self):
        audits = split_audits(self.doc)
        self.assertEqual(len(audits), 1)
        audit = audits[0]
        self.assertEqual(audit["index"], 4)
        self.assertEqual(audit["merge_id"], "m-bad-hotline")
        self.assertIsNone(audit["code"])  # applied

        before_entities = {e["entity_id"]: e for e in audit["before"]["entities"]}
        after_entities = {e["entity_id"]: e for e in audit["after"]["entities"]}
        before_edges = {
            (e["src"], e["rel"], e["dst"]) for e in audit["before"]["edges"]
        }
        after_edges = {
            (e["src"], e["rel"], e["dst"]) for e in audit["after"]["edges"]
        }

        # Before withdrawal the equivalence closure (owl:sameAs transitivity)
        # contains all four person accounts in one canonical profile.
        self.assertEqual(
            before_entities["person:linlan"]["members"],
            ["person:linlan", "person:linlan_app",
             "person:linlan_web", "person:zhou_hotline"],
        )
        self.assertIn(("person:linlan", "works_at", "org:hengyu"), before_edges)
        self.assertEqual(audit["before"]["stats"]["active_merges"],
                         ["m-app", "m-web", "m-bad-hotline"])

        # After withdrawal the bad link is gone but the confirmed chain
        # m-app + m-web is untouched.
        self.assertEqual(
            after_entities["person:linlan"]["members"],
            ["person:linlan", "person:linlan_app", "person:linlan_web"],
        )
        self.assertEqual(
            after_entities["person:zhou_hotline"]["members"],
            ["person:zhou_hotline"],
        )
        self.assertNotIn(("person:linlan", "works_at", "org:hengyu"), after_edges)
        self.assertIn(("person:zhou_hotline", "works_at", "org:hengyu"), after_edges)
        self.assertEqual(audit["after"]["stats"]["active_merges"],
                         ["m-app", "m-web"])

    def test_replay_journal_is_deterministic_and_records_withdrawal(self):
        first = replay_timeline(self.doc)
        second = replay_timeline(self.doc)
        self.assertEqual(first["journal"], second["journal"])
        self.assertEqual(
            [(record["merge_id"], record["status"]) for record in first["journal"]],
            [("m-app", "active"), ("m-web", "active"),
             ("m-bad-hotline", "withdrawn")],
        )
        # The replayed final report is exactly evaluate_case's report.
        self.assertEqual(first["report"]["entities"], self.report["entities"])
        self.assertEqual(first["report"]["edges"], self.report["edges"])
        self.assertEqual(first["report"]["stats"], self.report["stats"])

    def test_manual_ledger_cross_check_passes(self):
        checks = ledger_checks(self.doc)
        self.assertIsNotNone(checks)
        failed = [c for c in checks["checks"] if not c["ok"]]
        self.assertEqual(failed, [], msg=json.dumps(failed, ensure_ascii=False))
        self.assertTrue(checks["ok"])


class NaiveAliasMapWouldFragmentTheStory(unittest.TestCase):
    """Characterize the root cause that the journal replay removes.

    The legacy implementation resolved each id through a single-level
    ``aliases[right] = left`` map built in op order.  Replaying that exact
    projection on the story journal proves why the old query/profile view
    diverged from the ledger: a chain of pair assertions never closes
    transitively and a withdrawn record cannot be removed.
    """

    def test_one_level_pointer_projection_is_not_an_equivalence_closure(self):
        # Reproduce the legacy engine's exact state construction: a flat
        # one-level pointer map updated per pair in stream order, with no
        # branch for ``split``.
        aliases = {}
        for op in self_story_ops():
            if op["op"] == "same_as":
                for left, right in op["pairs"]:
                    aliases[right] = left
            # legacy engine: split / query do not touch the alias map

        # The chain is not closed transitively: linlan_web resolves only to
        # linlan_app, and the bad hotline account is pinned under linlan_web.
        self.assertEqual(aliases["person:linlan_app"], "person:linlan")
        self.assertEqual(aliases["person:linlan_web"], "person:linlan_app")
        self.assertEqual(aliases["person:zhou_hotline"], "person:linlan_web")
        # The withdrawal op exists in the record but the legacy map keeps the
        # erroneous pointer -- the reported post-split inconsistency.
        split_ids = [op["merge_id"] for op in self_story_ops() if op["op"] == "split"]
        self.assertEqual(split_ids, ["m-bad-hotline"])
        self.assertEqual(aliases["person:zhou_hotline"], "person:linlan_web")

        # The fixed engine replays the active journal into a real closure and
        # honors the withdrawal: the verified chain closes on linlan while the
        # stray account is independent again.
        from entgraph.engine import equivalence_canonical

        doc = load_story()
        records = [
            record for record in replay_timeline(doc)["journal"]
            if record["status"] == "active"
        ]
        types = {e["entity_id"]: e["type"] for e in doc["entities"]}
        canonical = equivalence_canonical(types, records)
        self.assertEqual(canonical["person:linlan_app"], "person:linlan")
        self.assertEqual(canonical["person:linlan_web"], "person:linlan")
        self.assertEqual(canonical["person:zhou_hotline"], "person:zhou_hotline")


def self_story_ops():
    return load_story()["ops"]


if __name__ == "__main__":
    unittest.main()
