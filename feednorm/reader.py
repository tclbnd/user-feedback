"""Read RSS and Atom documents into flat entry dictionaries."""
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin

ATOM = "{http://www.w3.org/2005/Atom}"
STAMP = "%Y-%m-%dT%H:%M:%SZ"


class FeedError(ValueError):
    """Raised when a case cannot be processed."""


def _utc(moment):
    return moment.astimezone(timezone.utc).strftime(STAMP)


def _iso_date(text):
    if not text:
        return None
    return _utc(datetime.fromisoformat(text.strip().replace("Z", "+00:00")))


def _mail_date(text):
    if not text:
        return None
    return _utc(parsedate_to_datetime(text.strip()))


def _clean(text):
    return " ".join(text.split()) if text is not None else None


def read_rss(channel, base):
    info = {"format": "rss", "title": _clean(channel.findtext("title")),
            "link": urljoin(base, (channel.findtext("link") or "").strip()) or None}
    items = []
    for item in channel.findall("item"):
        link = (item.findtext("link") or "").strip()
        guid = (item.findtext("guid") or "").strip()
        link = urljoin(base, link) if link else guid or None
        when = _mail_date(item.findtext("pubDate"))
        items.append({"id": guid or link, "title": _clean(item.findtext("title")),
                      "summary": _clean(item.findtext("description")), "link": link,
                      "published": when, "updated": when})
    return info, items


def _first_link(node, base):
    link = node.find(ATOM + "link")
    if link is None:
        return None
    return urljoin(base, link.get("href", ""))


def read_atom(feed, base):
    info = {"format": "atom", "title": _clean(feed.findtext(ATOM + "title")), "link": _first_link(feed, base)}
    items = []
    for entry in feed.findall(ATOM + "entry"):
        items.append({"id": (entry.findtext(ATOM + "id") or "").strip() or None,
                      "title": _clean(entry.findtext(ATOM + "title")),
                      "summary": _clean(entry.findtext(ATOM + "summary")),
                      "link": _first_link(entry, base),
                      "published": _iso_date(entry.findtext(ATOM + "published")),
                      "updated": _iso_date(entry.findtext(ATOM + "updated"))})
    return info, items


def read_source(src):
    try:
        root = ET.fromstring(src["xml"])
    except ET.ParseError as exc:
        raise FeedError(f"{src['id']}: {exc}") from exc
    if root.tag == "rss":
        return read_rss(root.find("channel"), src["base"])
    if root.tag.endswith("feed"):
        return read_atom(root, src["base"])
    raise FeedError(f"{src['id']}: unsupported root element {root.tag}")
