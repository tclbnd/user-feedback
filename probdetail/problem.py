"""RFC 9457 Problem Details validation, localization, headers and merging."""
import re
from http import HTTPStatus

from .uri_pointer import resolve_uri_reference, validate_json_pointer

STANDARD_MEMBERS = ("type", "title", "status", "detail", "instance")
_STANDARD_SET = frozenset(STANDARD_MEMBERS)
_EXTENSION_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_PLACEHOLDER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# A safe replacement field is an identifier, optionally followed by a single
# conversion (!s, !r, !a).  Anything else (attributes, indexing, format specs,
# conversions followed by more text, etc.) is rejected.
_SAFE_FIELD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:![sra])?")
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_HTTP_TOKEN_RE = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
_QVALUE_RE = re.compile(r"(?:0(?:\.\d{0,3})?|1(?:\.0{0,3})?)$")


class ProblemError(ValueError):
    """Raised when a Problem Details case or document is invalid."""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

# Reason phrases updated by RFC 9110 that older Python ``http.HTTPStatus``
# builds still report with their RFC 2616 wording.
_MODERN_PHRASES = {
    413: "Content Too Large",
    414: "URI Too Long",
    416: "Range Not Satisfiable",
    422: "Unprocessable Content",
}


def http_status_phrase(status):
    if status in _MODERN_PHRASES:
        return _MODERN_PHRASES[status]
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return f"HTTP {status}"


def _is_real_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _require_non_empty_str(value, label):
    if not isinstance(value, str) or not value or value.strip() == "":
        raise ProblemError(f"{label} must be a non-empty string")


def _normalize_problem_keywords(problem):
    for key in problem:
        if not isinstance(key, str):
            raise ProblemError("problem member names must be strings")
        if key in _STANDARD_SET:
            continue
        lowered = key.lower()
        if lowered in _STANDARD_SET:
            raise ProblemError(f"standard member {key!r} must be lowercase")
    return problem


def _resolve_uri(ref, base_uri, label="URI-reference"):
    try:
        return resolve_uri_reference(ref, base_uri)
    except ValueError as exc:
        raise ProblemError(f"{label}: {exc}") from exc


def _validate_extension_key(key, label="extension"):
    if not isinstance(key, str) or not _EXTENSION_KEY_RE.match(key):
        raise ProblemError(f"{label} key {key!r} is not a legal extension member name")
    if key.lower() in _STANDARD_SET or key in _STANDARD_SET:
        raise ProblemError(f"{label} {key!r} would override a standard member")


# ---------------------------------------------------------------------------
# Accept-Language negotiation (RFC 9110 / RFC 4647)
# ---------------------------------------------------------------------------

def _parse_accept_language(accept_language):
    ranges = []
    for index, part in enumerate(accept_language.split(",")):
        tokens = part.split(";")
        language = tokens[0].strip()
        if not language:
            continue
        quality = 1.0
        valid = True
        for token in tokens[1:]:
            name, sep, value = token.partition("=")
            if sep and name.strip().lower() == "q":
                value = value.strip()
                if not _QVALUE_RE.match(value):
                    valid = False
                else:
                    quality = float(value)
        if not valid:
            continue
        ranges.append((language, quality, index))
    return ranges


def _language_specificity(language_range, locale):
    """Return matched subtag count, or ``None`` on no match."""
    if language_range == "*":
        return 0
    lr = language_range.lower()
    tag = locale.lower()
    if tag == lr:
        return lr.count("-") + 1
    if tag.startswith(lr + "-"):
        return lr.count("-") + 1
    return None


