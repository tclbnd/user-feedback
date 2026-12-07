"""Evaluate basic SQL windows with physical row frames."""

FUNCS = ("ROW_NUMBER", "LAG", "LEAD", "SUM", "AVG", "COUNT")


class WindowError(ValueError):
    """Invalid input document or unsupported window."""


def parse_case(payload):
    if not isinstance(payload, dict) or not payload.get("name"):
        raise WindowError("expected a named case")
    rows, windows = payload.get("rows"), payload.get("windows")
    if not isinstance(rows, list) or not isinstance(windows, list) or not windows:
        raise WindowError("expected rows and at least one window")
    for window in windows:
        if window.get("func") not in FUNCS:
            raise WindowError(f"unsupported function: {window.get('func')}")
        frame = window.get("frame")
        if frame and (frame["mode"] != "ROWS" or frame.get("exclude", "NO_OTHERS") != "NO_OTHERS"):
            raise WindowError("expected a ROWS frame without exclusions")
    return payload["name"], rows, windows


def partitions(rows, columns):
    groups = {}
    for index, row in enumerate(rows):
        key = tuple(row.get(col) for col in columns)
        groups.setdefault(key, []).append(index)
    return groups.values()


class Partition:
    def __init__(self, rows, members, window):
        self.members = members
        self.order = window.get("order_by") or []
        self.bounds = window.get("frame")
        if self.order:
            column = self.order[0]["column"]
            present = [i for i in members if rows[i].get(column) is not None]
            missing = [i for i in members if rows[i].get(column) is None]
            present.sort(key=lambda i: rows[i][column], reverse=self.order[0].get("direction") == "DESC")
            self.members = present + missing

    def bound(self, pos, bound):
        kind = bound["type"]
        if kind == "UNBOUNDED_PRECEDING":
            return 0
        if kind == "UNBOUNDED_FOLLOWING":
            return len(self.members) - 1
        if kind == "PRECEDING":
            return pos - bound["offset"]
        if kind == "FOLLOWING":
            return pos + bound["offset"]
        return pos

    def frame(self, pos):
        if self.bounds is None:
            return self.members[:pos + 1] if self.order else self.members
        start = max(0, self.bound(pos, self.bounds["start"]))
        end = min(len(self.members) - 1, self.bound(pos, self.bounds["end"]))
        return self.members[start:end + 1] if start <= end else []


def aggregate(func, values):
    present = [value for value in values if value is not None]
    if func == "COUNT":
        return len(present)
    if not present:
        return None
    total = sum(present)
    return round(total / len(present), 4) if func == "AVG" else total


def evaluate_window(rows, window):
    func, column = window["func"], window.get("arg")
    values = [None] * len(rows)
    for members in partitions(rows, window.get("partition_by") or []):
        partition = Partition(rows, members, window)
        for pos, index in enumerate(partition.members):
            if func == "ROW_NUMBER":
                values[index] = pos + 1
            elif func in ("LAG", "LEAD"):
                offset = window.get("offset", 1)
                other = pos - offset if func == "LAG" else pos + offset
                if 0 <= other < len(members):
                    values[index] = rows[partition.members[other]].get(column)
                else:
                    values[index] = window.get("default")
            else:
                frame = partition.frame(pos)
                selected = [rows[i].get(column) for i in frame] if column else frame
                values[index] = aggregate(func, selected)
    return values


def evaluate_case(payload):
    name, rows, windows = parse_case(payload)
    results = [
        {"alias": window["alias"], "func": window["func"], "values": evaluate_window(rows, window)}
        for window in windows
    ]
    return {"name": name, "valid": True, "error": None, "row_count": len(rows), "results": results}
