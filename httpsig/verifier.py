"""Server-side HTTP Message Signature verification (RFC 9421 + RFC 8941).

The module verifies one JSON-described HTTP message exchange (see README.md):

* request signatures and response signatures (``response`` present);
* multiple signature labels coexisting in ``Signature-Input`` / ``Signature``
  Structured Field dictionaries (possibly spread over several header lines);
* derived components ``@method``, ``@target-uri``, ``@authority``, ``@path``,
  ``@query``, ``@query-param`` (``;name=...``) and ``@status``;
* field parameters ``;sf`` (RFC 8941 canonical serialization) and ``;req``
  (take the component from the associated request of a response);
* signature metadata validation: ``keyid`` lookup, algorithm allow-list and
  key/algorithm consistency, ``created``/``expires`` window against ``now``;
* constant-time HMAC-SHA256 comparison.

Only the Python standard library is used.
"""

import base64
import hashlib
import hmac
from urllib.parse import parse_qsl, urlsplit

from . import sf

__all__ = ["verify_case", "build_signature_base", "canonical_target_uri"]

SUPPORTED_ALG = "hmac-sha256"
DEFAULT_SCHEME = "https"
_DEFAULT_PORTS = {"http": 80, "https": 443}

_COMPONENT_PARAMS = {"sf", "req", "name"}


class SignatureError(Exception):
    """A per-label verification failure with a human-readable reason."""


# ---------------------------------------------------------------------------
# Message / header modelling
# ---------------------------------------------------------------------------


def _header_entries(raw_headers):
    """Normalize the JSON header representation to ordered ``(name, value)``.

    Accepts a list of ``[name, value]`` pairs (repeated names preserved and
    ordered) or a mapping of name -> value / list of values.  Names are
    lower-cased; values are kept as strings.
    """
    entries = []
    if isinstance(raw_headers, list):
        for item in raw_headers:
            if isinstance(item, dict):
                for name, val in item.items():
                    _append_header_value(entries, name, val)
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                entries.append((str(item[0]).lower(), str(item[1])))
            else:
                raise SignatureError("invalid header entry: %r" % (item,))
    elif isinstance(raw_headers, dict):
        for name, val in raw_headers.items():
            _append_header_value(entries, name, val)
    elif raw_headers is not None:
        raise SignatureError("invalid headers representation: %r" % (type(raw_headers),))
    return entries


def _append_header_value(entries, name, val):
    lname = str(name).lower()
    if isinstance(val, (list, tuple)):
        for part in val:
            entries.append((lname, str(part)))
    else:
        entries.append((lname, str(val)))


class Message:
    """A request or response message with ordered header/trailer entries."""

    def __init__(self, spec, is_response=False):
        spec = spec or {}
        self.spec = spec if isinstance(spec, dict) else {}
        self.is_response = is_response
        self.entries = _header_entries(self.spec.get("headers"))
        # Trailers are accepted by the case format and treated as additional
        # field lines occurring after the headers.
        self.entries.extend(_header_entries(self.spec.get("trailers")))
        self.status = self.spec.get("status")

    def values(self, name):
        lname = str(name).lower()
        return [value for entry_name, value in self.entries if entry_name == lname]

    def combined_field(self, name):
        """RFC 9421 combination of repeated field lines.

        Each field value has leading/trailing OWS stripped and the values are
        joined in occurrence order with ``", "``.
        """
        raw = self.values(name)
        if not raw:
            return None
        return ", ".join(v.strip(" \t") for v in raw)


# ---------------------------------------------------------------------------
# URI / derived component handling
# ---------------------------------------------------------------------------


def _authority_from_host_header(host_value):
    """Split a Host header value into ``(hostname, port)``."""
    text = host_value.strip()
    if text.startswith("["):  # IPv6 literal
        end = text.find("]")
        host = text[1:end]
        rest = text[end + 1:]
        port = None
        if rest.startswith(":"):
            try:
                port = int(rest[1:])
            except ValueError:
                port = None
        return host, port
    if ":" in text:
        host, _, port_text = text.rpartition(":")
        try:
            return host, int(port_text)
        except ValueError:
            return text, None
    return text, None


