"""Scenario tests for the dhcplease DHCPv4 server state machine.

These tests pin the fixes for the four symptoms described in the task,
against RFC 2131 chapters 3-4 and the input/output contract in README.md:

* statically bound devices (printers) must always receive their bound IP and
  static addresses must never be handed out from the dynamic pool;
* addresses reported via DHCPDECLINE are quarantined for decline_hold and
  are not reallocated until the quarantine expires;
* leases, offers and quarantines whose expiry is <= the event time are
  reclaimed before each event (expired leases must not linger);
* REQUEST handling follows the RFC roles (SELECTING / INIT-REBOOT /
  RENEWING / REBINDING): wrong server-id is silent (IGNORED), valid renewals
  ACK and re-base T1/T2, dead/foreign leases NAK; STATUS reports BOUND /
  RENEWING / REBINDING / NONE per RFC 2131 §4.4.5.
"""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import dhcplease_check  # noqa: E402
from dhcplease import LeaseError, evaluate_case  # noqa: E402

FIXTURES = ROOT / "fixtures"
NET = "10.0.0.0/24"
SERVER = "10.0.0.1"
MAC_A = "00:11:22:33:44:01"
MAC_B = "00:11:22:33:44:02"
MAC_C = "00:11:22:33:44:03"
MAC_P = "00:aa:bb:cc:dd:01"


def ev(t, typ, mac=MAC_A, **kw):
    """Build one event document; ``net`` is added explicitly by callers."""
    document = {"t": t, "type": typ, "mac": mac}
    document.update(kw)
    return document


def base_doc(events, **overrides):
    document = {
        "name": "scenario",
        "server_id": SERVER,
        "subnets": [{"cidr": NET, "pool": ["10.0.0.10", "10.0.0.20"], "lease_time": 1000}],
        "events": events,
    }
    document.update(overrides)
    return document


def run(events, **overrides):
    return evaluate_case(base_doc(events, **overrides))


def replies(report):
    return [item["reply"] for item in report["results"]]


def discover(t, mac=MAC_A, requested=None):
    kw = {"net": NET}
    if requested is not None:
        kw["requested_ip"] = requested
    return ev(t, "DISCOVER", mac, **kw)


def selecting(t, ip, mac=MAC_A, server_id=SERVER):
    return ev(t, "REQUEST", mac, net=NET, server_id=server_id, requested_ip=ip)


def reboot(t, ip, mac=MAC_A):
    return ev(t, "REQUEST", mac, net=NET, requested_ip=ip)


def renew(t, ip, mac=MAC_A):
    return ev(t, "REQUEST", mac, net=NET, ciaddr=ip)


def ack_lease(t0=0, ip="10.0.0.10", mac=MAC_A):
    """DISCOVER + matching SELECTING REQUEST that establishes a lease.

    The subnet/lease duration is supplied by the calling document.
    """
    return [discover(t0, mac), selecting(t0 + 1, ip, mac)]


