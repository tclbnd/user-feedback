"""RFC 3986 URI resolution, RFC 8288 link assembly, indexing and serialization."""

import re

from .parser import (
    SINGLE_VALUED_PARAMS,
    LinkParseError,
    decode_ext_value,
    encode_ext_value,
    normalize_rel,
    normalize_rel_set,
    parse_raw_links,
)

__all__ = [
    "build_link_index",
    "evaluate_case",
    "parse_link_headers",
    "query_links",
    "resolve_uri",
    "serialize_links",
]

_ABS_URI = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
# RFC 3986 appendix B generic URI splitter.
_URI_RE = re.compile(
    r"^(([^:/?#]+):)?(//([^/?#]*))?([^?#]*)(\?([^#]*))?(#(.*))?"
)
_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")


def _split_uri(uri):
    m = _URI_RE.match(uri)
    return {
        "scheme": m.group(2),
        "authority": m.group(4),
        "path": m.group(5) or "",
        "query": m.group(7),
        "fragment": m.group(9),
    }


def _remove_dot_segments(path):
    """RFC 3986 section 5.2.4 remove_dot_segments."""
    inp = path
    out = ""
    while inp:
        if inp.startswith("../"):
            inp = inp[3:]
        elif inp.startswith("./"):
            inp = inp[2:]
        elif inp.startswith("/./"):
            inp = "/" + inp[3:]
        elif inp == "/.":
            inp = "/"
        elif inp.startswith("/../"):
            inp = "/" + inp[4:]
            out = out[: out.rfind("/")] if "/" in out else ""
        elif inp == "/..":
            inp = "/"
            out = out[: out.rfind("/")] if "/" in out else ""
        elif inp in (".", ".."):
            inp = ""
        else:
            start = 1 if inp.startswith("/") else 0
            idx = inp.find("/", start)
            if idx == -1:
                seg, inp = inp, ""
            else:
                seg, inp = inp[:idx], inp[idx:]
            out += seg
    return out


def _recompose(parts):
    uri = ""
    if parts["scheme"] is not None:
        uri += parts["scheme"] + ":"
    if parts["authority"] is not None:
        uri += "//" + parts["authority"]
    uri += parts["path"]
    if parts["query"] is not None:
        uri += "?" + parts["query"]
    if parts["fragment"] is not None:
        uri += "#" + parts["fragment"]
    return uri


def _validate_base(base_url):
    if not isinstance(base_url, str) or not base_url:
        raise LinkParseError("base_url is required")
    if not _ABS_URI.match(base_url):
        raise LinkParseError("base_url must be an absolute URI")
    return base_url


def resolve_uri(base_url, ref):
    """Resolve reference *ref* against *base_url* per RFC 3986 section 5.

    The base is normalized (dot-segments removed) first, so repeated
    resolution stays stable.  Targets always resolve against the original
    base, never against an anchor override.
    """
    _validate_base(base_url)
    if not isinstance(ref, str):
        raise LinkParseError("URI reference must be a string")
    base = _split_uri(base_url)
    base["path"] = _remove_dot_segments(base["path"])
    R = _split_uri(ref)
    if R["scheme"] is not None:
        R["path"] = _remove_dot_segments(R["path"])
        T = R
    else:
        if R["authority"] is not None:
            T = {
                "scheme": base["scheme"],
                "authority": R["authority"],
                "path": _remove_dot_segments(R["path"]),
                "query": R["query"],
                "fragment": R["fragment"],
            }
        else:
            if R["path"] == "":
                T = {
                    "scheme": base["scheme"],
                    "authority": base["authority"],
                    "path": base["path"],
                    "query": R["query"] if R["query"] is not None else base["query"],
                    "fragment": R["fragment"],
                }
            else:
                if R["path"].startswith("/"):
                    merged_path = R["path"]
                else:
                    if base["authority"] is not None and base["path"] == "":
                        merged_path = "/" + R["path"]
                    else:
                        slash = base["path"].rfind("/")
                        merged_path = (
                            base["path"][:slash + 1] if slash >= 0 else ""
                        ) + R["path"]
                T = {
                    "scheme": base["scheme"],
                    "authority": base["authority"],
                    "path": _remove_dot_segments(merged_path),
                    "query": R["query"],
                    "fragment": R["fragment"],
                }
    return _recompose(T)


def _apply_duplicate_policy(params):
    """Apply RFC 8288 section 3.3 first-wins vs. multi-valued semantics."""
    singles = {}
    hreflang = []
    extensions = {}
    for name, value in params:
        if name in SINGLE_VALUED_PARAMS:
            if name not in singles:
                singles[name] = value
        elif name == "hreflang":
            hreflang.append(value)
        else:
            extensions.setdefault(name, []).append(value)
    return singles, hreflang, extensions


def _resolve_title(singles):
    """Pick title*/title per RFC 8187 precedence; return (title, lang)."""
    title = singles.get("title")
    title_lang = None
    if "title*" in singles:
        decoded = decode_ext_value(singles["title*"])
        if decoded is not None:
            return decoded[0], decoded[1]
        # Malformed title*: ignore it and fall back to plain title.
    return title, title_lang


