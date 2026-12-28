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


def measured_plan(src, tags, scope, filters, text, message):
    """Disambiguate rates, package measurements and remaining quantities by unit."""
    from language import column_words, norm, phrase
    from schema_match import NUMERIC, PRIVATE, MEASURE_UNITS
    from planner import Plan

    keys = [k for k in tags if src.owner(k) in scope and not PRIVATE.search(k)]
    labels = {k: norm(column_words(src.columns[k][1])) for k in keys}
    numeric = [k for k in keys if src.columns[k][2] in NUMERIC]
    names = [k for k in filters if k in labels and tags[k] in ("name", "location", "code")]
    rules = list(filters.values())

    # A measured package size is an equality condition even when it is the
    # only filter. Match the written unit and preserve fractional amounts.
    ranking = re.search(
        r"\b(cheapest|lowest price|most expensive|highest price|sasta|sasti)\b", text
    )
    # Stock-qualified offers need the inventory planner and can have the
    # name, quantity and size on three different tables.
    if ranking and not re.search(r"\b(stock|available|remaining|left|sold out)\b", text):
        bound = re.search(
            r"(?<![\d.,-])\b(\d+(?:\.\d+)?)\s*(" + "|".join(sorted(MEASURE_UNITS)) + r")\b",
            message,
            re.I,
        )
        if bound and not re.search(
            r"\b(above|below|under|over|at least|at most|less than|more than|per|between)\b", text
        ):
            dimensions = [
                k
                for k in numeric
                if tags[k] in ("attribute", "size") and labels[k].endswith(" " + bound[2].lower())
            ]
            if len(dimensions) == 1:
                key = dimensions[0]
                prices = [
                    k for k in numeric if tags[k] == "price" and src.owner(k) == src.owner(key)
                ]
                titles = [k for k in keys if tags[k] == "name" and src.owner(k) == src.owner(key)]
                if (
                    len(titles) != 1
                    or len(prices) != 1
                    or len(re.findall(r"\d+(?:\.\d+)?", message)) != 1
                ):
                    return Plan(mode="handoff")
                return Plan(
                    mode="catalog",
                    fields=titles + [key, prices[0]],
                    order=prices[0],
                    limit=1,
                    descending=ranking[1] in ("highest price", "most expensive"),
                    filters=rules + [Rule(field=key, value=bound[1])],
                )
            if dimensions:
                return Plan(mode="handoff")
    if not filters:
        return None

    # Per-unit rates apply only when the quantity uses the same unit, and
    # must not be multiplied again by the generic item-quantity parser.
    units = {
        "daily": "day",
        "hourly": "hour",
        "weekly": "week",
        "monthly": "month",
        "yearly": "year",
        "nightly": "night",
        "annual": "year",
    }
    rates = {}
    for k in numeric:
        if tags[k] != "price":
            continue
        words = labels[k].split()
        unit = next((units[w] for w in words if w in units), None)
        if len(words) > 2 and words[-2] == "per":
            unit = words[-1]
        if unit:
            rates[k] = unit

    if (
        names
        and rates
        and re.search(r"\b(how much|cost|payout|charge|total|pay|rate|price)\b", text)
    ):
        for key, unit in rates.items():
            amount = re.search(
                r"\b(?:for|of|buy|need|want|rent|hire|book) (\d+|\w+) " + re.escape(unit) + r"\b",
                text,
            )
            if not amount:
                continue
            n = int(amount[1]) if amount[1].isdigit() else QUANTITIES.get(amount[1])
            if not n:
                continue
            if (
                n > 100000
                or list(rates.values()).count(unit) != 1
                or re.search(r"\d[.,]\d", message)
                or len(re.findall(r"\b\d+\b", text)) > 1
                or re.search(r"\b(plus|including|added|extra|and|except|discount)\b", text)
                or date_value(message)
                or not any(src.owner(k) == src.owner(key) for k in names)
            ):
                return Plan(mode="handoff")
            return Plan(mode="catalog", fields=names + [key], quantity=n, filters=rules)

    # Match numeric physical dimensions to the storage unit, not to a price.
    unit_pattern = "|".join(sorted(MEASURE_UNITS, key=len, reverse=True))
    measure = re.search(r"\b(\d+(?:\.\d+)?)\s*(" + unit_pattern + r")\b", message, re.I)
    if measure:
        value, unit = measure[1], measure[2].lower()
        dimensions = [
            k
            for k in numeric
            if tags[k] in ("attribute", "size") and labels[k].endswith(" " + unit)
        ]
        if (
            len(dimensions) == 1
            and names
            and re.search(r"\b(stock|left|remaining|available|availability|price|cost)\b", text)
            and not re.search(r"\b(under|above|over|below|at least|at most|per|between)\b", text)
        ):
            dimension = dimensions[0]
            kind = (
                "units"
                if re.search(r"\b(stock|left|remaining|available|availability)\b", text)
                else "price"
            )
            values = [
                k for k in numeric if tags[k] == kind and src.owner(k) == src.owner(dimension)
            ]
            if len(values) == 1:
                rules.append(Rule(field=dimension, value=value))
                return Plan(mode="catalog", fields=names + [dimension, values[0]], filters=rules)

    # A request in a physical unit must not default to counting records.
    measured_stock = [
        k
        for k in numeric
        if tags[k] == "units"
        and labels[k].split()[-1] in MEASURE_UNITS
        and phrase(text, labels[k].split()[-1])
    ]
    if len(measured_stock) != 1 or not names:
        return None
    key = measured_stock[0]
    if measure and re.match(r"^(which|list|show) ", text):
        bound = re.search(
            r"\b(at least|at most|more than|less than|above|under|over|below)\s*$",
            message[: measure.start()],
            re.I,
        )
        if bound:
            ops = {"at least": ">=", "at most": "<=", "more than": ">", "above": ">", "over": ">"}
            rules.append(Rule(field=key, op=ops.get(bound[1].lower(), "<"), value=measure[1]))
            sites = [
                k
                for k in keys
                if tags[k] in ("name", "location")
                and (
                    phrase(text, labels[k].removesuffix(" name"))
                    or phrase(text, norm(src.owner(k)))
                )
                and k not in filters
            ]
            if len(sites) == 1:
                return Plan(mode="lookup", fields=sites + [key], filters=rules)
            return Plan(mode="handoff")
    if re.search(r"\b(how many|how much|total|sum)\b", text) and not measure:
        if re.search(r"\b(per|by|each|price|rate|cost|amount)\b", text):
            return None
        return Plan(mode="lookup", op="sum", metric=key, filters=rules)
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
