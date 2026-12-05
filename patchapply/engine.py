"""Apply unified diffs to files stored in a JSON document."""
import re

DEFAULT_MAX_FUZZ = 2
HUNK_RE = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
FILE_RE = re.compile(r"^--- ([^\n]+)\n\+\+\+ ([^\n]+)\n", re.MULTILINE)


class PatchApplyError(ValueError):
    """Invalid case document."""


class Reject(Exception):
    def __init__(self, code, path=None, hunk=None):
        super().__init__(code)
        self.code = code
        self.path = path
        self.hunk = hunk


def _header_path(text):
    path = text.split("\t", 1)[0]
    name = path[2:] if path.startswith(("a/", "b/")) else path
    return None if path == "/dev/null" else name


def _parse_hunk(lines, i):
    header = HUNK_RE.match(lines[i])
    if header is None:
        raise Reject("MALFORMED_PATCH")
    a, b, c, d = header.groups()
    hunk = dict(a=int(a), b=int(b or 1), c=int(c), d=int(d or 1), old=[], new=[])
    i += 1
    while i < len(lines) and lines[i].startswith((" ", "+", "-")):
        tag, line = lines[i][0], lines[i][1:]
        if tag != "+":
            hunk["old"].append(line)
        if tag != "-":
            hunk["new"].append(line)
        i += 1
    return hunk, i


def parse_patch(text):
    headers = list(FILE_RE.finditer(text))
    if not headers:
        raise Reject("MALFORMED_PATCH")
    sections = []
    for i, header in enumerate(headers):
        old, new = map(_header_path, header.groups())
        end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        lines = text[header.end():end].splitlines()
        hunks, pos = [], 0
        while pos < len(lines) and lines[pos].startswith("@@"):
            hunk, pos = _parse_hunk(lines, pos)
            hunks.append(hunk)
        op = "create" if old is None else "delete" if new is None else "modify"
        sections.append({"op": op, "path": new or old, "hunks": hunks})
    return sections


def split_doc(content):
    return {"lines": content.splitlines()}


def join_doc(doc):
    return "".join(line + "\n" for line in doc["lines"])


def apply_hunks(doc, hunks, max_fuzz, path, reports):
    for k, hunk in enumerate(hunks, 1):
        pos = hunk["a"] if hunk["b"] == 0 else hunk["a"] - 1
        end = pos + len(hunk["old"])
        if doc["lines"][pos:end] != hunk["old"]:
            raise Reject("HUNK_FAILED", path, k)
        doc["lines"][pos:end] = hunk["new"]
        reports.append({"path": path, "hunk": k, "offset": 0})
    return doc


def apply_patch(files, sections, max_fuzz):
    reports = []
    for section in sections:
        path, op = section["path"], section["op"]
        if op != "create" and path not in files:
            raise Reject("FILE_NOT_FOUND", path)
        doc = split_doc("" if op == "create" else files[path])
        apply_hunks(doc, section["hunks"], max_fuzz, path, reports)
        if op == "delete":
            del files[path]
        else:
            files[path] = join_doc(doc)
    return files, reports


def evaluate_case(payload):
    name, files, patch = payload["name"], dict(payload["files"]), payload["patch"]
    if not name or not isinstance(patch, str):
        raise PatchApplyError("expected a case name and patch text")
    max_fuzz = payload.get("options", {}).get("max_fuzz", DEFAULT_MAX_FUZZ)
    result = {"name": name, "valid": True, "error": None}
    try:
        work, reports = apply_patch(files, parse_patch(patch), max_fuzz)
    except Reject as exc:
        location = {"path": exc.path, "hunk": exc.hunk} if exc.path is not None else None
        return dict(result, applied=False, error_code=exc.code, failed_at=location, files=files, hunks=[])
    return dict(result, applied=True, error_code=None, failed_at=None, files=work, hunks=reports)
