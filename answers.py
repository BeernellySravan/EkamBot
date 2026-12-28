"""Customer-facing, bounded answers rendered from the current read transaction."""

import calendar
import re
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from psycopg import sql

from engine import query
from language import (
    asks_material,
    asks_timing_comparison,
    column_words,
    fields_for,
    norm,
    role,
)
from planner import Rule


def display(value):
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, time):
        return value.strftime("%I:%M %p").lstrip("0")
    if isinstance(value, datetime):
        return value.strftime("%d %b %Y %H:%M")
    if isinstance(value, date):
        return value.strftime("%d %b %Y").lstrip("0")
    if isinstance(value, Decimal):
        v = format(value, "f")
        return v.rstrip("0").rstrip(".") if "." in v else v
    return " ".join(str(value).split())


def lines(parts):
    values = list(dict.fromkeys(v for v in parts if v))
    answer = ""
    for v in values:
        if len(answer) + len(v) > 964:
            return answer + "\nPlease narrow your request." if answer else None
        answer = (answer + "\n" + v).strip()
    return answer or None


def get(row, tags, kind):
    return next((v for k, v in row.items() if tags.get(k) == kind and v is not None), None)


def policy_rows(db, src, tags):
    texts = {}
    for body in fields_for(src, tags, "body"):
        table = src.owner(body)
        key = next(
            (
                k
                for k in fields_for(src, tags, "topic")
                if src.owner(k) == table and src.columns[k][2] in ("text", "character varying")
            ),
            None,
        )
        if not key:
            continue
        stmt = sql.SQL("SELECT {},{} FROM {} AS {} LIMIT 100").format(
            src.col(key), src.col(body), src.table(table), sql.Identifier(table)
        )
        for name, text in db.execute(stmt):
            if name and text:
                texts[norm(name)] = display(text)
    return texts


def policy_answer(db, src, tags, p, rows):
    policies = policy_rows(db, src, tags)
    topic = norm(p.policy)
    relevant = [v for k, v in policies.items() if topic in k.split() or k == topic]
    if not relevant:
        relevant = [v for k, v in policies.items() if k.startswith(topic) and len(topic) > 3]
    if len(relevant) != 1:
        return None
    rule = relevant[0]
    row = rows[0] if rows else {}
    price = get(row, tags, "price")
    status = str(get(row, tags, "state") or "").lower()
    delivered = next(
        (
            v
            for k, v in row.items()
            if "deliver" in k.lower() and "promis" not in k.lower() and isinstance(v, date)
        ),
        None,
    )
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    if isinstance(delivered, datetime):
        delivered = delivered.date()
    if "cancel" in topic and status:
        if re.search("until.*ship|before.*ship", rule, re.I) and status in (
            "placed",
            "pending",
            "processing",
            "confirmed",
            "unshipped",
        ):
            return "Yes, it has not shipped yet. " + rule
    if "return" in topic and delivered:
        duration = re.search(r"within (\d+) days? of delivery", rule, re.I)
        if duration:
            end = delivered + timedelta(days=int(duration[1]))
            if today > end:
                return f"The standard return window ended on {display(end)}. {rule}"
            return f"The standard return deadline is {display(end)}. {rule}"
    if "warrant" in topic:
        months = next(
            (v for k, v in row.items() if "month" in k.lower() and tags.get(k) == "warranty"),
            None,
        )
        if delivered and isinstance(months, int) and len(rows) == 1:
            y, m = divmod(delivered.month - 1 + months, 12)
            end = date(
                delivered.year + y,
                m + 1,
                min(delivered.day, calendar.monthrange(delivered.year + y, m + 1)[1]),
            )
            if delivered <= today < end:
                rule = "Within the warranty period. " + rule
            elif today >= end:
                rule = f"The warranty period ended on {display(end)}. " + rule
        if not delivered:
            # Include an applicable trial clause only when the category actually appears.
            words = set(norm(str(get(row, tags, "name") or "")).split())
            for text in policies.values():
                for line in re.split(r"(?<=\.)\s+", text):
                    if "trial" in line.lower() and words.intersection(norm(line).split()):
                        rule = line
    if price is not None and len(rows) == 1:
        clean = rule.replace(",", "")
        pair = re.search(r"(?:Rs\.?|INR|₹|\$)\s*(\d+)\s+or more", clean, re.I)
        local = re.search(r"\bbelow that pay\s+(Rs\.?|INR|₹|\$)\s*(\d+)", clean, re.I)
        if "delivery" in topic and pair and local and price * p.quantity < int(pair[1]):
            rule = f"The local delivery charge is {local[1]} {local[2]}. " + rule
        elif (
            "delivery" in topic
            and pair
            and price * p.quantity >= int(pair[1])
            and "free delivery" in rule.lower()
        ):
            rule = "This qualifies for free local delivery. " + rule
        threshold = re.search(
            r"\b(above|over|below|under|at least)\s*(?:Rs\.?|INR|₹|\$)?\s*(\d+)",
            clean,
            re.I,
        )
        if threshold:
            word, n = threshold[1].lower(), int(threshold[2])
            total = price * p.quantity
            if word in ("above", "over", "at least") and (
                total > n or (word == "at least" and total == n)
            ):
                rule = "This meets the stated price threshold. " + rule
            if "delivery" in topic and word in ("below", "under") and total < n:
                fee = re.search(
                    r"(?:pay|fee of|charged)\s*(Rs\.?|INR|₹|\$)\s*(\d+)",
                    clean[threshold.end() :],
                    re.I,
                )
                if fee:
                    rule = f"At this price the local charge is {fee[1]} {fee[2]}. " + rule
    return rule


