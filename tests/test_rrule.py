import json
from pathlib import Path
import unittest

from rrulesched import expand_schedule

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def run(case):
    return expand_schedule(case)


def occurrences(dtstart, rrule, limit=50, **extra):
    case = {"dtstart": dtstart, "rrule": rrule, "limit": limit}
    case.update(extra)
    return run(case)["occurrences"]


class BasicRRuleTests(unittest.TestCase):
    def test_basic_daily_fixture(self):
        raw = json.loads((FIXTURES / "basic_daily.json").read_text(encoding="utf-8"))
        res = expand_schedule(raw)
        self.assertTrue(res["valid"])
        self.assertEqual(
            res["occurrences"],
            [
                "2026-03-01T08:00:00Z",
                "2026-03-03T08:00:00Z",
                "2026-03-05T08:00:00Z",
                "2026-03-07T08:00:00Z",
            ],
        )

    def test_simple_weekly_step(self):
        res = expand_schedule({
            "name": "wk",
            "dtstart": "2026-01-05T09:00:00Z",
            "rrule": "FREQ=WEEKLY;COUNT=3",
        })
        self.assertTrue(res["valid"])
        self.assertEqual(
            res["occurrences"],
            ["2026-01-05T09:00:00Z", "2026-01-12T09:00:00Z", "2026-01-19T09:00:00Z"],
        )


class WeeklyStartTests(unittest.TestCase):
    """WKST must select which weeks the INTERVAL counts over (RFC 5545)."""

    def test_wkst_monday_example(self):
        self.assertEqual(
            occurrences("1997-08-05T09:00:00Z", "FREQ=WEEKLY;INTERVAL=2;COUNT=4;BYDAY=TU,SU;WKST=MO"),
            [
                "1997-08-05T09:00:00Z",
                "1997-08-10T09:00:00Z",
                "1997-08-19T09:00:00Z",
                "1997-08-24T09:00:00Z",
            ],
        )

    def test_wkst_sunday_example(self):
        self.assertEqual(
            occurrences("1997-08-05T09:00:00Z", "FREQ=WEEKLY;INTERVAL=2;COUNT=4;BYDAY=TU,SU;WKST=SU"),
            [
                "1997-08-05T09:00:00Z",
                "1997-08-17T09:00:00Z",
                "1997-08-19T09:00:00Z",
                "1997-08-31T09:00:00Z",
            ],
        )

    def test_wkst_changes_biweekly_parity_only(self):
        # DTSTART is Monday 2026-01-05.  With WKST=MO that week already
        # contains Sunday the 11th; with WKST=SU the Sunday belongs to the
        # preceding week and the first kept Sunday is the 18th.
        monday = occurrences("2026-01-05T09:00:00Z", "FREQ=WEEKLY;INTERVAL=2;COUNT=4;BYDAY=SU;WKST=MO")
        sunday = occurrences("2026-01-05T09:00:00Z", "FREQ=WEEKLY;INTERVAL=2;COUNT=4;BYDAY=SU;WKST=SU")
        self.assertEqual(monday, ["2026-01-11T09:00:00Z", "2026-01-25T09:00:00Z", "2026-02-08T09:00:00Z", "2026-02-22T09:00:00Z"])
        self.assertEqual(sunday, ["2026-01-18T09:00:00Z", "2026-02-01T09:00:00Z", "2026-02-15T09:00:00Z", "2026-03-01T09:00:00Z"])


