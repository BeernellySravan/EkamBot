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
        if len(w) > 3
        and w.endswith("s")
        and not w.endswith(("ss", "us"))
        and w not in {"does", "this", "his", "has", "across", "plus", "was", "yes", "always"}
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


def column_words(name):
    return re.sub(r"(?<=[a-z])(?=[A-Z])", "_", name).lower().replace(" ", "_")


def role(t, c, typ):
    c = column_words(c)
    t = t.lower()
    if re.search(r"policy|policies|rules|faq|terms", t):
        return (
            "body" if re.search("text|answer|description|detail|content|body|value", c) else "topic"
        )
    if re.search(r"(_id|^id|_ref)$", c):
        return "ref"
    if re.search("sku|code|number|_no$|^pnr$|^reference$", c):
        return "code"
    if typ == "boolean" and re.search("is_sell|purchas|can_order|for_sale|is_active|^active$", c):
        return "enabled"
    if re.search(r"status|^state$", c) and not re.search("store|branch|location", t):
        return "state"
    if typ == "boolean":
        return "flag"
    if typ == "date" or typ.startswith("timestamp"):
        return "date"
    if typ.startswith("time") or re.search(
        "opens?_at|clos(es|ing)?_at|day_off|weekly_off|hours|timing", c
    ):
        return "hours"
    if re.search(r"origin|destination|departure_from|^from_|^to_|carrier|operator|^route", c):
        return "route"
    if re.search("warrant|guarantee", c):
        return "warranty"
    if re.search("msrp|mrp|rrp|original_price|list_price|regular_price", c):
        return "list"
    if typ != "boolean" and re.search(
        "qty|quantity|stock|on_hand|left|remaining|vacanc|capacity_available|unsold|available|free_(?:seat|room|slot|unit)|_free|open_slots|units|^inventory$|in_hand|balance_qty|^seats_open$",
        c,
    ):
        return "units"
    # A descriptive label can contain a word such as "charge" or "rent".
    # Only numerical fields can support arithmetic and price comparisons.
    if typ in {
        "integer",
        "smallint",
        "bigint",
        "numeric",
        "real",
        "double precision",
        "money",
    } and re.search(
        "price|fare|cost|rate|fee|amount|charge|total|retail|_inr$|_usd$|_eur$|rent|tariff|tuition|^inr$|_rupees$",
        c,
    ):
        if re.search("list_|original|regular_price", c):
            return "list"
        return "price"
    if re.search(r"(?:^|_)(?:city|town|district|neighbourhood|locality)(?:_|$)", c):
        return "city"
    if re.search("phone|address|contact|email", c):
        return "contact"
    if not typ.startswith(("int", "bigint", "smallint")) and (
        re.search(
            "branch|outlet|location|store|office|venue|centre|center|hotel|property|depot|studio|campus",
            c,
        )
        or (
            re.search("name|label|title", c)
            and re.search(
                "store|branch|office|location|outlet|hotel|propert|venue|centre|depot|studio|campus|warehouse|showroom|dealer|clinic|center",
                t,
            )
        )
    ):
        return "location"
    if re.search("opens?|clos|day_off|weekly_off|hours|timing", c):
        return "hours"
    if re.search("colou?r|shade|finish|^hue$|^tint$", c):
        return "color"
    if re.search("size|dimension|capacity|configuration|memory|_gb$|max_guest", c):
        return "size"
    if re.search("category|type|class|family|kind|section|department|style|cabin|tier|diet", c):
        return "kind"
    if c.endswith("_name") and norm(c[:-5]) == norm(t):
        return "name"
    if re.search("material|fabric|composition|made_of|constructed_from|^textile$", c):
        return "material"
    if re.search(
        r"name|label|title|model|^topic$|physician|brand|instructor|^doctor$|^item$|^service$|^product$|^dish$|^course$|^artist$",
        c,
    ):
        return "name"
    return "attribute"


def similar(a, b):
    if min(len(a), len(b)) < 3 or not a.isalpha() or not b.isalpha():
        return False
    if len(a) == len(b) and len(a) >= 5:
        # Only use a transposition if find_label can resolve it unambiguously.
        different = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
        if len(different) == 2:
            i, j = different
            if j == i + 1 and (a[i], a[j]) == (b[j], b[i]):
                return True
    if len(a) + 1 == len(b) and any(b[:i] + b[i + 1 :] == a for i in range(1, len(b) - 1)):
        return True
    return abs(len(a) - len(b)) <= 1 and SequenceMatcher(None, a, b).ratio() >= 0.87


def find_label(text, labels, tag, subject_words=frozenset()):
    """Match full labels first, then distinctive words, then a unique near spelling."""
    forms = set(map(norm, labels)) - {""}
    hits = [v for v in forms if phrase(text, v)]
    if hits:
        best = max(hits, key=lambda v: (len(v), v))
        # A noun in the category can also occur as a size. A measurement is
        # a stronger size constraint when only one dimension is specified.
        dimensions = [v for v in hits if re.search(r"\d", v)]
        if (
            tag == "size"
            and len(dimensions) == 1
            and not re.search(r"\b(or|and|vs|versus)\b", text)
        ):
            return dimensions[0]
        if any(not phrase(best, v) for v in hits):
            raise ValueError("Multiple choices for one field")
        return best
    # An entity noun may also occur inside an unrelated business name.
    # Preserve exact labels above, but do not use that noun as partial evidence.
    parts = (
        set(text.split())
        - subject_words
        - {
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
    )
    if tag in (
        "name",
        "size",
        "location",
        "color",
        "kind",
        "material",
        "attribute",
        "city",
    ):
        overlap = {
            w for v in forms for w in v.split() if len(w) >= 3 and w in parts and not w.isdigit()
        }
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
            "state",
        ):
            continue
        if kind not in ("character varying", "character", "text", "citext"):
            continue
        if table_kind(table) != "public":
            continue
        if re.search(r"note|comment|description|details|content|message|review", col, re.I):
            continue
        if any(k == a for link in src.links for a, _ in link):
            continue
        yield k


def modifier_text(text, tags, labels):
    """Give a complete catalog label ownership of its words.

    For example, a 'family room' must not add a 'family' rate filter.
    A second, independently mentioned 'family' still applies.
    """
    phrases = {
        form
        for k, values in labels.items()
        if tags[k] in ("name", "kind")
        for v in values
        if " " in (form := norm(v)) and phrase(text, form)
    }
    for form in sorted(phrases, key=lambda s: (-len(s), s)):
        text = re.sub(r"(?<!\w)" + re.escape(form) + r"(?!\w)", " ", text)
    return " ".join(text.split())


