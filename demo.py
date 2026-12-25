"""Loopback-only demo. The deployed app has no UI or practice configuration."""

import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

load_dotenv()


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
        app.state.client = client
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


class Question(BaseModel):
    session_id: str = Field(pattern=r"^[a-zA-Z0-9-]{1,64}$")
    message: str = Field(min_length=1, max_length=4000)


@app.get("/")
async def page():
    return HTMLResponse(
        Path(__file__).with_name("demo.html").read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"},
    )


@app.post("/ask")
async def ask(body: Question, request: Request):
    if request.headers.get("origin") not in ("http://127.0.0.1:8011", "http://localhost:8011"):
        raise HTTPException(403)
    response = await app.state.client.post(
        "/chat", json={"source_id": app.state.source, **body.model_dump()}
    )
    response.raise_for_status()
    return response.json()