class StaticBindingTest(unittest.TestCase):
    def test_static_mac_receives_bound_ip_even_when_pool_has_earlier_free(self):
        report = run([discover(0, MAC_P)],
                     static=[{"mac": MAC_P, "ip": "10.0.0.15"}])
        self.assertEqual(replies(report), ["OFFER"])
        self.assertEqual(report["results"][0]["ip"], "10.0.0.15")
        self.assertEqual(report["offers"], [{"ip": "10.0.0.15", "mac": MAC_P, "until": 60}])

    def test_static_address_is_reserved_against_dynamic_allocation(self):
        # Static binding sits on the very first pool address.
        static = [{"mac": MAC_P, "ip": "10.0.0.10"}]
        report = run([discover(0, MAC_A), discover(1, MAC_P)], static=static)
        self.assertEqual([r["ip"] for r in report["results"]],
                         ["10.0.0.11", "10.0.0.10"])
        # The dynamic client must never have been offered the printer's IP.
        self.assertEqual(report["offers"][0]["ip"], "10.0.0.10")
        self.assertEqual(report["offers"][0]["mac"], MAC_P)

    def test_static_client_selecting_request_is_acked(self):
        static = [{"mac": MAC_P, "ip": "10.0.0.15"}]
        events = [discover(0, MAC_P), selecting(1, "10.0.0.15", MAC_P)]
        report = run(events, static=static)
        self.assertEqual(replies(report), ["OFFER", "ACK"])
        lease = report["leases"][0]
        self.assertEqual((lease["ip"], lease["mac"], lease["start"]),
                         ("10.0.0.15", MAC_P, 1))
        self.assertEqual(lease["t1"], 501)   # 1 + 1000 // 2
        self.assertEqual(lease["t2"], 876)    # 1 + 1000 * 7 // 8
        self.assertEqual(lease["expires"], 1001)

    def test_reboot_request_without_discover_is_confirmed_by_static_binding(self):
        # Printer rebooted and speaks INIT-REBOOT directly (requested only).
        static = [{"mac": MAC_P, "ip": "10.0.0.15"}]
        report = run([reboot(10, "10.0.0.15", MAC_P)], static=static)
        self.assertEqual(replies(report), ["ACK"])
        self.assertEqual(report["results"][0]["ip"], "10.0.0.15")
        self.assertEqual(report["leases"][0]["mac"], MAC_P)

    def test_static_validation(self):
        def invalid(static, **over):
            with self.assertRaises(LeaseError):
                run([ev(0, "STATUS", MAC_A)], static=static, **over)

        invalid([{"mac": MAC_P, "ip": "10.0.0.10"},
                 {"mac": MAC_P, "ip": "10.0.0.11"}])            # duplicate MAC
        invalid([{"mac": MAC_P, "ip": "10.0.0.10"},
                 {"mac": MAC_B, "ip": "10.0.0.10"}])            # duplicate IP
        invalid([{"mac": MAC_P, "ip": SERVER}])                   # equals server_id
        invalid([{"mac": MAC_P, "ip": "192.168.9.9"}])             # outside subnet
        invalid([{"mac": "bad-mac", "ip": "10.0.0.10"}])          # malformed MAC


class DeclineQuarantineTest(unittest.TestCase):
    def test_decline_records_quarantine_with_hold_ttl(self):
        report = run([ev(0, "DECLINE", MAC_A, requested_ip="10.0.0.10")])
        self.assertEqual(replies(report), ["DECLINED"])
        self.assertEqual(report["results"][0]["ip"], "10.0.0.10")
        self.assertEqual(report["quarantine"], [{"ip": "10.0.0.10", "until": 600}])

    def test_declined_address_is_skipped_by_later_dynamic_discover(self):
        report = run([ev(0, "DECLINE", MAC_A, requested_ip="10.0.0.10"),
                      discover(1, MAC_B)], decline_hold=100)
        self.assertEqual(replies(report), ["DECLINED", "OFFER"])
        # Ascending scan skips quarantined .10 and offers .11.
        self.assertEqual(report["results"][1]["ip"], "10.0.0.11")
        self.assertEqual(report["quarantine"], [{"ip": "10.0.0.10", "until": 100}])

    def test_quarantine_expires_exactly_at_until(self):
        declined = [ev(0, "DECLINE", MAC_A, requested_ip="10.0.0.10")]
        before = run(declined + [discover(99, MAC_B)], decline_hold=100)
        self.assertEqual(before["results"][1]["ip"], "10.0.0.11")
        self.assertEqual(before["quarantine"], [{"ip": "10.0.0.10", "until": 100}])

        at_boundary = run(declined + [discover(100, MAC_B)], decline_hold=100)
        # Reclamation uses expires <= t, so at t == until the address is free.
        self.assertEqual(at_boundary["results"][1]["ip"], "10.0.0.10")
        self.assertEqual(at_boundary["quarantine"], [])

    def test_decline_of_active_lease_drops_lease_and_quarantines(self):
        events = ack_lease(0, "10.0.0.10", MAC_A)
        events.append(ev(2, "DECLINE", MAC_A, requested_ip="10.0.0.10"))
        report = run(events, decline_hold=100)
        self.assertEqual(replies(report), ["OFFER", "ACK", "DECLINED"])
        self.assertEqual(report["leases"], [])
        self.assertEqual(report["quarantine"], [{"ip": "10.0.0.10", "until": 102}])

    def test_quarantine_snapshot_sorted_by_address(self):
        report = run([ev(0, "DECLINE", MAC_A, requested_ip="10.0.0.12"),
                      ev(0, "DECLINE", MAC_B, requested_ip="10.0.0.10")])
        self.assertEqual([q["ip"] for q in report["quarantine"]],
                         ["10.0.0.10", "10.0.0.12"])


