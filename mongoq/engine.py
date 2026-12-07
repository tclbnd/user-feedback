"""Evaluate catalog filters and projections against an in-memory collection."""
import copy
import operator

COMPARE = {"$gt": operator.gt, "$gte": operator.ge, "$lt": operator.lt, "$lte": operator.le}


class CaseError(ValueError):
    """Invalid input document."""


class QueryError(ValueError):
    """Filter that cannot be evaluated; args[0] is the result code."""


def validate(doc):
    if not isinstance(doc, dict) or not doc.get("name"):
        raise CaseError("expected a named case")
    docs, queries = doc.get("docs"), doc.get("queries")
    if len({d.get("_id") for d in docs}) != len(docs) or any(not d.get("_id") for d in docs):
        raise CaseError("every document needs a unique _id")
    if any(not q.get("id") or not isinstance(q.get("filter"), dict) for q in queries):
        raise CaseError("query needs id and filter")
    return doc["name"], docs, queries


def get_path(doc, path):
    for part in path.split("."):
        if isinstance(doc, list) and part.isdigit() and int(part) < len(doc):
            doc = doc[int(part)]
        elif isinstance(doc, dict) and part in doc:
            doc = doc[part]
        else:
            return None
    return doc


def check_op(op, value, arg):
    if op == "$eq":
        return value == arg or (isinstance(value, list) and arg in value)
    if op == "$ne":
        return value != arg
    if op in COMPARE:
        try:
            return COMPARE[op](value, arg)
        except TypeError:
            return False
    if op in ("$in", "$nin"):
        return any(check_op("$eq", value, a) for a in arg) == (op == "$in")
    if op == "$exists":
        return (value is not None) == arg
    if op == "$size":
        return isinstance(value, list) and len(value) == arg
    if op == "$all":
        return isinstance(value, list) and all(a in value for a in arg)
    if op == "$elemMatch":
        return isinstance(value, list) and any(element_ok(e, arg) for e in value)
    if op == "$not":
        return value is not None and not match_ops(value, arg)
    raise QueryError("UNKNOWN_OPERATOR")


def match_ops(value, spec):
    if isinstance(value, list) and all(op in COMPARE for op in spec):
        return any(all(check_op(op, e, a) for op, a in spec.items()) for e in value)
    return all(check_op(op, value, a) for op, a in spec.items())


def element_ok(element, cond):
    if all(k.startswith("$") for k in cond):
        return match_ops(element, cond)
    return isinstance(element, dict) and matches(element, cond)


def matches(doc, flt):
    for key, cond in flt.items():
        if key in ("$and", "$or", "$nor"):
            hits = [matches(doc, c) for c in cond]
            ok = all(hits) if key == "$and" else any(hits) == (key == "$or")
        elif key.startswith("$"):
            raise QueryError("UNKNOWN_OPERATOR")
        elif isinstance(cond, dict) and cond and all(k.startswith("$") for k in cond):
            ok = match_ops(get_path(doc, key), cond)
        else:
            ok = check_op("$eq", get_path(doc, key), cond)
        if not ok:
            return False
    return True


def copy_path(src, dst, path):
    *head, last = path.split(".")
    for part in head:
        if not isinstance(src.get(part), dict):
            return
        src, dst = src[part], dst.setdefault(part, {})
    if last in src:
        dst[last] = copy.deepcopy(src[last])


def drop_path(doc, path):
    *head, last = path.split(".")
    for part in head:
        doc = doc.get(part) if isinstance(doc, dict) else None
    if isinstance(doc, dict):
        doc.pop(last, None)


def project(doc, proj):
    if not proj:
        return copy.deepcopy(doc)
    fields = {k: v for k, v in proj.items() if k != "_id"}
    if any(fields.values()):
        out = {}
        for key, val in fields.items():
            if isinstance(val, dict) and "$elemMatch" in val:
                out[key] = [e for e in doc.get(key) or [] if element_ok(e, val["$elemMatch"])]
            elif val:
                copy_path(doc, out, key)
        if proj.get("_id", 1):
            out["_id"] = doc["_id"]
        return out
    out = copy.deepcopy(doc)
    for key in list(fields) + ([] if proj.get("_id", 1) else ["_id"]):
        drop_path(out, key)
    return out


def evaluate_case(doc):
    name, docs, queries = validate(doc)
    results = []
    for q in queries:
        try:
            hits = [d for d in docs if matches(d, q["filter"])]
            shown = [project(d, q.get("projection")) for d in hits]
        except QueryError as exc:
            hits, shown, code = None, None, exc.args[0]
        else:
            code, hits = None, [d["_id"] for d in hits]
        results.append({"id": q["id"], "ok": code is None, "code": code, "matched": hits, "docs": shown})
    return {"name": name, "valid": True, "error": None, "results": results}
