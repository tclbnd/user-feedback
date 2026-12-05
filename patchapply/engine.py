"""Apply unified diffs to files stored in a JSON document.

Implements the subset of the unified diff format documented in the GNU
diffutils manual ("Unified Format" and "Incomplete Lines") together with the
git extended headers described in git-diff(1).  All I/O is transactional: a
rejected patch leaves the workspace contents untouched.
"""
import re

DEFAULT_MAX_FUZZ = 2
NO_NEWLINE = chr(92) + " No newline at end of file"
HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
DIFF_GIT_RE = re.compile(r"^diff --git a/.+ b/.+$")
FROMTO_RE = re.compile(r"^--- (.+)$")
TOMARK_RE = re.compile(r"^\+\+\+ (.+)$")
EXT_HEADER_RE = re.compile(
    r"^(?:new file mode|deleted file mode|old mode|new mode|similarity index|"
    r"dissimilarity index|index|copy from|copy to|rename from|rename to) "
)


class PatchApplyError(ValueError):
    """Invalid case document (schema/JSON-level errors)."""


class Reject(Exception):
    """A well-formed patch that cannot be applied, or a malformed patch."""

    def __init__(self, code, path=None, hunk=None):
        super().__init__(code)
        self.code = code
        self.path = path
        self.hunk = hunk


def _header_path(text):
    """Path from a ---/+++ header: cut at first tab, strip a//b/, /dev/null -> None."""
    path = text.split("\t", 1)[0]
    if path == "/dev/null":
        return None
    return path[2:] if path.startswith(("a/", "b/")) else path


def _parse_hunk(lines, i):
    """Parse one hunk starting at lines[i].

    Incomplete-line markers (GNU diffutils "Incomplete Lines") belong to the
    side of the line they immediately follow: a context line marker applies
    to both sides, a '-' line marker to the old side, a '+' line marker to
    the new side.
    """
    header = HUNK_RE.match(lines[i])
    if header is None:
        raise Reject("MALFORMED_PATCH")
    tail = lines[i][header.end():]
    if tail != "" and not tail.startswith(" "):
        raise Reject("MALFORMED_PATCH")
    a, b, c, d = header.groups()
    hunk = dict(
        a=int(a),
        b=int(b) if b is not None else 1,
        c=int(c),
        d=int(d) if d is not None else 1,
        old=[],
        new=[],
        old_no_nl=False,
        new_no_nl=False,
    )
    i += 1
    last_tag = None
    while i < len(lines):
        text = lines[i]
        if text == NO_NEWLINE:
            if last_tag is None:
                raise Reject("MALFORMED_PATCH")
            if last_tag != "+":
                hunk["old_no_nl"] = True
            if last_tag != "-":
                hunk["new_no_nl"] = True
            i += 1
            last_tag = None
            continue
        # A next hunk header ends the body.  A '--- ' line is only a file
        # header when immediately followed by '+++ ' (the GNU patch
        # heuristic): otherwise it is a deletion line whose content itself
        # starts with '-- ' and must stay part of the hunk.
        if text.startswith("@@") or TOMARK_RE.match(text) or DIFF_GIT_RE.match(text):
            break
        if FROMTO_RE.match(text) and i + 1 < len(lines) and TOMARK_RE.match(lines[i + 1]):
            break
        if not text or text[0] not in " +-":
            break
        tag, line = text[0], text[1:]
        if tag != "+":
            hunk["old"].append(line)
        if tag != "-":
            hunk["new"].append(line)
        last_tag = tag
        i += 1
    if len(hunk["old"]) != hunk["b"] or len(hunk["new"]) != hunk["d"]:
        raise Reject("MALFORMED_PATCH")
    return hunk, i