class ReclamationTest(unittest.TestCase):
    def test_expired_lease_is_reclaimed_before_status(self):
        short_subnets = [{"cidr": NET, "pool": ["10.0.0.10", "10.0.0.20"], "lease_time": 100}]
        # ACK at t=1 with L=100 -> t1=51, t2=88, expires=101.
        doc = base_doc(ack_lease(0, "10.0.0.10", MAC_A) + [ev(100, "STATUS", MAC_A)],
                       subnets=short_subnets)
        report = evaluate_case(doc)
        status = report["results"][-1]
        self.assertEqual(status["phase"], "REBINDING")  # t=100 >= t2=88
        self.assertEqual(report["leases"][0]["expires"], 101)

        doc_expired = base_doc(ack_lease(0, "10.0.0.10", MAC_A) + [ev(101, "STATUS", MAC_A)],
                               subnets=short_subnets)
        expired = evaluate_case(doc_expired)
        self.assertEqual(expired["results"][-1]["phase"], "NONE")
        self.assertIsNone(expired["results"][-1]["ip"])
        self.assertEqual(expired["leases"], [])

    def test_renewal_after_expiry_is_nak_not_resurrection(self):
        doc = base_doc(ack_lease(0, "10.0.0.10", MAC_A)
                       + [renew(102, "10.0.0.10", MAC_A)],
                       subnets=[{"cidr": NET, "pool": ["10.0.0.10", "10.0.0.20"],
                                 "lease_time": 100}])
        report = evaluate_case(doc)
        self.assertEqual(replies(report)[-1], "NAK")
        self.assertEqual(report["results"][-1]["ip"], "10.0.0.10")
        self.assertEqual(report["leases"], [])

    def test_expired_offer_reserves_address_until_hold(self):
        report = run([discover(0, MAC_A), discover(29, MAC_B)], offer_hold=30)
        # A's offer (.10, until 30) still blocks at t=29.
        self.assertEqual(report["results"][1]["ip"], "10.0.0.11")
        boundary = run([discover(0, MAC_A), discover(30, MAC_B)], offer_hold=30)
        # At t == until the offer is reclaimed and .10 is allocatable.
        self.assertEqual(boundary["results"][1]["ip"], "10.0.0.10")

    def test_offer_hold_value_is_used(self):
        report = run([discover(10, MAC_A)], offer_hold=30)
        self.assertEqual(report["offers"], [{"ip": "10.0.0.10", "mac": MAC_A, "until": 40}])


class TimerAndPhaseTest(unittest.TestCase):
    def test_t1_t2_use_floor_halves(self):
        report = run(ack_lease(2, "10.0.0.10", MAC_A))  # ACK at t=3, L=1000
        lease = report["leases"][0]
        self.assertEqual((lease["start"], lease["t1"], lease["t2"], lease["expires"]),
                         (3, 503, 878, 1003))

    def test_status_phase_transitions_match_rfc445(self):
        # DISCOVER and ACK both at t=0 with L=100: t1=50, t2=87, expires=100.
        events = [discover(0, MAC_A), selecting(0, "10.0.0.10", MAC_A)]
        events += [ev(t, "STATUS", MAC_A) for t in (49, 50, 87, 99)]
        doc = base_doc(events, subnets=[{"cidr": NET, "pool": ["10.0.0.10", "10.0.0.20"],
                                         "lease_time": 100}])
        report = evaluate_case(doc)
        self.assertEqual([r["phase"] for r in report["results"][2:]],
                         ["BOUND", "RENEWING", "REBINDING", "REBINDING"])

    def test_status_unknown_mac_is_none(self):
        report = run([ev(5, "STATUS", MAC_C)])
        self.assertEqual(report["results"][0]["phase"], "NONE")
        self.assertIsNone(report["results"][0]["ip"])

    def test_renew_after_t2_acks_and_rebases_timers(self):
        doc = base_doc([discover(0, MAC_A), selecting(0, "10.0.0.10", MAC_A),
                        renew(90, "10.0.0.10", MAC_A)],
                       subnets=[{"cidr": NET, "pool": ["10.0.0.10", "10.0.0.20"],
                                 "lease_time": 100}])
        report = evaluate_case(doc)
        ack = report["results"][-1]
        self.assertEqual(ack["reply"], "ACK")
        self.assertEqual((ack["t1"], ack["t2"], ack["expires"]), (140, 177, 190))
        self.assertEqual(report["leases"][0]["start"], 90)


