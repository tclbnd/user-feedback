import json
import unittest
from pathlib import Path

from amqproute import (RouteError, bump_x_death, evaluate_case,
                       headers_match, topic_matches)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def make_case(exchanges, queues, events, bindings=None, name="case"):
    return {"name": name, "exchanges": exchanges, "queues": queues,
            "bindings": bindings or [], "events": events}


def pub(at, exchange, mid, key="", headers=None):
    return {"op": "publish", "at": at, "exchange": exchange, "key": key,
            "id": mid, "headers": headers or {}}


def tick(at):
    return {"op": "tick", "at": at}


def consume(at, queue, consumer, prefetch=0):
    return {"op": "consume", "at": at, "queue": queue, "consumer": consumer,
            "prefetch": prefetch}


def ack(at, consumer, tag, multiple=False):
    ev = {"op": "ack", "at": at, "consumer": consumer, "tag": tag}
    if multiple:
        ev["multiple"] = True
    return ev


def nack(at, consumer, tag, requeue=True, multiple=False):
    ev = {"op": "nack", "at": at, "consumer": consumer, "tag": tag,
          "requeue": requeue}
    if multiple:
        ev["multiple"] = True
    return ev


def reject(at, consumer, tag, requeue=True):
    return {"op": "reject", "at": at, "consumer": consumer, "tag": tag,
            "requeue": requeue}


def by_name(report, queue):
    return next(q for q in report["queues"] if q["name"] == queue)


class BasicReplayTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = load("basic_amqproute.json")
        self.assertEqual([r["code"] for r in rep["results"]], ["OK"] * 8 + ["NO_ROUTE"])
        self.assertEqual([(d["tag"], d["message"], d["redelivered"]) for r in rep["results"] for d in r["deliveries"]],
                         [(1, "m2", False), (2, "m3", False), (3, "m3", True)])
        self.assertEqual(rep["results"][7]["dead"][0]["to"], ["parking"])
        self.assertEqual([q["ready"] for q in rep["queues"]], [[], [], ["m1"], ["m3"]])

    def test_unknown_op(self):
        with self.assertRaises(RouteError):
            evaluate_case({"name": "t", "exchanges": [{"name": "e", "type": "direct"}], "queues": [{"name": "q"}],
                           "events": [{"op": "purge", "at": 0}]})


class TopicRoutingTest(unittest.TestCase):
    def test_single_word_star(self):
        self.assertTrue(topic_matches("order.*", "order.paid"))
        self.assertFalse(topic_matches("order.*", "order.paid.late"))
        self.assertFalse(topic_matches("order.*", "order."))

    def test_hash_matches_zero_or_more_words(self):
        # The old regex "# -> .*" could not match zero words, so plain "audit"
        # was reported as NO_ROUTE against "audit.#".
        self.assertTrue(topic_matches("audit.#", "audit"))
        self.assertTrue(topic_matches("audit.#", "audit.x"))
        self.assertTrue(topic_matches("audit.#", "audit.x.y"))
        self.assertFalse(topic_matches("audit.#", "other.x"))
        self.assertTrue(topic_matches("#", "anything.at.all"))
        self.assertTrue(topic_matches("#", ""))

    def test_mixed_wildcards(self):
        self.assertTrue(topic_matches("*.urgent.#", "job.urgent"))
        self.assertTrue(topic_matches("*.urgent.#", "job.urgent.retry.1"))
        self.assertFalse(topic_matches("*.urgent.#", "job.normal"))
        self.assertTrue(topic_matches("a.#.b", "a.b"))
        self.assertTrue(topic_matches("a.#.b", "a.x.y.b"))
        self.assertFalse(topic_matches("a.#.b", "a.x.c"))

    def test_hash_zero_words_routes_in_replay(self):
        case = make_case(
            [{"name": "app", "type": "topic"}],
            [{"name": "audit"}],
            [pub(0, "app", "a1", key="audit")],
            [{"exchange": "app", "queue": "audit", "key": "audit.#"}])
        rep = evaluate_case(case)
        self.assertEqual(rep["results"][0]["code"], "OK")
        self.assertEqual(rep["results"][0]["routed"], ["audit"])


class RoutingDedupTest(unittest.TestCase):
    def test_matching_bindings_deliver_one_copy(self):
        # Two topic bindings of the same queue both match: the queue must get
        # one copy, not two.
        case = make_case(
            [{"name": "app", "type": "topic"}],
            [{"name": "work"}],
            [pub(0, "app", "j1", key="job.urgent")],
            [{"exchange": "app", "queue": "work", "key": "job.*"},
             {"exchange": "app", "queue": "work", "key": "*.urgent"}])
        rep = evaluate_case(case)
        self.assertEqual(rep["results"][0]["routed"], ["work"])
        self.assertEqual(by_name(rep, "work")["ready"], ["j1"])

    def test_distinct_queues_still_each_get_a_copy(self):
        case = make_case(
            [{"name": "fan", "type": "fanout"}],
            [{"name": "q1"}, {"name": "q2"}],
            [pub(0, "fan", "m1")],
            [{"exchange": "fan", "queue": "q1"}, {"exchange": "fan", "queue": "q2"}])
        rep = evaluate_case(case)
        self.assertEqual(rep["results"][0]["routed"], ["q1", "q2"])
        self.assertEqual(by_name(rep, "q1")["ready"], ["m1"])
        self.assertEqual(by_name(rep, "q2")["ready"], ["m1"])