def canonical_target_uri(request):
    """Return the canonical target URI used for ``@target-uri``/``@authority``.

    The reference construction (as fixed by the shipped fixtures) lower-cases
    scheme and host and removes the default port for the scheme.  A relative
    ``url`` is resolved against ``request.scheme`` (default ``https``) and the
    ``Host`` header.
    """
    req = request if isinstance(request, dict) else {}
    raw_url = str(req.get("url") or "")
    scheme_override = str(req.get("scheme") or "").lower()

    if "://" in raw_url:
        parts = urlsplit(raw_url)
        scheme = (parts.scheme or scheme_override or DEFAULT_SCHEME).lower()
    else:
        scheme = scheme_override or DEFAULT_SCHEME
        host_values = []
        headers = req.get("headers")
        if isinstance(headers, list):
            host_values = [v for n, v in headers if str(n).lower() == "host"]
        elif isinstance(headers, dict):
            hv = headers.get("Host", headers.get("host"))
            if isinstance(hv, list):
                host_values = [str(v) for v in hv]
            elif hv is not None:
                host_values = [str(hv)]
        if not host_values:
            raise SignatureError(
                "relative url %r requires a Host header or absolute url" % raw_url
            )
        host, port = _authority_from_host_header(host_values[0])
        path = raw_url if raw_url.startswith("/") else "/" + raw_url
        authority = host
        if port and port != _DEFAULT_PORTS.get(scheme):
            authority += ":%d" % port
        raw_url = "%s://%s%s" % (scheme, authority, path)
        parts = urlsplit(raw_url)
        scheme = scheme

    hostname = parts.hostname or ""
    try:
        port = parts.port
    except ValueError:
        port = None

    if ":" in hostname:  # IPv6 literal
        authority = "[%s]" % hostname
    else:
        authority = hostname
    if port and port != _DEFAULT_PORTS.get(scheme):
        authority += ":%d" % port

    uri = "%s://%s%s" % (scheme, authority, parts.path or "")
    if parts.query:
        uri += "?" + parts.query
    if parts.fragment:
        uri += "#" + parts.fragment
    return uri


def _request_uri_parts(request):
    uri = canonical_target_uri(request)
    return uri, urlsplit(uri)


def _query_param_value(query, name):
    pairs = parse_qsl(query, keep_blank_values=True, errors="replace")
    for key, value in pairs:
        if key == name:
            return value
    raise SignatureError('query parameter %r not present' % name)


# ---------------------------------------------------------------------------
# Signature-Input / Signature dictionary extraction
# ---------------------------------------------------------------------------


def _parse_header_dictionary(message, field_name, what):
    """Parse every line of a dictionary header into an ordered label map.

    Returns ``(members, order)`` where ``members`` maps label -> SFItem (the
    dictionary member value) and ``order`` is the first-seen label order.
    Repeated header lines are merged in wire order.  Returns ``(None, None)``
    when the header is absent.
    """
    values = message.values(field_name)
    if not values:
        return None, None
    members = {}
    order = []
    for raw in values:
        try:
            dictionary = sf.parse_dictionary(raw)
        except sf.SFError as exc:
            raise SignatureError("malformed %s header: %s" % (what, exc)) from exc
        for key, item in dictionary.members:
            if key not in members:
                order.append(key)
            members[key] = item
    return members, order


def _signature_bytes_map(message):
    """Parse the Signature dictionary into label -> decoded byte sequence."""
    values = message.values("signature")
    if not values:
        return None
    result = {}
    for raw in values:
        try:
            dictionary = sf.parse_dictionary(raw)
        except sf.SFError as exc:
            raise SignatureError("malformed Signature header: %s" % exc) from exc
        for key, item in dictionary.members:
            if not isinstance(item.value, bytes):
                raise SignatureError(
                    "Signature member %r is not a byte sequence" % key
                )
            result[key] = item.value
    return result


# ---------------------------------------------------------------------------
# Signature base construction
# ---------------------------------------------------------------------------


