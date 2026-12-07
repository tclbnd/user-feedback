"""Read the statement body used by the reconciliation service."""

import re
from datetime import datetime


class FormatError(ValueError):
    def __init__(self, line):
        self.line = line
        super().__init__(f"invalid field on line {line}")


TAG = re.compile(r"^:([0-9]{2}[A-Z]?):(.*)$")
BALANCE = re.compile(r"([CD])([0-9]{6})([A-Z]{3})([0-9]+,[0-9]*)")
TRANSACTION = re.compile(
    r"([0-9]{6})([0-9]{4})?([CD]|R[CD])([A-Z]?)([0-9]+,[0-9]*)([NSF][A-Z0-9]{3})(.+)"
)


def date(source):
    return datetime.strptime(f"20{source}", "%Y%m%d").date().isoformat()


def number(value):
    return float(value.replace(",", "."))


def money(value):
    return f"{value:.2f}".rstrip("0").rstrip(".") if value else "0"


def balance(tag, value):
    mark, day, currency, amount = BALANCE.fullmatch(value).groups()
    return {"tag": tag, "mark": mark, "date": date(day), "currency": currency,
            "amount": money(number(amount))}


def transaction(value):
    day, booked, mark, funds, amount, kind, refs = TRANSACTION.fullmatch(value).groups()
    reference, _, bank = refs.partition("//")
    signed = -number(amount) if mark.endswith("D") else number(amount)
    return {
        "value_date": date(day),
        "entry_date": date(day[:2] + booked) if booked else None,
        "mark": mark,
        "funds_code": funds or None,
        "amount": money(signed),
        "type": kind,
        "reference": reference,
        "bank_reference": bank or None,
        "details": "",
        "memo": "",
    }


def audit(text):
    pages, issues = [], []
    current = None
    for line, raw in enumerate(text.splitlines(), 1):
        match = TAG.fullmatch(raw)
        if not match:
            continue
        tag, value = match.groups()
        try:
            if tag == "20":
                current = {"reference": value, "transactions": []}
                pages.append(current)
            elif tag == "25":
                current["account"] = value
            elif tag == "28C":
                serial, _, page = value.partition("/")
                current["statement"], current["sequence"] = int(serial), int(page or "1")
            elif tag in {"60F", "60M"}:
                current["opening"] = balance(tag, value)
                running = float(current["opening"]["amount"])
            elif tag == "61":
                row = transaction(value)
                running += float(row["amount"])
                row["running"] = money(running)
                current["transactions"].append(row)
            elif tag == "86":
                current["transactions"][-1]["memo"] = value
            elif tag in {"62F", "62M"}:
                current["closing"] = balance(tag, value)
                current["computed"] = money(running)
                if abs(running - float(current["closing"]["amount"])) > 0.01:
                    issues.append({"page": len(pages), "line": line, "code": "balance"})
        except (AttributeError, ValueError, IndexError, TypeError, KeyError, UnboundLocalError):
            raise FormatError(line) from None
    return {"pages": pages, "issues": issues}
