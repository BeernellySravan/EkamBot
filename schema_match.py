"""Resolve requested public facts against discovered columns, before default catalog output."""

import re
from planner import Plan, Rule

# Shared vocabulary for customer-facing measurements. Never expose arbitrary fields
# just because a customer guesses their column name.
PUBLIC = set(
    """author artist publisher director composer genre language edition format
page year publication published release duration turnaround interval frequency
sunlight watering rating age speed bandwidth data limit allowance capacity range
height length depth width resolution voltage power weight volume distance
material color colour size warranty coverage origin destination expiry validity
energy storage battery mileage fuel engine seat difficulty elevation altitude
temperature humidity pressure distance rating level runtime intensity skill
gear bedroom bathroom watt liter litre wheel breed species region province district county""".split()
)
PRIVATE = re.compile(
    r"internal|admin|customer|member(?!ship)|staff|employee|user|private|supplier|vendor|access|security|account|owner|birth|audit|note|risk|profit|margin|personal|secret|token|credential|contact|phone|email|address|tenant|salary|cost_price|wholesale",
    re.I,
)
ALIASES = {
    "old": "age",
    "wrote": "author",
    "written": "author",
    "writer": "author",
    "published": "publication",
    "released": "release",
    "water": "watering",
    "runtime": "duration",
    "long": "duration",
    "often": "interval",
    "lengthy": "duration",
    "tall": "height",
    "tallest": "height",
    "heavy": "weight",
    "heaviest": "weight",
    "lightest": "weight",
    "recently": "recent",
}
# Exact matches for measured attributes can include unfamiliar business nouns.
# Only expose catalog measures with a recognizable unit and a non-private name.
MEASURE_UNITS = {"g", "mg", "kg", "km", "cm", "mm", "ml", "hz", "kw", "kwh", "gb", "mb"}
DURATION_UNITS = {"minute", "second", "hour", "day", "month"}
NUMERIC = {"integer", "smallint", "bigint", "numeric", "real", "double precision"}
RANK = re.compile(
    r"\b(tallest|heaviest|lightest|shortest|longest|fastest|slowest|most recent|latest|newest|earliest|oldest|highest|lowest|largest|smallest|fewest|youngest|least(?! expensive)|most)\b"
)


# Public activity counters are measurements of one item. Asking "how many"
# can mean this value, while "how many items" always counts entities.
COUNTERS = set(
    "view visit download play stream listen like review vote impression click "
    "attendance participant follower subscriber sale win loss point run goal".split()
)
BOUND = {
    "more than": ">",
    "over": ">",
    "above": ">",
    "at least": ">=",
    "less than": "<",
    "below": "<",
    "under": "<",
    "at most": "<=",
}


def quantity_condition(message, labels, numeric):
    """Bind a number to the words naming its measure before assuming money."""
    from language import norm

    match = re.fullmatch(
        r"(which|list|show|how many|count) (?:the )?(.+?) "
        r"(?:have|has|with|last|lasting|take|taking|weigh|weighing|are|offer|contain) "
        r"(" + "|".join(BOUND) + r")\s+(\d+(?:\.\d+)?)\s+([\w ]+?)\s*[?.!]?",
        message.strip(),
        re.I,
    )
    if not match:
        return None
    label = norm(match[5])
    unit = label in MEASURE_UNITS | DURATION_UNITS
    targets = [
        k
        for k in numeric
        if (
            (labels[k] == label and label in PUBLIC | COUNTERS)
            or (unit and labels[k].endswith(" " + label))
            or (label in COUNTERS and labels[k] in (label + " count", "total " + label))
        )
    ]
    if not targets:
        return None
    if len(targets) > 1:
        raise ValueError("Ambiguous numeric condition")
    return (
        norm(match[1]),
        norm(match[2]),
        Rule(field=targets[0], op=BOUND[match[3].lower()], value=match[4]),
    )


