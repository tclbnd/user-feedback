"""Minimal baseline SPDX expression parser and evaluator."""

DEFAULT_LICENSES = [
    "MIT", "Apache-2.0", "BSD-3-Clause", "GPL-2.0-only",
    "GPL-3.0-only", "LGPL-2.1-or-later", "ISC", "MPL-2.0",
]
DEFAULT_EXCEPTIONS = [
    "Classpath-exception-2.0", "LLVM-exception", "GCC-exception-3.1",
]


class SpdxEngine:
    def __init__(self, known_licenses=None, known_exceptions=None):
        self.lic_map = {x.lower(): x for x in (known_licenses or DEFAULT_LICENSES)}
        self.exc_map = {x.lower(): x for x in (known_exceptions or DEFAULT_EXCEPTIONS)}

    def normalize(self, expr):
        parts = [p.strip() for p in expr.split()]
        out = []
        for p in parts:
            up = p.upper()
            if up in ("AND", "OR", "WITH"):
                out.append(up)
            elif p.lower() in self.lic_map:
                out.append(self.lic_map[p.lower()])
            else:
                out.append(p)
        return {"op": "normalize", "ok": True, "error_code": None, "canonical": " ".join(out)}

    def evaluate(self, expr, allowed=None, denied=None):
        denied_set = {x.lower() for x in (denied or [])}
        tokens = [t.strip("()") for t in expr.split() if t.upper() not in ("AND", "OR", "WITH")]
        blocking = sorted({self.lic_map.get(t.lower(), t) for t in tokens if t.lower() in denied_set})
        if blocking:
            return {"op": "evaluate", "ok": True, "error_code": None, "compliant": False, "chosen": [], "blocking": blocking}
        chosen = sorted({self.lic_map.get(t.lower(), t) for t in tokens})
        return {"op": "evaluate", "ok": True, "error_code": None, "compliant": True, "chosen": chosen, "blocking": []}


def run_scenario(operations, known_licenses=None, known_exceptions=None):
    eng = SpdxEngine(known_licenses, known_exceptions)
    out = []
    for item in operations:
        op = item["op"]
        if op == "normalize":
            out.append(eng.normalize(item["expr"]))
        elif op == "evaluate":
            out.append(eng.evaluate(item["expr"], item.get("allowed"), item.get("denied")))
        else:
            raise ValueError(f"unsupported op: {op}")
    return out
