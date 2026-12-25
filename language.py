"""Local, schema-driven interpretation. No example messages or answer keys at runtime."""
import re
from difflib import SequenceMatcher
from collections import defaultdict

from engine import choices
from planner import Plan, Rule


def tokens(s):
    words = re.findall(r"[^\W_]+", str(s).casefold())
    return [w[:-2] if w.endswith(("sses", "ches", "xes")) else
            w[:-1] if len(w)>3 and w.endswith("s") and not w.endswith(("ss","us")) else w
            for w in words]


def norm(s):
    return " ".join(tokens(s))


def phrase(haystack, part):
    return (" " + part + " ") in (" " + haystack + " ")


def role(t, c, typ):
    c = re.sub(r"(?<=[a-z])(?=[A-Z])","_",c).lower().replace(" ","_")
    t = t.lower()
    if re.search(r"policy|policies|rules|faq|terms", t):
        return "body" if re.search("text|answer|description|detail|content|body|value", c) else "topic"
    if re.search(r"(_id|^id|_ref)$", c):
        return "ref"
    if re.search("sku|code|number|_no$",c):
        return "code"
    if re.search("is_sell|purchas|can_order|for_sale|is_active",c):
        return "enabled"
    if re.search(r"status|^state$",c) and not re.search("store|branch|location",t):
        return "state"
    if re.search("price|fare|cost|rate|fee|amount|charge|total",c):
        if re.search("list_|original|retail_price|regular_price",c):
            return "list"
        return "price"
    if re.search("mrp|msrp|rrp",c):
        return "list"
    if typ == "date" or typ.startswith("timestamp"):
        return "date"
    if typ != "boolean" and re.search("qty|quantity|stock|on_hand|left|remaining|vacanc|capacity_available|unsold|available|free_|_free|open_slots|units",c):
        return "units"
    if re.search("warrant|guarantee",c):
        return "warranty"
    if re.search("city|town|district|neighbourhood|locality",c):
        return "city"
    if re.search("phone|address|contact|email",c):
        return "contact"
    if re.search("branch|outlet|location|store|office|venue|centre|center|hotel|property",c) or (
        "name" in c and re.search("store|branch|office|location|outlet|hotel|propert|venue|centre",t)):
        return "location"
    if re.search("opens?|clos|day_off|weekly_off|hours|timing",c):
        return "hours"
    if re.search("colou?r|shade|finish",c):
        return "color"
    if re.search("size|dimension|capacity|configuration",c):
        return "size"
    if re.search("category|type|class|family|kind|section|department",c):
        return "kind"
    if re.search("material|fabric|composition",c):
        return "material"
    if re.search("name|label|title|model|physician|brand",c):
        return "name"
    if typ == "boolean":
        return "flag"
    return "attribute"


def similar(a,b):
    if min(len(a),len(b))<4 or not a.isalpha() or not b.isalpha():
        return False
    return abs(len(a)-len(b))<=1 and SequenceMatcher(None,a,b).ratio() >= 0.87


def find_label(text, labels, tag):
    """Match full labels first, then distinctive words, then a unique near spelling."""
    forms = set(map(norm,labels)) - {""}
    hits = [v for v in forms if phrase(text,v)]
    if hits:
        return max(hits,key=len)
    parts = set(text.split()) - {"what","where","which","price","the","your","do","with",
                                "is","order","have","are","how","available","time","want"}
    if tag in ("name","size","location","color","kind","material","attribute","city"):
        overlap = {w for v in forms for w in v.split() if len(w)>=3 and w in parts}
        if tag == "name":
            overlap = {w for w in overlap if sum(w in v.split() for v in forms)==1}
        if len(overlap)==1:
            w = next(iter(overlap))
            # A generic noun shared by many names belongs in a category filter.
            return w
    matches = {v for v in forms if any(similar(w,v) for w in parts)}
    if len(matches)==1:
        return matches.pop()
    return None


def lookups(db, src, tags, text):
    matches = {}
    for k, (table, col, kind) in src.columns.items():
        tag = tags[k]
        if tag not in ("name","kind","location","city","size","color","material","attribute","code"):
            continue
        if kind not in ("character varying","character","text","citext"):
            continue
        if re.search(r"order|booking|invoice|reservation|payment|transaction",table,re.I):
            continue
        if re.search(r"note|comment|description|details|content|message|review",col,re.I):
            continue
        if tag == "code" and not re.search(r"\w\d|\d\w",text):
            continue
        values = choices(db,src,k)
        value = find_label(text, values, tag)
        if not value:
            continue
        raw = [v for v in values if norm(v)==value]
        if len(raw)==1:
            matches[k] = Rule(field=k, value=raw[0])
        else:
            partial = [v for v in values if phrase(norm(v),value)]
            if len(partial)==1:
                matches[k] = Rule(field=k,value=partial[0])
            elif partial and all(value in v.lower() for v in partial):
                matches[k] = Rule(field=k,op="contains",value=value)
    return matches


def policy_topic(text):
    for pattern,topic in [
        (r"cancel","cancellation"), (r"warr[ae]nt|guarantee","warranty"),
        (r"\breturn|exchange","return"), (r"\bemi\b|install?ment","emi"),
        (r"delivery (?:fee|cost|charge)|shipping (?:fee|cost|charge)|free (?:delivery|shipping)","delivery"),
        (r"assembl|installation","assembly"), (r"refund","refund")
    ]:
        if re.search(pattern,text):
            return topic
    return ""