def lookups(src, tags, text, labels):
    matches = {}
    modifiers = modifier_text(text, tags, labels)
    subject_words = {
        word
        for table, (_, raw) in src.tables.items()
        if table_kind(table) == "public" and phrase(text, norm(column_words(raw)))
        for word in norm(column_words(raw)).split()
    }
    # A requested field such as "city" should not select an item
    # whose multi-word name happens to contain that field.
    requested = re.match(r"^(?:what|which) (\w+) (?:is|are) ", text)
    if requested and any(norm(column_words(v[1])) == requested[1] for v in src.columns.values()):
        subject_words.add(requested[1])
    for k, values in labels.items():
        tag = tags[k]
        col = src.columns[k][1]
        if tag == "code" and not re.search(r"\w\d|\d\w", text):
            continue
        search = modifiers if tag in ("size", "color", "material", "attribute") else text
        if tag == "route" and re.search("origin|destination|departure_from|^from_|^to_", col, re.I):
            pieces = re.split(r"\s+(?:to|se)\s+", text, maxsplit=1)
            origin = re.search("origin|departure_from|^from_", col, re.I)
            if len(pieces) == 2:
                search = pieces[0 if origin else 1]
            elif re.search(r"\b(from|depart|leaving|leave)\b", text) and not origin:
                continue
            elif re.search(r"\b(arrive|arriving|reach)\b", text) and origin:
                continue
        if tag == "state" and " or " in text:
            continue
        # Asking for a multiword property must not match a fragment of a
        # category value ("type" in a label such as "Type A", for example).
        field_label = norm(column_words(col))
        if tag == "kind" and " " in field_label and phrase(search, field_label):
            search = re.sub(r"\b" + re.escape(field_label) + r"\b", " ", search)
        ignored = subject_words if tag in ("name", "location") else frozenset()
        value = find_label(search, values, tag, ignored)
        if not value and tag == "kind" and phrase(search, "vegetarian"):
            value = find_label("veg", values, tag)
        if not value:
            continue
        raw = [v for v in values if norm(v) == value]
        if (
            tag == "name"
            and not raw
            and value in (norm(src.owner(k)), norm(col).removesuffix(" name"))
        ):
            continue
        # A simple shade can appear alone in one product family and as
        # part of a finish in another. Match whole words, not substrings.
        if (
            tag == "color"
            and value.isalpha()
            and any(phrase(norm(v), value) and norm(v) != value for v in values)
        ):
            matches[k] = Rule(field=k, op="word", value=value)
        elif len(raw) == 1:
            matches[k] = Rule(field=k, value=raw[0])
        else:
            partial = [v for v in values if phrase(norm(v), value)]
            if len(partial) == 1:
                matches[k] = Rule(field=k, value=partial[0])
            elif partial and all(value in v.lower() for v in partial):
                matches[k] = Rule(field=k, op="contains", value=value)
    # A spelling correction inside a compound name must not also create a
    # second, fuzzy qualifier. Keep any independently supplied exact qualifier.
    compounds = [
        norm(rule.value)
        for k, rule in matches.items()
        if tags[k] in ("name", "kind") and " " in norm(rule.value)
    ]
    for k in list(matches):
        if tags[k] in ("size", "color", "material", "attribute"):
            value = norm(matches[k].value)
            if not phrase(modifiers, value) and any(phrase(c, value) for c in compounds):
                del matches[k]
    # Words like "open" and "closed" may belong to the question about
    # hours rather than a state filter on an unrelated child record.
    if re.search(
        r"\b(?:closed day|weekly off|what day|which day|what time|opening time|closing time)\b",
        text,
    ):
        for key in list(matches):
            if tags[key] == "state" and norm(matches[key].value) in ("open", "closed"):
                if any(
                    tags[k] in ("name", "location") and src.owner(k) != src.owner(key)
                    for k in matches
                ):
                    del matches[key]
    # The same modifier can occur in disconnected catalogues. Only drop
    # the duplicate when the identified subject already carries that filter.
    anchors = {k: f for k, f in matches.items() if tags[k] in ("name", "kind", "code")}
    if anchors:
        group = public_scope(src, anchors, text)
        selected = {(tags[k], norm(f.value)) for k, f in matches.items() if src.owner(k) in group}
        matches = {
            k: f
            for k, f in matches.items()
            if src.owner(k) in group or (tags[k], norm(f.value)) not in selected
        }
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
    if re.search(
        "order|booking|reservation|shipment|invoice|transaction|appointment|payment|service_request|purchase",
        t,
        re.I,
    ):
        return "record"
    return "public"


def fields_for(src, tags, *roles, scope="public"):
    return [k for k, tag in tags.items() if tag in roles and table_kind(src.owner(k)) == scope]


def public_scope(src, filters, text):
    """Avoid unrelated lookup tables and never traverse sales records for a catalogue join."""
    public = {t for t in src.tables if table_kind(t) == "public"}
    roots = {src.owner(k) for k in filters}
    if not roots:
        roots = {t for t in public if phrase(text, norm(t))}
    if not roots:
        return public
    reached = {sorted(roots)[0]}
    while True:
        old = len(reached)
        for edge in src.links:
            pair = set(map(src.owner, edge[0]))
            if pair <= public and reached & pair:
                reached.update(pair)
        if old == len(reached):
            break
    if not roots <= reached:
        raise ValueError("Labels describe unrelated subjects")
    return reached