class HeadersRoutingTest(unittest.TestCase):
    def test_any_and_all_match_modes(self):
        any_args = {"x-match": "any", "format": "pdf", "region": "eu"}
        self.assertTrue(headers_match(any_args, {"format": "pdf", "region": "us"}))
        self.assertFalse(headers_match(any_args, {"format": "doc", "region": "us"}))
        all_args = {"x-match": "all", "format": "pdf", "pages": 3}
        self.assertTrue(headers_match(all_args, {"format": "pdf", "pages": 3}))
        self.assertFalse(headers_match(all_args, {"format": "pdf", "pages": 5}))
        self.assertTrue(headers_match({"x-match": "all"}, {"format": "pdf"}))

    def test_headers_replay(self):
        case = make_case(
            [{"name": "docs", "type": "headers"}],
            [{"name": "pdf-eu"}, {"name": "audit"}],
            [pub(0, "docs", "d1", headers={"format": "pdf", "region": "us"}),
             pub(1, "docs", "d2", headers={"format": "pdf", "pages": 3})],
            [{"exchange": "docs", "queue": "pdf-eu",
              "args": {"x-match": "any", "format": "pdf", "region": "eu"}},
             {"exchange": "docs", "queue": "audit",
              "args": {"x-match": "all", "format": "pdf", "pages": 3}}])
        rep = evaluate_case(case)
        self.assertEqual(rep["results"][0]["routed"], ["pdf-eu"])
        self.assertEqual(rep["results"][1]["routed"], ["audit", "pdf-eu"])
        self.assertEqual(by_name(rep, "pdf-eu")["ready"], ["d1", "d2"])
        self.assertEqual(by_name(rep, "audit")["ready"], ["d2"])


class AcknowledgementTest(unittest.TestCase):
    def _prefetch_case(self):
        return make_case(
            [{"name": "e", "type": "direct"}],
            [{"name": "work"}],
            [pub(0, "e", "m1", key="k"), pub(1, "e", "m2", key="k"),
             pub(2, "e", "m3", key="k"), consume(3, "work", "w", prefetch=3)],
            [{"exchange": "e", "queue": "work", "key": "k"}])

    def test_ack_multiple_clears_up_to_tag(self):
        case = self._prefetch_case()
        case["events"].append(ack(4, "w", 2, multiple=True))
        rep = evaluate_case(case)
        self.assertEqual(by_name(rep, "work")["unacked"], ["m3"])

    def test_nack_multiple_requeues_up_to_tag(self):
        case = self._prefetch_case()
        case["events"].append(nack(4, "w", 2, requeue=True, multiple=True))
        rep = evaluate_case(case)
        # Tags 1 and 2 (m1, m2) return in tag order and are redelivered first;
        # m3 stays unacked the whole time.
        redeliveries = [(d["tag"], d["message"], d["redelivered"])
                        for d in rep["results"][-1]["deliveries"]]
        self.assertEqual(redeliveries, [(4, "m1", True), (5, "m2", True)])
        # queues.unacked is ordered by delivery tag: m3(tag3), m1(tag4), m2(tag5).
        self.assertEqual(by_name(rep, "work")["unacked"], ["m3", "m1", "m2"])

    def test_nack_without_multiple_touches_one_tag(self):
        case = self._prefetch_case()
        case["events"].append(nack(4, "w", 2, requeue=True))
        rep = evaluate_case(case)
        # Only tag 2 (m2) comes back; m1 and m3 keep their delivery tags.
        redeliveries = [(d["tag"], d["message"], d["redelivered"])
                        for d in rep["results"][-1]["deliveries"]]
        self.assertEqual(redeliveries, [(4, "m2", True)])
        # Tag order: m1(tag1), m3(tag3), redelivered m2(tag4).
        self.assertEqual(by_name(rep, "work")["unacked"], ["m1", "m3", "m2"])

    def test_unknown_tag_is_precondition_failed_and_keeps_state(self):
        case = self._prefetch_case()
        case["events"].append(ack(4, "w", 9))
        rep = evaluate_case(case)
        self.assertEqual(rep["results"][-1]["code"], "PRECONDITION_FAILED")
        self.assertEqual(by_name(rep, "work")["unacked"], ["m1", "m2", "m3"])

    def test_reject_without_requeue_dead_letters(self):
        case = make_case(
            [{"name": "e", "type": "direct"}, {"name": "dlx", "type": "fanout"}],
            [{"name": "work", "dlx": "dlx"}, {"name": "graveyard"}],
            [pub(0, "e", "m1", key="k"), consume(1, "work", "w"),
             reject(2, "w", 1, requeue=False)],
            [{"exchange": "e", "queue": "work", "key": "k"},
             {"exchange": "dlx", "queue": "graveyard"}])
        rep = evaluate_case(case)
        self.assertEqual(rep["results"][-1]["dead"][0]["reason"], "rejected")
        self.assertEqual(by_name(rep, "graveyard")["ready"], ["m1"])
        self.assertEqual(by_name(rep, "work")["ready"], [])