def explicit_measure(src, tags, text, message):
    """Resolve complete requests against public schema names, without guessing a metric."""
    from language import column_words, norm, table_kind

    tables = {}
    for t, (_, raw) in src.tables.items():
        if table_kind(t) == "public" and not PRIVATE.search(t):
            tables.setdefault(norm(column_words(raw)), []).append(t)

    def table(subject):
        choices = tables.get(subject, [])
        return choices[0] if len(choices) == 1 else None

    count = re.fullmatch(
        r"(?:how many|count|(?:what is the )?(?:total )?number of) (?:the |all )?"
        r"(.+?)(?: are there| do you have)?(?: in total)?",
        text,
    )
    if count and (target := table(count[1])):
        # Inventory can mean either rows or available units. Preserve stock logic.
        if count[1] not in {"stock", "inventory", "unit"}:
            return Plan(mode="lookup", op="count", table=target)

    def metric(target, label):
        label = re.sub(r"^(?:a|an|the) ", "", label)
        matches = [
            k
            for k, (owner, name, typ) in src.columns.items()
            if owner == target
            and typ in NUMERIC
            and not PRIVATE.search(k)
            and norm(column_words(name)) == label
            and (
                tags[k] in ("units", "price", "list", "size")
                or (
                    tags[k] == "attribute"
                    and set(label.split()) & (PUBLIC | DURATION_UNITS | MEASURE_UNITS | {"deposit"})
                )
            )
        ]
        return matches[0] if len(matches) == 1 else None

    distinct = re.fullmatch(
        r"(?:how many|count|number of) (?:different |distinct |unique )?(.+?)"
        r"(?: are there| do you have| do you offer| are listed| in total)?",
        text,
    )
    if distinct:
        noun = distinct[1]
        targets = [
            k
            for k, (owner, name, _) in src.columns.items()
            if (
                tags[k] == "kind"
                or (
                    tags[k] == "attribute"
                    and re.search(r"\b(different|unique|distinct)\b", text)
                    and src.columns[k][2] in ("text", "character varying", "character")
                    and norm(column_words(name))
                    in (PUBLIC | {"theme", "flavour", "flavor", "collection", "subject"})
                )
            )
            and table_kind(owner) == "public"
            and not PRIVATE.search(k)
            and noun
            in (
                norm(column_words(name)),
                norm(column_words(owner) + " " + column_words(name)),
            )
        ]
        if len(targets) == 1:
            return Plan(mode="lookup", op="distinct_count", metric=targets[0])

    total = re.fullmatch(
        r"(?:what is (?:the )?)?(total|sum|average|mean|minimum|maximum) (?:of )?"
        r"(.+?) (?:across|of|for|in) (?:all |the )?(.+)",
        text,
    )
    if total and (target := table(total[3])):
        key = metric(target, total[2])
        if key:
            op = {
                "total": "sum",
                "sum": "sum",
                "average": "avg",
                "mean": "avg",
                "minimum": "min",
                "maximum": "max",
            }[total[1]]
            return Plan(mode="lookup", op=op, metric=key)

    capacity = re.fullmatch(
        r"(which|list|show|how many) (.+?) (?:can )?(?:seat|hold|accommodate|fit) "
        r"(at least|at most|more than|less than|up to)? ?(\d+)(?: people| person| guest)?",
        text,
    )
    if capacity and (target := table(capacity[2])):
        keys = [
            k
            for k, (t, c, typ) in src.columns.items()
            if t == target
            and typ in NUMERIC
            and not PRIVATE.search(k)
            and norm(column_words(c)) in ("capacity", "seating capacity", "max guest", "seat")
        ]
        if len(keys) == 1:
            key = keys[0]
            op = {
                "at most": "<=",
                "up to": "<=",
                "more than": ">",
                "less than": "<",
            }.get(capacity[3], ">=")
            rule = Rule(field=key, op=op, value=capacity[4])
            if capacity[1] == "how many":
                return Plan(mode="lookup", op="count", table=target, filters=[rule])
            names = [
                k
                for k in tags
                if src.owner(k) == target
                and tags[k] in ("name", "location")
                and not PRIVATE.search(k)
            ]
            if names:
                return Plan(mode="catalog", fields=names + [key], filters=[rule])

    # Match the original number so normalizing punctuation cannot turn 2.5 into 25.
    comparison = re.fullmatch(
        r"(how many|count|number of|which|list|show) (?:the )?(.+?) (?:have|has|with|where) "
        r"(.+?) (?:is )?(at least|at most|over|above|under|below|more than|less than) "
        r"(-?\d+(?:\.\d+)?)\s*[?.!]?",
        message.strip(),
        re.I,
    )
    if comparison and (target := table(norm(comparison[2]))):
        key = metric(target, norm(comparison[3]))
        if not key:
            return Plan(mode="handoff")
        ops = {
            "at least": ">=",
            "at most": "<=",
            "over": ">",
            "above": ">",
            "more than": ">",
            "under": "<",
            "below": "<",
            "less than": "<",
        }
        rule = Rule(field=key, op=ops[comparison[4].lower()], value=comparison[5])
        if comparison[1].lower() in ("which", "list", "show"):
            names = [
                k
                for k in tags
                if src.owner(k) == target and tags[k] == "name" and not PRIVATE.search(k)
            ]
            if not names:
                return Plan(mode="handoff")
            return Plan(mode="lookup", fields=names + [key], filters=[rule])
        return Plan(mode="lookup", table=target, op="count", filters=[rule])


