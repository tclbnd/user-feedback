import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from feednorm import FeedError, normalize_case
from feednorm_check import main as cli_main

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

ATOM_NS = 'xmlns="http://www.w3.org/2005/Atom"'


def load(name):
    return normalize_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def source(sid, xml, base="https://example.org/feed.xml", fmt=None):
    return {"id": sid, "base": base, "xml": xml}


def atom(body, extra=""):
    return f"<feed {ATOM_NS} {extra}>{body}</feed>"


def atom_entry(eid, updated, body="", title=None):
    title = f"<title>{title}</title>" if title is not None else ""
    return (f"<entry><id>{eid}</id><updated>{updated}</updated>"
            f"{title}{body}</entry>")


def rss(body, extra=""):
    return f'<rss version="2.0"><channel {extra}>{body}</channel></rss>'


def rss_item(title, body=""):
    return f"<item><title>{title}</title>{body}</item>"


def case(*sources_, name="case"):
    return {"name": name, "sources": list(sources_)}


def entries_of(payload):
    return normalize_case(payload)["entries"]


class BasicFeedsTest(unittest.TestCase):
    def test_sources(self):
        rep = load("basic_feeds.json")
        self.assertEqual([(s["id"], s["format"], s["count"]) for s in rep["sources"]],
                         [("news", "rss", 2), ("blog", "atom", 2)])

    def test_timeline_order(self):
        rep = load("basic_feeds.json")
        self.assertEqual([e["title"] for e in rep["entries"]],
                         ["Release 2.4", "Rate decision announced", "Weather update", "We are hiring"])
        self.assertEqual(rep["duplicates"], 0)

    def test_utc_times(self):
        rep = load("basic_feeds.json")
        weather = rep["entries"][2]
        self.assertEqual(weather["updated"], "2026-03-02T17:00:00Z")
        self.assertEqual(weather["link"], "https://news.example.com/2026/03/weather")
        self.assertIsNone(rep["entries"][3]["published"])

    def test_missing_sources(self):
        with self.assertRaises(FeedError):
            normalize_case({"name": "empty", "sources": []})


class MixedFixturesTest(unittest.TestCase):
    def setUp(self):
        self.rep = load("mixed_feeds.json")

    def test_source_metadata(self):
        self.assertEqual(
            [(s["id"], s["format"], s["title"], s["link"], s["count"]) for s in self.rep["sources"]],
            [("eng", "atom", "Engineering & Ops", "https://eng.example.com/blog/", 2),
             ("ops", "rss", "Ops Status", "https://ops.example.net/incidents/", 3)])

    def test_cross_format_dedup_keeps_latest(self):
        self.assertEqual(self.rep["duplicates"], 1)
        ids = [e["id"] for e in self.rep["entries"]]
        self.assertEqual(ids.count("tag:eng.example.com,2026:release"), 1)
        winner = next(e for e in self.rep["entries"] if e["id"] == "tag:eng.example.com,2026:release")
        self.assertEqual(winner["source"], "eng")
        self.assertEqual(winner["updated"], "2026-03-03T02:00:00Z")

    def test_timeline_order_and_null_updated_last(self):
        self.assertEqual([e["title"] for e in self.rep["entries"]],
                         ["Faster builds & caches", "On-call rotation",
                          "Database maintenance", "Status page moved"])
        self.assertIsNone(self.rep["entries"][-1]["updated"])

    def test_xml_base_chain_resolves_link(self):
        release = self.rep["entries"][0]
        self.assertEqual(release["link"],
                         "https://eng.example.com/blog/2026/03/release?x=1")
        oncall = self.rep["entries"][1]
        self.assertEqual(oncall["link"], "https://eng.example.com/oncall#2026")

    def test_text_constructs_normalized_to_plain_text(self):
        release = self.rep["entries"][0]
        self.assertEqual(release["title"], "Faster builds & caches")
        self.assertEqual(release["summary"], "Cache hits doubled after the rollout.")

    def test_utc_normalization_with_offsets_and_two_digit_year(self):
        self.assertEqual(self.rep["entries"][0]["published"], "2026-03-02T12:00:00Z")
        maint = next(e for e in self.rep["entries"] if e["id"] == "ops-maint-7")
        self.assertEqual(maint["published"], "2026-03-03T02:00:00Z")

    def test_non_permalink_guid_is_not_a_link(self):
        maint = next(e for e in self.rep["entries"] if e["id"] == "ops-maint-7")
        self.assertIsNone(maint["link"])
        moved = next(e for e in self.rep["entries"] if e["id"] == "/status/v2")
        self.assertEqual(moved["link"], "https://ops.example.net/status/v2")


