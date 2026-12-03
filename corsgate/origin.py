"""Basic Origin parser prototype."""


class CorsError(ValueError):
    """Raised on invalid CORS policy or case schemas."""


def parse_origin(raw):
    if not isinstance(raw, str):
        raise CorsError("origin must be a string")
    if raw == "null":
        return {"valid": True, "is_null": True, "serialized": "null", "tuple": None}
    if "://" not in raw:
        return {"valid": False, "is_null": False, "serialized": None, "tuple": None}
    scheme, rest = raw.split("://", 1)
    host_part = rest.split("/", 1)[0]
    port = None
    if ":" in host_part and not host_part.startswith("["):
        host, p_str = host_part.rsplit(":", 1)
        port = int(p_str) if p_str.isdigit() else None
    else:
        host = host_part
    scheme_l, host_l = scheme.lower(), host.lower()
    ser = f"{scheme_l}://{host_l}" + (f":{port}" if port is not None else "")
    return {
        "valid": True,
        "is_null": False,
        "serialized": ser,
        "tuple": {"scheme": scheme_l, "host": host_l, "port": port},
    }


def is_same_origin(origin_a, origin_b):
    pa, pb = parse_origin(origin_a), parse_origin(origin_b)
    if not pa["valid"] or not pb["valid"]:
        return False
    return pa["serialized"] == pb["serialized"]
