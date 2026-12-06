"""Evaluate nginx location selection, rewrite flags and try_files fallbacks."""
import re
from urllib.parse import unquote_to_bytes

MODIFIERS = ("=", "^~", "~", "~*", "")
FLAGS = ("last", "break", "redirect", "permanent", None)
MAX_INTERNAL_REDIRECTS = 10
REDIRECT_CODES = (301, 302, 303, 307, 308)
CAPTURE = re.compile(r"\$([1-9])")
BAD_PCT = re.compile(r"%(?![0-9A-Fa-f]{2})")


class RouteConfigError(ValueError):
    """Server definition or operation does not follow the case schema."""


class BadRequest(Exception):
    pass


class Location:
    def __init__(self, raw, index):
        if not isinstance(raw, dict):
            raise RouteConfigError(f"locations[{index}] must be an object")
        self.match = raw.get("match", "")
        self.path = raw.get("path")
        if self.match not in MODIFIERS:
            raise RouteConfigError(f"locations[{index}].match is invalid")
        if not isinstance(self.path, str) or not self.path:
            raise RouteConfigError(f"locations[{index}].path must be a non-empty string")
        self.named = self.path.startswith("@")
        if self.named and self.match:
            raise RouteConfigError(f"locations[{index}] named location cannot carry a modifier")
        self.regex = None
        if self.match in ("~", "~*"):
            try:
                self.regex = re.compile(self.path, re.IGNORECASE if self.match == "~*" else 0)
            except re.error as exc:
                raise RouteConfigError(f"locations[{index}].path regex: {exc}") from None
        elif not self.named and not self.path.startswith("/"):
            raise RouteConfigError(f"locations[{index}].path must start with /")
        self.label = f"{self.match} {self.path}" if self.match else self.path
        self.rewrites = []
        for j, rw in enumerate(raw.get("rewrites", [])):
            if not (isinstance(rw, list) and len(rw) == 3 and isinstance(rw[0], str) and isinstance(rw[1], str) and rw[2] in FLAGS):
                raise RouteConfigError(f"locations[{index}].rewrites[{j}] must be [regex, replacement, flag]")
            try:
                self.rewrites.append((re.compile(rw[0]), rw[1], rw[2]))
            except re.error as exc:
                raise RouteConfigError(f"locations[{index}].rewrites[{j}] regex: {exc}") from None
        self.try_files = raw.get("try_files")
        if self.try_files is not None:
            if not (isinstance(self.try_files, list) and len(self.try_files) >= 2 and all(isinstance(x, str) and x for x in self.try_files)):
                raise RouteConfigError(f"locations[{index}].try_files needs at least two non-empty strings")
            last = self.try_files[-1]
            if last.startswith("="):
                if not re.fullmatch(r"=[1-5][0-9][0-9]", last):
                    raise RouteConfigError(f"locations[{index}].try_files status is invalid")
            elif not (last.startswith("@") or last.startswith("/")):
                raise RouteConfigError(f"locations[{index}].try_files fallback is invalid")
        ret = raw.get("return")
        if ret is not None:
            if isinstance(ret, int) and not isinstance(ret, bool):
                ret = [ret, None]
            if not (isinstance(ret, list) and len(ret) == 2 and isinstance(ret[0], int) and not isinstance(ret[0], bool)
                    and 100 <= ret[0] <= 599 and (ret[1] is None or isinstance(ret[1], str))):
                raise RouteConfigError(f"locations[{index}].return must be code or [code, text]")
        self.ret = ret


class Server:
    def __init__(self, raw):
        if not isinstance(raw, dict) or not isinstance(raw.get("locations"), list):
            raise RouteConfigError("server.locations must be a list")
        self.locations = [Location(x, i) for i, x in enumerate(raw["locations"])]
        seen = set()
        for loc in self.locations:
            key = (loc.match if loc.match in ("=", "~", "~*") else "prefix", loc.path)
            if key in seen:
                raise RouteConfigError(f"duplicate location {loc.label}")
            seen.add(key)
        self.named = {loc.path: loc for loc in self.locations if loc.named}
        for loc in self.locations:
            if loc.try_files and loc.try_files[-1].startswith("@") and loc.try_files[-1] not in self.named:
                raise RouteConfigError(f"unknown named location {loc.try_files[-1]}")
        self.files = self._paths(raw.get("files", []), "files")
        self.dirs = self._paths(raw.get("dirs", []), "dirs")

    @staticmethod
    def _paths(value, what):
        if not isinstance(value, list) or not all(isinstance(x, str) and x.startswith("/") for x in value):
            raise RouteConfigError(f"server.{what} must be a list of absolute paths")
        return set(value)

    def select(self, path):
        # nginx: an exact match ("=") terminates location lookup immediately.
        for loc in self.locations:
            if loc.match == "=" and loc.path == path:
                return loc
        # Then remember the longest matching prefix among plain and "^~" locations.
        longest = None
        for loc in self.locations:
            if loc.match in ("", "^~") and not loc.named and path.startswith(loc.path):
                if longest is None or len(loc.path) > len(longest.path):
                    longest = loc
        # Only the longest prefix match matters: when it carries "^~" nginx
        # skips the regex stage; an "^~" that lost to a longer plain prefix does not.
        if longest is not None and longest.match == "^~":
            return longest
        # Regex locations are checked in declaration order; PCRE matches are
        # unanchored, so re.search (not re.match) mirrors nginx semantics.
        for loc in self.locations:
            if loc.regex is not None and loc.regex.search(path):
                return loc
        return longest