def requested_feature(src, tags, text, scope):
    """Only answer a feature question from a column which actually describes it."""
    for phrase_re, field_re in (
        (r"how far|distance", r"distance|range_km"),
        (r"cashback", r"cash_?back"),
        (r"electricity", r"electricity"),
        (r"square feet|sq ft|sqft", r"sq_?ft|square_feet"),
        (r"people .*seat|seating capacity", r"seat.*capacity|max_people"),
        (r"how long .*run", r"duration|length"),
        (r"occupied or vacant|vacant or occupied", r"status|occupancy"),
        (r"(?:when|what date).*available from", r"available_from|availability_date"),
        (r"insurance", r"insurance"),
        (r"parking", r"parking"),
        (r"breakfast included|include breakfast", r"breakfast"),
        (r"pet|dog", r"pet|dog"),
        (r"stylus", r"stylus"),
        (r"bathtub", r"bathtub"),
        (r"meal voucher", r"voucher"),
        (r"luggage|baggage", r"luggage|baggage"),
        (r"calorie", r"calorie|kcal"),
        (r"battery life|battery last", r"battery"),
        (r"check out time|checkout time", r"check_?out"),
        (r"check in time|checkin time", r"check_?in"),
        (r"wi fi|wifi", r"wi_?fi"),
        (r"weight|weigh", r"weight|_kg$"),
        (r"duration|how long does .*last", r"duration|minute|length"),
        (r"rating|rated|star rating", r"rating|stars?"),
        (r"waterproof", r"waterproof"),
        (r"wheelchair|accessible", r"wheelchair|accessible"),
        (r"allergy|allergen", r"allerg"),
        (r"vegan", r"vegan|diet"),
        (r"gluten free", r"gluten"),
    ):
        if re.search(r"\b(?:" + phrase_re + r")\b", text):
            found = [
                k
                for k in tags
                if src.owner(k) in scope and re.search(field_re, src.columns[k][1], re.I)
            ]
            if len(found) != 1:
                raise ValueError("Unknown or ambiguous feature")
            return found[0]
    # Recognize public specifications even with prefixes and unit suffixes.
    for term in (
        "certificate",
        "gearbox",
        "withdrawal",
        "balance",
        "interest",
        "deposit",
        "transmission",
        "mileage",
        "bandwidth",
        "speed",
        "altitude",
        "elevation",
        "amenity",
    ):
        if phrase(text, term) and not re.search(r"\b(add|plus|combined)\b", text):
            found = [
                k
                for k in tags
                if src.owner(k) in scope
                and phrase(norm(column_words(src.columns[k][1])), term)
                and tags[k] in ("attribute", "flag", "size", "price")
                and not re.search(
                    "internal|private|customer|staff|vendor|supplier|admin|account",
                    k,
                    re.I,
                )
            ]
            if len(found) != 1:
                raise ValueError("Unverified specification")
            return found[0]
    return None


def catalog_detail(src, tags, text, filters):
    """Read an explicitly named specification on the identified item itself."""
    # Limit open-ended field matching to customer-facing specifications.
    # Never treat an arbitrary column name as permission to display its value.
    detail = r"\b(connector|language|format|diameter|width|height|depth|length|resolution|voltage|frequency|edition|year|level|compatibility|interface|wattage)\b"
    if not re.search(r"\b(what|which|tell me|show me)\b", text) or not re.search(detail, text):
        return None
    subjects = {src.owner(k) for k in filters if tags[k] in ("name", "code")}
    matches = []
    mentioned = False
    for k in fields_for(src, tags, "attribute"):
        table, column, typ = src.columns[k]
        label = norm(column_words(column))
        if " " not in label or not phrase(text, label) or not re.search(detail, label):
            continue
        mentioned = True
        if table not in subjects or re.search(
            r"\b(internal|admin|customer|staff|employee|member|user|private|supplier|vendor|access|security|account|owner|birth|audit|note|risk|profit|margin)\b",
            norm(column_words(table)) + " " + label,
        ):
            continue
        if typ in (
            "text",
            "character varying",
            "character",
            "citext",
            "integer",
            "bigint",
            "smallint",
            "numeric",
            "real",
            "double precision",
        ):
            matches.append(k)
    if len(matches) > 1:
        raise ValueError("Ambiguous product detail")
    if not matches:
        # A request for a missing specification must not degrade into a price list.
        if mentioned or re.search(
            r"\b(?:what (?:is|s)|which|show me|tell me) (?:the |its )?\w+ " + detail,
            text,
        ):
            raise ValueError("Unverified product detail")
        return None
    return matches[0]


def asks_material(text):
    return bool(
        re.search(
            r"\b(?:what|which|kya)\b.*\b(?:material|fabric|composition|textile|made (?:of|from)|constructed (?:of|from))\b|"
            r"\b(?:material|composition|fabric) (?:of|for|kya)\b",
            text,
        )
    )


def asks_timing_comparison(text):
    return bool(
        re.search(
            r"\b(late|delayed|delay|on time|early|ahead of schedule|behind schedule|"
            r"before (?:the )?(?:deadline|promised|scheduled)|after (?:the )?(?:deadline|promised|scheduled))\b",
            norm(text),
        )
    )


def record_query(src, tags, ref, topic, text, subject):
    ids = fields_for(src, tags, "ref", "code", scope="record")
    ids = [
        k
        for k in ids
        if src.primary.get(src.owner(k)) == [k]
        or re.fullmatch(
            r"(?:order|booking|reservation|invoice|ticket|tracking|appointment|shipment|request)_?(?:id|no|code|ref|number)",
            src.columns[k][1],
            re.I,
        )
    ]
    if subject:
        matches = [k for k in ids if subject in src.owner(k).lower()]
        if matches:
            ids = matches
    if re.search("[a-z]", ref, re.I):
        ids = [
            k
            for k in ids
            if src.columns[k][2] in ("text", "character varying", "character", "citext")
        ]
    else:
        numeric = [k for k in ids if src.columns[k][2] in ("integer", "bigint", "smallint")]
        if numeric:
            ids = numeric
    if len(ids) != 1:
        return None
    key = ids[0]
    where = [Rule(field=key, value=ref)]
    targets = {src.owner(key)}
    # Follow only the referenced record, its line items and their public parents.
    for edge in src.links:
        child, parent = map(src.owner, edge[0])
        if parent in targets and table_kind(child) == "line":
            targets.add(child)
    for _ in range(len(src.tables)):
        before = len(targets)
        for edge in src.links:
            child, parent = map(src.owner, edge[0])
            if child in targets and table_kind(parent) == "public":
                targets.add(parent)
        if len(targets) == before:
            break

    def related(*roles, scope="public"):
        return [k for k in fields_for(src, tags, *roles, scope=scope) if src.owner(k) in targets]

    fields = [key] + related("state", "date", scope="record")
    if topic in ("return", "warranty") or re.search(
        "what did|which item|what.*(?:contain|buy|purchase)|order item", text
    ):
        items = related("name", "size", "color") + related("name", "units", "price", scope="line")
        if not items:
            return None
        fields += items
        if topic == "warranty":
            fields += related("warranty")
    elif not topic:
        fields += related("location")
        fields += related("price", scope="record")
        if len(fields) == 1:
            return None
    return Plan(mode="record", fields=fields[:14], filters=where, policy=topic)