class AtomParseTest(unittest.TestCase):
    def test_alternate_link_preferred_and_default_rel(self):
        xml = atom(
            atom_entry("urn:x:1", "2026-01-01T00:00:00Z",
                       '<link rel="edit" href="/api/1"/>'
                       '<link rel="alternate" href="/posts/1"/>'
                       '<link href="/posts/default"/>'))
        entry = entries_of(case(source("a", xml)))[0]
        self.assertEqual(entry["link"], "https://example.org/posts/1")

    def test_self_link_only_yields_null_entry_link(self):
        xml = atom(atom_entry("urn:x:2", "2026-01-01T00:00:00Z",
                              '<link rel="self" href="/self/2"/>'))
        self.assertIsNone(entries_of(case(source("a", xml)))[0]["link"])

    def test_missing_id_or_updated_is_invalid(self):
        no_id = atom('<entry><updated>2026-01-01T00:00:00Z</updated></entry>')
        no_updated = atom('<entry><id>urn:x:3</id></entry>')
        blank_id = atom('<entry><id>  </id><updated>2026-01-01T00:00:00Z</updated></entry>')
        for xml in (no_id, no_updated, blank_id):
            with self.assertRaises(FeedError):
                normalize_case(case(source("a", xml)))

    def test_unknown_text_type_is_invalid(self):
        xml = atom('<entry><id>urn:x:4</id><updated>2026-01-01T00:00:00Z</updated>'
                   '<title type="markdown"># hi</title></entry>')
        with self.assertRaises(FeedError):
            normalize_case(case(source("a", xml)))

    def test_xhtml_summary_text_and_whitespace_fold(self):
        xml = atom(
            '<entry><id>urn:x:5</id><updated>2026-01-01T00:00:00Z</updated>'
            '<title type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml">Hello '
            '<strong>world</strong></div></title>'
            '<summary type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml">Line one\n'
            '   <em>Line</em> two</div></summary></entry>')
        entry = entries_of(case(source("a", xml)))[0]
        self.assertEqual(entry["title"], "Hello world")
        self.assertEqual(entry["summary"], "Line one Line two")

    def test_html_text_construct_decodes_entities_and_drops_tags(self):
        xml = atom('<entry><id>urn:x:6</id><updated>2026-01-01T00:00:00Z</updated>'
                   '<title type="html">A &amp; B &lt;tag&gt; C</title></entry>')
        self.assertEqual(entries_of(case(source("a", xml)))[0]["title"], "A & B C")

    def test_entry_xml_base_applies_to_relative_href(self):
        xml = atom(
            atom_entry("urn:x:7", "2026-01-01T00:00:00Z",
                       '<link rel="alternate" href="detail"/>'),
            extra='xml:base="https://blog.example.net/2026/"')
        entry = entries_of(case(source("a", xml)))[0]
        self.assertEqual(entry["link"], "https://blog.example.net/2026/detail")

    def test_feed_link_uses_feed_level_base(self):
        xml = atom('<title>Feed</title><link rel="alternate" href="index.html"/>'
                   '<entry><id>urn:x:8</id><updated>2026-01-01T00:00:00Z</updated></entry>',
                   extra='xml:base="https://blog.example.net/feed/"')
        rep = normalize_case(case(source("a", xml)))
        self.assertEqual(rep["sources"][0]["link"], "https://blog.example.net/feed/index.html")

    def test_link_elements_own_xml_base_stacks(self):
        xml = atom(
            '<entry><id>urn:x:8b</id><updated>2026-01-01T00:00:00Z</updated>'
            '<link rel="alternate" xml:base="sub/" href="p/1"/></entry>',
            extra='xml:base="https://a.example.com/root/"')
        entry = entries_of(case(source("a", xml)))[0]
        self.assertEqual(entry["link"], "https://a.example.com/root/sub/p/1")

    def test_published_missing_is_null_and_fractional_seconds_truncated(self):
        xml = atom(atom_entry("urn:x:9", "2026-01-01T08:30:45.750Z"))
        entry = entries_of(case(source("a", xml)))[0]
        self.assertIsNone(entry["published"])
        self.assertEqual(entry["updated"], "2026-01-01T08:30:45Z")

    def test_missing_summary_and_title_are_null(self):
        xml = atom(atom_entry("urn:x:10", "2026-01-01T00:00:00Z"))
        entry = entries_of(case(source("a", xml)))[0]
        self.assertIsNone(entry["summary"])
        self.assertIsNone(entry["title"])