def describe(src, tags, row, p):
    if p.op != "rows":
        labels = {
            "sum": "Total",
            "avg": "Average",
            "count": "Count",
            "min": "Minimum",
            "max": "Maximum",
            "distinct_count": "Distinct count",
        }
        if row.get("$result") is None:
            return None
        group = ", ".join(display(v) for k, v in row.items() if k != "$result" and v is not None)
        result = row["$result"]
        if p.op == "avg" and tags.get(p.metric) in ("price", "list"):
            result = round(result, 2)
        unit = ""
        if p.metric and tags[p.metric] == "units" and p.op == "sum":
            from schema_match import MEASURE_UNITS

            suffix = column_words(src.columns[p.metric][1]).split("_")[-1]
            if suffix in MEASURE_UNITS:
                unit = " " + suffix
        return (group + " — " if group else "") + labels[p.op] + " " + display(result) + unit
    price = get(row, tags, "price")
    full = get(row, tags, "list")
    parts = []
    for k, v in row.items():
        if v is None:
            continue
        field = column_words(src.columns[k][1]).replace("_", " ")
        tag = tags[k]
        if tag == "price" and isinstance(v, (int, Decimal, float)):
            amount = display(v)
            suffix = ""
            if p.quantity > 1:
                amount = f"{p.quantity} × {amount} = {display(p.quantity * v)}"
            if full and v == price and isinstance(full, (int, Decimal, float)) and full > 0:
                if full > v:
                    suffix = f" ({display(full - v)} off {display(full)}, {round(100 * (full - v) / full)}%)"
                elif v == full:
                    suffix = " (no discount)"
            parts.append(f"{field.capitalize()} {amount}{suffix}")
        elif tag == "list" and price is not None and full and full >= price:
            continue
        elif tag == "units" and p.mode == "stock":
            parts.append("Out of stock (0)" if v == 0 else f"{display(v)} available")
        elif tag == "warranty" and isinstance(v, (int, Decimal)) and "month" in field.lower():
            parts.append(
                f"Warranty {display(v)} months"
                + (f" ({int(v // 12)} years)" if v > 12 and v % 12 == 0 else "")
            )
        elif tag == "size" and isinstance(v, (int, Decimal, float)):
            parts.append(f"{field.capitalize()} {display(v)}")
        elif tag in ("name", "location", "color", "size", "city", "material"):
            parts.append(display(v))
        elif tag == "kind" and str(v).lower() in str(get(row, tags, "name")).lower():
            continue
        else:
            parts.append(f"{field.capitalize()} {display(v)}")
    return " · ".join(dict.fromkeys(parts))


def catalog_query(db, src, tags, p):
    """Do not present retired or blocked variants as purchasable."""
    tables = {
        src.owner(k)
        for k in p.fields + [f.field for f in p.filters] + [k for k in (p.metric, p.order) if k]
    }
    if p.table:
        tables.add(p.table)
    extra = []
    for k in fields_for(src, tags, "enabled", "state"):
        if src.owner(k) not in tables:
            continue
        if tags[k] == "enabled" and src.columns[k][2] == "boolean":
            extra.append(Rule(field=k, value="true"))
        if tags[k] == "state" and src.columns[k][2] in (
            "text",
            "character varying",
            "character",
            "citext",
        ):
            extra.extend(
                Rule(field=k, op="!=", value=v) for v in ("discontinued", "retired", "inactive")
            )
    active = p.model_copy(update={"filters": p.filters + extra})
    return query(db, src, active)