def normalize(raw_path):
    if not raw_path.startswith("/") or BAD_PCT.search(raw_path):
        raise BadRequest()
    try:
        decoded = unquote_to_bytes(raw_path).decode("utf-8")
    except UnicodeDecodeError:
        raise BadRequest() from None
    out = []
    parts = decoded.split("/")
    for seg in parts[1:]:
        if seg in ("", "."):
            continue
        if seg == "..":
            # nginx (ngx_http_parse_complex_uri) rejects any dot segment that
            # would climb above the document root with 400 Bad Request instead
            # of silently collapsing the URI inside the root.
            if not out:
                raise BadRequest()
            out.pop()
        else:
            out.append(seg)
    trailing = parts[-1] in ("", ".", "..") and len(parts) > 1
    path = "/" + "/".join(out)
    if trailing and out:
        path += "/"
    return path


def _substitute(template, match):
    def group(m):
        index = int(m.group(1))
        return (match.group(index) or "") if index <= match.re.groups else ""
    return CAPTURE.sub(group, template)


def _split_rewrite(new, args):
    # Per nginx rewrite documentation: if a replacement string ends with "?",
    # the question mark is dropped and the original request arguments are not
    # appended to the rewritten URI.
    drop_original = new.endswith("?")
    if drop_original:
        new = new[:-1]
    path, sep, query = new.partition("?")
    if not sep:
        return path, ("" if drop_original else args)
    if drop_original:
        return path, query
    return path, f"{query}&{args}" if args else query


def _result(status, loc, path, args, redirects, file=None, redirect=None):
    return {"op": "route", "status": status, "location": loc.label if loc else None, "uri": path,
            "args": args, "file": file, "redirect": redirect, "internal_redirects": redirects}


def _internal_redirect(server, path, redirects):
    """Perform an internal redirect, applying nginx's cycle limit.

    nginx allows up to 10 internal redirects (the default
    internal_redirect_count / rewrite cycle limit): the counter is tested
    before incrementing, so the eleventh attempt terminates with 500.
    """
    if redirects >= MAX_INTERNAL_REDIRECTS:
        return redirects, None
    return redirects + 1, server.select(path)


def route(server, uri):
    raw_path, _, args = uri.partition("?")
    try:
        path = normalize(raw_path)
    except BadRequest:
        return _result(400, None, None, args, 0)
    redirects = 0
    loc = server.select(path)
    while True:
        if loc is None:
            return _result(404, None, path, args, redirects)
        restart = False
        stopped = False
        uri_changed = False
        for regex, replacement, flag in loc.rewrites:
            m = regex.search(path)
            if not m:
                continue
            old_path, old_args = path, args
            new_path, new_args = _split_rewrite(_substitute(replacement, m), args)
            external = new_path.startswith(("http://", "https://"))
            if flag in ("redirect", "permanent") or external:
                target = new_path + (f"?{new_args}" if new_args else "")
                return _result(301 if flag == "permanent" else 302, loc, path, new_args, redirects, redirect=target)
            if not new_path.startswith("/"):
                return _result(500, loc, path, args, redirects)
            path, args = new_path, new_args
            if (path, args) != (old_path, old_args):
                uri_changed = True
            if flag == "last":
                # "last": stop processing rewrite directives and re-search
                # locations for the changed URI (internal redirect).
                restart = True
                break
            if flag == "break":
                # "break": stop processing rewrite directives but keep the
                # current location; the content phase runs next.
                stopped = True
                break
        if not restart and not stopped and loc.ret is not None:
            code, text = loc.ret
            return _result(code, loc, path, args, redirects, redirect=text if code in REDIRECT_CODES else None)
        # A rewrite without a flag only changes the URI; once every rewrite
        # directive in the location has been evaluated nginx restarts the
        # location search for the new URI (internal redirect).
        if restart or (uri_changed and not stopped):
            redirects, new_loc = _internal_redirect(server, path, redirects)
            if new_loc is None and redirects >= MAX_INTERNAL_REDIRECTS:
                return _result(500, loc, path, args, redirects)
            loc = new_loc
            continue
        if loc.try_files:
            for entry in loc.try_files[:-1]:
                cand = entry.replace("$uri", path)
                if (cand.endswith("/") and cand in server.dirs) or (not cand.endswith("/") and cand in server.files):
                    return _result(200, loc, path, args, redirects, file=cand)
            last = loc.try_files[-1].replace("$uri", path)
            if last.startswith("="):
                return _result(int(last[1:]), loc, path, args, redirects)
            if last.startswith("@"):
                redirects, new_loc = _internal_redirect(server, path, redirects)
                if new_loc is None and redirects >= MAX_INTERNAL_REDIRECTS:
                    return _result(500, loc, path, args, redirects)
                loc = server.named[last]
                continue
            fb_path, sep, fb_args = last.partition("?")
            path = fb_path
            if sep:
                args = fb_args
            redirects, new_loc = _internal_redirect(server, path, redirects)
            if new_loc is None and redirects >= MAX_INTERNAL_REDIRECTS:
                return _result(500, loc, path, args, redirects)
            loc = new_loc
            continue
        if path in server.files:
            return _result(200, loc, path, args, redirects, file=path)
        return _result(404, loc, path, args, redirects)


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise RouteConfigError("case must be an object")
    name = payload.get("name")
    ops = payload.get("operations")
    if not isinstance(name, str) or not name:
        raise RouteConfigError("name must be a non-empty string")
    if not isinstance(ops, list) or not ops:
        raise RouteConfigError("operations must be a non-empty list")
    server = Server(payload.get("server"))
    results = []
    for i, op in enumerate(ops):
        if not isinstance(op, dict) or op.get("op") != "route" or not isinstance(op.get("uri"), str):
            raise RouteConfigError(f"operations[{i}] must be {{\"op\": \"route\", \"uri\": str}}")
        results.append(route(server, op["uri"]))
    return {"name": name, "valid": True, "error": None, "results": results}