def parse_patch(text):
    """Parse a unified diff into ordered file sections.

    A section starts at a 'diff --git' header or a '---' header.  Sections
    made only of git extended headers (rename/copy without hunks) are
    supported as documented in git-diff(1).
    """
    if not isinstance(text, str) or text == "":
        raise Reject("MALFORMED_PATCH")
    lines = text.split("\n")
    n = len(lines)
    i = 0
    sections = []
    while i < n:
        if not (DIFF_GIT_RE.match(lines[i]) or FROMTO_RE.match(lines[i])):
            i += 1  # ignore preamble / inter-section text
            continue
        rename_from = rename_to = None
        if DIFF_GIT_RE.match(lines[i]):
            i += 1
            while i < n and EXT_HEADER_RE.match(lines[i]):
                if lines[i].startswith("rename from "):
                    rename_from = lines[i][len("rename from "):]
                elif lines[i].startswith("rename to "):
                    rename_to = lines[i][len("rename to "):]
                i += 1
        old = new = None
        if i < n and FROMTO_RE.match(lines[i]):
            old = _header_path(lines[i][4:])
            i += 1
            if i >= n or not TOMARK_RE.match(lines[i]):
                raise Reject("MALFORMED_PATCH")
            new = _header_path(lines[i][4:])
            i += 1
        hunks = []
        while i < n and lines[i].startswith("@@"):
            hunk, i = _parse_hunk(lines, i)
            hunks.append(hunk)
        while i < n and lines[i] == "":
            i += 1
        if old is None and new is None:
            # git extended-header-only section: only rename/copy is meaningful
            if rename_from is None or rename_to is None:
                raise Reject("MALFORMED_PATCH")
            op = "rename"
            old, new = rename_from, rename_to
            path, report_path = new, new
        else:
            if old is None or new is None:
                if rename_from is not None or rename_to is not None:
                    raise Reject("MALFORMED_PATCH")
                op = "create" if old is None else "delete"
            elif rename_from is not None or rename_to is not None:
                if rename_from != old or rename_to != new:
                    raise Reject("MALFORMED_PATCH")
                op = "rename"
            else:
                op = "modify"
            path = new or old
            report_path = path
        if not hunks and op == "modify":
            raise Reject("MALFORMED_PATCH")
        sections.append(dict(
            op=op, path=path, old_path=old, hunks=hunks, report_path=report_path,
        ))
    if not sections:
        raise Reject("MALFORMED_PATCH")
    return sections


def split_doc(content):
    """Split content into lines plus newline metadata.

    Returns the line contents without terminators, whether every terminator
    is CRLF, and whether the file ends with a terminator (see "Incomplete
    Lines": an empty file has no final line at all).
    """
    if content == "":
        return dict(lines=[], crlf=False, final_newline=True)
    final_newline = content.endswith(("\n", "\r"))
    body = content
    bare = body.replace("\r\n", "")
    crlf = "\r\n" in body and "\n" not in bare and "\r" not in bare
    if body.endswith("\r\n"):
        body = body[:-2]
    elif body.endswith("\n") or body.endswith("\r"):
        body = body[:-1]
    lines = [] if body == "" else body.split("\r\n" if crlf else "\n")
    return dict(lines=lines, crlf=crlf, final_newline=final_newline)


def join_doc(doc):
    """Inverse of split_doc, honoring CRLF preservation and final-newline state."""
    if not doc["lines"]:
        return ""
    sep = "\r\n" if doc["crlf"] else "\n"
    text = sep.join(doc["lines"])
    return text + sep if doc["final_newline"] else text


def _find_match(doc_lines, old, base, center, radius):
    """Locate the unique nearest exact match of `old` around `center`.

    The search window is center +/- max_fuzz.  Returns (position, offset) or
    raises HUNK_FAILED / AMBIGUOUS_HUNK per the README contract.  An empty
    old side is a pure insertion.
    """
    if not old:
        pos = max(0, min(base, len(doc_lines)))
        return pos, pos - base
    upper = len(doc_lines) - len(old)
    candidates = [
        pos
        for pos in range(max(0, center - radius), min(upper, center + radius) + 1)
        if doc_lines[pos:pos + len(old)] == old
    ]
    if not candidates:
        raise Reject("HUNK_FAILED")
    nearest = min(abs(pos - base) for pos in candidates)
    tied = [pos for pos in candidates if abs(pos - base) == nearest]
    if len(tied) > 1:
        raise Reject("AMBIGUOUS_HUNK")
    pos = tied[0]
    return pos, pos - base