def resolve(src, tags, scope, filters, text, message=None):
    from language import norm, column_words, phrase

    def words(s):
        return {ALIASES.get(w, w) for w in norm(s).split()}

    keys = [k for k in tags if src.owner(k) in scope and not PRIVATE.search(k)]
    labels = {k: norm(column_words(src.columns[k][1])) for k in keys}
    names = [k for k in keys if tags[k] == "name"]
    # A catalogue can use a public SKU instead of a title. Never enumerate
    # tracking or reference numbers just because they are the only identifier.
    for table in scope:
        if any(src.owner(k) == table for k in names):
            continue
        codes = [
            k
            for k in keys
            if src.owner(k) == table
            and tags[k] == "code"
            and re.fullmatch(r"sku|(?:product|model|item|catalog|part) (?:code|number)", labels[k])
        ]
        if len(codes) == 1:
            names.extend(codes)
    rules = list(filters.values())

    def row(fields, **kwargs):
        return Plan(mode="catalog", fields=list(dict.fromkeys(fields)), filters=rules, **kwargs)

    def identities(field):
        same = [k for k in names if src.owner(k) == src.owner(field)]
        locations = [k for k in keys if tags[k] == "location" and src.owner(k) == src.owner(field)]
        return (
            same
            or (locations if len(locations) == 1 else [])
            or [k for k in filters if tags[k] == "code" and src.owner(k) == src.owner(field)]
            or [k for k in filters if tags[k] in ("name", "location", "code")]
        )

    # Resolve a requested entity independently of filters on related tables.
    subjects = [
        k
        for k in names
        if any(
            phrase(text, s)
            for s in (norm(src.owner(k)), re.sub(r" name$", "", labels[k]))
            if s not in {"name", "title", "label"}
        )
    ]

    # A referenced table can supply a label even when the label column
    # doesn't repeat the table's name. The join compiler verifies the path.
    def identity(table):
        candidates = [k for k in keys if src.owner(k) == table and tags[k] in ("name", "location")]
        return candidates[0] if len(candidates) == 1 else None

    def subject_table(noun):
        targets = [t for t in scope if norm(column_words(src.tables[t][1])) == noun]
        return targets[0] if len(targets) == 1 else None

    # Resolve the subject and the measured property separately. Use only
    # descriptive numeric fields on the public side of declared relationships.
    numeric = [
        k
        for k in keys
        if src.columns[k][2] in NUMERIC
        and tags[k] in ("attribute", "size")
        and k not in src.primary.get(src.owner(k), [])
        and not any(k == a for edge in src.links for a, _ in edge)
    ]
    condition = quantity_condition(message or text, labels, numeric)
    if condition:
        verb, noun, rule = condition
        target = subject_table(noun)
        if target and src.owner(rule.field) == target:
            rules.append(rule)
            if verb in ("how many", "count"):
                return Plan(mode="lookup", op="count", table=target, filters=rules)
            label = identity(target)
            return row([label, rule.field]) if label else Plan(mode="handoff")

    # An exact, public metric can be looked up, ranked or added. Never
    # choose a similarly named key, hidden column, or arbitrary number.
    counters = {}
    for k in numeric:
        noun = re.sub(r"^total | count$", "", labels[k])
        if noun in COUNTERS and phrase(text, noun):
            counters[k] = noun
    if len(counters) == 1:
        key, noun = next(iter(counters.items()))
        label = identity(src.owner(key))
        metric = re.escape(noun)
        if label and re.search(
            r"\b(most|fewest|highest|lowest|least) (?:number of )?" + metric + r"\b", text
        ):
            return row(
                [label, key],
                order=key,
                limit=1,
                descending=bool(re.search(r"\b(most|highest)\b", text)),
            )
        if re.search(r"\b(?:total|sum|average|mean) (?:number of |of )?" + metric + r"\b", text):
            if filters or re.fullmatch(
                r"(?:what (?:is|are) (?:the )?)?(?:total|sum|average|mean) (?:of )?" + metric, text
            ):
                op = "avg" if re.search(r"\b(average|mean)\b", text) else "sum"
                return Plan(mode="catalog", op=op, metric=key, filters=rules)
        if label in filters and re.search(
            r"\b(how many|number of|what (?:is|are) (?:the )?) " + metric + r"\b", text
        ):
            return row([label, key])

    # Resolve a named item's hours, classification or current state against
    # that item's own columns. A related price cannot answer these questions.
    anchors = [k for k in filters if tags[k] in ("name", "location", "code")]
    if len(anchors) == 1:
        anchor = anchors[0]
        local = [k for k in keys if src.owner(k) == src.owner(anchor)]
        if re.search(
            r"\b(?:day|when)\b.*\b(?:off|closed|shut)\b|\b(?:weekly off|closed day)\b", text
        ):
            days = [
                k for k in local if tags[k] == "hours" and re.search("off|closed day", labels[k])
            ]
            if len(days) == 1:
                return row([anchor, days[0]])
        if re.match(r"^(?:which|what) ", text):
            categories = [
                k
                for k in local
                if tags[k] == "kind"
                and " " in labels[k]
                and phrase(text, labels[k])
                and k not in filters
            ]
            if len(categories) == 1:
                return row([anchor, categories[0]])
        if re.match(r"^is ", text) and " or " in text:
            states = [k for k in local if tags[k] == "state"]
            if len(states) == 1 and re.search(
                r"\b(available|unavailable|busy|open|closed|active|inactive|offline|online|occupied|vacant|ready|reserved)\b",
                text,
            ):
                return row([anchor, states[0]])

    # Group by a linked entity's display name. The SQL compiler enforces
    # a many-to-one path for counts and prevents duplicate totals.
    grouping = re.fullmatch(
        r"(?:how many|count|number of) (.+?)(?: are there| are)? (?:does each|at each|per|by|for each|in each) (.+?)(?: have)?",
        text,
    )
    if grouping:
        counted = subject_table(grouping[1])
        group = identity(subject_table(grouping[2]))
        if counted and group and src.owner(group) != counted:
            return Plan(mode="lookup", op="count", table=counted, fields=[group], filters=rules)

    # Count linked items once even if a many-to-many association has
    # several records per item. Do not expose the key in the answer.
    linked = re.fullmatch(
        r"how many (.+?) (?:are (?:there )?)?(?:on|in|through) (?:the )?(.+?) (?:at|for|in) (.+)",
        text,
    )
    if linked and len(anchors) == 1 and norm(filters[anchors[0]].value) == linked[3]:
        counted, bridge = subject_table(linked[1]), subject_table(linked[2])
        if counted and bridge and len(src.primary.get(counted, [])) == 1:
            parents = {
                src.owner(edge[0][1]) for edge in src.links if src.owner(edge[0][0]) == bridge
            }
            if {counted, src.owner(anchors[0])} <= parents:
                return Plan(
                    mode="lookup",
                    op="distinct_count",
                    metric=src.primary[counted][0],
                    filters=rules,
                )

    # Availability can be a stored Boolean rather than a stock quantity.
    has_flag = re.fullmatch(
        r"(?:how many|count|number of) (.+?) (?:have|has|are|with) (?:a |an |the )?(.+)", text
    )
    if has_flag and (target := subject_table(has_flag[1])):
        flags = [
            k
            for k in keys
            if src.owner(k) == target
            and tags[k] == "flag"
            and re.sub(r"^(?:is|has|can) ", "", labels[k]) == has_flag[2]
        ]
        if len(flags) == 1:
            return Plan(
                mode="lookup",
                op="count",
                table=target,
                filters=rules + [Rule(field=flags[0], value="true")],
            )

    # A unit-priced comparison must rank the rate with the matching denominator.
    by_unit = re.search(
        r"\b(cheapest|most expensive|least expensive|lowest|highest) (?:\w+ )?per (\w+)\b", text
    )
    if by_unit:
        rates = [k for k in keys if tags[k] == "price" and labels[k].endswith(" per " + by_unit[2])]
        if len(rates) == 1 and identities(rates[0]):
            rate = rates[0]
            return row(
                identities(rate) + [rate],
                order=rate,
                limit=1,
                descending=by_unit[1] in ("most expensive", "highest"),
            )

    if len(filters) == 1 and re.match(r"^(?:which|what) ", text):
        link = re.fullmatch(
            r"(?:which|what) (.+?) (?:is|does) (.+?) (?:at|in|from|belong to)", text
        )
        if link and norm(rules[0].value) == link[2]:
            target = identity(subject_table(link[1]))
            if target and src.owner(target) != src.owner(rules[0].field):
                return row([rules[0].field, target])

    if re.search(r"\b(where|located|region|province|district)\b", text) and len(filters) == 1:
        anchor = rules[0].field
        areas = [
            k
            for k in keys
            if src.owner(k) == src.owner(anchor)
            and labels[k] in {"region", "province", "county", "district", "city"}
        ]
        if (
            areas
            and tags[anchor] in ("name", "location")
            and any(tags[k] == "attribute" for k in areas)
            and not re.search(r"\b(price|stock|cheapest|fee|rent|under|above)\b", text)
        ):
            return row([anchor] + areas)

    # Distinguish available as a recorded status from an integer quantity.
    states = [k for k in filters if tags[k] == "state" and norm(filters[k].value) == "available"]
    if len(states) == 1 and not re.search(
        r"\b(cheapest|most|least|youngest|oldest|price|fee|under|over)\b", text
    ):
        table = src.owner(states[0])
        if re.match(r"^(how many|count|number of) ", text) and text.endswith(" available"):
            if phrase(text, norm(column_words(src.tables[table][1]))):
                return Plan(mode="lookup", op="count", table=table, filters=rules)
        group = re.search(r"\b(?:at each|per|by|for each) (.+)$", text)
        if group and re.match(r"^(how many|count|number of) ", text):
            label = identity(subject_table(group[1]))
            if label:
                return Plan(
                    mode="lookup",
                    op="count",
                    table=table,
                    fields=[label],
                    filters=rules,
                )
        if re.match(r"^(which|list|show) ", text) and identity(table):
            return row([identity(table)])

    # The geographic field belongs to the named record. Avoid projecting
    # unrelated inventory or child tables for a request about that record.
    location = re.fullmatch(
        r"(?:what|which) (city|town|region|district|province|county) (?:is|are) (.+?) (?:located )?in",
        text,
    )
    if location and len(anchors) == 1 and norm(filters[anchors[0]].value) == location[2]:
        areas = [
            k
            for k in keys
            if src.owner(k) == src.owner(anchors[0])
            and location[1] in labels[k].split()
            and tags[k] in ("city", "attribute")
        ]
        if len(areas) == 1:
            return row([anchors[0], areas[0]])

    # A property can constrain a list even without a named item.
    if len(subjects) == 1 and re.match(r"^(which|list|show) ", text):
        label = subjects[0]
        for k in keys:
            if tags[k] != "flag" or src.owner(k) != src.owner(label):
                continue
            attribute = re.sub(r"^(?:is|has|can|accept) ", "", labels[k])
            if re.fullmatch(
                r"(?:which|list|show) (?:all )?"
                + re.escape(norm(src.owner(k)))
                + r" (?:are |have |with )?(not )?"
                + re.escape(attribute),
                text,
            ):
                rules.append(Rule(field=k, value="false" if " not " in text else "true"))
                return row([label])

    # Numeric rates can be quoted per unit. Rank the requested rate itself.
    rates = [
        k for k in keys if tags[k] == "price" and " per " in labels[k] and phrase(text, labels[k])
    ]
    if len(rates) == 1 and re.search(r"\b(average|mean|avg)\b", text) and filters:
        return Plan(mode="catalog", op="avg", metric=rates[0], filters=rules)
    if len(rates) == 1 and re.search(r"\b(highest|lowest|largest|smallest)\b", text):
        rate = rates[0]
        if identities(rate):
            return row(
                identities(rate) + [rate],
                order=rate,
                limit=1,
                descending=bool(re.search(r"\b(highest|largest)\b", text)),
            )

    # A list filtered solely by a local category needs no joins to prices
    # or inventory. Joining those could omit unscheduled or unstocked entries.
    if len(subjects) == 1 and len(filters) == 1:
        subject = subjects[0]
        key, rule = next(iter(filters.items()))
        if (
            src.owner(key) == src.owner(subject)
            and tags[key] in ("attribute", "kind", "color", "material")
            and rule.op == "="
            and re.fullmatch(
                r"(?:which|list|show)(?: me)?(?: all| the)? "
                + re.escape(norm(src.owner(subject)))
                + r"(?: are| is)?(?: in| of| with)?(?: the)? "
                + re.escape(norm(rule.value))
                + r"(?: "
                + re.escape(labels[key])
                + r")?",
                text,
            )
        ):
            return row([subject])

    distinct = re.search(r"\b(?:different|distinct|unique)\s+(\w+)", text)
    if distinct and re.search(r"\b(how many|count|number of)\b", text):
        targets = [
            k
            for k in keys
            if labels[k] == distinct[1] and distinct[1] in PUBLIC and tags[k] == "attribute"
        ]
        if (
            not targets
            and len(subjects) == 1
            and distinct[1] in words(labels[subjects[0]] + " " + src.owner(subjects[0]))
        ):
            targets = subjects
        if len(targets) == 1:
            return Plan(mode="catalog", op="distinct_count", metric=targets[0], filters=rules)
    if (
        len(subjects) == 1
        and filters
        and all(tags[k] in ("city", "location") for k in filters)
        and re.match(r"^(which|list|show)\b", text)
        and not re.search(
            r"\b(price|rate|fee|under|over|below|above|cheapest|expensive|stock|available|most|least|highest|lowest|start|date|time)\b",
            text,
        )
    ):
        return row(subjects)

    # Rank stock and show the corresponding location rather than returning every site.
    stock = [k for k in keys if tags[k] == "units"]
    # A stock table can link to a site under an unfamiliar noun. Use the
    # named parent of the foreign key and rank only one row per site and item.
    at_site = re.search(
        r"^which (.+?) (?:has|have|hold|offer) (?:the )?(most|fewest|least)\b", text
    )
    if (
        at_site
        and len(stock) == 1
        and filters
        and re.search(r"\b(stock|left|remaining|available)\b", text)
    ):
        place = subject_table(at_site[1])
        label = identity(place)
        inv = src.owner(stock[0])
        covered = {
            a
            for edge in src.links
            for a, b in edge
            if src.owner(a) == inv
            and (
                src.owner(b) == place
                or any(
                    src.owner(k) == src.owner(b)
                    and tags[k] in ("name", "code")
                    and filters[k].op == "="
                    for k in filters
                )
            )
        }
        if label and src.primary.get(inv) and set(src.primary[inv]) <= covered:
            return row([label, stock[0]], order=stock[0], descending=at_site[2] == "most", limit=1)
    places = [k for k in keys if tags[k] == "location"]
    if (
        len(stock) == len(places) == 1
        and filters
        and re.search(r"\b(most|fewest|least|highest|lowest)\b", text)
        and re.search(r"\b(stock|available|left|remaining)\b", text)
        and re.search(r"\b(branch|store|outlet|location|site|venue)\b", text)
    ):
        return row(
            places + stock,
            order=stock[0],
            descending=bool(re.search("most|highest", text)),
            limit=1,
        )

    wanted = words(text)
    # Do not use the customer's item name as evidence for a feature.
    for k, f in filters.items():
        if tags[k] in ("name", "location", "code", "kind"):
            wanted -= words(f.value)
    # Superlatives like "best" require an explicit comparison dimension.
    text = re.sub(r"\bbest (?=rating|score|rated)", "highest ", text)
    text = re.sub(r"\bworst (?=rating|score|rated)", "lowest ", text)
    rank = RANK.search(text)
    if rank and rank[1] in ("shortest", "longest", "fastest", "slowest"):
        wanted.update(("duration", "turnaround", "length", "speed"))
    if rank and rank[1] in ("most recent", "latest", "newest", "earliest", "oldest"):
        wanted.update(("publication", "release", "year"))
    if (
        rank
        and rank[1] in ("youngest", "oldest")
        and any("age" in words(v) for v in labels.values())
    ):
        if rank[1] == "oldest":
            wanted.difference_update(("publication", "release", "year"))
        wanted.add("age")
    if "duration" in wanted and "long" in text.split():
        wanted.update(("length", "turnaround"))
    scores = {}
    for k, label in labels.items():
        field = words(label)
        overlap = field & wanted
        if tags[k] == "state" and filters and phrase(text, label) and k not in filters:
            scores[k] = len(field) + 1
        if tags[k] == "flag":
            terms = field - {
                "is",
                "has",
                "can",
                "include",
                "included",
                "available",
                "allowed",
                "enabled",
                "free",
                "with",
                "offer",
                "required",
                "mandatory",
                "provided",
            }
            joined = re.sub(r"^(?:is|has|can) ", "", label).replace(" ", "")
            if (
                terms
                and (terms <= wanted or (len(joined) >= 6 and joined in text.replace(" ", "")))
                and filters
                and not re.search(r"\b(which|list|show|only|without)\b", text)
            ):
                scores[k] = len(terms) + 1
        elif (
            tags[k] == "attribute"
            and src.columns[k][2] in NUMERIC
            and field & (MEASURE_UNITS | DURATION_UNITS)
            and (field - MEASURE_UNITS - DURATION_UNITS) & wanted
            and (rank or filters)
            and not re.search(r"\b(under|below|above|at least|at most)\b", text)
        ):
            scores[k] = len(overlap) + int(phrase(text, label))
        elif tags[k] in ("attribute", "date", "size", "name", "kind", "hours") and (
            overlap & PUBLIC
            or (overlap & DURATION_UNITS and phrase(text, label) and src.columns[k][2] in NUMERIC)
        ):
            if (
                tags[k] == "name"
                and label.endswith(" name")
                and not field & {"author", "director", "artist"}
            ):
                continue
            if overlap <= {
                "size",
                "year",
                "language",
                "level",
                "material",
                "origin",
                "destination",
                "color",
                "colour",
                "capacity",
                "storage",
            } and not (
                (rank and "capacity" in overlap)
                or field & {"publication", "release"}
                or label in ("language", "publication year", "release year")
            ):
                continue
            if "duration" in field and "duration" in wanted and "how long" in text:
                continue  # existing duration resolver also handles time unit aliases
            scores[k] = len(overlap) + int(phrase(text, label))
    if not scores:
        return None
    best = [k for k in scores if scores[k] == max(scores.values())]
    if len(best) != 1:
        raise ValueError("Ambiguous specification")
    key = best[0]
    if key in filters:
        return None
    ids = identities(key)
    numeric = src.columns[key][2] in NUMERIC
    if numeric:
        threshold = re.search(
            r"\b(more than|less than|above|below|under|over|at least|at most) (\d+) (\w+)",
            text,
        )
        if threshold and threshold[3] in words(labels[key]):
            op = {
                "at least": ">=",
                "at most": "<=",
                "more than": ">",
                "above": ">",
                "over": ">",
            }.get(threshold[1], "<")
            rules.append(Rule(field=key, op=op, value=threshold[2]))
            return row(ids + [key])
        if re.search(r"\b(average|mean|avg)\b", text):
            return Plan(mode="catalog", op="avg", metric=key, filters=rules)
    if (
        rank
        and ids
        and (numeric or tags[key] == "date")
        and not re.search(r"\b(most expensive|highest price|lowest price)\b", text)
    ):
        desc = rank[1] in (
            "highest",
            "tallest",
            "heaviest",
            "largest",
            "longest",
            "most",
            "most recent",
            "latest",
            "newest",
            "slowest",
        )
        if "age" in words(labels[key]) and rank[1] in ("oldest", "youngest"):
            desc = rank[1] == "oldest"
        if "speed" in words(labels[key]) and rank[1] in ("fastest", "slowest"):
            desc = not desc
        return row(ids + [key], order=key, descending=desc, limit=1)
    if (
        filters
        and (
            phrase(text, labels[key])
            or re.search(r"\b(what|which|who|how|does|is|can|tell|do|when)\b", text)
        )
        and not re.search(r"\b(cheapest|price|cost|stock|under|over|fee|fare|average)\b", text)
    ):
        return row(ids + [key])
    return None


