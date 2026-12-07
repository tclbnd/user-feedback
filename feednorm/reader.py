"""Parse RSS 2.0 and Atom 1.0 documents into normalized entry dictionaries.

The rules follow RFC 4287 (Atom 1.0), the RSS 2.0 specification,
RFC 3986 section 5.2 (relative reference resolution), RFC 3339
section 5.6 and RFC 822 section 5.
"""
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

ATOM = "{http://www.w3.org/2005/Atom}"
XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"
STAMP = "%Y-%m-%dT%H:%M:%SZ"
TEXT_TYPES = ("text", "html", "xhtml")


class FeedError(ValueError):
    """Raised when a feed cannot be parsed or violates the input contract."""


# --------------------------------------------------------------------- #
# Text normalization
# --------------------------------------------------------------------- #
def _clean(text):
    """Fold whitespace runs into one space and trim; ``None`` passes through."""
    if text is None:
        return None
    return " ".join(text.split())


class _HTMLToText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._chunks = []

    def handle_data(self, data):
        self._chunks.append(data)

    def get_text(self):
        return "".join(self._chunks)


def _html_to_text(markup):
    """Drop markup tags from entity-decoded HTML, keeping the text nodes."""
    parser = _HTMLToText()
    parser.feed(markup)
    return parser.get_text()


def _xhtml_text(element):
    """Concatenate every text node inside an XHTML text construct (RFC 4287)."""
    chunks = []
    for node in element.iter():
        if node.text:
            chunks.append(node.text)
        if node is not element and node.tail:
            chunks.append(node.tail)
    return "".join(chunks)


def _atom_text(element):
    """Normalize an Atom text construct (RFC 4287 section 3.1) to plain text."""
    if element is None:
        return None
    kind = element.get("type", "text")
    if kind not in TEXT_TYPES:
        raise FeedError(f"unsupported Atom text construct type: {kind!r}")
    if kind == "xhtml":
        raw = _xhtml_text(element)
    elif kind == "html":
        raw = _html_to_text(element.text or "")
    else:
        raw = element.text or ""
    return _clean(raw)


# --------------------------------------------------------------------- #
# Date parsing
# --------------------------------------------------------------------- #
def _utc(moment):
    return moment.astimezone(timezone.utc).strftime(STAMP)


_ISO_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?"
    r"(?:[Zz]|[+-]\d{2}:\d{2})$"
)


def _iso_date(text):
    """Parse an RFC 3339 date-time to a UTC stamp, truncating sub-seconds."""
    if text is None:
        return None
    raw = text.strip()
    if not raw or not _ISO_RE.match(raw):
        raise FeedError(f"invalid RFC 3339 date-time: {text!r}")
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError as exc:
        raise FeedError(f"invalid RFC 3339 date-time: {text!r}") from exc
    if moment.tzinfo is None:  # the regex requires an offset, kept explicit
        raise FeedError(f"date-time lacks a timezone offset: {text!r}")
    return _utc(moment)


_MILITARY_ZONE_RE = re.compile(r"(\s)([A-Za-z])$")


def _mail_date(text):
    """Parse an RFC 822/1123 date to a UTC stamp."""
    if text is None:
        return None
    raw = text.strip()
    if not raw:
        raise FeedError("invalid RFC 822 date: empty value")
    # RFC 1123 section 5.2.14: single-letter "military" zones mean GMT.
    normalized = _MILITARY_ZONE_RE.sub(r"\1+0000", raw)
    try:
        moment = parsedate_to_datetime(normalized)
    except (TypeError, ValueError) as exc:
        raise FeedError(f"invalid RFC 822 date: {text!r}") from exc
    if moment is None or moment.tzinfo is None:
        raise FeedError(f"invalid RFC 822 date: {text!r}")
    return _utc(moment)