def select_locale(accept_language, locales, default_locale):
    """Select a locale via RFC 9110 q-values and RFC 4647 prefix matching.

    For each catalog locale the *governing* language range is the most specific
    matching range; ties on specificity are broken by the highest qvalue.  A
    ``q=0`` on a more specific range therefore overrides a shorter range (or
    ``*``).  Among locales whose governing qvalue is positive the highest
    ``(q, specificity, -index)`` wins.
    """
    language_index = {tag.lower(): tag for tag in locales}
    if not accept_language or not accept_language.strip():
        return default_locale

    ranges = _parse_accept_language(accept_language)
    best = None  # (quality, specificity, -index, locale_order, locale)
    for locale_order, tag in enumerate(locales):
        best_spec = -1
        governing_q = None
        governing_index = None
        for language_range, quality, index in ranges:
            specificity = _language_specificity(language_range, tag)
            if specificity is None:
                continue
            if specificity > best_spec:
                best_spec, governing_q, governing_index = specificity, quality, index
            elif specificity == best_spec and quality > governing_q:
                governing_q, governing_index = quality, index
        if governing_q is None or governing_q <= 0:
            continue
        candidate = (governing_q, best_spec, -governing_index, -locale_order)
        if best is None or candidate > best[:4]:
            best = candidate + (tag,)
    if best is None:
        return default_locale
    return language_index[best[4].lower()]


# ---------------------------------------------------------------------------
# Safe template rendering
# ---------------------------------------------------------------------------

def _render_scalar(value, name):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value
    if value is None:
        raise ProblemError(f"template parameter {name!r} is null")
    if isinstance(value, (dict, list, tuple)):
        raise ProblemError(f"template parameter {name!r} must be a scalar")
    raise ProblemError(f"template parameter {name!r} has unsupported type")


def _parse_placeholder(body):
    match = _SAFE_FIELD_RE.fullmatch(body)
    if not match:
        raise ProblemError(f"unsafe template placeholder {{{body}}}")
    name, conversion = body, ""
    if "!" in body:
        name, conversion = body.split("!", 1)
    if not _PLACEHOLDER_RE.match(name):
        raise ProblemError(f"invalid template placeholder {{{body}}}")
    return name, conversion


def render_template(template, params=None):
    """Single-pass, injection-safe ``{name}`` placeholder substitution."""
    if not isinstance(template, str):
        raise ProblemError("template must be a string")
    params = {} if params is None else params
    if not isinstance(params, dict):
        raise ProblemError("params must be an object")

    output = []
    index = 0
    length = len(template)
    while index < length:
        char = template[index]
        if char == "{":
            if template.startswith("{{", index):
                output.append("{")
                index += 2
                continue
            close = template.find("}", index + 1)
            if close == -1:
                raise ProblemError("unmatched '{' in template")
            body = template[index + 1:close]
            name, conversion = _parse_placeholder(body)
            if name not in params:
                raise ProblemError(f"missing template parameter {name!r}")
            value = _render_scalar(params[name], name)
            if conversion == "!r":
                value = repr(value)
            elif conversion == "!s":
                value = str(value)
            elif conversion == "!a":
                value = ascii(value)
            output.append(value)
            index = close + 1
            continue
        if char == "}":
            if template.startswith("}}", index):
                output.append("}")
                index += 2
                continue
            raise ProblemError("unmatched '}' in template")
        output.append(char)
        index += 1
    return "".join(output)


# ---------------------------------------------------------------------------
# Response headers
# ---------------------------------------------------------------------------

def _title_kebab(name):
    if not isinstance(name, str) or not _HEADER_NAME_RE.match(name):
        raise ProblemError(f"invalid HTTP header name {name!r}")
    return "-".join(part.capitalize() for part in name.split("-"))


def _split_values(value):
    if isinstance(value, (list, tuple)):
        values = []
        for item in value:
            if not isinstance(item, str):
                raise ProblemError("header values must be strings")
            values.extend(item.split(","))
        return values
    if not isinstance(value, str):
        raise ProblemError("header values must be strings")
    return value.split(",")


def _canonical_value(header_lower, values):
    tokens = [token.strip() for token in values]
    if header_lower == "vary":
        tokens = [_title_kebab(token) if token and _HTTP_TOKEN_RE.fullmatch(token) else token
                  for token in tokens]
        seen = set()
        deduped = []
        for token in tokens:
            lowered = token.lower()
            if lowered in seen:
                continue
            seen.add(lowered)
            deduped.append(token)
        return ", ".join(deduped)
    seen = set()
    deduped = []
    for token in tokens:
        lowered = token.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        deduped.append(token)
    return ", ".join(deduped)