def parse_link_headers(headers, base_url):
    """Parse Link header value(s) into fully resolved link dictionaries."""
    _validate_base(base_url)
    default_context = resolve_uri(base_url, "")
    links = []
    for item in parse_raw_links(headers):
        singles, hreflang, extensions = _apply_duplicate_policy(item["params"])
        rels = normalize_rel_set(singles.get("rel", ""))
        if not rels:
            # RFC 8288 section 3.3: a link without a usable rel is discarded.
            continue
        title, title_lang = _resolve_title(singles)
        context = default_context
        if "anchor" in singles:
            context = resolve_uri(base_url, singles["anchor"])
        links.append(
            {
                "target": resolve_uri(base_url, item["raw_target"]),
                "raw_target": item["raw_target"],
                "context": context,
                "rels": rels,
                "title": title,
                "title_lang": title_lang,
                "type": singles.get("type"),
                "media": singles.get("media"),
                "hreflang": hreflang,
                "extensions": extensions,
            }
        )
    return links


def build_link_index(links):
    """Build sorted, order-preserving by_rel and by_context indexes."""
    by_rel = {}
    by_ctx = {}
    for idx, lk in enumerate(links):
        for rel in lk["rels"]:
            by_rel.setdefault(rel, []).append(
                {
                    "target": lk["target"],
                    "context": lk["context"],
                    "title": lk["title"],
                    "index": idx,
                }
            )
        by_ctx.setdefault(lk["context"], []).append(
            {
                "target": lk["target"],
                "rels": list(lk["rels"]),
                "index": idx,
            }
        )
    return {
        "by_rel": {key: by_rel[key] for key in sorted(by_rel)},
        "by_context": {key: by_ctx[key] for key in sorted(by_ctx)},
    }


def query_links(links, base_url, rel=None, context=None):
    """Filter links by normalized relation and/or resolved context URI."""
    wanted_rel = normalize_rel(rel) if isinstance(rel, str) else None
    wanted_context = (
        resolve_uri(base_url, context) if isinstance(context, str) else None
    )
    out = []
    for lk in links:
        if wanted_rel is not None and wanted_rel not in lk["rels"]:
            continue
        if wanted_context is not None and lk["context"] != wanted_context:
            continue
        out.append(lk)
    return out


def _quote(value):
    """Escape a value for use inside an HTTP quoted-string."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _serialized_value(value):
    """Token values stay bare; everything else becomes a quoted-string."""
    if _TOKEN_RE.match(value):
        return value
    return _quote(value)


def _needs_ext_encoding(title, title_lang):
    if title_lang is not None:
        return True
    if title is None:
        return False
    for ch in title:
        if ord(ch) > 126 or ord(ch) < 0x20:
            return True
    return False


def _serialize_one(lk, default_context):
    target = lk.get("target")
    if not isinstance(target, str) or not target:
        raise LinkParseError("serialized links require a string 'target'")
    rels = lk.get("rels") or []
    if not isinstance(rels, list) or not rels:
        raise LinkParseError("serialized links require a non-empty 'rels' list")
    parts = ["<" + target + ">"]
    parts.append("; rel=" + _quote(" ".join(rels)))

    context = lk.get("context")
    if isinstance(context, str) and context != default_context:
        parts.append("; anchor=" + _quote(context))

    for lang in lk.get("hreflang") or []:
        parts.append("; hreflang=" + _serialized_value(lang))

    media = lk.get("media")
    if media is not None:
        parts.append("; media=" + _serialized_value(media))

    title = lk.get("title")
    title_lang = lk.get("title_lang")
    if title is not None and _needs_ext_encoding(title, title_lang):
        payload = encode_ext_value(title)
        parts.append(
            "; title*=UTF-8'" + (title_lang or "") + "'" + payload
        )
    elif title is not None:
        parts.append("; title=" + _quote(title))

    ltype = lk.get("type")
    if ltype is not None:
        parts.append("; type=" + _serialized_value(ltype))

    extensions = lk.get("extensions") or {}
    for name in sorted(extensions):
        for value in extensions[name]:
            if value == "":
                parts.append("; " + name)
            else:
                parts.append("; " + name + "=" + _serialized_value(value))
    return "".join(parts)


def serialize_links(links, base_url=None):
    """Serialize link dictionaries into a canonical Link header string."""
    if not isinstance(links, list):
        raise LinkParseError("links must be a list of link objects")
    default_context = (
        resolve_uri(base_url, "") if isinstance(base_url, str) else None
    )
    return ", ".join(
        _serialize_one(lk, default_context) for lk in links
    )


def evaluate_case(case, default_name="case"):
    """Validate and execute a JSON case description, returning a report dict."""
    name = (
        case.get("name")
        if isinstance(case, dict) and isinstance(case.get("name"), str)
        else default_name
    )
    try:
        if not isinstance(case, dict) or not isinstance(
            case.get("operations"), list
        ):
            raise LinkParseError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise LinkParseError("each operation must be an object")
            kind = op.get("op")
            if kind == "parse":
                links = parse_link_headers(op.get("headers"), op.get("base_url"))
                out = {"links": links, "index": build_link_index(links)}
            elif kind == "query":
                links = parse_link_headers(op.get("headers"), op.get("base_url"))
                matched = query_links(
                    links,
                    op.get("base_url"),
                    rel=op.get("rel"),
                    context=op.get("context"),
                )
                out = {"links": matched, "count": len(matched)}
            elif kind == "serialize":
                if "headers" in op:
                    links = parse_link_headers(
                        op.get("headers"), op.get("base_url")
                    )
                else:
                    raw_links = op.get("links", [])
                    if not isinstance(raw_links, list):
                        raise LinkParseError("links must be a list of link objects")
                    links = raw_links
                out = {
                    "header": serialize_links(links, base_url=op.get("base_url"))
                }
            else:
                raise LinkParseError("unsupported op: {!r}".format(kind))
            results.append({"op": kind, **out})
        return {
            "name": name,
            "valid": True,
            "error": None,
            "results": results,
        }
    except LinkParseError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}