def timing_answer(src, tags, row, message):
    """Compare one unambiguous pair of deadlines and actual event dates."""
    events = {
        "delivery": r"deliver|received|receipt",
        "arrival": r"arriv|check_in",
        "departure": r"depart|check_out",
        "payment": r"paid|payment|settled",
        "start": r"start|began",
        "completion": r"complet|finish",
        "shipment": r"shipp|dispatch",
    }
    requested = {k for k, pattern in events.items() if re.search(pattern, message.lower())}
    if "arrival" in requested and re.search(r"\border\b", message, re.I):
        requested.add("delivery")
    # The record name 'shipment' need not refer to dispatch.
    planned = []
    actual = []
    for k, v in row.items():
        if tags[k] != "date":
            continue
        label = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", src.columns[k][1]).lower()
        event = next((e for e, p in events.items() if re.search(p, label)), None)
        if requested and event and event not in requested:
            continue
        if re.search(
            r"promis|expected|planned|estimated|scheduled|deadline|target|(?:^|_)due(?:_|$)|^eta$",
            label,
        ):
            planned.append((event, v))
        elif re.search(
            r"actual|delivered|received|arrived|departed|paid|settled|completed|finished|started|shipped|dispatched|checked_in",
            label,
        ):
            actual.append((event, v))
    if len(planned) != 1 or len(actual) != 1:
        return None
    (target, due), (event, done) = planned[0], actual[0]
    if target and event and target != event:
        return None
    if not isinstance(due, date) or not isinstance(done, date):
        return None
    if isinstance(due, datetime) and isinstance(done, datetime):
        if (due.tzinfo is None) != (done.tzinfo is None):
            return None
        seconds = abs((done - due).total_seconds())
        scale, unit = next(
            (n, u)
            for n, u in [(86400, "day"), (3600, "hour"), (60, "minute"), (1, "second")]
            if n == 1 or seconds % n == 0
        )
        amount = seconds / scale
        duration = f"{amount:g} {unit}"
    else:
        due = due.date() if isinstance(due, datetime) else due
        done = done.date() if isinstance(done, datetime) else done
        amount = abs((done - due).days)
        duration = f"{amount} day"
    label = (event or target or "event").capitalize()
    if done == due:
        conclusion = "on time"
    else:
        conclusion = duration + ("s" if amount != 1 else "") + (" late" if done > due else " early")
    return f"{label} was {conclusion}. Expected {display(due)}. Actual {display(done)}."


