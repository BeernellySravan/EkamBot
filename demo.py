"""Loopback-only demo. The deployed app has no UI or practice configuration."""

import asyncio
import os
import re
import secrets
from contextlib import asynccontextmanager
from dataclasses import replace
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from psycopg import sql
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from answers import respond
from app import Chat, RegistryEntry, customer_counts, handoff, work
from database import discover, reading
from language import norm, role, table_kind
from planner import Plan, Rule, restricted, validate

load_dotenv()


def table_menu(url):
    """Build isolated demo sources from the same safe schema used by the API."""
    source = discover(url)
    entries = {}
    options = []
    with reading(source.config) as db:
        db_name = db.execute("SELECT current_database()").fetchone()[0]
        tables = db.execute("""
            SELECT table_schema, table_name FROM information_schema.tables
            WHERE table_schema NOT IN ('pg_catalog','information_schema')
            AND table_type='BASE TABLE' AND table_schema NOT LIKE 'pg_%'
            ORDER BY table_schema, table_name
        """).fetchall()
        aliases = {v: k for k, v in source.tables.items()}
        for schema, name in tables:
            alias = aliases.get((schema, name))
            label = name if schema == "public" else f"{schema}.{name}"
            if (schema, name) in source.customer_groups:
                key = label
                groups = source.customer_groups[(schema, name)]
                scoped = replace(
                    source,
                    tables={},
                    columns={},
                    primary={},
                    links=[],
                    customer_groups={(schema, name): groups},
                )
                entries[key] = RegistryEntry(scoped)
                count = db.execute(
                    sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, name))
                ).fetchone()[0]
                options.append(
                    f'<option value="{escape(key)}" data-counts="yes">{escape(label)} · {count:,} rows · counts only</option>'
                )
                continue
            if alias is None:
                options.append(f"<option disabled>{escape(label)} · restricted</option>")
                continue
            columns = {k: v for k, v in source.columns.items() if v[0] == alias}
            # No other tables or relationship edges are available to this planner.
            scoped = replace(
                source,
                tables={alias: (schema, name)},
                columns=columns,
                primary={alias: source.primary.get(alias, [])},
                links=[],
                customer_groups={},
            )
            entries[alias] = RegistryEntry(scoped)
            fields = ", ".join(
                v[1]
                for v in columns.values()
                if not re.search(r"(customer|patient|user|member|client)_?id$", v[1], re.I)
            )
            count = db.execute(
                sql.SQL("SELECT count(*) FROM {}").format(source.table(alias))
            ).fetchone()[0]
            options.append(
                f'<option value="{escape(alias)}" data-fields="{escape(fields)}">{escape(label)} · {count:,} rows</option>'
            )
    return entries, escape(db_name), "".join(options)


def table_fact(src, text):
    """Answer simple scoped counts or referenced line items without crossing tables."""
    table = next(iter(src.tables))
    if restricted(text):
        return None
    with reading(src.config) as db:
        if table_kind(table) == "public" and re.fullmatch(
            r"(?:how many|count)(?: total)? (?:row|record|entry|"
            + re.escape(norm(table))
            + r")(?: are there| in total| in this table)?",
            norm(text),
        ):
            n = db.execute(sql.SQL("SELECT count(*) FROM {}").format(src.table(table))).fetchone()[
                0
            ]
            return f"{table} · {n:,} rows"
        if table_kind(table) != "line":
            return None
        ref = re.fullmatch(
            r"(?:show |list |what are |what did i order in )?(?:the )?(?:items? (?:in |for )?)?(order|invoice|booking|purchase) (?:id )?(\d+)(?: items?)?",
            text.strip().lower().rstrip("?."),
        )
        if not ref:
            return None
        keys = [k for k, (_, c, _) in src.columns.items() if norm(c) == ref[1] + " id"]
        fields = [
            k
            for k, (_, c, _) in src.columns.items()
            if norm(c)
            in (
                "qty",
                "quantity",
                "unit price",
                "sku",
                "item name",
                "product name",
                "variant id",
                "product id",
            )
        ]
        if len(keys) != 1 or not fields:
            return None
        plan = Plan(
            mode="record", fields=keys + fields, filters=[Rule(field=keys[0], value=ref[2])]
        )
        validate(src, plan, text, [])
        return respond(db, src, plan, text)