class RssParseTest(unittest.TestCase):
    def test_default_permalink_guid_resolves_relative(self):
        xml = rss(rss_item("Moved", '<guid>status/v2</guid>'),
                  extra='xml:base="https://ops.example.net/incidents/"')
        entry = entries_of(case(source("r", xml)))[0]
        self.assertEqual(entry["link"], "https://ops.example.net/incidents/status/v2")
        self.assertEqual(entry["id"], "status/v2")

    def test_explicit_non_permalink_guid_keeps_link_null(self):
        xml = rss(rss_item("Maint", '<guid isPermaLink="false">maint-7</guid>'))
        entry = entries_of(case(source("r", xml)))[0]
        self.assertIsNone(entry["link"])
        self.assertEqual(entry["id"], "maint-7")

    def test_link_drives_id_when_guid_missing(self):
        xml = rss(rss_item("No guid", '<link>/posts/9</link>'))
        entry = entries_of(case(source("r", xml, base="https://site.example.com/rss.xml")))[0]
        self.assertEqual(entry["link"], "https://site.example.com/posts/9")
        self.assertEqual(entry["id"], "https://site.example.com/posts/9")

    def test_no_link_no_guid_yields_null_id_and_link(self):
        xml = rss(rss_item("Lonely", "<description>hi</description>"))
        entry = entries_of(case(source("r", xml)))[0]
        self.assertIsNone(entry["id"])
        self.assertIsNone(entry["link"])

    def test_description_treated_as_html(self):
        xml = rss(rss_item("Post", "<description>&lt;p&gt;Rolled &lt;b&gt;back&lt;/b&gt;.&lt;/p&gt;</description>"))
        self.assertEqual(entries_of(case(source("r", xml)))[0]["summary"], "Rolled back.")

    def test_cdata_description_and_relative_item_link(self):
        xml = rss(rss_item("CDATA post", "<link>../p/2</link>"
                                         "<description><![CDATA[<p>keep <b>this</b> text</p>]]></description>"),
                  extra='xml:base="https://r.example.net/n/"')
        entry = entries_of(case(source("r", xml)))[0]
        self.assertEqual(entry["link"], "https://r.example.net/p/2")
        self.assertEqual(entry["summary"], "keep this text")

    def test_item_without_title_and_description_is_invalid(self):
        with self.assertRaises(FeedError):
            normalize_case(case(source("r", rss(rss_item("", "<link>/x</link>")))))

    def test_channel_xml_base_applies_to_channel_link(self):
        xml = rss("<title>Status</title><link>.</link>",
                  extra='xml:base="https://ops.example.net/incidents/"')
        rep = normalize_case(case(source("r", xml)))
        self.assertEqual(rep["sources"][0]["link"], "https://ops.example.net/incidents/")

    def test_count_is_pre_dedup(self):
        item = rss_item("Dup", "<guid>shared-id</guid><pubDate>Tue, 03 Mar 2026 02:00:00 GMT</pubDate>")
        rep = normalize_case(case(source("r", rss(item + item))))
        self.assertEqual(rep["sources"][0]["count"], 2)
        self.assertEqual(rep["duplicates"], 1)

    def test_unsupported_rss_version_and_missing_channel_are_invalid(self):
        with self.assertRaises(FeedError):
            normalize_case(case(source("r", '<rss version="0.91"><channel/></rss>')))
        with self.assertRaises(FeedError):
            normalize_case(case(source("r", '<rss version="2.0"><foo/></rss>')))