class RequeueOrderTest(unittest.TestCase):
    def test_requeue_restores_original_enqueue_position(self):
        # Five messages and two prefetch-2 consumers. Rejecting the first
        # consumer's head requeues a message whose enqueue position sits ahead
        # of the still-waiting tail; tail-append would instead put it last.
        case = make_case(
            [{"name": "e", "type": "direct"}],
            [{"name": "work"}],
            [pub(0, "e", "m1", key="k"), pub(1, "e", "m2", key="k"),
             pub(2, "e", "m3", key="k"), pub(3, "e", "m4", key="k"),
             pub(4, "e", "m5", key="k"),
             consume(5, "work", "a", prefetch=2),
             consume(6, "work", "b", prefetch=2),
             nack(7, "a", 1, requeue=True)],
            [{"exchange": "e", "queue": "work", "key": "k"}])
        rep = evaluate_case(case)
        # Initially a holds m1,m2; b holds m3,m4; ready = [m5]. Rejecting m1
        # requeues it ahead of m5 by its original enqueue sequence, and a
        # (first in dispatch order) redelivers that head (m1), leaving m5
        # waiting in ready.
        self.assertEqual(by_name(rep, "work")["ready"], ["m5"])
        deliveries = [(d["consumer"], d["message"], d["redelivered"])
                      for d in rep["results"][-1]["deliveries"]]
        self.assertEqual(deliveries, [("a", "m1", True)])
        # unacked is sorted by (consumer, tag): b's m3(tag1), a's m2(tag2),
        # b's m4(tag2), then a's redelivered m1(tag3).
        self.assertEqual(by_name(rep, "work")["unacked"], ["m3", "m2", "m4", "m1"])

    def test_requeue_to_same_consumer_is_redelivered_first(self):
        case = make_case(
            [{"name": "e", "type": "direct"}],
            [{"name": "work"}],
            [pub(0, "e", "m1", key="k"), pub(1, "e", "m2", key="k"),
             consume(2, "work", "w", prefetch=2),
             nack(3, "w", 1, requeue=True)],
            [{"exchange": "e", "queue": "work", "key": "k"}])
        rep = evaluate_case(case)
        delivery = rep["results"][-1]["deliveries"][0]
        self.assertEqual((delivery["tag"], delivery["message"], delivery["redelivered"]),
                         (3, "m1", True))


