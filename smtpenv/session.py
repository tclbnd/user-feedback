"""Basic SMTP session simulator."""
from .paths import SmtpSchemaError, parse_path


def run_session(lines, config=None):
    state = "INIT"
    esmtp = False
    replies = []
    txns = []
    cur = None
    data_lines = []
    for line in lines:
        if state == "DATA":
            if line == ".":
                body = "\n".join(data_lines)
                txns.append({
                    "mail_from": cur["mail_from"],
                    "rcpt_to": cur["rcpt_to"],
                    "esmtp_params": cur["params"],
                    "body": body,
                    "bytes": sum(len(x.encode("utf-8")) + 2 for x in data_lines),
                })
                cur = None
                data_lines = []
                state = "GREETED"
                replies.append({"line": line, "code": 250})
            else:
                data_lines.append(line)
            continue
        up = line.upper()
        if up.startswith("EHLO "):
            esmtp = True
            state = "GREETED"
            replies.append({"line": line, "code": 250})
        elif up.startswith("HELO "):
            esmtp = False
            state = "GREETED"
            replies.append({"line": line, "code": 250})
        elif up.startswith("MAIL FROM:"):
            rest = line[10:].strip().split()
            p = parse_path(rest[0] if rest else "", "mail_from")
            if not p["ok"]:
                replies.append({"line": line, "code": 501})
            else:
                cur = {"mail_from": p["normalized"], "rcpt_to": [], "params": {}}
                state = "IN_MAIL"
                replies.append({"line": line, "code": 250})
        elif up.startswith("RCPT TO:"):
            p = parse_path(line[8:].strip(), "rcpt_to")
            if not p["ok"] or cur is None:
                replies.append({"line": line, "code": 501})
            else:
                cur["rcpt_to"].append(p["normalized"])
                state = "HAS_RCPT"
                replies.append({"line": line, "code": 250})
        elif up == "DATA":
            state = "DATA"
            data_lines = []
            replies.append({"line": line, "code": 354})
        elif up == "QUIT":
            state = "CLOSED"
            replies.append({"line": line, "code": 221})
        else:
            replies.append({"line": line, "code": 500})
    return {
        "final_state": state,
        "esmtp": esmtp,
        "unterminated_data": state == "DATA",
        "replies": replies,
        "transactions": txns,
    }


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) and case.get("name") else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise SmtpSchemaError("case must be an object with operations list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise SmtpSchemaError("operation must be an object")
            kind = op.get("op")
            if kind == "parse_path":
                res = parse_path(op.get("raw"), op.get("role", "mail_from"))
                results.append({"op": "parse_path", **res})
            elif kind == "session":
                lines = op.get("lines")
                if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
                    raise SmtpSchemaError("lines must be list of strings")
                res = run_session(lines, op.get("config"))
                results.append({"op": "session", **res})
            else:
                raise SmtpSchemaError(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except SmtpSchemaError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
