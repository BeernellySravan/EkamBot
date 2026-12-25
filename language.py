"""Local, schema-driven interpretation. No example messages or answer keys at runtime."""

import re
from difflib import SequenceMatcher

from engine import label_values
from planner import Plan, Rule


def tokens(s):
    words = re.findall(r"[^\W_]+", re.sub(r"(\d)(gb|kg|ml|cm|ft)\b", r"\1 \2", str(s).casefold()))
    return [
        w[:-1]
        if w.endswith(("calories", "movies", "cookies"))
        else w[:-3] + "y"
        if w.endswith("ies")
        else w[:-2]
        if w.endswith(("sses", "ches", "xes"))
        else w[:-1]
        if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us"))
        else w
        for w in words
    ]


def norm(s):
    return " ".join(tokens(s))


def phrase(haystack, part):
    return (" " + part + " ") in (" " + haystack + " ")


def needs_context(text):
    """A bare change to a previous selection has no subject in a new conversation."""
    return bool(
        re.search(
            r"^(?:and|aur|instead|make it|which other|just (?:at|in)|same)\b|"
            r"\b(?:those|that one|same one|same item|of them|of it)\b|"
            r"^(?:how many|kitne|are any)(?: are)? (?:left|remaining|available|bache)(?: there)?$",
            norm(text),
        )
    )


def is_follow_up(text):
    return bool(
        re.search(
            r"^(?:and|aur|just|also|make it|what about|how about|which other|how many|how much|"
            r"what colour|what color|in (?:red|blue|green|black|white))\b|"
            r"\b(it|that|same|them|those|there|she|he|instead|its)\b",
            text,
        )
    )


def only_recent_record(messages, reference):
    # End the chain when the customer starts a different topic. Never reach
    # through a product conversation to retrieve an unrelated old order.
    for message in reversed(messages):
        match = re.search(reference, message.replace("#", " "), re.I)
        if match:
            return match[1]
        if not is_follow_up(norm(message)):
            break
    return None


def role(t, c, typ):
    c = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", c).lower().replace(" ", "_")
    t = t.lower()
    if re.search(r"policy|policies|rules|faq|terms", t):
        return (
            "body" if re.search("text|answer|description|detail|content|body|value", c) else "topic"
        )
    if re.search(r"(_id|^id|_ref)$", c):
        return "ref"
    if re.search("sku|code|number|_no$", c):
        return "code"
    if re.search("is_sell|purchas|can_order|for_sale|is_active", c):
        return "enabled"
    if re.search(r"status|^state$", c) and not re.search("store|branch|location", t):
        return "state"
    if typ == "date" or typ.startswith("timestamp"):
        return "date"
    if typ != "boolean" and re.search(
        "qty|quantity|stock|on_hand|left|remaining|vacanc|capacity_available|unsold|available|free_|_free|open_slots|units",
        c,
    ):
        return "units"
    if re.search(
        "price|fare|cost|rate|fee|amount|charge|total|retail|_inr$|_usd$|_eur$|rent|tariff", c
    ):
        if re.search("list_|original|regular_price", c):
            return "list"
        return "price"
    if re.search("mrp|msrp|rrp", c):
        return "list"
    if re.search("warrant|guarantee", c):
        return "warranty"
    if re.search("city|town|district|neighbourhood|locality", c):
        return "city"
    if re.search("phone|address|contact|email", c):
        return "contact"
    if not typ.startswith(("int", "bigint", "smallint")) and (
        re.search("branch|outlet|location|store|office|venue|centre|center|hotel|property", c)
        or (
            "name" in c
            and re.search("store|branch|office|location|outlet|hotel|propert|venue|centre", t)
        )
    ):
        return "location"
    if re.search("opens?|clos|day_off|weekly_off|hours|timing", c):
        return "hours"
    if re.search("colou?r|shade|finish", c):
        return "color"
    if re.search("size|dimension|capacity|configuration|memory|_gb$|max_guest", c):
        return "size"
    if re.search("category|type|class|family|kind|section|department|style|cabin|tier|diet", c):
        return "kind"
    if re.search("material|fabric|composition", c):
        return "material"
    if re.search("name|label|title|model|physician|brand", c):
        return "name"
    if typ == "boolean":
        return "flag"
    if re.search(r"origin|destination|departure_from|^from_|^to_|carrier|operator|^route", c):
        return "route"
    return "attribute"


def similar(a, b):
    if min(len(a), len(b)) < 3 or not a.isalpha() or not b.isalpha():
        return False
    if len(a) + 1 == len(b) and any(b[:i] + b[i + 1 :] == a for i in range(1, len(b) - 1)):
        return True
    return abs(len(a) - len(b)) <= 1 and SequenceMatcher(None, a, b).ratio() >= 0.87