def _resolve_component(component_name, params, ctx):
    """Resolve one covered component to its signature-base value string."""
    unknown = set(params) - _COMPONENT_PARAMS
    if unknown:
        raise SignatureError(
            "unsupported component parameter(s) %s on %s"
            % (", ".join(sorted(unknown)), component_name)
        )

    is_sf = bool(params.get("sf", False))
    is_req = bool(params.get("req", False))
    name_param = params.get("name")

    if component_name.startswith("@"):
        if is_sf:
            raise SignatureError(";sf is not valid on derived component %s" % component_name)
        if "name" in params and component_name != "@query-param":
            raise SignatureError(';name parameter is only valid on "@query-param"')
        if component_name == "@method":
            return str(ctx["request"].spec.get("method", ""))
        if component_name == "@target-uri":
            return ctx["target_uri"]
        if component_name == "@authority":
            return ctx["authority"]
        if component_name == "@path":
            return ctx["path"]
        if component_name == "@query":
            return ctx["query"]
        if component_name == "@query-param":
            if not isinstance(name_param, str):
                raise SignatureError('"@query-param" requires a string ;name parameter')
            return _query_param_value(ctx["query"], name_param)
        if component_name == "@status":
            if ctx["target_kind"] != "response":
                raise SignatureError('"@status" is only valid in response signatures')
            if ctx["response"].status is None:
                raise SignatureError("response has no status code")
            return str(ctx["response"].status)
        raise SignatureError("unsupported derived component: %s" % component_name)

    # Ordinary HTTP header field component.
    if "name" in params:
        raise SignatureError(';name parameter is only valid on "@query-param"')
    target_message = ctx["request"] if is_req else ctx["target"]
    combined = target_message.combined_field(component_name)
    if combined is None:
        scope = "request" if is_req else ctx["target_kind"]
        raise SignatureError("covered header %r not present in %s message"
                             % (component_name, scope))
    if is_sf:
        try:
            parsed = sf.parse_field(combined)
            return sf.serialize(parsed)
        except sf.SFError as exc:
            raise SignatureError(
                "header %r is not a valid RFC 8941 structured field: %s"
                % (component_name, exc)
            ) from exc
    return combined


def build_signature_base(case, label, input_item, ctx=None):
    """Construct the RFC 9421 signature base string for one label.

    ``input_item`` is the parsed ``Signature-Input`` dictionary member (an
    SFItem whose value is an SFInnerList of component items and whose params
    are the signature metadata).  Returns the base string.
    """
    if ctx is None:
        ctx = _build_context(case)
    inner = input_item.value
    if not isinstance(inner, sf.SFInnerList):
        raise SignatureError("Signature-Input label %r value is not an inner list" % label)

    lines = []
    for component in inner.items:
        name = component.value
        # RFC 9421 component identifiers are RFC 8941 Strings (quoted); a
        # bare token here is a malformed Signature-Input.
        if not isinstance(name, str) or isinstance(name, sf.SFToken):
            raise SignatureError(
                "component identifier must be a quoted string, got %r" % (name,))
        identifier = sf.serialize_item(component)
        value = _resolve_component(name, component.params, ctx)
        lines.append("%s: %s" % (identifier, value))

    # The @signature-params line carries the canonical serialization of the
    # covered-component inner list together with the signature parameters.
    lines.append('"@signature-params": %s' % sf.serialize_item(input_item))
    return "\n".join(lines)


def _build_context(case):
    request_spec = case.get("request") or {}
    response_spec = case.get("response")
    target_kind = "response" if response_spec is not None else "request"
    request = Message(request_spec, is_response=False)
    response = Message(response_spec, is_response=True) if response_spec is not None else None
    target = response if response is not None else request

    uri, parts = _request_uri_parts(request_spec)
    scheme = (parts.scheme or DEFAULT_SCHEME).lower()
    hostname = parts.hostname or ""
    try:
        port = parts.port
    except ValueError:
        port = None
    authority = "[%s]" % hostname if ":" in hostname else hostname
    if port and port != _DEFAULT_PORTS.get(scheme):
        authority += ":%d" % port

    return {
        "target_kind": target_kind,
        "target": target,
        "request": request,
        "response": response,
        "target_uri": uri,
        "authority": authority,
        "path": parts.path or "",
        "query": parts.query or "",
    }


# ---------------------------------------------------------------------------
# Metadata validation
# ---------------------------------------------------------------------------


def _validate_metadata(params, case, key_entry):
    """Validate signature metadata and return ``(keyid, alg)`` or raise."""
    keyid = params.get("keyid")
    if not isinstance(keyid, str) or not keyid:
        raise SignatureError("signature parameters missing string keyid")

    if not isinstance(key_entry, dict):
        raise SignatureError("unknown keyid: %s" % keyid)

    key_alg = key_entry.get("alg") or SUPPORTED_ALG
    if not isinstance(key_alg, str):
        raise SignatureError("invalid alg configuration for key %s" % keyid)

    sig_alg = params.get("alg")
    if sig_alg is not None:
        if not isinstance(sig_alg, sf.SFToken) and not isinstance(sig_alg, str):
            raise SignatureError("invalid alg parameter: %r" % (sig_alg,))
        sig_alg = str(sig_alg)
        if sig_alg != key_alg:
            raise SignatureError(
                "algorithm mismatch: Signature-Input declares %r but key %r is "
                "configured for %r" % (sig_alg, keyid, key_alg)
            )
    alg = sig_alg or key_alg
    if alg != SUPPORTED_ALG:
        raise SignatureError("unsupported signature algorithm: %s" % alg)

    now = case.get("now")
    if now is not None:
        created = params.get("created")
        expires = params.get("expires")
        if created is not None and (not isinstance(created, int) or isinstance(created, bool)):
            raise SignatureError("invalid created parameter: %r" % (created,))
        if expires is not None and (not isinstance(expires, int) or isinstance(expires, bool)):
            raise SignatureError("invalid expires parameter: %r" % (expires,))
        if isinstance(created, int) and created > now:
            raise SignatureError(
                "signature not yet valid: created=%d is after now=%s" % (created, now)
            )
        if isinstance(expires, int) and now >= expires:
            raise SignatureError(
                "signature expired: expires=%d <= now=%s" % (expires, now)
            )
        if isinstance(created, int) and isinstance(expires, int) and expires <= created:
            raise SignatureError("invalid time window: expires=%d <= created=%d"
                                 % (expires, created))

    return keyid, alg


