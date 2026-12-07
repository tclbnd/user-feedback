"""Replay limit orders against an in-memory order book."""

import argparse
import json
from pathlib import Path


def result(order_id):
    return {
        "id": order_id, "status": "filled", "filled": 0,
        "resting": 0, "canceled": 0, "trades": [], "stp": [],
    }


class Book:
    def __init__(self):
        self.buy = []
        self.sell = []
        self.used = set()

    def sides(self, side):
        if side == "buy":
            return self.buy, self.sell
        return self.sell, self.buy

    def cancel(self, order_id):
        report = result(order_id)
        for side in (self.buy, self.sell):
            for index, order in enumerate(side):
                if order["id"] == order_id:
                    side.pop(index)
                    report.update(status="canceled", canceled=order["qty"])
                    return report
        report.update(status="rejected", reason="unknown")
        return report

    def add(self, order):
        order_id = order["id"]
        report = result(order_id)
        if order_id in self.used:
            report.update(status="rejected", reason="duplicate", canceled=order["qty"])
            return report

        self.used.add(order_id)
        same, opposite = self.sides(order["side"])
        limit = order["price"]
        amount = order["qty"]
        while amount and opposite:
            best = opposite[0]
            if order["side"] == "buy" and limit < best["price"]:
                break
            if order["side"] == "sell" and limit > best["price"]:
                break
            traded = min(amount, best["qty"])
            amount -= traded
            best["qty"] -= traded
            best["visible"] -= traded
            report["filled"] += traded
            report["trades"].append({
                "maker": best["id"], "price": best["price"], "qty": traded,
            })
            if best["qty"] == 0:
                opposite.pop(0)

        if not amount:
            return report
        if order.get("tif") == "IOC":
            report.update(status="canceled", canceled=amount)
        else:
            same.append({
                "id": order_id, "owner": order["owner"], "price": limit,
                "qty": amount, "visible": amount,
            })
            same.sort(key=lambda row: row["price"], reverse=order["side"] == "buy")
            report.update(status="resting", resting=amount)
        return report

    def apply(self, event):
        if event["op"] == "cancel":
            return self.cancel(event["id"])
        return self.add(event)

    def snapshot(self):
        return {"bids": self.buy, "asks": self.sell}


def replay(request):
    book = Book()
    results = [book.apply(event) for event in request["events"]]
    return {"results": results, "book": book.snapshot()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    options = parser.parse_args()
    try:
        request = json.loads(options.request.read_text(encoding="utf-8"))
        output = replay(request)
    except (OSError, KeyError, TypeError, ValueError):
        print(json.dumps({"error": {"code": "BAD_REQUEST"}}))
        return 1
    print(json.dumps(output, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