def _collect_headers(header_dicts):
    """Canonicalize, merge and deduplicate header mappings (by lowercase name)."""
    collected = {}
    order = []
    for header_dict in header_dicts:
        if header_dict is None:
            continue
        if not isinstance(header_dict, dict):
            raise ProblemError("headers must be an object")
        for raw_name, raw_value in header_dict.items():
            canonical = _title_kebab(raw_name)
            lowered = canonical.lower()
            if lowered not in collected:
                collected[lowered] = []
                order.append(lowered)
            collected[lowered].extend(_split_values(raw_value))
    return collected, order


def _finalize_headers(collected, order, *, content_language=None):
    out = {}
    for lowered in order:
        out[_title_kebab(lowered)] = _canonical_value(lowered, collected[lowered])

    # Locked Content-Type, canonical name.
    out = {key: value for key, value in out.items() if key.lower() != "content-type"}
    out["Content-Type"] = "application/problem+json"

    if content_language:
        out = {key: value for key, value in out.items() if key.lower() != "content-language"}
        out["Content-Language"] = content_language

    return dict(sorted(out.items(), key=lambda item: item[0].lower()))


def build_problem_headers(extra_headers=None, *, content_language=None, vary=None):
    """Build canonical, deduplicated problem headers with Content-Type locked."""
    collected, order = _collect_headers([extra_headers])
    if vary is not None:
        if "vary" not in collected:
            collected["vary"] = []
            order.append("vary")
        for token in vary:
            if not isinstance(token, str) or not token:
                raise ProblemError("Vary tokens must be non-empty strings")
            collected["vary"].append(token)
    return _finalize_headers(collected, order, content_language=content_language)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _validate_errors(errors, base_uri):
    if not isinstance(errors, list) or not errors:
        raise ProblemError("errors must be a non-empty list")
    normalized = []
    for item in errors:
        if not isinstance(item, dict):
            raise ProblemError("each errors item must be an object")
        _normalize_problem_keywords(item)
        detail = item.get("detail")
        _require_non_empty_str(detail, "errors detail")
        if "pointer" not in item and "parameter" not in item:
            raise ProblemError("errors item requires pointer or parameter")
        entry = {"detail": detail}
        if "pointer" in item:
            try:
                entry["pointer"] = validate_json_pointer(item["pointer"])
            except ValueError as exc:
                raise ProblemError(f"errors pointer: {exc}") from exc
        if "parameter" in item:
            parameter = item["parameter"]
            if not isinstance(parameter, str) or not parameter or any(
                ord(c) <= 0x20 or ord(c) >= 0x7F or c.isspace() for c in parameter
            ):
                raise ProblemError("errors parameter must be a non-empty token string")
            entry["parameter"] = parameter
        if "code" in item:
            _require_non_empty_str(item["code"], "errors code")
            entry["code"] = item["code"]
        if "type" in item:
            entry["type"] = _resolve_uri(item["type"], base_uri, "errors type")
        if "instance" in item:
            entry["instance"] = _resolve_uri(item["instance"], base_uri, "errors instance")
        known = {"detail", "pointer", "parameter", "code", "type", "instance"}
        for key in item:
            if key in known:
                continue
            _validate_extension_key(key, "errors member")
            entry[key] = item[key]
        normalized.append(entry)
    return normalized


def _validate_problem_member_values(problem, base_uri):
    """Validate standard member values in-place and return normalizations."""
    # type
    if "type" in problem:
        problem["type"] = _resolve_uri(problem["type"], base_uri, "type")
    else:
        problem["type"] = "about:blank"

    # status
    if "status" in problem:
        status = problem["status"]
        if not _is_real_int(status):
            raise ProblemError("status must be an integer")
        if not 100 <= status <= 599:
            raise ProblemError("status must be between 100 and 599")

    # title
    if "title" in problem:
        _require_non_empty_str(problem["title"], "title")

    # detail
    if "detail" in problem and not isinstance(problem["detail"], str):
        raise ProblemError("detail must be a string")

    # instance
    if "instance" in problem:
        problem["instance"] = _resolve_uri(problem["instance"], base_uri, "instance")

    return problem


def _apply_default_title(problem):
    if (
        problem["type"] == "about:blank"
        and "title" not in problem
        and "status" in problem
    ):
        problem["title"] = http_status_phrase(problem["status"])