# --------------------------------------------------------------------- #
# Document parsing
# --------------------------------------------------------------------- #
class _FeedParser:
    """Holds one XML tree and resolves references through stacked xml:base."""

    def __init__(self, root, doc_base):
        self.root = root
        self.doc_base = doc_base
        self._parents = {child: parent for parent in root.iter() for child in parent}

    def base_of(self, element):
        """Resolve the base URI in scope at ``element`` per RFC 3986 5.2."""
        refs = []
        node = element
        while node is not None:
            ref = node.get(XML_BASE)
            if ref and ref.strip():
                refs.append(ref.strip())
            node = self._parents.get(node)
        base = self.doc_base
        for ref in reversed(refs):
            base = urljoin(base, ref)
        return base

    def resolve(self, element, ref):
        if ref is None:
            return None
        ref = ref.strip()
        if not ref:
            return None
        return urljoin(self.base_of(element), ref)

    # -- RSS 2.0 ------------------------------------------------------- #
    def read_rss(self, channel):
        info = {
            "format": "rss",
            "title": _clean(channel.findtext("title")),
            "link": self.resolve(channel, channel.findtext("link")),
        }
        items = []
        for item in channel.findall("item"):
            title = _clean(item.findtext("title"))
            summary = self._rss_description(item)
            if not title and not summary:
                raise FeedError("RSS item must provide a title or description")
            guid_el = item.find("guid")
            guid = ""
            if guid_el is not None and guid_el.text:
                guid = guid_el.text.strip()
            link = self._rss_link(item, guid_el)
            when = _mail_date(item.findtext("pubDate"))
            items.append({"id": guid or link, "title": title, "summary": summary,
                          "link": link, "published": when, "updated": when})
        return info, items

    def _rss_link(self, item, guid_el):
        link_text = item.findtext("link")
        if link_text and link_text.strip():
            return self.resolve(item, link_text)
        if guid_el is not None and (guid_el.text or "").strip():
            # isPermaLink defaults to true in the RSS 2.0 specification.
            permanent = (guid_el.get("isPermaLink", "true") or "true").strip().lower() != "false"
            if permanent:
                return self.resolve(item, guid_el.text)
        return None

    def _rss_description(self, item):
        raw = item.findtext("description")
        if raw is None:
            return None
        return _clean(_html_to_text(raw))

    # -- Atom 1.0 ------------------------------------------------------ #
    def read_atom(self, feed):
        info = {
            "format": "atom",
            "title": _atom_text(feed.find(ATOM + "title")),
            "link": self._atom_link(feed),
        }
        items = []
        for entry in feed.findall(ATOM + "entry"):
            id_text = entry.findtext(ATOM + "id")
            updated_el = entry.find(ATOM + "updated")
            if id_text is None or not id_text.strip():
                raise FeedError("Atom entry must provide an id")
            if updated_el is None or not (updated_el.text or "").strip():
                raise FeedError("Atom entry must provide updated")
            items.append({
                "id": id_text.strip(),
                "title": _atom_text(entry.find(ATOM + "title")),
                "summary": _atom_text(entry.find(ATOM + "summary")),
                "link": self._atom_link(entry),
                "published": _iso_date(entry.findtext(ATOM + "published")),
                "updated": _iso_date(updated_el.text),
            })
        return info, items

    def _atom_link(self, node):
        """First alternate link; a missing rel defaults to alternate."""
        for link in node.findall(ATOM + "link"):
            if link.get("rel", "alternate") == "alternate":
                return self.resolve(link, link.get("href"))
        return None


_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*$")


def _is_absolute_uri(value):
    parts = urlsplit(value)
    return bool(_SCHEME_RE.match(parts.scheme)) and bool(parts.netloc or parts.path)


def read_source(src):
    if not isinstance(src, dict):
        raise FeedError("each source must be an object")
    sid = src.get("id")
    if not isinstance(sid, str) or not sid.strip():
        raise FeedError("source id must be a non-empty string")
    base = src.get("base")
    if not isinstance(base, str) or not _is_absolute_uri(base.strip()):
        raise FeedError(f"{sid}: base must be an absolute URI")
    xml_text = src.get("xml")
    if not isinstance(xml_text, str):
        raise FeedError(f"{sid}: xml must be a string")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise FeedError(f"{sid}: malformed XML: {exc}") from exc
    parser = _FeedParser(root, base.strip())
    if root.tag == "rss":
        if (root.get("version") or "").strip() != "2.0":
            raise FeedError(f"{sid}: only RSS version 2.0 is supported")
        channel = root.find("channel")
        if channel is None:
            raise FeedError(f"{sid}: RSS document is missing its channel")
        return parser.read_rss(channel)
    if root.tag == ATOM + "feed":
        return parser.read_atom(root)
    raise FeedError(f"{sid}: unsupported root element {root.tag!r}")
