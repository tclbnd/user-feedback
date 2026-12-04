"""Minimal baseline Dockerfile parser and auditor."""


def parse_dockerfile(text, build_args=None):
    stages = []
    cur = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        cmd = parts[0].upper()
        rest = parts[1] if len(parts) > 1 else ""
        if cmd == "FROM":
            toks = rest.split()
            img = toks[0] if toks else ""
            alias = toks[2].lower() if len(toks) >= 3 and toks[1].upper() == "AS" else None
            cur = {"index": len(stages), "alias": alias, "base_image": img, "env": {}, "user": None, "instructions": []}
            stages.append(cur)
        elif cur is not None:
            if cmd == "USER":
                cur["user"] = rest.strip()
            elif cmd == "ENV" and "=" in rest:
                k, v = rest.split("=", 1)
                cur["env"][k.strip()] = v.strip()
            cur["instructions"].append({"cmd": cmd, "args": rest, "exec_form": False})
    if not stages:
        return {"op": "parse", "ok": False, "error_code": "NO_FROM", "escape": "\\", "stages": []}
    return {"op": "parse", "ok": True, "error_code": None, "escape": "\\", "stages": stages}


def audit_dockerfile(text, build_args=None):
    parsed = parse_dockerfile(text, build_args)
    if not parsed["ok"]:
        return {"op": "audit", "ok": False, "error_code": parsed["error_code"], "stage_count": 0, "issue_count": 0, "issues": []}
    issues = []
    final = parsed["stages"][-1]
    if not final["user"] or final["user"] in ("root", "0"):
        issues.append({"code": "RUN_AS_ROOT", "stage_index": final["index"], "detail": final["user"] or "unset"})
    issues.sort(key=lambda x: (x["code"], x["stage_index"], x["detail"]))
    return {"op": "audit", "ok": len(issues) == 0, "error_code": None, "stage_count": len(parsed["stages"]), "issue_count": len(issues), "issues": issues}


def run_operations(operations):
    out = []
    for item in operations:
        op = item["op"]
        bargs = item.get("build_args") or {}
        if op == "parse":
            out.append(parse_dockerfile(item["dockerfile"], bargs))
        elif op == "audit":
            out.append(audit_dockerfile(item["dockerfile"], bargs))
        else:
            raise ValueError(f"unsupported op: {op}")
    return out