def _validate_extensions(problem, base_uri):
    for key in problem:
        if key in _STANDARD_SET:
            continue
        _validate_extension_key(key, "problem member")
        if key == "errors":
            problem["errors"] = _validate_errors(problem["errors"], base_uri)
    return problem


def validate_problem(problem, base_uri=None, extra_headers=None):
    if not isinstance(problem, dict):
        raise ProblemError("problem must be an object")
    doc = dict(problem)
    _normalize_problem_keywords(doc)
    _validate_problem_member_values(doc, base_uri)
    _validate_extensions(doc, base_uri)
    _apply_default_title(doc)
    return {"problem": doc, "headers": build_problem_headers(extra_headers)}


# ---------------------------------------------------------------------------
# Catalog + rendering
# ---------------------------------------------------------------------------

def _normalize_catalog(catalog, base_uri):
    if catalog is None:
        return {}
    if not isinstance(catalog, dict):
        raise ProblemError("catalog must be an object")
    normalized = {}
    for raw_key, entry in catalog.items():
        if not isinstance(entry, dict):
            raise ProblemError("catalog entries must be objects")
        key = _resolve_uri(raw_key, base_uri, "catalog type")
        if key in normalized:
            raise ProblemError(f"duplicate catalog type after normalization: {key}")
        locales = entry.get("locales")
        if not isinstance(locales, dict) or not locales:
            raise ProblemError("catalog entry requires a non-empty locales object")
        default_locale = entry.get("default_locale")
        if not isinstance(default_locale, str) or default_locale not in locales:
            raise ProblemError("catalog default_locale must exist in locales")
        clean_locales = {}
        for tag, text in locales.items():
            if not isinstance(tag, str) or not tag:
                raise ProblemError("locale tags must be non-empty strings")
            if not isinstance(text, dict):
                raise ProblemError("locale entries must be objects")
            _require_non_empty_str(text.get("title"), f"locale {tag} title")
            clean = {"title": text["title"]}
            if "detail" in text:
                if not isinstance(text["detail"], str):
                    raise ProblemError(f"locale {tag} detail must be a string")
                clean["detail"] = text["detail"]
            clean_locales[tag] = clean
        normalized_entry = {"default_locale": default_locale, "locales": clean_locales}
        if "default_status" in entry:
            status = entry["default_status"]
            if not _is_real_int(status) or not 100 <= status <= 599:
                raise ProblemError("catalog default_status must be a valid HTTP status")
            normalized_entry["default_status"] = status
        normalized[key] = normalized_entry
    return normalized


def _pick_text(entry, locale, field, params):
    text = entry["locales"][locale].get(field)
    if text is None:
        return None
    return render_template(text, params)


def render_problem(spec, catalog=None, base_uri=None):
    if not isinstance(spec, dict):
        raise ProblemError("render operation must be an object")
    catalog = _normalize_catalog(catalog, base_uri)

    problem_type = _resolve_uri(spec.get("type", "about:blank"), base_uri, "type")
    params = spec.get("params")
    if params is not None and not isinstance(params, dict):
        raise ProblemError("params must be an object")

    status = spec.get("status")
    if status is not None:
        if not _is_real_int(status):
            raise ProblemError("status must be an integer")
        if not 100 <= status <= 599:
            raise ProblemError("status must be between 100 and 599")

    if problem_type == "about:blank" and problem_type not in catalog:
        if status is None:
            raise ProblemError("about:blank render requires a status")
        language = "en"
        title = http_status_phrase(status)
        detail = None
    else:
        entry = catalog.get(problem_type)
        if entry is None:
            raise ProblemError(f"unknown problem type: {problem_type}")
        language = select_locale(
            spec.get("accept_language"), entry["locales"], entry["default_locale"]
        )
        title = _pick_text(entry, language, "title", params)
        detail = _pick_text(entry, language, "detail", params)
        if status is None:
            status = entry.get("default_status")

    doc = {"type": problem_type, "title": title}
    if status is not None:
        doc["status"] = status
    elif problem_type == "about:blank":
        raise ProblemError("about:blank render requires a status")
    if detail is not None:
        doc["detail"] = detail
    if "instance" in spec:
        doc["instance"] = _resolve_uri(spec["instance"], base_uri, "instance")

    extensions = spec.get("extensions")
    if extensions is not None:
        if not isinstance(extensions, dict):
            raise ProblemError("extensions must be an object")
        for key, value in extensions.items():
            _validate_extension_key(key, "extension")
            if key in doc:
                raise ProblemError(f"extension {key!r} would override a standard member")
            doc[key] = value

    if "errors" in doc:
        doc["errors"] = _validate_errors(doc["errors"], base_uri)

    headers = build_problem_headers(
        spec.get("extra_headers"), content_language=language, vary=["Accept-Language"]
    )
    return {"resolved_language": language, "problem": doc, "headers": headers}