class RequestRoleTest(unittest.TestCase):
    def test_request_for_other_server_is_silent_ignored(self):
        events = [discover(0, MAC_A),
                  ev(1, "REQUEST", MAC_A, net=NET, server_id="10.0.0.99",
                     requested_ip="10.0.0.10")]
        report = run(events)
        self.assertEqual(replies(report), ["OFFER", "IGNORED"])
        # Silent discard must not commit a lease or clear our outstanding offer.
        self.assertEqual(report["leases"], [])
        self.assertEqual(report["offers"], [{"ip": "10.0.0.10", "mac": MAC_A, "until": 60}])

    def test_selecting_conflict_with_foreign_lease_is_nak(self):
        events = ack_lease(0, "10.0.0.10", MAC_A)
        events.append(selecting(2, "10.0.0.10", MAC_B))
        report = run(events)
        self.assertEqual(replies(report)[-1], "NAK")
        self.assertEqual(report["results"][-1]["ip"], "10.0.0.10")
        self.assertEqual([l["mac"] for l in report["leases"]], [MAC_A])

    def test_init_reboot_with_matching_lease_acks(self):
        events = ack_lease(0, "10.0.0.10", MAC_A)
        events.append(reboot(10, "10.0.0.10", MAC_A))
        report = run(events)
        self.assertEqual(replies(report)[-1], "ACK")
        # The successful reboot confirmation re-bases the lease at event time.
        self.assertEqual(report["leases"][0]["start"], 10)

    def test_init_reboot_for_foreign_address_is_nak(self):
        events = ack_lease(0, "10.0.0.10", MAC_A)
        events.append(reboot(5, "10.0.0.10", MAC_B))
        report = run(events)
        self.assertEqual(replies(report)[-1], "NAK")

    def test_init_reboot_for_unknown_free_address_is_ignored(self):
        # Single-server replay: no lease and no static binding for this claim.
        report = run([reboot(5, "10.0.0.20", MAC_C)])
        self.assertEqual(replies(report), ["IGNORED"])
        self.assertEqual(report["leases"], [])

    def test_renew_with_foreign_mac_is_nak(self):
        events = ack_lease(0, "10.0.0.10", MAC_A)
        events.append(renew(5, "10.0.0.10", MAC_B))
        report = run(events)
        self.assertEqual(replies(report)[-1], "NAK")

    def test_release_flow_and_unknown_release_ignored(self):
        events = ack_lease(0, "10.0.0.10", MAC_A)
        events.append(ev(10, "RELEASE", MAC_A, ciaddr="10.0.0.10"))
        events.append(ev(11, "RELEASE", MAC_A, ciaddr="10.0.0.10"))
        events.append(ev(12, "RELEASE", MAC_B, ciaddr="10.0.0.10"))
        report = run(events)
        self.assertEqual(replies(report), ["OFFER", "ACK", "RELEASED", "IGNORED", "IGNORED"])
        self.assertEqual(report["results"][2]["ip"], "10.0.0.10")
        self.assertEqual(report["leases"], [])