def table_kind(t):
    if re.search("line|item|detail",t,re.I) and re.search("order|purchase|booking|invoice",t,re.I):
        return "line"
    if re.search("order|booking|reservation|shipment|invoice|transaction|appointment",t,re.I):
        return "record"
    return "public"


def fields_for(src, tags, *roles, scope="public"):
    return [k for k, tag in tags.items() if tag in roles and table_kind(src.owner(k))==scope]


def record_query(src,tags,ref,topic,text):
    ids = fields_for(src,tags,"ref","code",scope="record")
    ids = [k for k in ids if k in src.primary.get(src.owner(k),[]) or
           re.search("order|booking|reservation|invoice|ticket|tracking",src.columns[k][1],re.I)]
    if not ids:
        return None
    key = ids[0]
    where = [Rule(field=key,value=ref)]
    fields = [key]+fields_for(src,tags,"state","date",scope="record")
    if topic in ("return","warranty") or re.search("what did|which item|what.*(?:contain|buy|purchase)|order item",text):
        fields += fields_for(src,tags,"name","size","color")
        fields += fields_for(src,tags,"units","price",scope="line")
        if topic=="warranty":
            fields += fields_for(src,tags,"warranty")
    elif not topic:
        fields += fields_for(src,tags,"location")
        fields += fields_for(src,tags,"price",scope="record")
    return Plan(mode="record",fields=fields[:14],filters=where,policy=topic)


def reject(text):
    return re.search(r"\b(?:custom|bespoke|made to order|personalized|future|new release|launch|"
                     r"coming soon|delivery time|how long.*deliver|deliver.*how long)\b",text)


def local_plan(db, src, tags, messages):
    message = messages[-1]
    text = norm(message)
    if reject(text):
        return None
    topic = policy_topic(text)
    refs = re.findall(r"\b(?:order|booking|reservation|invoice|ticket)(?: id| no| number)? ([a-z]*\d{2,})\b",
                      norm(" ".join(messages)))
    follow = bool(re.search(r"^(and|aur|just|also|what about|which other|how many|how much)|\b(it|that|same|them|those|there)\b",text))
    if refs and (follow or re.search(r"order|booking|reservation|invoice|ticket",text)):
        return record_query(src,tags,refs[-1],topic,text)

    filters = lookups(db, src, tags, text)
    stock = bool(re.search(r"\b(stock|available|availability|left|remaining|bache|in hand)\b",text))
    if follow and len(messages)>1:
        before = norm(messages[-2])
        old = lookups(db,src,tags,before)
        if re.search("other|all (?:store|branch)", text):
            old = {k:f for k,f in old.items() if tags[k] not in ("city","location")}
        old.update(filters)
        filters = old
        stock = stock or bool(re.search("stock|available|left|remaining",before))
    # A stock request may mention both a product and a place. Do not force a
    # stock join merely because a customer supplied their delivery location.
    units = fields_for(src,tags,"units")
    prices = fields_for(src,tags,"price")
    kinds = {tags[k] for k in filters}
    catalog = bool(kinds & {"name","kind","color","size","material","code","attribute"})
    if topic and not catalog:
        return Plan(mode="policy",policy=topic)
    if topic:
        stock = False
        filters = {k:f for k,f in filters.items() if tags[k] not in ("city","location")}
    if not catalog and not stock:
        fields = fields_for(src,tags,"location","city")
        for k in fields_for(src,tags,"flag"):
            name = norm(src.columns[k][1])
            if phrase(text,re.sub("^(is|has|can) ","",name)):
                filters[k] = Rule(field=k,value="true")
        if re.search(r"open|clos|hour|timing|time",text):
            fields += fields_for(src,tags,"hours")
        if re.search("phone|contact|address",text):
            fields += fields_for(src,tags,"contact")
        if filters and fields:
            return Plan(mode="lookup",fields=fields[:14],filters=list(filters.values()))
        return None
    if not catalog and not filters:
        return None

    fields = fields_for(src,tags,"name","kind","size","color","material")
    if topic=="warranty":
        fields = fields_for(src,tags,"name","warranty")
    else:
        fields += prices + fields_for(src,tags,"list")
    if stock:
        fields += units + fields_for(src,tags,"location","city")
        if not units:
            return None
    if not fields:
        return None
    p = Plan(mode="stock" if stock else "catalog",filters=list(filters.values()),
             fields=fields[:14],policy=topic)
    if prices:
        price = prices[0]
        p.order = price
        if re.search(r"cheap|costliest|expensive|lowest|highest|sasta|sabse",text):
            p.limit=1
            p.descending=bool(re.search("costliest|expensive|highest",text))
        threshold = re.search(r"(under|below|above|over|less than|more than|up to)\s*(?:rs\.?|₹)?\s*([\d,.]+)\s*(k|lakh)?\b",message.lower())
        if threshold:
            op, n, scale = threshold.groups()
            amount = float(n.replace(",",""))*{"k":1000,"lakh":100000}.get(scale,1)
            p.filters.append(Rule(field=price,op=">" if op in ("above","over","more than") else "<=" if op=="up to" else "<",value=f"{amount:g}"))
        qty = re.search(r"\b(?:for|buy|want|need)\s+(\d+)\b(?!\s*(?:seater|door|cm|ft|inch|kg|gb))",text)
        if qty:
            p.quantity=int(qty[1])
    return p