def apply_hunks(doc, hunks, max_fuzz, path, reports):
    delta_sum = 0
    prev_offset = 0
    for k, hunk in enumerate(hunks, 1):
        base = (hunk["a"] if hunk["b"] == 0 else hunk["a"] - 1) + delta_sum
        center = base + prev_offset
        # Incomplete Lines: in a CRLF document the hunk body carries the
        # carriage returns of its terminators; strip them symmetrically so
        # comparison and replacement use bare content like split_doc does.
        if doc["crlf"]:
            old_lines = [ln[:-1] if ln.endswith("\r") else ln for ln in hunk["old"]]
            new_lines = [ln[:-1] if ln.endswith("\r") else ln for ln in hunk["new"]]
        else:
            old_lines, new_lines = hunk["old"], hunk["new"]
        try:
            pos, offset = _find_match(doc["lines"], old_lines, base,
                                      center, max_fuzz)
        except Reject as exc:
            raise Reject(exc.code, path, k)
        end = pos + len(old_lines)
        doc["lines"][pos:end] = new_lines
        delta_sum += len(new_lines) - len(old_lines)
        prev_offset = offset
        # Only the new-side incomplete-line marker suppresses the trailing
        # terminator.  A complete new final line (with or without an old-side
        # marker) means the patch establishes a terminator, per GNU diff.
        if hunk["new_no_nl"]:
            doc["final_newline"] = False
        elif hunk["new"]:
            doc["final_newline"] = True
        reports.append(dict(path=path, hunk=k, offset=offset))
    return doc


def apply_patch(files, sections, max_fuzz):
    """Apply parsed sections to a workspace copy; never mutates on failure."""
    touched = set()
    for section in sections:
        path, op, old_path = section["path"], section["op"], section["old_path"]
        if path in touched or (op == "rename" and old_path in touched):
            raise Reject("PATH_CONFLICT", path)
        touched.add(path)
        if op == "rename":
            touched.add(old_path)
        if op in ("create", "rename") and path in files:
            raise Reject("FILE_EXISTS", path)
        if op in ("modify", "delete", "rename") and old_path not in files:
            raise Reject("FILE_NOT_FOUND", old_path)

    work = dict(files)
    reports = []
    for section in sections:
        path, op, old_path = section["path"], section["op"], section["old_path"]
        if op == "create":
            doc = dict(lines=[], crlf=False, final_newline=True)
        else:
            doc = split_doc(work[old_path])
        apply_hunks(doc, section["hunks"], max_fuzz,
                    section["report_path"], reports)
        if op == "delete":
            if doc["lines"]:
                raise Reject("HUNK_FAILED", path, len(section["hunks"]) or None)
            del work[old_path]
        elif op == "rename":
            del work[old_path]
            work[path] = join_doc(doc)
        else:
            work[path] = join_doc(doc)
    return dict(sorted(work.items())), reports


def evaluate_case(payload):
    """Validate one case document and apply its patch, returning a report."""
    if not isinstance(payload, dict):
        raise PatchApplyError("case document must be an object")
    name = payload.get("name")
    files = payload.get("files")
    patch = payload.get("patch")
    options = payload.get("options", {})
    if not isinstance(name, str) or not name:
        raise PatchApplyError("expected a non-empty case name")
    if (not isinstance(files, dict) or not files
            or not all(isinstance(p, str) and p and isinstance(c, str)
                       for p, c in files.items())):
        raise PatchApplyError("files must be a non-empty path-to-content object")
    if not isinstance(patch, str):
        raise PatchApplyError("patch must be a string")
    if not isinstance(options, dict):
        raise PatchApplyError("options must be an object")
    max_fuzz = options.get("max_fuzz", DEFAULT_MAX_FUZZ)
    if (not isinstance(max_fuzz, int) or isinstance(max_fuzz, bool)
            or max_fuzz < 0):
        raise PatchApplyError("options.max_fuzz must be a non-negative integer")

    original = dict(files)
    result = dict(name=name, valid=True, error=None)
    try:
        sections = parse_patch(patch)
        work, reports = apply_patch(dict(files), sections, max_fuzz)
    except Reject as exc:
        location = (
            None
            if exc.path is None
            else dict(path=exc.path, hunk=exc.hunk)
        )
        return dict(
            result,
            applied=False,
            error_code=exc.code,
            failed_at=location,
            files=dict(sorted(original.items())),
            hunks=[],
        )
    return dict(
        result,
        applied=True,
        error_code=None,
        failed_at=None,
        files=work,
        hunks=reports,
    )