class StrictFixtureRegressionTest(unittest.TestCase):
    """The shipped strict fixture reproduces every reported production symptom."""

    @classmethod
    def setUpClass(cls):
        cls.report = evaluate_case(json.loads((FIXTURES / "strict_dhcplease.json").read_text(encoding="utf-8")))

    def test_overall_reply_sequence(self):
        self.assertEqual(replies(self.report), [
            "OFFER",      # 0 mac01 DISCOVER -> dynamic .10
            "OFFER",      # 1 mac03 printer DISCOVER -> static .11
            "ACK",        # 2 mac01 SELECTING .12
            "DECLINED",   # 3 mac01 DECLINE .12 -> quarantine 300s
            "OFFER",      # 4 mac02 DISCOVER -> ascending .10 (requested .14 ignored)
            "IGNORED",    # 5 mac02 REQUEST names server 10.20.0.99
            "OFFER",      # 6 mac01 DISCOVER after decline -> .13 (.12 quarantined)
            "ACK",        # 7 mac01 SELECTING .13
            "ACK",        # 8 printer mac03 SELECTING static .11
            "NAK",        # 9 mac04 INIT-REBOOT claims mac01's .13
            "NAK",        # 10 mac03 INIT-REBOOT claims mac01's .13
            "STATUS",     # 11 mac01 at t=600 -> RENEWING
            "STATUS",     # 12 mac03 at t=884 -> REBINDING (past T2=882)
            "ACK",        # 13 mac03 REBIND renew ciaddr .11 at t=900
            "STATUS",     # 14 mac01 at t=1010 -> .13 expired at 1006 -> NONE
            "OFFER",      # 15 mac04 DISCOVER -> .10, hold=30 -> until 1041
            "NAK",        # 16 mac01 rebind ciaddr .13 after reclamation
        ])

    def test_phases_at_key_timestamps(self):
        results = self.report["results"]
        self.assertEqual(results[11]["phase"], "RENEWING")
        self.assertEqual((results[11]["t1"], results[11]["t2"], results[11]["expires"]),
                         (506, 881, 1006))
        self.assertEqual(results[12]["phase"], "REBINDING")
        self.assertEqual(results[12]["ip"], "10.20.0.11")
        self.assertEqual(results[13]["reply"], "ACK")
        self.assertEqual((results[13]["t1"], results[13]["t2"], results[13]["expires"]),
                         (1400, 1775, 1900))
        self.assertEqual(results[14]["phase"], "NONE")
        self.assertIsNone(results[14]["ip"])
        self.assertEqual(results[16]["reply"], "NAK")
        self.assertEqual(results[16]["ip"], "10.20.0.13")

    def test_final_snapshot(self):
        self.assertEqual(self.report["leases"], [{
            "ip": "10.20.0.11", "mac": "00:1a:2b:3c:4d:03",
            "start": 900, "t1": 1400, "t2": 1775, "expires": 1900}])
        self.assertEqual(self.report["offers"], [
            {"ip": "10.20.0.10", "mac": "00:1a:2b:3c:4d:04", "until": 1041}])
        # .12 quarantine (until 302) was reaped at the t=600 STATUS event.
        self.assertEqual(self.report["quarantine"], [])

    def test_mac_addresses_normalized_to_lowercase(self):
        macs = {r["mac"] for r in self.report["results"]}
        self.assertIn("00:1a:2b:3c:4d:04", macs)
        self.assertNotIn("00:1A:2B:3C:4D:04", macs)

    def test_static_printer_never_receives_dynamic_address(self):
        # The statically bound printer mac03 is offered/ACKed its .11 binding.
        self.assertEqual(self.report["results"][1]["ip"], "10.20.0.11")
        self.assertEqual(self.report["results"][8]["ip"], "10.20.0.11")


