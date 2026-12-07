"""Read the statement body used by the reconciliation service."""

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation


class FormatError(ValueError):
    def __init__(self, line):
        self.line = line
        super().__init__(f"invalid field on line {line}")


TAG = re.compile(r"^:([0-9]{2}[A-Z]?):(.*)$")
BALANCE = re.compile(r"([CD])([0-9]{6})([A-Z]{3})([0-9]+,[0-9]*)")
# :61: value date (YYMMDD) [entry date (MMDD)] debit/credit mark, which may
# be plain D/C or a reversal pair RC/RD (R before the original direction in
# these exports; CR/DR is the standard suffix spelling), optional 3-letter
# funds code, comma-decimal amount, 4-char type and the references.
TRANSACTION = re.compile(
    r"([0-9]{6})([0-9]{4})?"
    r"(RC|RD|CR|DR|[CD])"
    r"([A-Z]{3})?"
    r"([0-9]+,[0-9]*)"
    r"([NSF][A-Z0-9]{3})(.*)"
)


def parse_date(source):
    """Parse a six digit YYMMDD value; the short year counts from 2000."""
    return datetime.strptime(f"20{source}", "%Y%m%d").date()


def date(source):
    return parse_date(source).isoformat()


def entry_date(value_day, booked):
    """Resolve a four digit MMDD entry date to the nearest calendar year."""
    value = parse_date(value_day)
    month, day = int(booked[:2]), int(booked[2:])
    candidates = []
    for year in (value.year - 1, value.year, value.year + 1):
        try:
            candidates.append(datetime(year, month, day).date())
        except ValueError:
            # e.g. 02-29 on a non-leap year: skip that candidate year.
            continue
    if not candidates:
        raise ValueError("invalid entry date")
    return min(candidates, key=lambda candidate: abs((candidate - value).days)).isoformat()


def parse_cents(value):
    """Read a comma-decimal amount as exact minor units (cents)."""
    try:
        decimal_value = Decimal(value.replace(",", "."))
    except InvalidOperation as exc:
        raise ValueError("invalid amount") from exc
    return int(decimal_value * 100)


def format_cents(cents):
    """Format signed minor units as a plain decimal string without extra zeros."""
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(int(cents)), 100)
    if fraction == 0:
        return f"{sign}{whole}"
    if fraction % 10 == 0:
        return f"{sign}{whole}.{fraction // 10}"
    return f"{sign}{whole}.{fraction:02d}"


def number(value):
    """Parse a comma-decimal amount as an exact Decimal (legacy helper)."""
    return Decimal(value.replace(",", "."))


def money(value):
    """Format a numeric amount with trailing decimal zeros removed."""
    text = f"{Decimal(str(value)):.2f}".rstrip("0").rstrip(".")
    return text or "0"


def mark_is_debit(mark):
    """Effective cash direction of a :61 debit/credit flag.

    Plain ``D`` is a debit and ``C`` a credit.  For a reversal pair the
    C/D letter names the original entry; the reversal itself moves money
    the opposite way, so ``RC`` posts as a debit and ``RD`` as a credit
    (the same rule applies to the suffix spellings ``CR``/``DR``).
    """
    if mark in ("D", "C"):
        return mark == "D"
    base_is_debit = mark.replace("R", "") == "D"
    return not base_is_debit


def parse_balance(tag, value):
    match = BALANCE.fullmatch(value)
    if match is None:
        raise ValueError("invalid balance field")
    mark, day, currency, amount = match.groups()
    cents = parse_cents(amount)
    if mark == "D":
        cents = -cents
    row = {
        "tag": tag,
        "mark": mark,
        "date": parse_date(day).isoformat(),
        "currency": currency,
        "amount": format_cents(cents),
    }
    return row, cents


def balance(tag, value):
    row, _cents = parse_balance(tag, value)
    return row


