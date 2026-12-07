"""Keep a current timeline of facts."""

HISTORY_FIELDS = ("id", "value", "source", "valid_from", "valid_to", "tx_from")


class FactError(Exception):
    """Invalid input document."""


class FactStore:
    def __init__(self, half_life):
        self.half_life = half_life
        self.rows = []
        self.next_id = 1

    def _matching(self, entity, attr):
        return [row for row in self.rows if (row["entity"], row["attr"]) == (entity, attr)]

    def _save(self, row):
        stored = dict(row, id=self.next_id)
        self.rows.append(stored)
        self.next_id += 1
        return stored["id"]

    def assert_fact(self, tx, entity, attr, value, start, end, source, authority, confidence):
        if end is not None:
            raise FactError("expected an open-ended assertion")
        superseded = []
        for row in self._matching(entity, attr):
            if row["source"] == source and row["valid_to"] is None:
                self.rows.remove(row)
                superseded.append(row["id"])
                if row["valid_from"] < start:
                    self._save(dict(row, valid_to=start, tx_from=tx))

        fact_id = self._save({
            "entity": entity, "attr": attr, "value": value, "source": source,
            "valid_from": start, "valid_to": end, "tx_from": tx,
            "authority": authority, "confidence": confidence,
        })
        return {"id": fact_id, "superseded": superseded}

    def query(self, entity, attr, at, as_of):
        if as_of is not None:
            raise FactError("expected the current timeline")
        rows = [
            row for row in self._matching(entity, attr)
            if row["valid_from"] <= at and (row["valid_to"] is None or at < row["valid_to"])
        ]
        if not rows:
            return dict(value=None, source=None, valid=None, tx_from=None,
                        effective_conf=None, candidates=0)

        row = max(rows, key=lambda item: (item["authority"], item["confidence"]))
        age = at - row["valid_from"]
        confidence = row["confidence"] * 0.5 ** (age / self.half_life)
        return dict(value=row["value"], source=row["source"], tx_from=row["tx_from"],
                    valid=[row["valid_from"], row["valid_to"]],
                    effective_conf=round(confidence, 6), candidates=len(rows))

    def history(self, entity, attr, as_of):
        if as_of is not None:
            raise FactError("expected the current timeline")
        rows = sorted(self._matching(entity, attr), key=lambda row: row["valid_from"])
        return {"rows": [{key: row[key] for key in HISTORY_FIELDS} for row in rows]}


def _run(store, op):
    kind, entity, attr = op["op"], op["entity"], op["attr"]
    if kind == "assert":
        return store.assert_fact(
            op["tx"], entity, attr, op["value"], op["valid_from"], op.get("valid_to"),
            op["source"], op.get("authority", 0), op.get("confidence", 1),
        )
    if kind == "query":
        return store.query(entity, attr, op["at_valid"], op.get("as_of_tx"))
    if kind == "history":
        return store.history(entity, attr, op.get("as_of_tx"))
    raise FactError(f"unsupported operation: {kind}")


def evaluate_case(doc):
    if not isinstance(doc, dict) or not doc.get("name") or not doc.get("operations"):
        raise FactError("expected a named case with operations")
    if doc["half_life"] <= 0:
        raise FactError("expected a positive half life")
    store = FactStore(doc["half_life"])
    results = [
        {"op": op["op"], "ok": True, "error_code": None, **_run(store, op)}
        for op in doc["operations"]
    ]
    return {"name": doc["name"], "valid": True, "error": None, "results": results}