def reject(text):
    return re.search(
        r"\b(?:custom|bespoke|made to order|personalized|future|new release|launch|"
        r"coming soon|delivery time|how long.*deliver|deliver.*how long|"
        r"come with extra|fit in my|restock date|when.*restock|price match|special request)\b",
        text,
    )


def unknown_description(text, tags, filters):
    """Reject missing qualifiers instead of pricing a broader product family."""
    from intent import QUANTITIES

    terms = {word for f in filters.values() for word in tokens(f.value)}
    dimension = re.search(r"\b(\d+) (seater|door|gb|ft|inch|cm|kg|ml)\b", text)
    if dimension and any(tags[k] == "size" for k in filters):
        if not any(
            dimension[1] in tokens(f.value) for k, f in filters.items() if tags[k] == "size"
        ):
            return True
    # In 'price of the Prism camera', recognizing 'camera' alone leaves
    # the actual subject unverified. Spelling matches are already resolved.
    specific = re.search(
        r"\b(?:price|cost|rate|fare|warranty) (?:of|for|on) (?:a |an |the )?([a-z]{3,})\b",
        text,
    )
    if specific and any(tags[k] == "kind" for k in filters):
        word = specific[1]
        if (
            word not in QUANTITIES
            and word
            not in terms
            | {
                "all",
                "your",
                "any",
                "our",
                "this",
                "that",
                "each",
                "one",
                "every",
                "both",
                "cheapest",
                "new",
            }
            and not any(similar(word, t) for t in terms)
        ):
            return True
    return False