# ---------------------------------------------------------------------------
# Batch merging
# ---------------------------------------------------------------------------

def merge_problems(spec, base_uri=None):
    if not isinstance(spec, dict):
        raise ProblemError("merge operation must be an object")
    problems = spec.get("problems")
    if not isinstance(problems, list) or not problems:
        raise ProblemError("problems list required")

    merged = []
    statuses = []
    for problem in problems:
        validated = validate_problem(problem, base_uri)["problem"]
        if "status" in validated:
            statuses.append(validated["status"])
        errors = validated.get("errors")
        if errors:
            merged.extend(errors)
        else:
            merged.append({
                "pointer": "",
                "detail": validated.get("detail") or validated.get("title") or validated["type"],
                "type": validated["type"],
            })

    deduped = []
    seen = set()
    for entry in merged:
        key = (
            entry.get("pointer"), entry.get("parameter"), entry.get("detail"),
            entry.get("code"), entry.get("type"),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(entry)

    summary_status = spec.get("summary_status")
    if summary_status is not None:
        if not _is_real_int(summary_status) or not 100 <= summary_status <= 599:
            raise ProblemError("summary_status must be a valid HTTP status")
    elif statuses:
        if len(set(statuses)) == 1:
            summary_status = statuses[0]
        elif any(status >= 500 for status in statuses):
            summary_status = 500
        else:
            summary_status = 400
    else:
        summary_status = 400

    doc = {
        "type": _resolve_uri(spec.get("summary_type", "urn:problem:batch"), base_uri, "summary_type"),
        "title": spec.get("summary_title", "Multiple Problems Occurred"),
    }
    _require_non_empty_str(doc["title"], "summary_title")
    doc["status"] = summary_status
    doc["detail"] = f"{len(deduped)} error(s) across {len(problems)} problem(s)"
    if "instance" in spec:
        doc["instance"] = _resolve_uri(spec["instance"], base_uri, "instance")
    doc["problem_count"] = len(problems)
    doc["errors"] = deduped

    sub_headers = spec.get("sub_headers") or []
    if not isinstance(sub_headers, list):
        raise ProblemError("sub_headers must be a list")
    collected, order = _collect_headers([spec.get("extra_headers")] + sub_headers)
    headers = _finalize_headers(collected, order)
    return {"problem": doc, "headers": headers}


# ---------------------------------------------------------------------------
# Case driver
# ---------------------------------------------------------------------------

def _run_operation(op, base_uri, catalog):
    if not isinstance(op, dict):
        raise ProblemError("operations entries must be objects")
    kind = op.get("op")
    op_base = op.get("base_uri", base_uri)
    if kind == "validate":
        return validate_problem(op.get("problem"), op_base, op.get("extra_headers"))
    if kind == "render":
        return render_problem(op, op.get("catalog", catalog), op_base)
    if kind == "merge":
        return merge_problems(op, op_base)
    raise ProblemError(f"unsupported op: {kind!r}")


def evaluate_case(case, default_name="case"):
    if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
        return {"name": default_name, "valid": False,
                "error": "case must be an object with an operations list", "results": []}
    name = case["name"] if isinstance(case.get("name"), str) else default_name
    base_uri = case.get("base_uri")
    catalog = case.get("catalog")
    results = []
    try:
        for op in case["operations"]:
            out = _run_operation(op, base_uri, catalog)
            results.append({"op": op.get("op"), **out})
    except Exception as exc:  # noqa: BLE001 - surface every failure in the report
        return {"name": name, "valid": False, "error": str(exc), "results": []}
    return {"name": name, "valid": True, "error": None, "results": results}