def _decode_secret(key_entry, keyid):
    secret_b64 = key_entry.get("secret_b64")
    if not isinstance(secret_b64, str):
        raise SignatureError("key %s has no string secret_b64" % keyid)
    try:
        return base64.b64decode(secret_b64, validate=True)
    except Exception as exc:
        raise SignatureError("key %s has invalid base64 secret_b64: %s" % (keyid, exc)) from exc


# ---------------------------------------------------------------------------
# Case verification entry point
# ---------------------------------------------------------------------------


def _failed_result(label, error, keyid=None, alg=None, base=None):
    return {
        "label": label,
        "valid": False,
        "keyid": keyid,
        "alg": alg,
        "signature_base": base,
        "error": error,
    }


def verify_case(case):
    """Verify all (or the selected) signature labels of one JSON case.

    Returns the output contract documented in README.md:
    ``{name, target, valid, error, results:[...]}``.
    """
    case = case if isinstance(case, dict) else {}
    name = str(case.get("name", "unnamed"))
    target_kind = "response" if case.get("response") is not None else "request"

    def top_error(message):
        return {
            "name": name,
            "target": target_kind,
            "valid": False,
            "error": message,
            "results": [],
        }

    try:
        ctx = _build_context(case)
    except SignatureError as exc:
        return top_error(str(exc))

    target = ctx["target"]
    keys = case.get("keys") or {}
    if not isinstance(keys, dict):
        return top_error("invalid keys table (expected object keyed by keyid)")

    try:
        input_members, input_order = _parse_header_dictionary(
            target, "signature-input", "Signature-Input")
    except SignatureError as exc:
        return top_error(str(exc))
    if input_members is None:
        return top_error("missing Signature-Input header")

    try:
        signature_map = _signature_bytes_map(target)
    except SignatureError as exc:
        return top_error(str(exc))
    if signature_map is None:
        return top_error("missing Signature header")

    wanted = case.get("labels")
    if wanted is not None:
        if not isinstance(wanted, list):
            return top_error("labels must be an array of label strings")
        labels = [str(label) for label in wanted]
    else:
        labels = list(input_order)

    results = []
    for label in labels:
        input_item = input_members.get(label)
        if input_item is None:
            results.append(_failed_result(label, "label %r not found in Signature-Input" % label))
            continue

        params = input_item.params
        keyid = params.get("keyid")
        keyid_text = keyid if isinstance(keyid, str) else None
        sig_alg = params.get("alg")
        alg_hint = str(sig_alg) if isinstance(sig_alg, (str, sf.SFToken)) else None

        signature_bytes = signature_map.get(label)
        if signature_bytes is None:
            results.append(_failed_result(
                label, "missing Signature value for label %r" % label,
                keyid=keyid_text, alg=alg_hint))
            continue

        try:
            key_entry = keys.get(keyid_text) if keyid_text else None
            keyid_out, alg_out = _validate_metadata(params, case, key_entry)
            secret = _decode_secret(key_entry, keyid_out)
            base = build_signature_base(case, label, input_item, ctx)
        except SignatureError as exc:
            results.append(_failed_result(
                label, str(exc), keyid=keyid_text, alg=alg_hint))
            continue

        expected = hmac.new(secret, base.encode("utf-8"), hashlib.sha256).digest()
        matched = hmac.compare_digest(expected, signature_bytes)
        results.append({
            "label": label,
            "valid": matched,
            "keyid": keyid_out,
            "alg": alg_out,
            "signature_base": base,
            "error": None if matched else "signature mismatch",
        })

    top_valid = bool(results) and all(result["valid"] for result in results)
    return {
        "name": name,
        "target": target_kind,
        "valid": top_valid,
        "error": None,
        "results": results,
    }

