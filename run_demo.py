"""Local practice only. Start the API and demo together, then shut down cleanly."""

import argparse
import asyncio
import os
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import uvicorn
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
API = "http://127.0.0.1:8010"
UI = "http://127.0.0.1:8011"


@contextmanager
def database():
    """Only manage a dedicated user-configured cluster that this process starts."""
    url = urlsplit(os.environ["PRACTICE_URL"])
    if url.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Local practice only")
    pgdata = os.getenv("PRACTICE_PGDATA")
    if not pgdata:
        yield
        return
    port = int(os.environ["LOCAL_DB_PORT"])
    if port != url.port or port == 5432 or not 1024 <= port <= 65535 or url.hostname != "127.0.0.1":
        raise ValueError("Use a dedicated loopback practice cluster on a non-default port")
    directory = Path(pgdata).resolve(strict=True)
    if not (directory / "PG_VERSION").is_file():
        raise ValueError("Check PRACTICE_PGDATA")
    ctl = os.getenv("PG_CTL") or shutil.which("pg_ctl")
    if not ctl:
        raise ValueError("Set PG_CTL to your pg_ctl executable")
    cmd = [ctl, "-D", str(directory)]
    if (directory / "postmaster.pid").exists():
        # An already-running cluster belongs to its original operator.
        yield
        return
    logs = ROOT / "local"
    logs.mkdir(exist_ok=True)
    subprocess.run(
        cmd + ["-l", str(logs / "practice.log"), "-o", f"-h 127.0.0.1 -p {port}", "-w", "start"],
        check=True,
    )
    try:
        yield
    finally:
        subprocess.run(cmd + ["stop", "-m", "fast", "-w"], check=True)


@contextmanager
def server(module, port):
    config = uvicorn.Config(
        module,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        timeout_graceful_shutdown=30,
    )
    worker = uvicorn.Server(config)
    thread = threading.Thread(target=worker.run, daemon=True)
    thread.start()
    try:
        until = time.monotonic() + 60
        while not worker.started:
            if not thread.is_alive() or time.monotonic() >= until:
                raise RuntimeError(
                    f"Server startup failed on {port}. Check the port and database settings."
                )
            time.sleep(0.05)
        yield
    finally:
        worker.should_exit = True
        thread.join(35)


async def verify(pack):
    from check_pack import run

    async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
        page = await client.get(UI)
        assert page.status_code == 200 and 'id="question"' in page.text
        assert 'id="history"' in page.text and "__DEMO_RUN__" not in page.text
        assert os.environ["PRACTICE_URL"] not in page.text
        for asset in ("/demo.js", "/demo.css"):
            assert (await client.get(UI + asset)).status_code == 200
            assert (await client.get(API + asset)).status_code == 404
        assert (await client.get(API + "/docs")).status_code == 404
        assert (await client.get(API + "/")).status_code == 404
        bad = await client.post(UI + "/ask", json={"session_id": "local", "message": "Hello"})
        assert bad.status_code == 403
        stale = await client.post(
            UI + "/ask",
            json={"session_id": "local", "message": "Hello"},
            headers={"Origin": UI, "X-Demo-Run": "previous-run"},
        )
        assert stale.status_code == 409
        good = await client.post(
            UI + "/ask",
            json={"session_id": "local", "message": "How many are left?"},
            headers={"Origin": UI},
        )
        assert good.status_code == 200 and good.json()["handoff"] is True
    await run(pack, live=True, quiet=True)


@contextmanager
def practice():
    with database(), server("app:app", 8010), server("demo:app", 8011):
        yield


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--verify",
        metavar="ZIP",
        help="Check the local page and replay the official examples, then exit.",
    )
    args = parser.parse_args()
    try:
        with practice():
            if args.verify:
                asyncio.run(verify(args.verify))
            else:
                print(f"Open {UI} in your browser. Press Ctrl+C here to stop.", flush=True)
                while True:
                    time.sleep(1)
    except KeyboardInterrupt:
        print("Stopped the practice demo.")
