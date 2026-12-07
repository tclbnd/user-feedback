"""Replay basic row versions and transaction schedules."""


class MvccError(ValueError):
    """Invalid case input."""


class Snapshot:
    def __init__(self, xmin, xmax, xip):
        self.xmin = xmin
        self.xmax = xmax
        self.xip = set(xip)

    def in_progress(self, xid):
        return xid >= 3 and (xid >= self.xmax or xid in self.xip)


def committed(xid, clog):
    return xid in (1, 2) or clog.get(xid) == "committed"


def tuple_visible(row, snap, clog, cur):
    return committed(row["xmin"], clog) and not committed(row.get("xmax", 0), clog)


def visibility(op):
    clog = {int(xid): status for xid, status in op.get("clog", {}).items()}
    return {"visible": [row["id"] for row in op["tuples"] if tuple_visible(row, None, clog, None)]}


def version(key, value, xid, cid=0):
    return dict(key=key, value=value, xmin=xid, xmax=0, cmin=cid, cmax=0)


def schedule(op):
    tuples = [version(key, value, 2) for key, value in sorted(op.get("rows", {}).items())]
    active = {}
    clog = {}
    steps = []
    next_xid = op.get("first_xid", 100)
    for step in op["steps"]:
        tx, action = step["tx"], step["action"]
        code = None
        if action == "begin":
            value = next_xid
            active[tx] = (next_xid, 0)
            next_xid += 1
        elif action in ("commit", "rollback"):
            xid, _ = active.pop(tx)
            clog[xid] = "committed" if action == "commit" else "aborted"
            value = "committed" if action == "commit" else "rolled_back"
        elif action in ("read", "update", "delete", "insert"):
            xid, cid = active[tx]
            key = step["key"]
            row = next(
                (row for row in reversed(tuples) if row["key"] == key
                 and (row["xmin"] == xid or committed(row["xmin"], clog))
                 and row["xmax"] != xid and not committed(row["xmax"], clog)),
                None,
            )
            if action == "read":
                value = row["value"] if row else None
            elif action == "insert":
                tuples.append(version(key, step["value"], xid, cid))
                value = 1
            else:
                value = int(row is not None)
                if row is not None:
                    row.update(xmax=xid, cmax=cid)
                    if action == "update":
                        tuples.append(version(key, step["value"], xid, cid))
            active[tx] = (xid, cid + 1)
        else:
            value, code = None, "NO_SUCH_SAVEPOINT"
        steps.append(dict(tx=tx, action=action, ok=code is None, error_code=code, value=value))

    rows = {row["key"]: row["value"] for row in tuples if tuple_visible(row, None, clog, None)}
    return dict(steps=steps, final_rows=dict(sorted(rows.items())), tuples=tuples, next_xid=next_xid)


def vacuum(op):
    running = set(op.get("running", []))
    oldest = min(running | {op["next_xid"]})
    limit = max(oldest - op.get("freeze_min_age", 50), 3)
    clog = {int(xid): status for xid, status in op.get("clog", {}).items()}
    groups = {name: [] for name in ("removable", "recently_dead", "live", "in_progress", "frozen")}
    for row in op["tuples"]:
        xmin, xmax = row["xmin"], row.get("xmax", 0)
        if xmin in running or xmax in running:
            group = "in_progress"
        elif not committed(xmin, clog):
            group = "removable"
        elif committed(xmax, clog):
            group = "removable" if xmax < oldest else "recently_dead"
        else:
            group = "live"
        groups[group].append(row["id"])
    return dict(oldest_xmin=oldest, freeze_limit=limit, **groups)


def evaluate_case(payload):
    name, operations = payload["name"], payload["operations"]
    if not isinstance(name, str) or not name or not isinstance(operations, list) or not operations:
        raise MvccError("expected a name and at least one operation")
    handlers = {"visible": visibility, "schedule": schedule, "vacuum": vacuum}
    results = []
    for request in operations:
        op = request["op"]
        results.append(dict(op=op, ok=True, error_code=None, **handlers[op](request)))
    return dict(name=name, valid=True, error=None, results=results)