class SchemaValidationTest(unittest.TestCase):
    def valid_doc(self, events=None, **over):
        return base_doc([ev(0, "STATUS", MAC_A)] if events is None else events, **over)

    def assertInvalid(self, doc):
        with self.assertRaises(LeaseError):
            evaluate_case(doc)

    def test_top_level_fields(self):
        self.assertInvalid({"server_id": SERVER, "subnets": [{"cidr": NET, "pool": ["10.0.0.10", "10.0.0.20"]}],
                            "events": [ev(0, "STATUS")]})  # missing name
        self.assertInvalid(self.valid_doc(name=""))
        self.assertInvalid(self.valid_doc(name=123))
        self.assertInvalid(self.valid_doc(server_id="not-an-ip"))
        self.assertInvalid(self.valid_doc(server_id="10.0.0.256"))

    def test_subnet_rules(self):
        self.assertInvalid(self.valid_doc(subnets=[]))
        self.assertInvalid(self.valid_doc(subnets=[{"cidr": "10.0.0.1/24",
                                                    "pool": ["10.0.0.10", "10.0.0.20"]}]))
        self.assertInvalid(self.valid_doc(subnets=[{"cidr": "10.0.0.0/31",
                                                    "pool": ["10.0.0.0", "10.0.0.1"]}]))
        self.assertInvalid(self.valid_doc(subnets=[
            {"cidr": "10.0.0.0/24", "pool": ["10.0.0.10", "10.0.0.20"]},
            {"cidr": "10.0.0.0/25", "pool": ["10.0.0.10", "10.0.0.20"]}]))
        self.assertInvalid(self.valid_doc(subnets=[{"cidr": NET,
                                                    "pool": ["10.0.1.5", "10.0.1.9"]}]))
        self.assertInvalid(self.valid_doc(subnets=[{"cidr": NET,
                                                    "pool": ["10.0.0.20", "10.0.0.10"]}]))
        self.assertInvalid(self.valid_doc(subnets=[{"cidr": NET, "pool": ["10.0.0.10"]}]))
        self.assertInvalid(self.valid_doc(subnets=[{"cidr": NET, "pool": ["10.0.0.10", "10.0.0.20"],
                                                    "lease_time": 0}]))
        self.assertInvalid(self.valid_doc(subnets=[{"cidr": NET, "pool": ["10.0.0.10", "10.0.0.20"],
                                                    "lease_time": -5}]))

    def test_hold_durations_must_be_positive_ints(self):
        self.assertInvalid(self.valid_doc(offer_hold=0))
        self.assertInvalid(self.valid_doc(decline_hold=-1))
        self.assertInvalid(self.valid_doc(offer_hold="60"))

    def test_event_time_and_mac(self):
        self.assertInvalid(self.valid_doc(events=[ev(-1, "STATUS")]))
        self.assertInvalid(self.valid_doc(events=[ev(1.5, "STATUS")]))
        self.assertInvalid(self.valid_doc(events=[ev(5, "STATUS"), ev(4, "STATUS")]))
        self.assertInvalid(self.valid_doc(events=[ev(0, "BOGUS")]))
        self.assertInvalid(self.valid_doc(events=[ev(0, "STATUS", mac="00:11:22:33:44")]))
        self.assertInvalid(self.valid_doc(events=[ev(0, "STATUS", mac="zz:11:22:33:44:01")]))

    def test_discovery_and_request_require_configured_net(self):
        self.assertInvalid(self.valid_doc(events=[ev(0, "DISCOVER", MAC_A)]))
        # REQUEST with valid combo but no net.
        self.assertInvalid(self.valid_doc(events=[
            {"t": 1, "type": "REQUEST", "mac": MAC_A,
             "server_id": SERVER, "requested_ip": "10.0.0.10"}]))
        # net references a CIDR that is not configured.
        self.assertInvalid(self.valid_doc(events=[
            {"t": 0, "type": "DISCOVER", "mac": MAC_A, "net": "192.168.99.0/24"}]))

    def test_request_combo_rules(self):
        bad_combos = [
            {"t": 1, "type": "REQUEST", "mac": MAC_A, "net": NET, "server_id": SERVER},
            {"t": 1, "type": "REQUEST", "mac": MAC_A, "net": NET, "server_id": SERVER,
             "ciaddr": "10.0.0.10"},
            {"t": 1, "type": "REQUEST", "mac": MAC_A, "net": NET,
             "requested_ip": "10.0.0.10", "ciaddr": "10.0.0.10"},
            {"t": 1, "type": "REQUEST", "mac": MAC_A, "net": NET, "server_id": SERVER,
             "requested_ip": "10.0.0.10", "ciaddr": "10.0.0.10"},
        ]
        for combo in bad_combos:
            self.assertInvalid(self.valid_doc(events=[combo]))

    def test_release_and_decline_required_fields(self):
        self.assertInvalid(self.valid_doc(events=[ev(0, "RELEASE", MAC_A)]))
        self.assertInvalid(self.valid_doc(events=[ev(0, "DECLINE", MAC_A)]))
        self.assertInvalid(self.valid_doc(events=[ev(0, "DECLINE", MAC_A, requested_ip="not-ip")]))

    def test_empty_events_still_rejected(self):
        self.assertInvalid(self.valid_doc(events=[]))


class CliEntryTest(unittest.TestCase):
    def test_no_arguments_prints_usage_and_exits_2(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = dhcplease_check.main([])
        self.assertEqual(rc, 2)
        self.assertIn("usage", stderr.getvalue())

    def test_fixture_arguments_produce_ordered_json_array(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = dhcplease_check.main([str(FIXTURES / "strict_dhcplease.json"),
                                       str(FIXTURES / "basic_dhcplease.json")])
        self.assertEqual(rc, 0)
        reports = json.loads(stdout.getvalue())
        self.assertEqual([r["name"] for r in reports],
                         ["strict_dhcplease", "basic_dhcplease"])
        self.assertTrue(all(r["valid"] for r in reports))

    def test_missing_file_reports_invalid_and_exits_1(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = dhcplease_check.main([str(ROOT / "does_not_exist.json")])
        self.assertEqual(rc, 1)
        report = json.loads(stdout.getvalue())[0]
        self.assertFalse(report["valid"])
        self.assertIsNone(report["results"])
        self.assertIsNone(report["leases"])
        self.assertIsNone(report["offers"])
        self.assertIsNone(report["quarantine"])


if __name__ == "__main__":
    unittest.main()