def paired_total(db, src, tags, message):
    """Compute a basket or price difference only for two unambiguous catalog entries."""
    from decimal import Decimal
    from answers import catalog_query, display
    from intent import QUANTITIES
    from language import column_words, label_columns, label_values, norm
    from planner import validate

    text = norm(message)
    text = re.sub(
        r"^how much (more|less) (is|does) (.+) per (\w+)$", r"how much \1 per \4 \2 \3", text
    )
    unit = re.match(r"^how much (?:more|less) per (\w+) (?:is|does) ", text)
    if unit:
        operation, separator = "compare", " than "
    elif re.search(r"\b(?:save|saving|difference)\b", text) and " instead of " in text:
        operation, separator = "save", " instead of "
    elif re.search(r"\b(?:total|combined|together|altogether)\b", text) and " and " in text:
        operation, separator = "total", " and "
    else:
        return None
    if text.count(separator) != 1:
        return None
    left, right = text.split(separator)
    fields = [
        k
        for k in label_columns(src, tags)
        if tags[k] in ("name", "code")
        and not PRIVATE.search(k)
        and (tags[k] != "code" or re.search(r"sku|part_number|product_code|item_code", k, re.I))
    ]
    labels = label_values(db, src, fields, message)
    totals, metrics = [], []
    for part in (left, right):
        hits = [
            (k, v)
            for k, vs in labels.items()
            for v in vs
            if norm(v) and (" " + norm(v) + " ") in (" " + part + " ")
        ]
        if len(hits) != 1:
            return None
        k, value = hits[0]
        prefix, suffix = part.split(norm(value), 1)
        # Reject additional qualifiers such as a site or size rather than
        # adding two broader lookups that ignore a requested condition.
        if suffix.strip() not in ("", "together", "altogether", norm(src.owner(k))):
            return None
        words = prefix.split()
        n = 1
        if words and (words[-1].isdigit() or words[-1] in QUANTITIES):
            token = words.pop()
            n = int(token) if token.isdigit() else QUANTITIES[token]
        if not 1 <= n <= 100000:
            return None
        if unit:
            if words and " ".join(words) != unit[0].strip():
                return None
        elif words and not re.fullmatch(
            r"(?:how much (?:would|will|does) it cost to (?:get|buy|adopt|order|purchase)|how much for|"
            r"how much (?:do|will|would|can) i save (?:by|when) (?:buying|getting|choosing)|"
            r"(?:what is )?(?:the )?(?:total|combined)(?: price| cost)? (?:for|of))",
            " ".join(words),
        ):
            return None
        rates = [
            f
            for f in src.columns
            if src.owner(f) == src.owner(k)
            and tags[f] == "price"
            and not PRIVATE.search(f)
            and src.columns[f][2] in NUMERIC
        ]
        if unit:
            rates = [
                f
                for f in rates
                if norm(column_words(src.columns[f][1])).endswith(" per " + unit[1])
                or {
                    "daily": "day",
                    "hourly": "hour",
                    "monthly": "month",
                    "weekly": "week",
                    "yearly": "year",
                }.get(norm(column_words(src.columns[f][1])).split()[0])
                == unit[1]
            ]
        if len(rates) != 1:
            return None
        rate = rates[0]
        plan = Plan(
            mode="catalog",
            fields=[k, rate],
            filters=[Rule(field=k, value=value)],
            limit=2,
        )
        validate(src, plan, message, [])
        rows = catalog_query(db, src, tags, plan)
        if len(rows) != 1 or rows[0].get(rate) is None:
            return None
        totals.append(Decimal(str(rows[0][rate])) * n)
        metrics.append(rate)
    if metrics[0] != metrics[1]:
        return None
    a, b = totals
    if operation == "total":
        return f"Total: {display(a)} + {display(b)} = {display(a + b)}"
    if operation == "save":
        if a > b:
            return f"The first option costs {display(a - b)} more."
        return f"Savings: {display(b)} - {display(a)} = {display(b - a)}"
    if a == b:
        return f"Both cost {display(a)} per {unit[1]}."
    return f"The first costs {display(abs(a - b))} {'more' if a > b else 'less'} per {unit[1]}."


def compare_prices(db, src, tags, match):
    """Compare only two uniquely resolved catalog items with the same price column."""
    from decimal import Decimal
    from answers import catalog_query, display
    from language import local_plan
    from planner import validate

    results = []
    for item in match.group(2, 3):
        question = "What is the price of " + item
        plan = local_plan(db, src, tags, [question])
        if (
            not plan
            or plan.mode != "catalog"
            or plan.op != "rows"
            or plan.policy
            or plan.order is None
            or plan.limit == 1
        ):
            return None
        if not any(tags[f.field] in ("name", "code") for f in plan.filters):
            return None
        validate(src, plan, question, [])
        rows = catalog_query(db, src, tags, plan)
        if len(rows) != 1 or rows[0].get(plan.order) is None:
            return None
        results.append((plan.order, Decimal(str(rows[0][plan.order]))))
    (key, a), (other, b) = results
    if key != other:
        return None
    relation = "more" if a > b else "less"
    return (
        f"{display(a)} vs {display(b)}. The first costs {display(abs(a - b))} {relation}."
        if a != b
        else f"Both cost {display(a)}."
    )