def parse_transaction(value):
    match = TRANSACTION.fullmatch(value)
    if match is None:
        raise ValueError("invalid transaction field")
    value_day, booked, mark, funds, amount, kind, refs = match.groups()
    amount_cents = parse_cents(amount)
    movement = -amount_cents if mark_is_debit(mark) else amount_cents
    reference, _separator, bank_reference = refs.partition("//")
    row = {
        "value_date": parse_date(value_day).isoformat(),
        "entry_date": entry_date(value_day, booked) if booked else None,
        "mark": mark,
        "funds_code": funds or None,
        "amount": format_cents(movement),
        "type": kind,
        "reference": reference,
        "bank_reference": bank_reference or None,
        "details": "",
        "memo": "",
    }
    return row, movement


def transaction(value):
    row, _movement = parse_transaction(value)
    return row


def _record(issues, page_index, line, code):
    if line is not None:
        issues.append({"page": page_index + 1, "line": line, "code": code})


def check_pages(pages, meta, issues):
    """Cross-page identity, continuity, tag-role, currency and carry checks."""
    # Same :20 reference on two pages means the same message was imported
    # twice (a duplicate page / duplicate import).
    seen_references = {}
    for index, page in enumerate(pages):
        reference = page["reference"]
        if not reference:
            continue
        if reference in seen_references:
            _record(issues, index, meta[index]["ref_line"], "duplicate_reference")
        else:
            seen_references[reference] = index

    # Pages of one bill share the :28C statement number; a different
    # statement number mixed into the file is reported on the later page.
    base_statement = pages[0]["statement"] if pages else None
    for index, page in enumerate(pages):
        if (
            base_statement is not None
            and page["statement"] is not None
            and page["statement"] != base_statement
        ):
            _record(issues, index, meta[index]["seq_line"], "statement")

    groups = {}
    for index, page in enumerate(pages):
        groups.setdefault(page["statement"], []).append(index)

    for indexes in groups.values():
        # :25 account must be the same for every page of a statement.
        account = None
        for index in indexes:
            page_account = pages[index]["account"]
            if page_account is None:
                continue
            if account is None:
                account = page_account
            elif page_account != account:
                _record(issues, index, meta[index]["account_line"], "account")

        # :28C page sequence must run 1, 2, 3 ... in receive order.
        previous_sequence = None
        for position, index in enumerate(indexes):
            sequence = pages[index]["sequence"]
            if sequence is None:
                continue
            line = meta[index]["seq_line"]
            if position == 0:
                if sequence != 1:
                    _record(issues, index, line, "sequence")  # first page is not page 1
            elif sequence == previous_sequence:
                _record(issues, index, line, "sequence")      # duplicate page
            elif sequence > previous_sequence + 1:
                _record(issues, index, line, "sequence")       # missing pages in between
            elif sequence < previous_sequence:
                _record(issues, index, line, "sequence")      # pages out of order
            previous_sequence = sequence

        # Opening/closing tag roles: 60F/62F belong to the first/last page
        # of the statement, 60M/62M to continuation (intermediate) pages.
        # The page number from :28C decides the role, so a duplicated page
        # does not look like an intermediate page.
        sequences = [pages[i]["sequence"] for i in indexes if pages[i]["sequence"] is not None]
        max_sequence = max(sequences) if sequences else None
        first_index, last_index = indexes[0], indexes[-1]
        for index in indexes:
            page = pages[index]
            info = meta[index]
            if page["opening"] is not None:
                if page["sequence"] is None:
                    expected_open = "60F" if index == first_index else "60M"
                else:
                    expected_open = "60F" if page["sequence"] == 1 else "60M"
                if page["opening"]["tag"] != expected_open:
                    _record(issues, index, info["opening_line"], "opening_tag")
            if page["closing"] is not None:
                if page["sequence"] is None:
                    expected_close = "62F" if index == last_index else "62M"
                else:
                    expected_close = "62F" if page["sequence"] == max_sequence else "62M"
                if page["closing"]["tag"] != expected_close:
                    _record(issues, index, info["closing_line"], "closing_tag")

        # Currency must agree across the statement's balance fields and the
        # optional funds code of every transaction.
        base_currency = None
        for index in indexes:
            for balance_obj, line_key in (
                (pages[index]["opening"], "opening_line"),
                (pages[index]["closing"], "closing_line"),
            ):
                if balance_obj is None:
                    continue
                if base_currency is None:
                    base_currency = balance_obj["currency"]
                elif balance_obj["currency"] != base_currency:
                    _record(issues, index, meta[index][line_key], "currency")
            page_currency = (
                pages[index]["opening"]["currency"]
                if pages[index]["opening"] is not None
                else None
            )
            tx_lines = meta[index].get("tx_lines", [])
            for tx_position, tx in enumerate(pages[index]["transactions"]):
                if tx["funds_code"] and page_currency and tx["funds_code"] != page_currency:
                    line = tx_lines[tx_position] if tx_position < len(tx_lines) else None
                    _record(issues, index, line, "currency")

        # Page turn: the next page's opening must equal the previous page's
        # closing, compared exactly to the smallest accounting unit.
        for previous, current in zip(indexes, indexes[1:]):
            previous_closing = pages[previous]["closing"]
            current_opening = pages[current]["opening"]
            if previous_closing is None or current_opening is None:
                continue
            if parse_cents(previous_closing["amount"]) != parse_cents(current_opening["amount"]):
                _record(issues, current, meta[current]["opening_line"], "carry")


