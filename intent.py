"""Parsing calculations and comparisons for the local planner."""

import re
from datetime import date, datetime
from decimal import Decimal

from planner import Rule


def date_value(message):
    iso = re.search(r"\b\d{4}-\d\d-\d\d\b", message)
    if iso:
        return date.fromisoformat(iso[0]).isoformat()
    words = re.search(
        r"\b\d{1,2} [a-zA-Z]{3,9},? \d{4}\b|\b[a-zA-Z]{3,9} \d{1,2},? \d{4}\b", message
    )
    if words:
        for fmt in ("%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y"):
            try:
                return datetime.strptime(words[0].replace(",", ""), fmt).date().isoformat()
            except ValueError:
                pass
    return None


def measure_filters(src, tags, filters, text, message, price, unit):
    numeric = [
        k
        for k, t in tags.items()
        if t == "size"
        and src.columns[k][2]
        in ("integer", "bigint", "numeric", "smallint", "real", "double precision")
    ]
    for k in numeric:
        label = src.columns[k][1].lower().split("_")[-1].rstrip("s")
        match = re.search(r"\b(at least |up to )?(\d+)\s*" + re.escape(label) + r"\b", text)
        if match:
            filters[k] = Rule(
                field=k, op={"at least ": ">=", "up to ": "<=", None: "="}[match[1]], value=match[2]
            )
    rules = list(filters.values())
    if unit and "sold out" in text and "even if" not in text:
        rules.append(Rule(field=unit, value="0"))
    if unit and re.search(
        r"(cheapest|lowest|most expensive|highest|which|with seat|largest).*available", text
    ):
        rules.append(Rule(field=unit, op=">", value="0"))
    raw = message.lower().replace(",", "")
    comp = re.search(
        r"(under|below|above|over|less than|more than|up to|at most)\s*(?:rs\.?|₹|\$)?\s*(\d+(?:\.\d+)?)\s*(k|lakh)?\b",
        raw,
    )
    interval = re.search(
        r"(?:between|from|priced|costing)\s+(\d+)\s+(?:and|to)\s+(\d+)(?!\s*(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec))\b",
        raw,
    )
    if comp:
        if not price:
            return None
        word, n, scale = comp.groups()
        amount = Decimal(n) * {"k": 1000, "lakh": 100000}.get(scale, 1)
        op = (
            ">"
            if word in ("above", "over", "more than")
            else "<="
            if word in ("up to", "at most")
            else "<"
        )
        rules.append(Rule(field=price, op=op, value=str(amount)))
    if interval and price and not date_value(message):
        rules += [
            Rule(field=price, op=">=", value=interval[1]),
            Rule(field=price, op="<=", value=interval[2]),
        ]
    return rules


def select_operation(src, tags, p, text, price, unit):
    from language import fields_for, norm

    def cols(*kinds):
        return fields_for(src, tags, *kinds)

    def aggregate(op, metric=None):
        p.op, p.metric, p.fields, p.order = op, metric, [], None
        grouping = re.search(r"\b(?:per|by|each)\s+(\w+)", text)
        if grouping:
            target = grouping[1]
            matches = [
                k
                for k in src.columns
                if target in norm(src.columns[k][1]).split()
                and tags[k] not in ("ref", "units", "price")
            ]
            if not matches and target in ("hotel", "branch", "outlet", "store", "site", "property"):
                matches = cols("location")
            if len(matches) != 1:
                return None
            p.fields = matches
        return p

    if "time of day" in text and not cols("hours"):
        return None
    if re.search(r"\b(average|mean|avg)\b", text):
        return aggregate("avg", price) if price else None
    if re.search(r"largest|smallest|maximum|minimum", text):
        target = [
            k
            for k in cols("size", "units", "price")
            if set(norm(src.columns[k][1]).split()).intersection(text.split())
        ]
        if len(target) == 1:
            return aggregate("max" if re.search("largest|maximum", text) else "min", target[0])
    count = re.search(
        r"\b(how many|(?<!part )(?<!model )number of|count|kitne(?! ka| ki| ke))\b", text
    )
    if (
        unit
        and price
        and re.search(r"every|all", text)
        and re.search(
            r"total.*(?:price|rate|fare|amount)|buy every|total cost|total value|revenue", text
        )
        and src.owner(price) == src.owner(unit)
    ):
        p.multiply_by = price
        return aggregate("sum", unit)
    if (
        p.mode == "stock"
        and unit
        and (count or re.search(r"\b(total|altogether|per|by|each)\b", text))
    ):
        return aggregate("sum", unit)
    if count and not p.policy:
        tables = {src.owner(f.field) for f in p.filters}
        named = [t for t in src.tables if norm(t) in text.split()]
        if len(named) == 1:
            p.table = named[0]
        elif len(tables) == 1:
            p.table = tables.pop()
        elif len(src.tables) == 1:
            p.table = next(iter(src.tables))
        else:
            return None
        if re.search("different|distinct|unique", text):
            metric = [
                k for k in p.fields if set(norm(src.columns[k][1]).split()) & set(text.split())
            ]
            if len(metric) != 1:
                return None
            return aggregate("distinct_count", metric[0])
        return aggregate("count")
    if price and price in p.fields:
        p.order = price
        if re.search(r"cheap|costliest|most expensive|lowest|highest|least|sasta|sasti", text):
            p.limit = 1
            p.descending = bool(re.search("costliest|expensive|highest", text))
        qty = re.search(
            r"\b(?:for|buy|want|need)\s+(\d+)\b(?!\s*(?:seater|door|cm|ft|inch|kg|gb|guest))", text
        )
        if qty:
            p.quantity = int(qty[1])
    return p if p.fields else None
