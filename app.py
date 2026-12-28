"""Two public endpoints. One process, concurrent requests, in-memory capabilities."""

import asyncio
import os
import re
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from psycopg import sql
from answers import respond
from schema_match import compare_prices, paired_total
from database import discover, reading
from language import local_plan, needs_context, role
from planner import plan_question, restricted, validate

load_dotenv(Path(__file__).with_name(".env"))
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
sources = {}
model_paused_until = 0.0


class Connect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    db_url: SecretStr = Field(min_length=1, max_length=4096)


class Chat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str = Field(min_length=1, max_length=256)
    session_id: str = Field(min_length=1, max_length=512)
    message: str = Field(min_length=1, max_length=4000)


class Reply(BaseModel):
    answer: str = Field(min_length=1, max_length=1000)
    handoff: bool


@dataclass
class Conversation:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    messages: list = field(default_factory=list)
    touched: float = field(default_factory=time.monotonic)


@dataclass
class RegistryEntry:
    source: object
    sessions: OrderedDict = field(default_factory=OrderedDict)

    def conversation(self, key):
        # No await while modifying the mapping. The event loop owns this state.
        now = time.monotonic()
        for sid, chat in list(self.sessions.items()):
            if not chat.lock.locked() and (now - chat.touched > 3600 or len(self.sessions) > 1024):
                del self.sessions[sid]
        chat = self.sessions.setdefault(key, Conversation())
        self.sessions.move_to_end(key)
        chat.touched = now
        return chat


def handoff():
    return Reply(answer="I'll ask a team member to help you with this.", handoff=True)


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exc):
    # Validation errors must never echo the supplied connection string.
    return JSONResponse({"detail": "Invalid request fields"}, status_code=400)


@app.post("/connect")
async def connect(body: Connect):
    try:
        src = await asyncio.wait_for(
            asyncio.to_thread(discover, body.db_url.get_secret_value()), timeout=53
        )
    except Exception:
        raise HTTPException(400, "Unable to connect to this PostgreSQL source") from None
    token = secrets.token_urlsafe(32)
    sources[token] = RegistryEntry(src)
    return {"source_id": token}


def answer_locally(src, messages, proposed=None):
    with reading(src.config) as db:
        tags = {k: role(*v) for k, v in src.columns.items()}

        if not proposed and re.search(
            r"\b(?:instead of|(?:more|less) per \w+|than .+ per \w+|together|altogether|combined|total)\b",
            messages[-1],
            re.I,
        ):
            combined = paired_total(db, src, tags, messages[-1])
            if combined:
                return combined
        comparison = re.fullmatch(
            r"how much (more|less) (?:is|does) (.+?) (?:cost )?than (.+?)[?.!]*",
            messages[-1].strip(),
            re.I,
        )
        if comparison:
            return compare_prices(db, src, tags, comparison)
        plan = proposed or local_plan(db, src, tags, messages)
        if not plan or plan.mode == "handoff":
            return None
        validate(src, plan, messages[-1], [{"message": m} for m in messages[:-1]])
        return respond(db, src, plan, messages[-1])


