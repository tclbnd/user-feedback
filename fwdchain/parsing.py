"""Basic proxy header parsing routines."""


class ForwardError(ValueError):
    """Error raised when proxy headers cannot be parsed."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def parse_node(raw, was_quoted=True, in_forwarded=True, err_ip="INVALID_IP"):
    s = raw.strip().strip('"')
    ip, port = s, None
    if ":" in s and not s.startswith("["):
        ip, p = s.split(":", 1)
        port = int(p) if p.isdigit() else None
    return {"ip": ip, "identifier": ip, "kind": "ipv4", "port": port}


def parse_peer(peer):
    return parse_node(peer, in_forwarded=False)


def validate_proto(raw):
    return raw.strip().lower()


def validate_host(raw):
    return raw.strip().lower()


def parse_forwarded(header_values):
    elements = []
    for raw in header_values:
        for elem in raw.split(","):
            entry = {"for": None, "by": None, "proto": None, "host": None}
            for pair in elem.split(";"):
                if "=" not in pair:
                    continue
                k, v = pair.split("=", 1)
                k = k.strip().lower()
                v = v.strip().strip('"')
                if k in ("for", "by"):
                    entry[k] = parse_node(v)
                elif k == "proto":
                    entry["proto"] = validate_proto(v)
                elif k == "host":
                    entry["host"] = validate_host(v)
            elements.append(entry)
    return elements


def parse_xff(header_values):
    nodes = []
    for raw in header_values:
        for part in raw.split(","):
            if part.strip():
                nodes.append(parse_node(part.strip(), in_forwarded=False))
    return nodes