class WeekdayAndMonthEndTests(unittest.TestCase):
    def test_first_friday_of_month(self):
        self.assertEqual(
            occurrences("1997-09-02T09:00:00Z", "FREQ=MONTHLY;COUNT=4;BYDAY=1FR"),
            ["1997-09-05T09:00:00Z", "1997-10-03T09:00:00Z", "1997-11-07T09:00:00Z", "1997-12-05T09:00:00Z"],
        )

    def test_first_and_last_sunday(self):
        self.assertEqual(
            occurrences("1997-09-07T09:00:00Z", "FREQ=MONTHLY;INTERVAL=2;COUNT=6;BYDAY=1SU,-1SU"),
            [
                "1997-09-07T09:00:00Z",
                "1997-09-28T09:00:00Z",
                "1997-11-02T09:00:00Z",
                "1997-11-30T09:00:00Z",
                "1998-01-04T09:00:00Z",
                "1998-01-25T09:00:00Z",
            ],
        )

    def test_last_weekday_of_month_with_setpos(self):
        self.assertEqual(
            occurrences("1997-09-02T09:00:00Z", "FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1;COUNT=3"),
            ["1997-09-30T09:00:00Z", "1997-10-31T09:00:00Z", "1997-11-28T09:00:00Z"],
        )

    def test_last_monday_with_setpos(self):
        self.assertEqual(
            occurrences("1997-09-01T09:00:00Z", "FREQ=MONTHLY;BYDAY=MO;BYSETPOS=-1;COUNT=3"),
            ["1997-09-29T09:00:00Z", "1997-10-27T09:00:00Z", "1997-11-24T09:00:00Z"],
        )

    def test_negative_monthday(self):
        self.assertEqual(
            occurrences("2026-01-01T09:00:00Z", "FREQ=MONTHLY;BYMONTHDAY=-1;COUNT=3"),
            ["2026-01-31T09:00:00Z", "2026-02-28T09:00:00Z", "2026-03-31T09:00:00Z"],
        )

    def test_negative_monthday_combined_with_weekday_filter(self):
        self.assertEqual(
            occurrences("1997-09-02T09:00:00Z", "FREQ=MONTHLY;BYMONTHDAY=-1;BYDAY=MO,TU,WE,TH,FR;COUNT=3"),
            ["1997-09-30T09:00:00Z", "1997-10-31T09:00:00Z", "1997-12-31T09:00:00Z"],
        )

    def test_nth_weekday_of_year(self):
        self.assertEqual(
            occurrences("1997-05-19T09:00:00Z", "FREQ=YEARLY;BYDAY=20MO;COUNT=3"),
            ["1997-05-19T09:00:00Z", "1998-05-18T09:00:00Z", "1999-05-17T09:00:00Z"],
        )


class MonthDayOverflowTests(unittest.TestCase):
    def test_31st_skips_short_months(self):
        self.assertEqual(
            occurrences("2026-01-31T09:00:00Z", "FREQ=MONTHLY;COUNT=4"),
            ["2026-01-31T09:00:00Z", "2026-03-31T09:00:00Z", "2026-05-31T09:00:00Z", "2026-07-31T09:00:00Z"],
        )

    def test_31st_does_not_roll_into_next_month(self):
        found = occurrences("2026-01-31T09:00:00Z", "FREQ=MONTHLY;COUNT=6")
        self.assertNotIn("2026-03-03T09:00:00Z", found)
        self.assertNotIn("2026-03-02T09:00:00Z", found)
        self.assertTrue(all(value.endswith("-31T09:00:00Z") for value in found))

    def test_february_29_yearly(self):
        self.assertEqual(
            occurrences("2024-02-29T09:00:00Z", "FREQ=YEARLY;COUNT=3"),
            ["2024-02-29T09:00:00Z", "2028-02-29T09:00:00Z", "2032-02-29T09:00:00Z"],
        )

    def test_january_31_yearly(self):
        self.assertEqual(
            occurrences("2026-01-31T09:00:00Z", "FREQ=YEARLY;COUNT=3"),
            ["2026-01-31T09:00:00Z", "2027-01-31T09:00:00Z", "2028-01-31T09:00:00Z"],
        )

    def test_impossible_combination_terminates_empty(self):
        self.assertEqual(occurrences("2026-01-01T09:00:00Z", "FREQ=MONTHLY;BYMONTH=2;BYMONTHDAY=31;COUNT=2"), [])