class DeadLetterTest(unittest.TestCase):
    def _retry_case(self):
        return make_case(
            [{"name": "retry", "type": "direct"}],
            [{"name": "retry-a", "ttl": 100, "dlx": "retry", "dlrk": "to-b"},
             {"name": "retry-b", "ttl": 100, "dlx": "retry", "dlrk": "to-a"}],
            [pub(0, "retry", "r1", key="to-a"), tick(120), tick(220), tick(320)],
            [{"exchange": "retry", "queue": "retry-a", "key": "to-a"},
             {"exchange": "retry", "queue": "retry-b", "key": "to-b"}])

    def test_retry_chain_then_cycle_is_dropped(self):
        rep = evaluate_case(self._retry_case())
        first, second, third = (rep["results"][i]["dead"] for i in (1, 2, 3))
        self.assertEqual(first[0]["to"], ["retry-b"])
        self.assertEqual(first[0]["cycled"], [])
        # The second hop points back at a queue already recorded in x-death:
        # the message must not be enqueued again.
        self.assertEqual(second[0]["to"], [])
        self.assertEqual(second[0]["cycled"], ["retry-a"])
        self.assertEqual(third, [])
        self.assertEqual(by_name(rep, "retry-a")["ready"], [])
        self.assertEqual(by_name(rep, "retry-b")["ready"], [])

    def test_x_death_newest_first_with_merged_count(self):
        rep = evaluate_case(self._retry_case())
        self.assertEqual(rep["results"][2]["dead"][0]["x_death"],
                         [{"queue": "retry-b", "reason": "expired", "count": 1},
                          {"queue": "retry-a", "reason": "expired", "count": 1}])
        # RabbitMQ merges a new x-death entry whose queue/reason already
        # appears in the header instead of appending a duplicate.
        history = [{"queue": "retry-b", "reason": "expired", "count": 1},
                   {"queue": "retry-a", "reason": "expired", "count": 1}]
        merged = bump_x_death(history, "retry-b", "expired")
        self.assertEqual(merged,
                         [{"queue": "retry-b", "reason": "expired", "count": 2},
                          {"queue": "retry-a", "reason": "expired", "count": 1}])
        fresh = bump_x_death([], "retry-a", "rejected")
        self.assertEqual(fresh, [{"queue": "retry-a", "reason": "rejected", "count": 1}])

    def test_empty_dlrk_overrides_routing_key(self):
        case = make_case(
            [{"name": "e", "type": "direct"}, {"name": "dlx", "type": "direct"}],
            [{"name": "work", "dlx": "dlx", "dlrk": ""}, {"name": "parking"}],
            [pub(0, "e", "m1", key="original"), consume(1, "work", "w"),
             reject(2, "w", 1, requeue=False)],
            [{"exchange": "e", "queue": "work", "key": "original"},
             {"exchange": "dlx", "queue": "parking", "key": ""}])
        rep = evaluate_case(case)
        self.assertEqual(rep["results"][-1]["dead"][0]["to"], ["parking"])
        self.assertEqual(by_name(rep, "parking")["ready"], ["m1"])

    def test_expiry_runs_on_non_tick_events(self):
        # TTL must be reaped before every event, not only before ticks.
        case = make_case(
            [{"name": "e", "type": "direct"}, {"name": "dlx", "type": "fanout"}],
            [{"name": "work", "ttl": 100, "dlx": "dlx"}, {"name": "parking"}],
            [pub(0, "e", "m1", key="k"), pub(150, "e", "m2", key="k")],
            [{"exchange": "e", "queue": "work", "key": "k"},
             {"exchange": "dlx", "queue": "parking"}])
        rep = evaluate_case(case)
        self.assertEqual(rep["results"][1]["dead"][0]["message"], "m1")
        self.assertEqual(by_name(rep, "work")["ready"], ["m2"])
        self.assertEqual(by_name(rep, "parking")["ready"], ["m1"])


class StrictFixtureTest(unittest.TestCase):
    def test_strict_fixture_end_to_end(self):
        rep = load("strict_amqproute.json")
        results = rep["results"]
        # "#" matches zero words; duplicate topic bindings collapse to one copy.
        self.assertEqual(results[0]["routed"], ["audit"])
        self.assertEqual(results[1]["routed"], ["work"])
        self.assertEqual(results[3]["routed"], ["work"])
        self.assertEqual(results[4]["routed"], ["pdf-eu"])
        self.assertEqual(results[5]["routed"], ["audit", "pdf-eu"])
        # Prefetch 3 delivers j1, j2, j3 in order.
        self.assertEqual([d["message"] for d in results[7]["deliveries"]],
                         ["j1", "j2", "j3"])
        # nack tag 1 requeues j1 at the head; w1's free slot redelivers j1,
        # leaving j3 waiting in ready.
        self.assertEqual([(d["message"], d["redelivered"])
                          for d in results[8]["deliveries"]], [("j1", True)])
        # ack multiple tag 3 settles tags 2 (j2) and 3 (j3); j4 is delivered next.
        self.assertEqual([d["message"] for d in results[9]["deliveries"]], ["j4"])
        # reject requeue=false dead-letters the requeued j1 to the graveyard.
        self.assertEqual(results[10]["dead"][0]["message"], "j1")
        self.assertEqual(results[10]["dead"][0]["to"], ["graveyard"])
        # Delayed-retry chain: one hop then the cycle back is suppressed.
        self.assertEqual(results[12]["dead"][0]["to"], ["retry-b"])
        self.assertEqual(results[13]["dead"][0]["to"], [])
        self.assertEqual(results[13]["dead"][0]["cycled"], ["retry-a"])
        self.assertEqual(results[14]["dead"], [])
        # The last ack references a tag the consumer never held.
        self.assertEqual(results[15]["code"], "PRECONDITION_FAILED")
        snapshot = {q["name"]: (q["ready"], q["unacked"]) for q in rep["queues"]}
        self.assertEqual(snapshot["audit"], (["a1", "d2"], []))
        self.assertEqual(snapshot["graveyard"], (["j1"], []))
        self.assertEqual(snapshot["pdf-eu"], (["d1", "d2"], []))
        self.assertEqual(snapshot["retry-a"], ([], []))
        self.assertEqual(snapshot["retry-b"], ([], []))
        self.assertEqual(snapshot["work"], ([], ["j4"]))


if __name__ == "__main__":
    unittest.main()