class DateNormalizationTest(unittest.TestCase):
    def test_iso_lowercase_separators_accepted(self):
        xml = atom(atom_entry("urn:d:1", "2026-03-03t02:00:00z"))
        self.assertEqual(entries_of(case(source("a", xml)))[0]["updated"],
                         "2026-03-03T02:00:00Z")

    def test_iso_offset_converted_to_utc(self):
        xml = atom(atom_entry("urn:d:2", "2026-03-02T23:30:00-02:30"))
        self.assertEqual(entries_of(case(source("a", xml)))[0]["updated"],
                         "2026-03-03T02:00:00Z")

    def test_invalid_iso_dates_are_rejected(self):
        for stamp in ("not-a-date", "2026-03-02", "2026-03-02T10:00:00"):
            with self.assertRaises(FeedError):
                normalize_case(case(source("a", atom(atom_entry("urn:d:3", stamp)))))

    def test_rfc822_two_digit_year(self):
        xml = rss(rss_item("Y2k", "<pubDate>Mon, 2 Mar 26 20:40:00 EST</pubDate>"))
        self.assertEqual(entries_of(case(source("r", xml)))[0]["updated"],
                         "2026-03-03T01:40:00Z")

    def test_military_single_letter_zone_is_utc(self):
        xml = rss(rss_item("Mil", "<pubDate>Wed, 04 Mar 2026 10:00:00 A</pubDate>"))
        self.assertEqual(entries_of(case(source("r", xml)))[0]["updated"],
                         "2026-03-04T10:00:00Z")

    def test_named_and_offset_zones(self):
        for stamp, expected in (
                ("Tue, 03 Mar 2026 02:00:00 GMT", "2026-03-03T02:00:00Z"),
                ("Tue, 03 Mar 2026 03:30:00 +0130", "2026-03-03T02:00:00Z")):
            xml = rss(rss_item("Z", f"<pubDate>{stamp}</pubDate>"))
            self.assertEqual(entries_of(case(source("r", xml)))[0]["updated"], expected)

    def test_garbage_and_blank_mail_dates_are_rejected(self):
        for stamp in ("yesterday", "   "):
            with self.assertRaises(FeedError):
                normalize_case(case(source("r", rss(rss_item("Bad", f"<pubDate>{stamp}</pubDate>")))))


class DedupTest(unittest.TestCase):
    def _feed(self, sid, eid, updated, title=None):
        return source(sid, atom(atom_entry(eid, updated, f"<title>{title or sid}</title>")))

    def test_latest_updated_wins_null_is_earliest(self):
        payload = case(
            self._feed("first", "urn:same", "2026-01-01T00:00:00Z", "old"),
            self._feed("second", "urn:same", "2026-02-01T00:00:00Z", "new"),
            self._feed("third", "urn:other", "2026-01-15T00:00:00Z", "other"))
        rep = normalize_case(payload)
        self.assertEqual(rep["duplicates"], 1)
        winner = next(e for e in rep["entries"] if e["id"] == "urn:same")
        self.assertEqual(winner["title"], "new")
        self.assertEqual(winner["source"], "second")

    def test_null_updated_loses_to_any_timestamp(self):
        rss_xml = rss(rss_item("rss-first", "<guid>urn:same</guid>"))
        payload = case(source("r", rss_xml),
                       self._feed("a", "urn:same", "2026-01-01T00:00:00Z", "stamped"))
        winner = next(e for e in normalize_case(payload)["entries"] if e["id"] == "urn:same")
        self.assertEqual(winner["source"], "a")

    def test_tie_keeps_earlier_input(self):
        payload = case(
            self._feed("first", "urn:tie", "2026-01-01T00:00:00Z", "first-wins"),
            self._feed("second", "urn:tie", "2026-01-01T00:00:00Z", "second-loses"))
        winner = next(e for e in normalize_case(payload)["entries"] if e["id"] == "urn:tie")
        self.assertEqual(winner["source"], "first")
        self.assertEqual(normalize_case(payload)["duplicates"], 1)

    def test_null_ids_never_merge(self):
        xml = rss(rss_item("A", "<description>one</description>") +
                  rss_item("B", "<description>two</description>"))
        rep = normalize_case(case(source("r", xml)))
        self.assertEqual(rep["duplicates"], 0)
        self.assertEqual(len(rep["entries"]), 2)
        self.assertTrue(all(e["id"] is None for e in rep["entries"]))

    def test_three_copies_count_two_discards(self):
        payload = case(
            self._feed("s1", "urn:trip", "2026-01-01T00:00:00Z"),
            self._feed("s2", "urn:trip", "2026-03-01T00:00:00Z"),
            self._feed("s3", "urn:trip", "2026-02-01T00:00:00Z"))
        rep = normalize_case(payload)
        self.assertEqual(rep["duplicates"], 2)
        self.assertEqual(len(rep["entries"]), 1)
        self.assertEqual(rep["entries"][0]["source"], "s2")