def respond(db, src, p, message):
    tags = {k: role(*v) for k, v in src.columns.items()}
    if p.mode == "handoff":
        return None
    if p.mode == "policy":
        return policy_answer(db, src, tags, p, [])
    if p.mode not in ("stock", "catalog"):
        rows = query(db, src, p)
    else:
        rows = catalog_query(db, src, tags, p)
    if p.mode == "record" and asks_timing_comparison(message):
        return timing_answer(src, tags, rows[0], message) if len(rows) == 1 else None
    if p.mode in ("lookup", "catalog") and p.op == "rows":
        for field in p.fields:
            if tags[field] == "attribute" and (
                not rows
                or any(row.get(field) is None or not str(row[field]).strip() for row in rows)
            ):
                return None
    # A table name such as "fabrics" can also be a material synonym.
    subject_text = norm(message)
    for t in src.tables:
        subject = norm(src.tables[t][1])
        if subject in ("fabric", "textile", "material") and subject in subject_text.split():
            subject_text = re.sub(r"\b" + subject + r"\b", "", subject_text)
    if asks_material(subject_text) and (
        not rows or any(get(row, tags, "material") is None for row in rows)
    ):
        return None
    if not rows:
        if p.op != "rows":
            return None
        if p.mode not in ("stock", "catalog") or p.policy:
            return None
        names = [f for f in p.filters if tags[f.field] == "name"]
        if names:
            t = src.owner(names[0].field)
            info = [
                k
                for k in fields_for(src, tags, "name", "kind", "material", "state")
                if src.owner(k) == t
            ]
            found = query(
                db,
                src,
                p.model_copy(update=dict(fields=info, filters=names, order=None, limit=2)),
            )
            if len(found) == 1:
                row = found[0]
                state = str(get(row, tags, "state")).lower()
                if state in ("discontinued", "retired", "inactive"):
                    answer = f"{get(row, tags, 'name')} is {state}."
                    similar = [
                        Rule(field=k, value=str(v))
                        for k, v in row.items()
                        if tags[k] in ("kind", "material") and v
                    ]
                    if similar:
                        related = catalog_query(
                            db,
                            src,
                            tags,
                            p.model_copy(
                                update=dict(fields=info, filters=similar, order=None, limit=5)
                            ),
                        )
                        labels = [str(get(r, tags, "name")) for r in related[:5]]
                        if labels:
                            answer += " Similar options include " + ", ".join(labels) + "."
                    return answer
        shades = [f for f in p.filters if tags[f.field] == "color"]
        if shades and len(p.filters) > len(shades):
            other = p.model_copy(update={"filters": [f for f in p.filters if f not in shades]})
            options = catalog_query(db, src, tags, other)
            if options:
                return lines(
                    [f"No match in {shades[0].value}. Available alternatives:"]
                    + [describe(src, tags, r, p) for r in options[: p.limit]]
                )
        return None
    if p.op == "rows" and p.order and rows[0].get(p.order) is None and p.limit == 1:
        return None
    if p.mode == "stock" and p.op == "rows" and any(get(r, tags, "units") is None for r in rows):
        return None
    if p.op == "rows" and p.mode == "stock" and all(get(r, tags, "units") == 0 for r in rows):
        # Show other nearby branches only when the original query identifies a site.
        place = [f for f in p.filters if tags[f.field] == "location"]
        city = next((k for k in rows[0] if tags[k] == "city" and rows[0][k]), None)
        if place and city:
            criteria = [f for f in p.filters if f not in place] + [
                Rule(field=city, value=str(rows[0][city]))
            ]
            nearby = catalog_query(db, src, tags, p.model_copy(update={"filters": criteria}))
            rows += [r for r in nearby if (get(r, tags, "units") or 0) > 0]
    # For a location list, state common item details once, keeping each
    # quantity next to its own location. Do not compress distinct variants.
    if p.mode == "stock" and p.op == "rows" and 1 < len(rows) <= p.limit and not p.policy:
        common = {
            k: v
            for k, v in rows[0].items()
            if tags[k] not in ("location", "city", "units") and all(r[k] == v for r in rows)
        }
        if any(tags[k] == "price" and k not in common for k in rows[0]):
            common = {k: v for k, v in common.items() if tags[k] != "list"}
        if common and all(
            get(r, tags, "location") and get(r, tags, "units") is not None for r in rows
        ):
            parts = [describe(src, tags, common, p)]
            # For a stock question that spans sites, keep each site's quantity
            # and calculate a total only through a duplicate-safe SQL path.
            measures = [k for k in p.fields if tags[k] == "units"]
            if len(measures) == 1 and re.search(
                r"\b(?:kitna|kitni|how much|total)\s+(?:available )?stock\b", subject_text
            ):
                total = p.model_copy(
                    update=dict(
                        op="sum",
                        metric=measures[0],
                        fields=[],
                        order=None,
                        descending=False,
                        limit=1,
                    )
                )
                try:
                    summed = catalog_query(db, src, tags, total)
                except ValueError:
                    summed = []
                if len(summed) == 1 and summed[0].get("$result") is not None:
                    parts.append("Total " + display(summed[0]["$result"]))
            for r in sorted(rows[: p.limit], key=lambda r: get(r, tags, "units"), reverse=True):
                details = {k: v for k, v in r.items() if k not in common}
                parts.append(describe(src, tags, details, p))
            return lines(parts)
    if p._charges:
        if len(rows) != 1 or p.op != "rows":
            return None
        amounts = [rows[0].get(k) for k in p._charges]
        if len(amounts) != 2 or not all(type(v) in (int, float, Decimal) for v in amounts):
            return None
        base, extra = map(lambda v: Decimal(str(v)), amounts)
        return f"{p.quantity} × {display(base)} + {display(extra)} = {display(p.quantity * base + extra)}"
    parts = [describe(src, tags, r, p) for r in rows[: p.limit]]
    if len(rows) > p.limit and p.limit > 1:
        parts.append(f"Showing the first {p.limit} matches.")
    if p.policy:
        rule = policy_answer(db, src, tags, p, rows)
        if not rule and not any(get(r, tags, "warranty") is not None for r in rows):
            return None
        parts.append(rule)
    return lines(parts)