def find_label(text, labels, tag):
    """Match full labels first, then distinctive words, then a unique near spelling."""
    forms = set(map(norm, labels)) - {""}
    hits = [v for v in forms if phrase(text, v)]
    if hits:
        return max(hits, key=len)
    parts = set(text.split()) - {
        "what",
        "where",
        "which",
        "price",
        "the",
        "your",
        "do",
        "with",
        "is",
        "order",
        "have",
        "are",
        "how",
        "available",
        "time",
        "want",
    }
    if tag in ("name", "size", "location", "color", "kind", "material", "attribute", "city"):
        overlap = {w for v in forms for w in v.split() if len(w) >= 3 and w in parts}
        if tag == "name":
            overlap = {w for w in overlap if sum(w in v.split() for v in forms) == 1}
        if len(overlap) == 1:
            w = next(iter(overlap))
            # A generic noun shared by many names belongs in a category filter.
            return w
    matches = {v for v in forms if any(similar(w, v) for w in parts)}
    if not matches:
        matches = {
            v
            for v in forms
            if len(v.split()) > 1
            and all(any(word == w or similar(w, word) for w in parts) for word in v.split())
        }
    if len(matches) == 1:
        return matches.pop()
    return None


def label_columns(src, tags):
    for k, (table, col, kind) in src.columns.items():
        tag = tags[k]
        if tag not in (
            "name",
            "kind",
            "location",
            "city",
            "size",
            "color",
            "material",
            "attribute",
            "code",
            "route",
        ):
            continue
        if kind not in ("character varying", "character", "text", "citext"):
            continue
        if re.search(r"order|booking|invoice|reservation|payment|transaction", table, re.I):
            continue
        if re.search(r"note|comment|description|details|content|message|review", col, re.I):
            continue
        if any(k == a for link in src.links for a, _ in link):
            continue
        yield k


def lookups(src, tags, text, labels):
    matches = {}
    for k, values in labels.items():
        tag = tags[k]
        col = src.columns[k][1]
        if tag == "code" and not re.search(r"\w\d|\d\w", text):
            continue
        search = text
        if tag == "route" and re.search("origin|destination|departure_from|^from_|^to_", col, re.I):
            pieces = re.split(r"\s+(?:to|se)\s+", text, maxsplit=1)
            origin = re.search("origin|departure_from|^from_", col, re.I)
            if len(pieces) == 2:
                search = pieces[0 if origin else 1]
            elif re.search(r"\b(from|depart|leaving|leave)\b", text) and not origin:
                continue
            elif re.search(r"\b(arrive|arriving|reach)\b", text) and origin:
                continue
        value = find_label(search, values, tag)
        if not value and tag == "kind" and phrase(search, "vegetarian"):
            value = find_label("veg", values, tag)
        if not value:
            continue
        raw = [v for v in values if norm(v) == value]
        if len(raw) == 1:
            matches[k] = Rule(field=k, value=raw[0])
        else:
            partial = [v for v in values if phrase(norm(v), value)]
            if len(partial) == 1:
                matches[k] = Rule(field=k, value=partial[0])
            elif partial and all(value in v.lower() for v in partial):
                matches[k] = Rule(field=k, op="contains", value=value)
    return matches


def policy_topic(text):
    for pattern, topic in [
        (r"cancel", "cancellation"),
        (r"warr[ae]nt|guarantee", "warranty"),
        (r"\breturn|exchange", "return"),
        (r"\bemi\b|install?ment", "emi"),
        (
            r"delivery (?:fee|cost|charge)|shipping (?:fee|cost|charge)|free (?:delivery|shipping)",
            "delivery",
        ),
        (r"assembl|installation", "assembly"),
        (r"refund", "refund"),
    ]:
        if re.search(pattern, text):
            return topic
    return ""


def table_kind(t):
    if re.search("line|item|detail", t, re.I) and re.search(
        "order|purchase|booking|invoice", t, re.I
    ):
        return "line"
    if re.search("order|booking|reservation|shipment|invoice|transaction|appointment", t, re.I):
        return "record"
    return "public"


def fields_for(src, tags, *roles, scope="public"):
    return [k for k, tag in tags.items() if tag in roles and table_kind(src.owner(k)) == scope]


def record_query(src, tags, ref, topic, text):
    ids = fields_for(src, tags, "ref", "code", scope="record")
    ids = [
        k
        for k in ids
        if k in src.primary.get(src.owner(k), [])
        or re.search("order|booking|reservation|invoice|ticket|tracking", src.columns[k][1], re.I)
    ]
    if not ids:
        return None
    key = ids[0]
    where = [Rule(field=key, value=ref)]
    fields = [key] + fields_for(src, tags, "state", "date", scope="record")
    if topic in ("return", "warranty") or re.search(
        "what did|which item|what.*(?:contain|buy|purchase)|order item", text
    ):
        fields += fields_for(src, tags, "name", "size", "color")
        fields += fields_for(src, tags, "units", "price", scope="line")
        if topic == "warranty":
            fields += fields_for(src, tags, "warranty")
    elif not topic:
        fields += fields_for(src, tags, "location")
        fields += fields_for(src, tags, "price", scope="record")
    return Plan(mode="record", fields=fields[:14], filters=where, policy=topic)


