"""Minimal baseline PromQL evaluator supporting simple selectors and sum()."""

import re


class PromQLEngine:
    def __init__(self, series):
        self.series = series

    def eval_query(self, query, eval_time):
        q = query.strip()
        try:
            v = float(q)
            return {"op": "eval", "ok": True, "error_code": None, "result_type": "scalar", "value": round(v, 6)}
        except ValueError:
            pass

        is_sum = False
        if q.startswith("sum(") and q.endswith(")"):
            is_sum = True
            q = q[4:-1].strip()

        m = re.match(r"^([A-Za-z_:][A-Za-z0-9_:]*)(?:\{(.*)\})?$", q)
        if not m:
            return {"op": "eval", "ok": False, "error_code": "SYNTAX_ERROR", "result_type": None}
        metric_name = m.group(1)
        matcher_str = m.group(2) or ""
        eq_filters = {}
        for seg in matcher_str.split(","):
            seg = seg.strip()
            if "=" in seg:
                k, v = seg.split("=", 1)
                eq_filters[k.strip()] = v.strip().strip('"')

        vec = []
        for s in self.series:
            met = s["metric"]
            if met.get("__name__") != metric_name:
                continue
            if any(met.get(k, "") != v for k, v in eq_filters.items()):
                continue
            pts = [pt for pt in s["samples"] if pt[0] <= eval_time]
            if not pts:
                continue
            vec.append({"metric": dict(met), "value": round(float(pts[-1][1]), 6)})

        if is_sum:
            total = sum(x["value"] for x in vec)
            vec = [{"metric": {}, "value": round(total, 6)}] if vec else []
        vec.sort(key=lambda x: sorted(x["metric"].items()))
        return {"op": "eval", "ok": True, "error_code": None, "result_type": "vector", "samples": vec}


def run_scenario(series, operations):
    eng = PromQLEngine(series)
    return [eng.eval_query(item["query"], item["eval_time"]) for item in operations]