def customer_counts(src, message, scoped=False):
    """Only accept complete count requests. Never look up a person or accept a predicate."""
    if len(src.customer_groups) != 1:
        return handoff()
    table, groups = next(iter(src.customer_groups.items()))
    text = " ".join(message.casefold().strip().rstrip("?.!").split())
    dimension = r"(?:city|cities|(?:membership |loyalty |member )?tiers?)"
    if scoped and text in ("how many rows", "how many rows are there", "count rows"):
        text = "total customers"
    if scoped and re.fullmatch(
        r"(?:and |what about )?(?:by |per |in each )?(?:city|(?:membership |loyalty )?tier)", text
    ):
        text = "count customers by " + re.sub(
            r"^(?:and |what about )?(?:by |per |in each )?", "", text
        )
    match = re.fullmatch(
        r"(?:please )?(?:(?:show|give|tell)(?: me)? )?(?:the )?"
        r"(?:(?:how many|count(?: of)?|number of|total(?: number of)?) (?:registered )?customers?|customers?(?: counts?)?)"
        r"(?: are there| do (?:we|you) have| are registered)?(?: in total)?"
        r"(?: (?:grouped )?(?:by|per|in|for|across) (?:each |every )?(" + dimension + r")"
        r"(?: (?:and|or) (?:by |per |each )?(" + dimension + r"))?)?",
        text,
    )
    if not match or (not match[1] and not re.search(r"\b(counts?|many|number|total)\b", text)):
        return handoff()
    dimensions = list(
        dict.fromkeys("city" if d.startswith("cit") else "tier" for d in match.groups() if d)
    )
    if any(len(groups.get(key, [])) != 1 for key in dimensions):
        return handoff()
    target = sql.Identifier(*table)
    with reading(src.config) as db:
        if not dimensions:
            n = db.execute(sql.SQL("SELECT count(*) FROM {}").format(target)).fetchone()[0]
            return Reply(answer=f"Total customers: {n:,}", handoff=False)
        parts = []
        for key in dimensions:
            col = sql.Identifier(groups[key][0])
            rows = db.execute(
                sql.SQL(
                    "SELECT {0}, count(*) FROM {1} GROUP BY {0} ORDER BY 2 DESC, 1 LIMIT 101"
                ).format(col, target)
            ).fetchall()
            if not rows or len(rows) > 100:
                return handoff()
            parts.append("Customers by city" if key == "city" else "Customers by membership tier")
            for label, count in rows:
                label = (label or "").strip() or "Unspecified"
                if not re.fullmatch(r"[\w .'-]{1,60}", label) or re.search(r"\d{6}", label):
                    return handoff()
                parts.append(f"{label}: {count:,}")
    answer = "\n".join(parts)
    return Reply(answer=answer, handoff=False) if len(answer) <= 1000 else handoff()


async def work(body, entry):
    global model_paused_until
    message = body.message.strip()
    conversation = entry.conversation(body.session_id)
    async with conversation.lock:
        history = conversation.messages
        # Fail closed on an unsupported or interrupted turn. A later pronoun
        # must not silently jump back across a handoff to a stale selection.
        conversation.messages = []
        if re.search(r"\bcustomers?\b", message, re.I) and entry.source.customer_groups:
            return await asyncio.to_thread(customer_counts, entry.source, message)
        if not message or restricted(message) or (not history and needs_context(message)):
            return handoff()
        messages = history + [message]
        src = entry.source
        answer = None
        if (
            os.getenv("MODEL_KEY")
            and os.getenv("USE_MODEL", "0") == "1"
            and time.monotonic() >= model_paused_until
        ):
            try:
                plan = await asyncio.wait_for(
                    plan_question(src, [{"message": m} for m in history], message), timeout=12
                )
                if plan.mode == "handoff":
                    return handoff()
                if not plan.anchor:
                    answer = await asyncio.to_thread(answer_locally, src, messages, plan)
            except httpx.HTTPStatusError as error:
                if error.response.status_code in (401, 403, 429):
                    model_paused_until = time.monotonic() + 60
            except (TimeoutError, httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
                pass
        if not answer:
            answer = await asyncio.to_thread(answer_locally, src, messages)
        if not answer:
            return handoff()
        plain = re.sub(r"[*\x60#]+", "", answer).strip()
        if not plain or len(plain) > 1000:
            return handoff()
        # Only customer input survives the transaction. Recompute references
        # on the next turn instead of persisting result rows or answer text.
        conversation.messages = messages[-5:]
        return Reply(answer=plain, handoff=False)


@app.post("/chat")
async def chat(body: Chat) -> Reply:
    entry = sources.get(body.source_id)
    if entry is None:
        return handoff()
    try:
        return await asyncio.wait_for(work(body, entry), timeout=27)
    except Exception:
        # Keep exceptions, credentials and database values out of HTTP/log output.
        return handoff()