def reject(text):
    return re.search(
        r"\b(?:custom|bespoke|made to order|personalized|future|new release|launch|"
        r"coming soon|delivery time|how long.*deliver|deliver.*how long)\b",
        text,
    )


def local_plan(db, src, tags, messages, labels=None):
    from intent import date_value, measure_filters, select_operation

    message = messages[-1]
    text = norm(message)
    topic = policy_topic(text)
    follow = is_follow_up(text)
    if len(messages) == 1 and needs_context(message):
        return None
    reference = r"\b(?:order|booking|reservation|invoice|ticket|appointment|shipment)(?:\s+(?:id|no\.?|number|ref|code))?\s*[:#-]?\s+([a-z]*-?\d+[a-z0-9-]*)\b"
    refs = re.findall(reference, message.replace("#", " "), re.I)
    if len(refs) > 1:
        return None
    if not refs and follow and re.search(r"\b(it|its|that|same|them|those|my order)\b", text):
        previous_ref = only_recent_record(messages[:-1], reference)
        if previous_ref:
            refs = [previous_ref]
    if refs:
        return record_query(src, tags, refs[-1], topic, text)
    if reject(text):
        return None

    def cols(*kinds):
        return fields_for(src, tags, *kinds)

    guards = (
        (
            r"\b(insurance|parking|breakfast included|pet|dog|stylus|bathtub|meal voucher|luggage|calorie|battery life|battery last|check out time)\b",
            r"insurance|parking|breakfast|pet|dog|stylus|bathtub|voucher|luggage|calorie|battery|checkout",
        ),
        (r"\b(time of day|what time|start time)\b", r"time|open|clos|hour"),
        (r"\b(deliver|delivery|shipping)\b", r"delivery|shipping"),
    )
    if not topic and any(
        re.search(pattern, text) and not any(re.search(needed, k.lower()) for k in src.columns)
        for pattern, needed in guards
    ):
        return None
    if labels is None:
        labels = label_values(db, src, list(label_columns(src, tags)))
    filters = lookups(src, tags, text, labels)
    # Don't silently return an unrelated variant when a specific finish or
    # dimension is absent from the entire catalogue.
    shade = re.search(
        r"\b(blue|red|green|yellow|pink|white|orange|black|gold|silver|purple|grey|gray|brown|beige|teal|navy|violet|maroon)\b",
        text,
    )
    if shade and not any(shade[0] in norm(f.value).split() for f in filters.values()):
        return None
    if re.search(r"\b\d+\s*(?:seater|door|gb|ft|inch|cm|kg|ml)\b", text) and not (
        any(tags[k] == "size" for k in filters)
        or any(
            src.columns[k][2]
            in ("integer", "bigint", "numeric", "smallint", "real", "double precision")
            for k in cols("size")
        )
    ):
        return None
    # An unrecognised booking/service code must never broaden into all records.
    if (
        re.search(r"\b[a-z]{1,5}\d{2,}\b", text)
        and cols("code")
        and not any(tags[k] == "code" for k in filters)
    ):
        return None
    for k in cols("flag"):
        name = norm(src.columns[k][1])
        if phrase(text, re.sub("^(is|has|can) ", "", name)):
            filters[k] = Rule(field=k, value="true")
    prices, units = cols("price"), cols("units")
    if not prices:
        prices = cols("list")
    date_filter = date_value(message)
    if date_filter:
        if len(cols("date")) == 1:
            key = cols("date")[0]
            filters[key] = Rule(field=key, value=date_filter)
        else:
            return None

    stock = bool(
        re.search(
            r"\b(stock|available|availability|left|remaining|bache|in hand|on hand|unsold|vacancy|opening|slot|seat|sold out|still serve|rooms? free|khali)\b",
            text,
        )
    )
    if re.search("listed|even if sold out|any date", text):
        stock = False
    if follow and len(messages) > 1:
        previous = local_plan(db, src, tags, messages[:-1], labels)
        if (not previous or previous.mode in ("record", "policy")) and needs_context(text):
            return None
        if previous and previous.mode not in ("record", "policy"):
            old = {f.field: f for f in previous.filters}
            if previous.limit == 1 and previous.op == "rows":
                from answers import catalog_query

                prior = catalog_query(db, src, tags, previous)
                if not prior:
                    return None
                for k, v in prior[0].items():
                    if v is not None and tags[k] in (
                        "name",
                        "code",
                        "kind",
                        "size",
                        "color",
                        "location",
                        "city",
                        "route",
                        "date",
                    ):
                        old[k] = Rule(field=k, value=str(v))
            # A fresh subject drops stale restrictions. Changing a single
            # attribute keeps the remaining selection and replaces paired IDs.
            if any(
                tags[k] == "name" and k in old and old[k].value != f.value
                for k, f in filters.items()
            ):
                old = {k: f for k, f in old.items() if tags[k] in ("city", "location", "date")}
            if any(
                tags[k] in ("size", "color", "material") and k in old and old[k].value != f.value
                for k, f in filters.items()
            ):
                old = {k: f for k, f in old.items() if tags[k] != "code"}
            if any(tags[k] == "location" for k in filters):
                old = {k: f for k, f in old.items() if tags[k] != "city"}
            if any(tags[k] == "city" for k in filters):
                old = {k: f for k, f in old.items() if tags[k] != "location"}
            if re.search("other|all (?:store|branch)", text):
                old = {k: f for k, f in old.items() if tags[k] not in ("city", "location")}
            if any(
                tags[k] == "kind" and filters[k].value != f.value
                for k, f in old.items()
                if k in filters
            ):
                old = {
                    k: f
                    for k, f in old.items()
                    if tags[k] not in ("size", "name", "code", "color", "material")
                }
            if re.search(r"\b(price|how much|cost|rent|fare)\b", text) is None:
                stock = stock or previous.mode == "stock"
            old.update(filters)
            filters = old
    if (
        follow
        and len(messages) == 1
        and re.search(r"\b(that|those|it|there|same)\b", text)
        and not filters
    ):
        return None
    kinds = {tags[k] for k in filters}
    commercial = bool(
        kinds & {"name", "kind", "color", "size", "material", "code", "attribute", "route"}
    )
    if (
        not commercial
        and kinds & {"location", "city"}
        and re.search(r"\b(rate|price|fare|rent|cost|discount)\b", text)
        and not topic
        and not re.search(
            r"\b(cheapest|lowest|most expensive|highest|every|all|average|total|list)\b", text
        )
    ):
        return None
    if (
        stock
        and not kinds
        and len(messages) == 1
        and re.search(
            r"^(how many|kitne|are any)(?: are)? (?:left|remaining|available|bache)$", text
        )
    ):
        return None
    if topic and not commercial:
        return Plan(mode="policy", policy=topic)
    if topic:
        stock = False
        filters = {k: f for k, f in filters.items() if tags[k] not in ("location", "city")}

    price = prices[0] if len(prices) == 1 else None
    unit = units[0] if len(units) == 1 else None
    rules = measure_filters(src, tags, filters, text, message, price, unit)
    if rules is None:
        return None
    if not rules and not topic and re.search(r"\b(price|rate|cost|how much|fare|kitna)\b", text):
        # An unmatched item name is not a request to list the whole catalogue.
        if not re.search(r"\b(all|average|list|lowest|highest|cheapest|most expensive)\b", text):
            return None
    if (
        re.search(r"\b(total|altogether|in all|kitne|many|how much|count|unsold)\b", text)
        and unit
        and (
            re.search(
                r"\b(stock|room|seat|portion|unit|appointment|opening|serve|slot|left|remaining|on hand|bache|device|tablet)\b",
                text,
            )
            or re.search("by |per |each ", text)
        )
    ):
        stock = True
    if stock and not unit:
        return None
    if (
        not stock
        and not commercial
        and not topic
        and not rules
        and not re.search(
            r"\b(price|cost|how many|list|cheapest|charge|count|average|highest|lowest|show all)\b",
            text,
        )
    ):
        return None
    mode = "stock" if stock else "catalog" if commercial or price and not filters else "lookup"
    if mode == "lookup":
        fields = cols("location", "city")
        if re.search("open|clos|hour|timing|time", text):
            fields += cols("hours")
        if re.search("phone|contact|address", text):
            fields += cols("contact")
    else:
        fields = cols("name", "kind", "size", "color", "material")
        if topic == "warranty":
            fields = cols("name", "warranty")
        else:
            fields += prices + cols("list")
        if cols("route"):
            fields += cols("route", "date", "code")
        if re.search("sku|part number|product code", text):
            fields += cols("code")
        if stock or (
            not topic
            and (
                kinds & {"city", "location"}
                or re.search(
                    r"\b(where|neighbou?rhood|which (?:area|district|branch|town|city|location))\b",
                    text,
                )
            )
        ):
            fields += cols("location", "city")
        if stock:
            fields += units
    if re.search(r"\b(date|when|scheduled|which day)\b", text) and not date_filter:
        fields += cols("date")
    if not fields and not rules:
        return None
    p = Plan(mode=mode, filters=rules, fields=list(dict.fromkeys(fields))[:14], policy=topic)
    return select_operation(src, tags, p, text, price, unit)