class MergePriorityTests(unittest.TestCase):
    def test_complex_fixture_merges_rdate_and_exdate(self):
        raw = json.loads((FIXTURES / "complex_schedule.json").read_text(encoding="utf-8"))
        res = expand_schedule(raw)
        self.assertTrue(res["valid"], res["error"])
        self.assertEqual(
            res["occurrences"],
            [
                "1997-08-05T09:00:00Z",
                "1997-08-17T09:00:00Z",
                "1997-08-25T09:00:00Z",
                "1997-08-31T09:00:00Z",
            ],
        )

    def test_exdate_beats_rrule_and_rdate(self):
        res = run({
            "dtstart": "2026-01-05T09:00:00Z",
            "rrule": "FREQ=DAILY;COUNT=5",
            "rdate": ["2026-01-06T09:00:00Z", "2026-01-02T09:00:00Z"],
            "exdate": ["2026-01-05T09:00:00Z", "2026-01-06T09:00:00Z"],
        })
        self.assertTrue(res["valid"], res["error"])
        self.assertEqual(
            res["occurrences"],
            [
                "2026-01-02T09:00:00Z",
                "2026-01-07T09:00:00Z",
                "2026-01-08T09:00:00Z",
                "2026-01-09T09:00:00Z",
            ],
        )

    def test_duplicates_collapse(self):
        res = run({
            "dtstart": "2026-01-05T09:00:00Z",
            "rrule": "FREQ=DAILY;COUNT=2",
            "rdate": ["2026-01-05T09:00:00Z", "2026-01-05T09:00:00Z", "2026-01-06T09:00:00Z"],
        })
        self.assertEqual(res["occurrences"], ["2026-01-05T09:00:00Z", "2026-01-06T09:00:00Z"])

    def test_window_filters_after_count(self):
        res = run({
            "dtstart": "2026-01-01T09:00:00Z",
            "rrule": "FREQ=DAILY;COUNT=5",
            "window_start": "2026-01-03T00:00:00Z",
            "window_end": "2026-01-10T00:00:00Z",
        })
        self.assertEqual(
            res["occurrences"],
            ["2026-01-03T09:00:00Z", "2026-01-04T09:00:00Z", "2026-01-05T09:00:00Z"],
        )

    def test_window_bounds_unbounded_rules(self):
        res = run({
            "dtstart": "2026-01-01T09:00:00Z",
            "rrule": "FREQ=DAILY",
            "window_start": "2026-01-10T00:00:00Z",
            "window_end": "2026-01-12T00:00:00Z",
            "limit": 5,
        })
        self.assertEqual(
            res["occurrences"],
            ["2026-01-10T09:00:00Z", "2026-01-11T09:00:00Z"],
        )


class ValidationTests(unittest.TestCase):
    def assert_invalid(self, rrule):
        res = run({"dtstart": "2026-01-01T00:00:00Z", "rrule": rrule})
        self.assertFalse(res["valid"], rrule)
        self.assertTrue(res["error"], rrule)
        self.assertEqual(res["occurrences"], [])

    def test_count_and_until_are_mutually_exclusive(self):
        self.assert_invalid("FREQ=DAILY;COUNT=3;UNTIL=20260110T000000Z")

    def test_invalid_freq(self):
        self.assert_invalid("FREQ=BOGUS;COUNT=3")

    def test_byweekno_only_with_yearly(self):
        self.assert_invalid("FREQ=MONTHLY;BYWEEKNO=3;COUNT=3")

    def test_numeric_byday_with_byweekno(self):
        self.assert_invalid("FREQ=YEARLY;BYWEEKNO=1;BYDAY=1MO")

    def test_numeric_byday_only_with_monthly_or_yearly(self):
        self.assert_invalid("FREQ=WEEKLY;BYDAY=1MO;COUNT=2")

    def test_bymonthday_not_with_weekly(self):
        self.assert_invalid("FREQ=WEEKLY;BYMONTHDAY=3;COUNT=3")

    def test_byyearday_not_with_daily_weekly_monthly(self):
        for rule in ("FREQ=DAILY;BYYEARDAY=3", "FREQ=WEEKLY;BYYEARDAY=3", "FREQ=MONTHLY;BYYEARDAY=3"):
            self.assert_invalid(rule)

    def test_bysetpos_needs_another_by_part(self):
        self.assert_invalid("FREQ=YEARLY;BYSETPOS=1")

    def test_duplicate_parts_rejected(self):
        self.assert_invalid("FREQ=DAILY;BYDAY=MO;BYDAY=TU")

    def test_out_of_range_values_rejected(self):
        for rule in (
            "FREQ=DAILY;INTERVAL=0",
            "FREQ=DAILY;COUNT=0",
            "FREQ=MONTHLY;BYMONTHDAY=32",
            "FREQ=YEARLY;BYMONTH=13",
            "FREQ=DAILY;BYHOUR=24",
            "FREQ=YEARLY;BYWEEKNO=54",
        ):
            self.assert_invalid(rule)

    def test_missing_freq(self):
        self.assert_invalid("COUNT=3")

    def test_unknown_part(self):
        self.assert_invalid("FREQ=DAILY;BYFOO=1")


if __name__ == "__main__":
    unittest.main()
