"""Build a preview from edits in delivery order."""


class CaseError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def read_case(payload):
    name, replicas, ops, deliveries = (payload[k] for k in ("name", "replicas", "ops", "deliveries"))
    if not isinstance(name, str) or not name or not isinstance(replicas, list) or not replicas:
        raise CaseError("BAD_SCHEMA")
    if not all(isinstance(r, str) for r in replicas) or not isinstance(ops, list) or not isinstance(deliveries, dict):
        raise CaseError("BAD_SCHEMA")
    table = {op["id"]: op for op in ops}
    for replica, keys in deliveries.items():
        if replica not in replicas:
            raise CaseError("UNKNOWN_REPLICA")
        if any(key not in table for key in keys):
            raise CaseError("UNKNOWN_OP")
    return name, replicas, table, deliveries


def gap(order, anchor, default):
    if anchor is None:
        return default
    return order.index(anchor["id"]) + (anchor["side"] == "after")


def snapshot(replica, ops):
    order, chars, styles, seen = [], {}, {}, set()
    clock = 0
    for op in ops:
        key = op["id"]
        if key in seen:
            continue
        seen.add(key)
        try:
            tick = int(key.split("@", 1)[0])
            kind = op["type"]
            if kind == "insert":
                char, parent = op["char"], op["after"]
                index = 0 if parent is None else order.index(parent) + 1
                order.insert(index, key)
                chars[key], styles[key] = char, {}
            elif kind == "delete":
                order.remove(op["target"])
            elif kind == "mark":
                start = gap(order, op["start"], 0)
                end = gap(order, op["end"], len(order))
                for changed in order[start:end]:
                    marks = styles[changed]
                    if op["value"] is None:
                        marks.pop(op["mark"], None)
                    else:
                        marks[op["mark"]] = op["value"]
            else:
                raise CaseError("BAD_SCHEMA")
        except ValueError:
            continue
        clock = max(clock, tick)

    spans = []
    for key in order:
        if spans and spans[-1]["marks"] == styles[key]:
            spans[-1]["text"] += chars[key]
        else:
            spans.append({"text": chars[key], "marks": styles[key]})
    return {"replica": replica, "text": "".join(chars[k] for k in order),
            "spans": spans, "clock": clock, "pending": 0}


def evaluate_case(payload):
    name, replicas, table, deliveries = read_case(payload)
    states = [snapshot(r, (table[k] for k in deliveries.get(r, []))) for r in replicas]
    converged = all(state["spans"] == states[0]["spans"] for state in states)
    return {"name": name, "valid": True, "error": None, "converged": converged, "replicas": states}
