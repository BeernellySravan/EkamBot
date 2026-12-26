"""Compile validated requests using only discovered identifiers and bound values."""

import re
from collections import deque

from psycopg import sql

S = sql.SQL
OPS = {"sum": "SUM", "count": "COUNT", "avg": "AVG", "min": "MIN", "max": "MAX"}


def join_tree(src, root, needed, aggregate):
    from language import table_kind

    public_only = all(table_kind(t) == "public" for t in needed | {root})

    def table(t):
        return S("{} AS {}").format(src.table(t), sql.Identifier(t))

    source = table(root)
    joined = {root}
    while needed - joined:
        queue = deque((start, []) for start in sorted(joined))
        visited = set(joined)
        route = None
        while queue and not route:
            here, path = queue.popleft()
            for edge in src.links:
                a, b = map(src.owner, edge[0])
                if here not in (a, b):
                    continue
                there = b if here == a else a
                if public_only and table_kind(there) != "public":
                    continue
                if there in visited or (aggregate and there == a):
                    continue
                # Reject multiple possible relationships between the same tables.
                if sum({a, b} == set(map(src.owner, e[0])) for e in src.links) != 1:
                    continue
                visited.add(there)
                steps = path + [(there, edge)]
                if there in needed:
                    route = steps
                    break
                queue.append((there, steps))
        if not route:
            raise ValueError("Missing relationship or duplicate risk")
        for t, edge in route:
            tests = [S("{} = {}").format(src.col(a), src.col(b)) for a, b in edge]
            source += S(" JOIN {} ON {}").format(table(t), S(" AND ").join(tests))
            joined.add(t)
    return source


def query(db, src, p):
    fields = list(dict.fromkeys(p.fields))
    keys = (
        fields + [f.field for f in p.filters] + [k for k in (p.metric, p.order, p.multiply_by) if k]
    )
    needed = {src.owner(k) for k in keys}
    root = src.owner(p.metric) if p.metric else p.table or src.owner(keys[0])
    source = join_tree(src, root, needed, p.op in ("sum", "avg", "count"))
    projections = [src.col(k) for k in fields]
    if p.op != "rows":
        metric = src.col(p.metric) if p.metric else S("*")
        if p.multiply_by:
            if p.op != "sum" or src.owner(p.multiply_by) != root:
                raise ValueError("Unsafe multiplication")
            metric = S("{}::numeric * {}").format(metric, src.col(p.multiply_by))
        if p.op == "distinct_count":
            projections.append(S("COUNT(DISTINCT {})").format(metric))
        else:
            projections.append(S(OPS[p.op]) + S("({})").format(metric))
    if not projections:
        raise ValueError("Empty projection")
    stmt = S("SELECT {} FROM {}").format(S(", ").join(projections), source)
    predicates, params = [], []
    for f in p.filters:
        col = src.col(f.field)
        kind = src.columns[f.field][2]
        if (
            kind.startswith("timestamp")
            and f.op == "="
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", f.value)
        ):
            predicates.append(S("{}::date = %s::date").format(col))
        elif f.op in ("word", "not_word"):
            check = S(
                "lower(%s::text) = ANY(regexp_split_to_array(lower({}::text), '[^[:alnum:]]+'))"
            ).format(col)
            predicates.append(check if f.op == "word" else S("NOT ({})").format(check))
        elif f.op == "contains":
            predicates.append(S("strpos(lower({}::text),lower(%s))>0").format(col))
        elif f.op in ("=", "!=") and kind in ("text", "character varying", "character", "citext"):
            predicates.append(S("lower({}::text) {} lower(%s)").format(col, S(f.op)))
        else:
            predicates.append(S("{} {} %s").format(col, S(f.op)))
        params.append(f.value)
    if predicates:
        stmt += S(" WHERE ") + S(" AND ").join(predicates)
    if p.op != "rows" and fields:
        stmt += S(" GROUP BY ") + S(", ").join(src.col(k) for k in fields)
    if p.order:
        stmt += S(" ORDER BY {}").format(src.col(p.order))
        stmt += S(" DESC NULLS LAST") if p.descending else S(" ASC NULLS LAST")
        # Repeat the same choice when a follow-up refers to a tied minimum.
        for k in fields:
            if k != p.order:
                stmt += S(", {}::text ASC NULLS LAST").format(src.col(k))
    rows = db.execute(stmt + S(" LIMIT %s"), params + [p.limit + 1]).fetchall()
    if p.op != "rows":
        fields.append("$result")
    return [dict(zip(fields, row)) for row in rows if any(v is not None for v in row)]


def label_values(db, src, keys, message=""):
    """Batch label reads across a network. Only the current request sees the results."""
    values = {}
    for start in range(0, len(keys), 24):
        batch = keys[start : start + 24]
        expressions = []
        for k in batch:
            t = src.owner(k)
            expressions.append(
                S(
                    "ARRAY(SELECT DISTINCT {0}::text FROM {1} AS {2} "
                    "WHERE length({0}::text) BETWEEN 1 AND 90 LIMIT 501)"
                ).format(src.col(k), src.table(t), sql.Identifier(t))
            )
        result = db.execute(S("SELECT ") + S(", ").join(expressions)).fetchone()
        for k, rows in zip(batch, result):
            if len(rows) < 501:
                values[k] = rows
                continue
            # For high-cardinality labels, use bounded matching in PostgreSQL
            # instead of trusting an arbitrary first page to cover the item.
            terms = list(dict.fromkeys(re.findall(r"[^\W_]{2,}", message.casefold())))
            terms = [
                w
                for w in terms
                if w
                not in {
                    "the",
                    "and",
                    "any",
                    "have",
                    "what",
                    "how",
                    "for",
                    "price",
                    "are",
                    "is",
                    "at",
                    "of",
                    "it",
                    "in",
                    "an",
                    "show",
                    "me",
                    "your",
                }
            ][:24]
            t = src.owner(k)
            stmt = S(
                "SELECT DISTINCT {0}::text FROM {1} AS {2} WHERE "
                "length({0}::text) BETWEEN 1 AND 90 AND lower({0}::text) LIKE ANY(%s::text[]) "
                "ORDER BY 1 LIMIT 501"
            ).format(src.col(k), src.table(t), sql.Identifier(t))
            matched = [v for (v,) in db.execute(stmt, (["%" + w + "%" for w in terms],))]
            if len(matched) == 501:
                exact = S(
                    "SELECT DISTINCT {0}::text FROM {1} AS {2} WHERE "
                    "lower({0}::text)=ANY(%s::text[]) LIMIT 25"
                ).format(src.col(k), src.table(t), sql.Identifier(t))
                matched = [v for (v,) in db.execute(exact, (terms,))]
            values[k] = matched
    return values