def local_plan(db, src, tags, messages, labels=None):
    from intent import date_value, measure_filters, select_operation

    message = messages[-1]
    text = norm(message)
    text = re.sub(r"\bkis din band\b", "closed day", text)
    from schema_match import explicit_measure

    measure = explicit_measure(src, tags, text, message)
    if measure:
        return measure
    # A table's record count is independent of any quantity stored in each row.
    # Match complete, unfiltered requests before label matching or stock summation.
    records = re.fullmatch(
        r"(?:how many|count(?: the)?|(?:what is the )?(?:total )?number of) (?:total )?"
        r"(?:(.+?) (?:row|record|entry)(?: are there)?|"
        r"(?:row|record|entry)(?: are there| are)? in (?:the )?(.+?)(?: table)?)"
        r"(?: in total| altogether)?",
        text,
    )
    if records:
        subject = records[1] or records[2]
        matches = [
            t
            for t, (_, name) in src.tables.items()
            if table_kind(t) == "public" and norm(column_words(name)) == subject
        ]
        if len(matches) == 1:
            return Plan(mode="lookup", op="count", table=matches[0])
        return None

    # In a standalone total, "units" is a measure, even if a catalog label
    # also contains "unit". Leave follow-ups to the normal context resolver.
    if len(messages) == 1 and re.fullmatch(
        r"(?:how many (?:stock )?unit(?: are)? (?:left|remaining|in stock|available)"
        r"(?: in total| altogether| across all stores?)?|total (?:stock )?unit (?:left|in stock))",
        text,
    ):
        units = fields_for(src, tags, "units")
        if len(units) != 1:
            return None
        return Plan(mode="lookup", op="sum", metric=units[0])

    # Named inventory measures should be summed across sites, independent
    # of the unit's business name. Do not silently drop a site predicate.
    inventory = re.fullmatch(
        r"(?:how many|total) (.+?) (?:are (?:there )?)?in stock across all (.+)", text
    )
    if inventory:
        nouns = {
            norm(column_words(name)): t
            for t, (_, name) in src.tables.items()
            if table_kind(t) == "public"
        }
        if inventory[1] in nouns and inventory[2] in nouns:
            units = fields_for(src, tags, "units")
            if len(units) == 1:
                root = src.owner(units[0])
                linked = {src.owner(e[0][1]) for e in src.links if src.owner(e[0][0]) == root}
                if {nouns[inventory[1]], nouns[inventory[2]]} <= linked | {root}:
                    return Plan(mode="lookup", op="sum", metric=units[0])
    # A stored add-on price takes precedence over the general policy topic.
    extra_terms = {
        norm(column_words(src.columns[k][1])).split()[0]
        for k in fields_for(src, tags, "price")
        if re.match(
            r"(installation|setup|activation|registration|joining|delivery|shipping|service)_(fee|charge|cost)",
            column_words(src.columns[k][1]),
        )
    }
    omitted = {
        term
        for term in extra_terms
        if re.search(r"\b(?:excluding|without) (?:the )?" + term + r"\b", text)
    }
    for term in omitted:
        text = re.sub(
            r"\b(?:excluding|without) (?:the )?" + term + r"(?: fee| charge| cost)?\b",
            "",
            text,
        ).strip()
    topic = policy_topic(text)
    if any(phrase(text, term) for term in extra_terms) and re.search(
        r"\b(free|fee|cost|charge|how much)\b", text
    ):
        topic = ""
    follow = is_follow_up(text)
    if len(messages) == 1 and needs_context(message):
        return None
    reference = r"\b(?:order|booking|reservation|invoice|ticket|appointment|shipment|request)(?:\s+(?:id|no\.?|number|ref|code))?\s*[:#-]?\s+([a-z]*-?\d+[a-z0-9-]*)\b"
    refs = re.findall(reference, message.replace("#", " "), re.I)
    if len(refs) > 1:
        return None
    if not refs and (
        (
            follow
            and re.search(
                r"\b(it|its|that|same|them|those|my order|did i pay|was i charged)\b",
                text,
            )
        )
        or asks_timing_comparison(text)
    ):
        previous_ref = only_recent_record(messages[:-1], reference)
        if previous_ref:
            refs = [previous_ref]
    if refs:
        subjects = re.findall(
            r"\b(order|booking|reservation|invoice|ticket|appointment|shipment|request)\b",
            norm(" ".join(messages)),
        )
        return record_query(src, tags, refs[-1], topic, text, subjects[-1] if subjects else "")
    if asks_timing_comparison(text) and re.search(
        r"\b(order|shipment|invoice|booking|reservation|appointment|it)\b", text
    ):
        return None
    if re.search(
        r"\b(?:my|track|where is|status of|list all|show all) (?:my )?(?:order|reservation|invoice|booking|shipment)\b",
        text,
    ):
        return None
    if reject(text):
        return None

    scope = set(src.tables)

    def cols(*kinds):
        return [k for k in fields_for(src, tags, *kinds) if src.owner(k) in scope]

    guards = (
        (r"\b(time of day|what time|start time)\b", r"time|open|clos|hour|start"),
        (r"\b(deliver|delivery|shipping|ship to)\b", r"delivery|shipping"),
    )
    if not topic and any(
        re.search(pattern, text)
        and not any(
            table_kind(src.owner(k)) == "public" and re.search(needed, k.lower())
            for k in src.columns
        )
        for pattern, needed in guards
    ):
        return None
    if labels is None:
        labels = label_values(db, src, list(label_columns(src, tags)), " ".join(messages))
    filters = lookups(src, tags, text, labels)
    if not topic and re.search(r"\b(price|how much|cost|fee|fare|kitne ka)\b", text):
        if not fields_for(src, tags, "price", "list") and not re.search(
            r"\b(stock|left|weight|duration|available)\b", text
        ):
            if re.search(r"\b(price|cost|fee|fare|ticket|admission)\b", text):
                return None
    if "safe for" in text:
        # Only report an explicit catalog flag for the requested audience.
        # A price, general compatibility flag or description cannot establish safety.
        audience = re.search(r"\bsafe for (?:a |an |the )?(\w+)$", text)
        names = [k for k in filters if tags[k] == "name"]
        flags = [
            k
            for k in cols("flag")
            if audience
            and table_kind(src.owner(k)) == "public"
            and norm(column_words(src.columns[k][1])).removeprefix("is ")
            in (f"{audience[1]} safe", f"safe for {audience[1]}")
        ]
        if len(flags) != 1 or len(names) != 1 or src.owner(flags[0]) != src.owner(names[0]):
            return None
        return Plan(mode="catalog", fields=names + flags, filters=list(filters.values()))
    if filters and not topic:
        # Some questions need facts that a price or product label cannot establish.
        # Match the requested property against accessible fields before fallback.
        fields = [
            norm(column_words(src.columns[k][1]))
            for k in tags
            if table_kind(src.owner(k)) == "public"
        ]
        if re.search(r"\b(contain|friendly|compatible|suitable)\b", text):
            terms = re.split(r"\b(?:contain|friendly|compatible|suitable)\b", text)[-1].split()
            qualifiers = set(terms) - {"any", "a", "the", "for", "with", "to", "added"}
            if not any(qualifiers.intersection(label.split()) for label in fields):
                return None
    # A product match alone cannot establish a facility, included accessory,
    # creator, package contents or a future release. Only allow an explicitly
    # supported property to continue to the normal public field resolver.
    if filters and not topic:
        if re.search(
            r"\b(?:coming out|next .+ (?:released|launching)|who will|who is going to)\b", text
        ):
            return None
        # If the user asks for a business name, require the entity to
        # be a directly referenced public table. Never infer staff identity.
        if re.match(r"^who ", text) and len(filters) == 1:
            from schema_match import PRIVATE

            anchor = next(iter(filters))
            parents = {
                src.owner(edge[0][1])
                for edge in src.links
                if src.owner(edge[0][0]) == src.owner(anchor)
            }
            business = [
                k
                for k in cols("name", "location")
                if src.owner(k) in parents
                and not PRIVATE.search(k)
                and phrase(text, norm(column_words(src.columns[k][1])))
                and len(norm(column_words(src.columns[k][1])).split()) > 1
            ]
            if len(business) == 1 and tags[anchor] == "name":
                return Plan(
                    mode="lookup", fields=[anchor, business[0]], filters=list(filters.values())
                )
        if re.match(r"^who ", text) and not re.search(
            r"\b(?:wrote|written|author|artist|director|directed|composer|publisher|instructor|doctor|physician|teach|teache|teaches)\b",
            text,
        ):
            return None
        enquiry = re.search(
            r"^(?:is|are) there (?:an? |any )?(.+?) (?:at|in|near|inside) "
            r"|^(?:is|are) (.+?) (?:supplied|provided|included) (?:at|in|with|by|for) ",
            text,
        )
        if enquiry:
            requested_words = set((enquiry[1] or enquiry[2]).split()) - {"a", "the", "any", "free"}
            if (
                not any(requested_words <= set(label.split()) for label in fields)
                and not any(requested_words <= set(tokens(rule.value)) for rule in filters.values())
                and not any(requested_words <= set(tokens(raw)) for _, raw in src.tables.values())
            ):
                return None
        if re.match(r"^(what|which) .*\binside\b", text) and not any(
            {"content", "ingredient", "component"} & set(label.split()) for label in fields
        ):
            return None
    # A permission question needs explicit evidence, not just a matching place.
    if re.match(r"^(?:can|may|could) (?:i|we) (?:take|bring|use|wear|carry|record|film)\b", text):
        if not any(
            tags[k] == "flag" and phrase(text, norm(src.columns[k][1])) for k in cols("flag")
        ):
            return None
    # An unreferenced tracking identifier is not a public catalogue label.
    if re.search(r"^(?:which|list|show|cheapest|most expensive)\b", text):
        for k in cols("code"):
            if (
                re.search("tracking|confirmation|reservation", k, re.I)
                and phrase(text, norm(src.owner(k)))
                and k not in filters
                and not any(src.owner(n) == src.owner(k) for n in cols("name"))
            ):
                return None
    # Do not substitute a price for a requested fact absent from the schema.
    if not topic and filters:
        descriptions = {
            norm(column_words(src.columns[k][1]))
            for k in src.columns
            if table_kind(src.owner(k)) == "public"
        }
        if re.search(r"\b(bio|biography|profile|background)\b", text) and not any(
            phrase(text, name) and re.search(r"\b(bio|biography|profile|background)\b", name)
            for name in descriptions
        ):
            return None
        if re.search(r"\b(delivery|arrival|dispatch|shipping) date\b", text) and not any(
            tags[k] == "date" and phrase(text, norm(column_words(src.columns[k][1])))
            for k in cols("date")
        ):
            return None
        requested = text
        for rule in filters.values():
            requested = re.sub(r"\b" + re.escape(norm(rule.value)) + r"\b", "", requested)
        spec = re.search(r"\b(\w+) (size|weight|height|width|capacity)\b", requested)
        if spec and not any(spec[2] in name.split() for name in descriptions):
            return None

    # Do not answer a benefit or inclusion question with unrelated catalog prices.
    if not topic and re.search(
        r"\b(included|include|come with|does .* have|do you offer|pick up|pickup|fine|penalty)\b",
        text,
    ):
        public = [k for k in src.columns if table_kind(src.owner(k)) == "public"]
        words = set(text.split())
        if re.search(r"\b(pick up|pickup)\b", text) and not any(
            re.search("pick_?up", k, re.I) for k in public
        ):
            return None
        if re.search(r"\b(fine|penalty)\b", text) and not any(
            re.search(r"fine|penalty|late_fee", k, re.I) for k in public
        ):
            return None
        # "Include the names" is an output instruction, not a benefit inquiry.
        if re.search(
            r"\b(included|come with|does .* have|(?:does|do|is|are|can) .+ include)\b",
            text,
        ) and not re.search(
            r"\b(how many|how much|what|which|when|where|show|list|tell|number|stock|available)\b",
            text,
        ):
            for f in filters.values():
                words -= set(tokens(f.value))
            words -= set(
                "is are do doe does a an the in it my me from your with at have come include included on of to for".split()
            )
            evidence = {
                w
                for k in public
                if tags[k] in ("flag", "attribute", "warranty", "material")
                for w in tokens(column_words(src.columns[k][1]))
            }
            if words and not words & evidence:
                return None
    if unknown_description(text, tags, filters):
        return None
    from intent import measured_plan

    if not topic and not (follow and len(messages) > 1):
        measured = measured_plan(
            src, tags, public_scope(src, filters, text), filters, text, message
        )
        if measured:
            return measured
    if re.search(r"\b(without|except|excluding|not in)\b", text):
        exclusions = [
            k
            for k, f in filters.items()
            if tags[k] in ("color", "kind", "material", "location", "city")
            and re.search(
                r"\b(?:without|except|excluding|not in) (?:the )?"
                + re.escape(norm(f.value))
                + r"\b",
                text,
            )
        ]
        if len(exclusions) != 1 or filters[exclusions[0]].op not in ("=", "word"):
            return None
        condition = filters[exclusions[0]]
        condition.op = "!=" if condition.op == "=" else "not_word"
    scope = public_scope(src, filters, text)
    from schema_match import resolve, PRIVATE

    # Separate one-off calendar dates from daily opening/closing hours.
    opened = re.search(r"\b(opened|opening date|when did .+ open|closed on|closing date)\b", text)
    if opened:
        event = "clos" if opened[1].startswith("clos") else "open"
        dates = [
            k
            for k in cols("date")
            if event in column_words(src.columns[k][1]) and not PRIVATE.search(k)
        ]
        if len(dates) == 1:
            key = dates[0]
            titles = [
                k
                for k in cols("name", "location")
                if src.owner(k) == src.owner(key) and not PRIVATE.search(k)
            ]
            value = date_value(message)
            if len(titles) == 1 and (value or titles[0] in filters):
                if value:
                    filters[key] = Rule(field=key, value=value)
                return Plan(mode="lookup", fields=titles + [key], filters=list(filters.values()))
    # Handle paired calendar and clock constraints together so neither can be lost.
    when = date_value(message)
    clock = re.search(r"\b(\d{1,2})(?::([0-5]\d))?\s*(am|pm)\b", message, re.I)
    if when and clock:
        times = [
            k
            for k in cols("hours")
            if src.columns[k][2].split()[0] == "time" and not PRIVATE.search(k)
        ]
        dates = [k for k in cols("date") if times and src.owner(k) == src.owner(times[0])]
        names = [
            k
            for k in cols("name")
            if not PRIVATE.search(k)
            and (
                phrase(text, norm(src.owner(k)))
                or phrase(text, norm(column_words(src.columns[k][1])).removesuffix(" name"))
            )
        ]
        if not 1 <= int(clock[1]) <= 12 or len(times) != 1 or len(dates) != 1 or len(names) != 1:
            return None
        hour = int(clock[1]) % 12 + 12 * (clock[3].lower() == "pm")
        filters[times[0]] = Rule(field=times[0], value=f"{hour:02}:{clock[2] or '00'}")
        filters[dates[0]] = Rule(field=dates[0], value=when)
        if re.match(r"^(which|list|show) ", text):
            return Plan(mode="catalog", fields=names + times, filters=list(filters.values()))
        return None

    if not topic and not date_value(message) and not (follow and len(messages) > 1):
        resolved = resolve(src, tags, scope, filters, text, message)
        if resolved:
            return resolved
    feature = requested_feature(src, tags, text, scope)
    if re.search(
        r"\b(?:at|in|near) (?:the )?([a-z]{3,})(?: (?:store|outlet|branch|city))?$",
        text,
    ):
        place = text.split()[-1]
        table_noun = any(text.endswith(" in " + norm(t)) for t in scope)
        if (
            not table_noun
            and not any(tags[k] in ("city", "location", "route") for k in filters)
            and not any(phrase(norm(f.value), place) for f in filters.values())
            and not re.search(
                r"\b(stock|hand|total|all|each|both|every|advance|general|it|there|particular|english|hindi|detail|cash|one|person|online|other|same|today|tomorrow|capacity|bulk|available)$",
                text,
            )
            and not any(
                f.value and any(similar(w, place) for w in norm(f.value).split())
                for f in filters.values()
            )
        ):
            return None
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
        if phrase(text, re.sub("^(is|has|can) ", "", name)) or k == feature:
            if not filters or re.search(r"\b(which|show|list|with|without|only)\b", text):
                filters[k] = Rule(field=k, value="false" if "without" in text else "true")
            else:
                feature = k
    scope = public_scope(src, filters, text)
    date_filter = date_value(message)
    if date_filter:
        dates = cols("date")
        if len(dates) > 1:
            # A date on the table with the requested time or remaining
            # quantity is more specific than a date on a parent catalogue.
            related = []
            if re.search(r"\b(left|remaining|available|stock|seats?)\b", text):
                related = cols("units")
            elif re.search(r"\b(time|when|start|end)\b", text):
                related = [k for k in cols("hours") if src.columns[k][2].startswith("time")]
            preferred = [
                k for k in dates if any(src.owner(k) == src.owner(other) for other in related)
            ]
            if len(preferred) == 1:
                dates = preferred
        if len(dates) > 1:
            dates = [
                k
                for k in dates
                if re.search(
                    "departure|visit|travel|schedule|session|show|service|event|flight|start|stay",
                    k,
                    re.I,
                )
            ]
        if len(dates) == 1:
            key = dates[0]
            filters[key] = Rule(field=key, value=date_filter)
        else:
            return None

    stock = bool(
        re.search(
            r"\b(stock|available|availability|left|remaining|bache|in hand|on hand|unsold|vacancy|opening|slot|seat|sold out|still serve|rooms? free|khali)\b",
            text,
        )
    )
    wants_available = bool(
        re.search(r"\b(?:can i|can we) (?:rent|hire|buy|borrow|collect)\b", text)
        and re.match(r"^(?:which|what|where) ", text)
    )
    if wants_available:
        stock = True
    if re.search("listed|even if sold out|any date", text):
        stock = False
    if follow and len(messages) > 1:
        previous = local_plan(db, src, tags, messages[:-1], labels)
        if (not previous or previous.mode in ("record", "policy")) and needs_context(text):
            return None
        if previous and previous.mode not in ("record", "policy"):
            old = {f.field: f for f in previous.filters}
            # A bare new subject can re-use the last single-property lookup.
            # Keep its measured field, without carrying forward the previous value.
            if (
                previous.mode in ("lookup", "catalog")
                and previous.op == "rows"
                and previous.order is None
                and len(filters) == len(old) == 1
                and filters.keys() == old.keys()
                and not previous.policy
            ):
                key, condition = next(iter(filters.items()))
                properties = [
                    k
                    for k in previous.fields
                    if tags[k] in ("flag", "attribute", "state", "date", "hours")
                ]
                if (
                    tags[key] in ("name", "code", "location")
                    and len(properties) == 1
                    and condition.op == "="
                    and re.fullmatch(
                        r"(?:and|aur|what about|how about)(?: for)? "
                        + re.escape(norm(condition.value)),
                        text,
                    )
                ):
                    previous.filters = [condition]
                    return previous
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
            # A bare replacement in a multi-table selection changes just
            # that table's name, even when a venue is tagged as a name.
            if (
                len(filters) == 1
                and len(old) > 1
                and previous.mode in ("catalog", "stock")
                and previous.op in ("rows", "sum")
                and (previous.limit != 1 or previous.op == "sum")
                and not previous.policy
            ):
                key, condition = next(iter(filters.items()))
                if (
                    key in old
                    and tags[key] == "name"
                    and condition.op == "="
                    and all(src.owner(k) != src.owner(key) for k in old if k != key)
                    and re.fullmatch(
                        r"(?:and|aur|what about|how about)(?: at| in| for)? "
                        + re.escape(norm(condition.value)),
                        text,
                    )
                ):
                    old[key] = condition
                    previous.filters = list(old.values())
                    return previous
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
            if (
                re.match(r"^(and|aur|how about|what about) ", text)
                and any(tags[k] == "hours" for k in previous.fields)
                and not re.search("price|cost|address|phone", text)
            ):
                text += " hours"
            # A location-only edit preserves the previous list or aggregate.
            # Reuse the validated plan shape, never the rows from the last reply.
            if (
                filters
                and all(tags[k] in ("city", "location") for k in filters)
                and re.fullmatch(
                    r"(?:and|aur|what about|how about) (?:in |at )?"
                    + re.escape(norm(next(iter(filters.values())).value)),
                    text,
                )
                and previous.mode in ("catalog", "lookup")
                and previous.limit != 1
                and any(tags[f.field] in ("city", "location") for f in previous.filters)
            ):
                previous.filters = [
                    f for f in previous.filters if tags[f.field] not in ("city", "location")
                ] + list(filters.values())
                return previous
            old.update(filters)
            filters = old
    scope = public_scope(src, filters, text)
    prices, units = cols("price") or cols("list"), cols("units")
    # Separate one-time charges from the base price before comparing or multiplying.
    extras = [
        k
        for k in cols("price", "attribute")
        if re.fullmatch(
            r"(?:(?:installation|setup|activation|registration|joining|delivery|shipping|service)_(?:fee|charge|cost)|(?:security_)?deposit)",
            column_words(src.columns[k][1]),
        )
    ]
    base = [k for k in prices if k not in extras]
    if base and extras:
        prices = base
        if re.search(r"\b(plus|add|combined)\b", text) and re.search(
            r"\b(fee|charge|deposit)\b", text
        ):
            requested = [
                k
                for k in extras
                if phrase(text, norm(src.columns[k][1]))
                or ("deposit" in text and k.endswith("deposit"))
            ]
            if len(requested) != 1 or len(base) != 1 or not filters:
                return None
            plan = Plan(
                mode="catalog",
                fields=cols("name", "code") + base + requested,
                filters=list(filters.values()),
            )
            plan._charges = (base[0], requested[0])
            return select_operation(src, tags, plan, text, base[0], None)
        if not topic and any(phrase(text, term) for term in extra_terms):
            fees = [k for k in extras if norm(src.columns[k][1]).split()[0] in text.split()]
            if len(fees) == 1:
                fee = fees[0]
                if re.search(r"\b(free|no|zero)\b", text):
                    filters[fee] = Rule(field=fee, value="0")
                    return Plan(
                        mode="catalog",
                        fields=cols("name", "kind") + [fee],
                        filters=list(filters.values()),
                    )
                if filters:
                    feature = fee
    for k in prices:
        if phrase(text, "no " + norm(src.columns[k][1])):
            filters[k] = Rule(field=k, value="0")
    if not topic and not feature and not asks_material(text):
        detail = catalog_detail(src, tags, text, filters)
        if detail:
            fields = [
                k
                for k in cols("name", "kind", "color", "size")
                if src.owner(k) == src.owner(detail)
            ]
            return Plan(mode="catalog", fields=fields + [detail], filters=list(filters.values()))
    if asks_material(text) and not topic:
        material = cols("material")
        if not material or not any(tags[k] in ("name", "code", "kind") for k in filters):
            return None
        if not re.search(r"\b(price|cost|how much|stock|cheapest|most expensive)\b", text):
            return Plan(
                mode="catalog",
                fields=cols("name", "kind") + material,
                filters=list(filters.values()),
            )
    if len(prices) > 1:
        sale = [
            k for k in prices if re.search("sale|selling|retail|current|final|discounted", k, re.I)
        ]
        if len(sale) == 1:
            prices = sale
    if feature:
        if src.owner(feature) not in scope or (not filters and not follow):
            return None
        names = [
            k
            for k in cols("name", "kind", "code", "location", "city")
            if src.owner(k) == src.owner(feature) or k in filters
        ]
        if re.search(r"\b(highest|lowest|best|top|most|least)\b", text):
            return Plan(
                mode="lookup",
                fields=names + [feature],
                filters=list(filters.values()),
                order=feature,
                limit=1,
                descending=not re.search("lowest|least", text),
            )
        return Plan(mode="lookup", fields=names + [feature], filters=list(filters.values()))
    if (
        follow
        and len(messages) == 1
        and re.search(r"\b(that|those|it|there|same)\b", text)
        and not filters
    ):
        return None
    kinds = {tags[k] for k in filters}
    ranked_item = bool(
        len(prices) == 1
        and re.search(r"\b(cheapest|most expensive|lowest price|highest price)\b", text)
        and phrase(text, norm(src.owner(prices[0])))
    )
    price_filter = len(prices) == 1 and re.search(
        r"\b(under|below|above|less than|more than|at most|at least|over) \d+", text
    )
    commercial = (
        ranked_item
        or bool(price_filter)
        or bool(
            kinds
            & {
                "name",
                "kind",
                "color",
                "size",
                "material",
                "code",
                "attribute",
                "state",
                "route",
            }
        )
    )
    if (
        not commercial
        and kinds & {"location", "city"}
        and re.search(r"\b(rate|price|fare|rent|cost|discount)\b", text)
        and not topic
        and not re.search(
            r"\b(cheapest|lowest|most expensive|highest|every|all|average|total|list)\b",
            text,
        )
    ):
        return None
    if (
        stock
        and not kinds
        and len(messages) == 1
        and re.search(
            r"^(how many|kitne|are any)(?: seat| unit| slot)?(?: are)? (?:left|remaining|available|bache)$",
            text,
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
    if (
        unit
        and phrase(text, "kitna stock")
        and any(tags[k] == "city" for k in filters)
        and not cols("location")
        and not topic
    ):
        return Plan(mode="stock", op="sum", metric=unit, filters=rules)
    if wants_available and unit:
        rules.append(Rule(field=unit, op=">", value="0"))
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
        availability = [
            k for k in cols("flag") if re.search("stock|available|vacant|in_service", k, re.I)
        ]
        if len(availability) == 1 and not re.search(
            r"\b(how many|kitne|total|count|number)\b", text
        ):
            return Plan(
                mode="lookup",
                fields=cols("name", "kind", "size", "color", "location", "city") + availability,
                filters=rules,
            )
        return None
    subject = re.split(
        r"\b(?:in|are|at|across|for|with|by|of all|left|remaining|unsold)\b", text, 1
    )[0]
    if (
        commercial
        and kinds & {"location", "city"}
        and unit
        and not topic
        and re.search(r"\b(are there|any|do you have|can i find|in stock)\b", text)
        and not re.search(r"\b(price|rate|cost|fare)\b", text)
    ):
        stock = True
        if re.search(r"\b(are there|which)\b", text) and not any(
            tags[k] == "name" for k in filters
        ):
            rules.append(Rule(field=unit, op=">", value="0"))
    if re.search(r"\b(how many|number of|count|kitne)\b", subject) and re.search(
        r"\b(variant|option|style|model|type|kind|colour|color|distinct|different)\b",
        subject,
    ):
        stock = False
        if unit and re.search(r"\b(available|in stock)\b", text):
            rules.append(Rule(field=unit, op=">", value="0"))
    business_hours = bool(
        re.search(r"\b(hour|timing|when.*open|when.*close)\b", text)
        and cols("hours")
        and not commercial
    )
    if (
        not stock
        and not commercial
        and not topic
        and not rules
        and not business_hours
        and not re.search(
            r"\b(price|cost|how many|list|cheapest|charge|count|average|highest|lowest|show all)\b",
            text,
        )
    ):
        return None
    mode = "stock" if stock else "catalog" if commercial or price and not filters else "lookup"
    if business_hours:
        mode = "lookup"
    if mode == "lookup":
        fields = cols("location", "city")
        if re.search("open|clos|hour|timing|time", text):
            fields += cols("hours")
        if re.search("phone|contact|address", text):
            fields += cols("contact")
    else:
        fields = cols("name", "kind", "size", "color", "material")
        if "state" in kinds:
            fields += [
                k
                for k in cols("code", "state")
                if any(src.owner(k) == src.owner(f) for f in filters if tags[f] == "state")
            ]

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
    if re.search(r"\b(date|when|scheduled|which day|what time|start time|timing)\b", text):
        if not date_filter and not cols("hours"):
            fields += cols("date")
        fields += cols("hours")
        if (
            not cols("hours")
            and re.search(r"\b(what time|start time|timing)\b", text)
            and not any(src.columns[k][2].startswith("timestamp") for k in cols("date"))
        ):
            return None
    if date_filter and re.search(r"\b(which|list|show)\b", text):
        subjects = [k for k in cols("name") if phrase(text, norm(src.owner(k)))]
        if subjects:
            fields = subjects
    if date_filter:
        fields += [k for k in cols("date") if src.columns[k][2].startswith("timestamp")]
    if re.search("discount|how much off", text) and not (cols("price") and cols("list")):
        return None
    if re.search(r"\b(phone|contact|address|email|mobile)\b", text):
        wanted = (
            r"phone|contact|mobile"
            if re.search(r"\b(phone|mobile)\b", text)
            else r"address"
            if "address" in text
            else r"email"
            if "email" in text
            else "."
        )
        if not any(re.search(wanted, k, re.I) for k in cols("contact")) or not (
            kinds & {"city", "location"}
        ):
            return None
    if not fields and not rules:
        return None
    p = Plan(mode=mode, filters=rules, fields=list(dict.fromkeys(fields))[:14], policy=topic)
    return select_operation(src, tags, p, text, price, unit)