class SortTest(unittest.TestCase):
    def test_updated_descending(self):
        payload = case(
            source("a", atom(atom_entry("urn:1", "2026-01-01T00:00:00Z"))),
            source("b", atom(atom_entry("urn:2", "2026-03-01T00:00:00Z"))),
            source("c", atom(atom_entry("urn:3", "2026-02-01T00:00:00Z"))))
        self.assertEqual([e["id"] for e in normalize_case(payload)["entries"]],
                         ["urn:2", "urn:3", "urn:1"])

    def test_null_updated_sorts_last_even_from_first_source(self):
        payload = case(
            source("a", rss(rss_item("no-date", "<description>x</description>"))),
            source("b", atom(atom_entry("urn:late", "2026-01-01T00:00:00Z"))))
        self.assertEqual(normalize_case(payload)["entries"][-1]["title"], "no-date")

    def test_tie_breaks_on_source_then_document_order(self):
        same = "2026-05-01T00:00:00Z"
        payload = case(
            source("s1", atom(atom_entry("urn:a", same) + atom_entry("urn:b", same))),
            source("s2", atom(atom_entry("urn:c", same) + atom_entry("urn:d", same))))
        self.assertEqual([e["id"] for e in normalize_case(payload)["entries"]],
                         ["urn:a", "urn:b", "urn:c", "urn:d"])


class ValidationTest(unittest.TestCase):
    def test_top_level_shape(self):
        for bad in ({"name": "", "sources": []}, {"name": "x"}, {"name": 5, "sources": []},
                    {"name": "x", "sources": {}}, "not-a-dict"):
            with self.assertRaises(FeedError):
                normalize_case(bad)

    def test_malformed_xml_and_unknown_root(self):
        with self.assertRaises(FeedError):
            normalize_case(case(source("a", "<rss><channel>")))
        with self.assertRaises(FeedError):
            normalize_case(case(source("a", "<html xmlns='x'/>")))

    def test_source_fields(self):
        good_atom = atom(atom_entry("urn:1", "2026-01-01T00:00:00Z"))
        with self.assertRaises(FeedError):
            normalize_case(case({"id": " ", "base": "https://x.example.com/f", "xml": good_atom}))
        with self.assertRaises(FeedError):
            normalize_case(case({"id": "x", "base": "relative/feed.xml", "xml": good_atom}))
        with self.assertRaises(FeedError):
            normalize_case(case({"id": "x", "base": "https://x.example.com/f", "xml": 123}))

    def test_duplicate_source_ids_rejected(self):
        xml = atom(atom_entry("urn:1", "2026-01-01T00:00:00Z"))
        with self.assertRaises(FeedError):
            normalize_case(case(source("same", xml), source("same", xml)))

    def test_one_bad_source_fails_the_whole_case(self):
        payload = case(
            source("good", atom(atom_entry("urn:ok", "2026-01-01T00:00:00Z"))),
            source("bad", atom("<entry><id>urn:broken</id></entry>")))
        with self.assertRaises(FeedError):
            normalize_case(payload)

    def test_entry_field_order_and_keys(self):
        rep = normalize_case(case(source("a", atom(atom_entry("urn:1", "2026-01-01T00:00:00Z")))))
        self.assertEqual(list(rep["entries"][0].keys()),
                         ["id", "source", "title", "summary", "link", "published", "updated"])
        self.assertEqual(list(rep["sources"][0].keys()),
                         ["id", "format", "title", "link", "count"])


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir=FIXTURES.parent))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _write(self, name, payload):
        path = self.tmp / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return str(path)

    def test_no_arguments_returns_2(self):
        self.assertEqual(cli_main([]), 2)

    def test_valid_and_invalid_files_exit_codes_and_report_shape(self):
        good = self._write("good.json", case(source("a", atom(atom_entry("urn:1", "2026-01-01T00:00:00Z")))))
        bad = self._write("bad.json", case(source("a", "<not-xml>")))
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main([good, bad])
        reports = json.loads(buf.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual([r["file"] for r in reports], ["good.json", "bad.json"])
        self.assertTrue(reports[0]["valid"])
        self.assertIsNone(reports[0]["error"])
        self.assertFalse(reports[1]["valid"])
        self.assertTrue(reports[1]["error"])
        self.assertIsNone(reports[1]["sources"])
        self.assertIsNone(reports[1]["entries"])
        self.assertIsNone(reports[1]["duplicates"])

    def test_missing_file_is_reported_not_raised(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main([str(self.tmp / "missing.json")])
        self.assertEqual(code, 1)
        report = json.loads(buf.getvalue())[0]
        self.assertFalse(report["valid"])
        self.assertTrue(report["error"])


if __name__ == "__main__":
    unittest.main()