async def scoped_reply(body, entry):
    question = Chat(source_id="local", session_id=body.session_id, message=body.message)
    try:
        if entry.source.customer_groups:
            result = await asyncio.to_thread(customer_counts, entry.source, body.message, True)
            return result.model_dump()
        table = next(iter(entry.source.tables))
        tags = {role(*v) for v in entry.source.columns.values()}
        if (
            table_kind(table) == "public"
            and "topic" not in tags
            and (
                (
                    re.search(r"\b(price|cost|cheapest|most expensive)\b", norm(body.message))
                    and not tags & {"price", "list"}
                )
                or (
                    re.search(r"\b(stock|left|remaining)\b", norm(body.message))
                    and "units" not in tags
                )
            )
        ):
            return {
                "answer": "This table lacks that information. Choose All tables to combine related data.",
                "handoff": True,
            }
        if table_kind(table) == "line" or re.match(r"^(how many|count) ", norm(body.message)):
            fact = await asyncio.to_thread(table_fact, entry.source, body.message)
            if fact and len(fact) <= 1000:
                entry.conversation(body.session_id).messages = []
                return {"answer": fact, "handoff": False}
        reply = await asyncio.wait_for(work(question, entry), timeout=27)
    except Exception:
        reply = handoff()
    if reply.handoff:
        reply.answer = "I couldn’t verify that in this table. Try All tables or ask a team member."
    return reply.model_dump()


@asynccontextmanager
async def lifespan(app):
    url = os.environ["PRACTICE_URL"]
    if urlsplit(url).hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Use a local practice database")
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8010", trust_env=False, timeout=60
    ) as client:
        response = await client.post("/connect", json={"db_url": url})
        if response.status_code != 200:
            raise RuntimeError("Start the practice database and API first.")
        app.state.source = response.json()["source_id"]
        # A public marker lets the tab distinguish old demo runs. Never
        # expose the API's source capability or any connection details.
        app.state.run_marker = secrets.token_hex(16)
        app.state.client = client
        app.state.entries, app.state.database, app.state.options = await asyncio.to_thread(
            table_menu, url
        )
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


class Question(BaseModel):
    table: str = Field(default="", max_length=128)
    session_id: str = Field(pattern=r"^[a-zA-Z0-9-]{1,64}$")
    message: str = Field(min_length=1, max_length=4000)


@app.get("/")
async def page():
    return HTMLResponse(
        Path(__file__)
        .with_name("demo.html")
        .read_text(encoding="utf-8")
        .replace("__DEMO_RUN__", app.state.run_marker)
        .replace("__DATABASE__", app.state.database)
        .replace("__TABLES__", app.state.options),
        headers={
            "Cache-Control": "no-store",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'",
        },
    )


@app.get("/demo.css")
async def styles():
    return FileResponse(
        Path(__file__).with_name("demo.css"),
        media_type="text/css",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/demo.js")
async def script():
    return FileResponse(
        Path(__file__).with_name("demo.js"),
        media_type="text/javascript",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/ask")
async def ask(body: Question, request: Request):
    if request.headers.get("origin") != str(request.base_url).rstrip("/"):
        raise HTTPException(403)
    if request.headers.get("x-demo-run", app.state.run_marker) != app.state.run_marker:
        raise HTTPException(409, "Reload this tab to start a new chat.")
    if body.table:
        entry = app.state.entries.get(body.table)
        if entry is None:
            raise HTTPException(400, "Select an available table.")
        data = await scoped_reply(body, entry)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})
    response = await app.state.client.post(
        "/chat", json={"source_id": app.state.source, **body.model_dump(exclude={"table"})}
    )
    response.raise_for_status()
    return JSONResponse(response.json(), headers={"Cache-Control": "no-store"})