def audit(text):
    # A leading UTF-8 BOM must not hide the first :20 tag.
    text = text.lstrip("﻿")
    # splitlines understands LF, CRLF and lone CR, so exports that mix
    # newline styles across pages replay with correct line numbers.
    lines = text.splitlines()

    pages = []
    page_meta = []
    issues = []

    current = None
    meta = None
    running = None
    memo_target = None
    memo_active = False

    for line_number, raw_line in enumerate(lines, 1):
        match = TAG.fullmatch(raw_line)
        if match is None:
            # Continuation lines of a multi-line :86 remittance stay attached
            # to the transaction they follow.  The '-' message terminator and
            # blank lines are not narrative text.
            if memo_active and memo_target is not None:
                stripped = raw_line.strip()
                if stripped and stripped != "-":
                    if memo_target["memo"]:
                        memo_target["memo"] += "\n" + raw_line
                    else:
                        memo_target["memo"] = raw_line
            continue

        tag, value = match.groups()
        memo_active = False
        try:
            if tag == "20":
                current = {
                    "reference": value,
                    "account": None,
                    "statement": None,
                    "sequence": None,
                    "opening": None,
                    "closing": None,
                    "computed": None,
                    "transactions": [],
                }
                pages.append(current)
                meta = {
                    "ref_line": line_number,
                    "account_line": None,
                    "seq_line": None,
                    "opening_line": None,
                    "closing_line": None,
                    "tx_lines": [],
                }
                page_meta.append(meta)
                running = None
                memo_target = None
            elif current is None:
                raise FormatError(line_number)
            elif tag == "25":
                current["account"] = value
                meta["account_line"] = line_number
            elif tag == "28C":
                serial, _slash, page = value.partition("/")
                current["statement"] = int(serial)
                current["sequence"] = int(page) if page.strip() else 1
                meta["seq_line"] = line_number
            elif tag in ("60F", "60M"):
                opening, opening_cents = parse_balance(tag, value)
                current["opening"] = opening
                meta["opening_line"] = line_number
                running = opening_cents
            elif tag == "61":
                if running is None:
                    raise ValueError("transaction before an opening balance")
                row, movement = parse_transaction(value)
                running += movement
                row["running"] = format_cents(running)
                current["transactions"].append(row)
                meta["tx_lines"].append(line_number)
                memo_target = row
                memo_active = True
            elif tag == "86":
                if not current["transactions"]:
                    raise ValueError("remittance without a transaction")
                memo_target = current["transactions"][-1]
                memo_target["memo"] = value
                memo_active = True
            elif tag in ("62F", "62M"):
                closing, closing_cents = parse_balance(tag, value)
                current["closing"] = closing
                meta["closing_line"] = line_number
                if running is None:
                    raise ValueError("closing balance without an opening balance")
                current["computed"] = format_cents(running)
                if running != closing_cents:
                    issues.append({"page": len(pages), "line": line_number, "code": "balance"})
        except FormatError:
            raise
        except (ValueError, TypeError, IndexError, AttributeError) as exc:
            raise FormatError(line_number) from exc

    check_pages(pages, page_meta, issues)
    issues.sort(key=lambda issue: (issue["page"], issue["line"], issue["code"]))
    return {"pages": pages, "issues": issues}
