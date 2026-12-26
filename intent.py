"""Parsing calculations and comparisons for the local planner."""

import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from planner import Rule

QUANTITIES = {
    word: n
    for n, word in enumerate(
        "one two three four five six seven eight nine ten eleven twelve".split(), start=1
    )
}


def date_value(message):
    relative = re.search(r"\b(today|tomorrow|yesterday|aaj)\b", message, re.I)
    if relative:
        today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
        offset = {"today": 0, "tomorrow": 1, "yesterday": -1, "aaj": 0}[relative[0].lower()]
        return (today + timedelta(days=offset)).isoformat()
    local = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", message)
    if local:
        return date(int(local[3]), int(local[2]), int(local[1])).isoformat()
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
    if (
        unit
        and re.search(
            r"(cheapest|lowest|most expensive|highest|which|with seat|largest|show|list).*(available|in stock|can order)",
            text,
        )
        and not re.search("even if sold out|including sold out", text)
    ):
        rules.append(Rule(field=unit, op=">", value="0"))
    raw = message.lower().replace(",", "")
    comp = re.search(
        r"\b(under|below|above|over|less than|more than|up to|at most|at least|within|upto)\s*(?:rs\.?|inr|₹|\$)?\s*(\d+(?:\.\d+)?)\s*(k|lakh)?\b(?!\s*(?:guest|people|person|gb|cm|kg|inch|ft|seater|door))",
        raw,
    )
    interval = re.search(
        r"(?:between|from|priced|costing)\s+(\d+)\s+(?:and|to)\s+(\d+)(?!\s*(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec))\b",
        raw,
    )
    if comp:
        target = (
            unit
            if re.match(r"\s*(?:units?|seats?|slots?|rooms?|pieces?)\b", raw[comp.end() :])
            else price
        )
        if not target:
            return None
        word, n, scale = comp.groups()
        amount = Decimal(n) * {"k": 1000, "lakh": 100000}.get(scale, 1)
        op = (
            ">"
            if word in ("above", "over", "more than")
            else "<="
            if word in ("up to", "at most", "within", "upto")
            else ">="
            if word == "at least"
            else "<"
        )
        rules.append(Rule(field=target, op=op, value=str(amount)))
    if interval and price and not date_value(message):
        rules += [
            Rule(field=price, op=">=", value=interval[1]),
            Rule(field=price, op="<=", value=interval[2]),
        ]
    return rules


def select_operation(src, tags, p, text, price, unit):
    from language import fields_for, norm, public_scope

    scope = public_scope(src, [f.field for f in p.filters], text)

    def cols(*kinds):
        return [k for k in fields_for(src, tags, *kinds) if src.owner(k) in scope]

    def aggregate(op, metric=None):
        p.op, p.metric, p.fields, p.order = op, metric, [], None
        grouping = re.search(r"\b(?:per|by|each)\s+(\w+)", text)
        if grouping:
            target = grouping[1]
            matches = [
                k
                for k in src.columns
                if src.owner(k) in scope
                and target in norm(src.columns[k][1]).split()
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
        r"\b(how many|(?<!part )(?<!model )(?<!phone )(?<!contact )(?<!mobile )number of|count|kitne(?! ka| ki| ke))\b",
        text,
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
        if re.search(r"\b(different|distinct|unique|how many)\b", text):
            named_roles = {
                "color": "color",
                "colour": "color",
                "size": "size",
                "model": "name",
                "city": "city",
                "branch": "location",
                "store": "location",
                "outlet": "location",
            }
            match = re.search(
                r"\b(?:how many|number of|count)(?: different| distinct| unique)? (color|colour|size|model|city|branch|store|outlet)\b",
                text,
            )
            if match:
                candidates = cols(named_roles[match[1]])
                if len(candidates) == 1:
                    return aggregate("distinct_count", candidates[0])
        if len(named) == 1:
            p.table = named[0]
        elif (
            len(
                subjects := {
                    src.owner(f.field)
                    for f in p.filters
                    if tags[f.field] in ("state", "kind", "code", "name")
                }
            )
            == 1
        ):
            p.table = subjects.pop()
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
    if (
        unit
        and unit in p.fields
        and re.search(
            r"\b(?:most|fewest|highest|lowest|maximum|minimum)\s+(?:seats?|stock|available|vacancy|room|slot|left|remaining)",
            text,
        )
    ):
        p.order, p.limit, p.descending = unit, 1, not bool(re.search("fewest|lowest|minimum", text))
        return p
    if price and price in p.fields:
        p.order = price
        if re.search(
            r"cheap|costliest|most expensive|lowest|highest|(?<!at )least|sasta|sasti|saste|mehenga|mehngi",
            text,
        ):
            p.limit = 1
            p.descending = bool(re.search("costliest|expensive|highest|mehenga|mehngi", text))
            amount = re.search(
                r"\b(?:top |show |the )?(\d{1,2}) (?:cheapest|most expensive|lowest|costliest)\b",
                text,
            )
            if amount:
                p.limit = max(1, min(40, int(amount[1])))
        qty = re.search(
            r"\b(?:for|buy|want|need|would|will|cost of)\s+(\d+|[a-z]+)\b(?!\s*(?:seater|door|cm|ft|inch|kg|gb|guest|night|day|hour))",
            text,
        )
        if qty and not date_value(text):
            n = int(qty[1]) if qty[1].isdigit() else QUANTITIES.get(qty[1], 1)
            if not 1 <= n <= 100000:
                return None
            p.quantity = n
    return p if p.fields else None
