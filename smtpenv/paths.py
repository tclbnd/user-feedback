"""Basic SMTP envelope path validator."""


class SmtpSchemaError(ValueError):
    """Raised on invalid case or config schema."""


def parse_path(raw, role="mail_from"):
    if not isinstance(raw, str):
        raise SmtpSchemaError("raw path must be a string")
    if role not in ("mail_from", "rcpt_to"):
        raise SmtpSchemaError("role must be 'mail_from' or 'rcpt_to'")
    s = raw.strip()
    if s.startswith("<") and s.endswith(">"):
        s = s[1:-1]
    if "@" not in s:
        return {"ok": False, "normalized": None, "local_part": None, "domain": None, "error": "missing @"}
    local, dom = s.split("@", 1)
    if not local or not dom:
        return {"ok": False, "normalized": None, "local_part": None, "domain": None, "error": "empty part"}
    return {"ok": True, "normalized": f"{local}@{dom.lower()}", "local_part": local, "domain": dom.lower(), "error": None}
