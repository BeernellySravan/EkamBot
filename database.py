"""Only connection settings and schema descriptions survive a request."""

import ipaddress
import os
import re
import socket
from contextlib import contextmanager
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, unquote, urlsplit

import psycopg
from psycopg import sql


def options(url):
    u = urlsplit(url)
    port = u.port or 5432
    host, name = u.hostname, unquote(u.path[1:])
    if (
        u.scheme not in {"postgres", "postgresql"}
        or not host
        or not name
        or not u.username
        or u.fragment
        or not re.fullmatch(r"[a-zA-Z0-9.:\-_%]+", host)
    ):
        raise ValueError("Invalid PostgreSQL URL")
    opts = dict(parse_qsl(u.query))
    if opts.keys() - {
        "sslmode",
        "channel_binding",
        "connect_timeout",
        "application_name",
        "ssl",
        "gssencmode",
        "target_session_attrs",
    }:
        raise ValueError("Unsupported connection option")
    local = host in ("localhost", "127.0.0.1", "::1") and str(port) == os.getenv("LOCAL_DB_PORT")
    if not local and port not in (5432, 6432, 6543):
        raise ValueError("Unsupported database port")
    ips = list(
        dict.fromkeys(x[4][0] for x in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
    )
    for address in ips:
        ip = ipaddress.ip_address(address)
        if not (ip.is_loopback if local else ip.is_global and not ip.is_multicast):
            raise ValueError("Disallowed network")
    # Pin the resolved IP to prevent a second DNS lookup when reconnecting.
    ip = next((x for x in ips if ":" not in x), ips[0])
    mode = opts.get("sslmode", "disable" if local else "prefer")
    if mode not in {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}:
        raise ValueError("Invalid sslmode")
    return dict(
        host=host,
        hostaddr=ip,
        port=port,
        user=unquote(u.username),
        password=unquote(u.password or ""),
        dbname=name,
        sslmode=mode,
        channel_binding=opts.get("channel_binding", "prefer"),
        connect_timeout=5,
        prepare_threshold=None,
    )


@contextmanager
def reading(config):
    with psycopg.connect(**config) as db:
        db.execute("SET TRANSACTION READ ONLY")
        db.execute("SET LOCAL search_path = pg_catalog")
        db.execute("SET LOCAL statement_timeout = '3500ms'")
        db.execute("SET LOCAL lock_timeout = '1200ms'")
        yield db


@dataclass
class Source:
    config: dict = field(repr=False)
    tables: dict = field(default_factory=dict)
    columns: dict = field(default_factory=dict)
    links: list = field(default_factory=list)
    primary: dict = field(default_factory=dict)

    # Never include these tables in normal queries, label matching or model input.
    customer_groups: dict = field(default_factory=dict)

    def describe(self):
        return {
            "columns": {
                t: {col: kind for owner, col, kind in self.columns.values() if owner == t}
                for t in self.tables
            },
            "keys": self.primary,
            "foreign_keys": self.links,
        }

    def table(self, t):
        return sql.Identifier(*self.tables[t])

    def col(self, key):
        t, col, _ = self.columns[key]
        return sql.Identifier(t, col)

    def owner(self, key):
        return self.columns[key][0]

    def key(self, value):
        if value in self.columns:
            return value
        matches = [
            k
            for k, (_, c, _) in self.columns.items()
            if value.casefold() in (k.casefold(), c.casefold())
        ]
        if len(matches) != 1:
            raise ValueError("Unknown or ambiguous column")
        return matches[0]


# Column-level exclusion is independent of model instructions.
PRIVATE = re.compile(
    r"password|passwd|secret|token|credential|passcode|api_key|ssn|aadhaar|"
    r"card_number|cvv|bank_account|password_hash|(?:customer|patient|guest|passenger|client|buyer)_?name|"
    r"first_name|last_name|passport|tax_id|medical_history|internal_notes?",
    re.I,
)
PERSON = re.compile(
    r"customer|client|users?$|patients?$|members?$|guests?$|passengers?$|accounts?$", re.I
)
CONTACT = re.compile(r"phone|mobile|email|address|contact|e_mail|birth|full_name", re.I)


def discover(url):
    src = Source(options(url))
    with reading(src.config) as db:
        rows = db.execute("""
            SELECT c.oid,n.nspname,c.relname,a.attname,format_type(a.atttypid,NULL)
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_attribute a ON a.attrelid=c.oid
            WHERE c.relkind IN ('r','p') AND NOT c.relispartition
              AND n.nspname !~ '^(pg_|information_schema$)'
              AND a.attnum>0 AND NOT a.attisdropped
              AND has_schema_privilege(n.oid,'USAGE')
              AND has_column_privilege(c.oid,a.attnum,'SELECT')
            ORDER BY n.nspname,c.relname,a.attnum
        """).fetchall()
        names = {}
        for oid, schema, table, col, kind in rows:
            if re.fullmatch(r"customers?", table, re.I):
                groups = src.customer_groups.setdefault((schema, table), {})
                label = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", col).lower()
                if kind in ("text", "character varying", "character", "citext"):
                    if label in ("city", "home_city", "customer_city"):
                        groups.setdefault("city", []).append(col)
                    if label in ("membership_tier", "loyalty_tier", "member_tier", "tier"):
                        groups.setdefault("tier", []).append(col)
                continue
            if PRIVATE.search(col) or PERSON.search(table):
                continue
            if CONTACT.search(col) and not re.search(
                r"store|outlet|branch|office|location|hotel|venue|clinic|centre|center", table, re.I
            ):
                continue
            alias = names.setdefault(oid, table if table not in src.tables else f"t{oid}")
            src.tables[alias] = (schema, table)
            src.columns[alias + "." + col] = (alias, col, kind)
        if not src.columns and not src.customer_groups:
            raise ValueError("No visible business tables")
        constraints = db.execute(
            """
            SELECT k.oid,k.contype,k.conrelid,a.attname,k.confrelid,b.attname
            FROM pg_constraint k
            CROSS JOIN LATERAL unnest(k.conkey) WITH ORDINALITY x(num,pos)
            JOIN pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=x.num
            LEFT JOIN pg_attribute b ON b.attrelid=k.confrelid AND b.attnum=k.confkey[x.pos]
            WHERE k.contype IN ('p','f') AND k.conrelid=ANY(%s::oid[])
            ORDER BY k.oid,x.pos
        """,
            (list(names),),
        ).fetchall()
        edges = {}
        for oid, typ, child, col, parent, ref in constraints:
            left = names[child] + "." + col
            if typ == "p":
                if left in src.columns:
                    src.primary.setdefault(names[child], []).append(left)
            elif parent in names and parent != child:
                edges.setdefault(oid, []).append((left, names[parent] + "." + ref))
        src.links = [
            edge for edge in edges.values() if all(k in src.columns for pair in edge for k in pair)
        ]
        # Infer only same-named references to a declared, single-column PK.
        candidates = {}
        for t, pk in src.primary.items():
            if len(pk) != 1:
                continue
            _, name, kind = src.columns[pk[0]]
            if name.lower() == "id":
                singular = re.sub("ies$", "y", t.lower())
                if singular == t.lower():
                    singular = re.sub(r"(?<!s)s$", "", singular)
                name = singular + "_id"
            elif not name.lower().endswith("_id"):
                continue
            for k, (other, label, typ) in src.columns.items():
                if (
                    t != other
                    and label.lower() == name.lower()
                    and typ == kind
                    and src.primary.get(other) != [k]
                    and src.tables[t][0] == src.tables[other][0]
                    and not any(k == a for edge in src.links for a, _ in edge)
                ):
                    candidates.setdefault(k, []).append(pk[0])
        for child, parents in candidates.items():
            if len(parents) == 1:
                src.links.append([(child, parents[0])])
    return src
