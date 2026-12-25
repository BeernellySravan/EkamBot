"""Send official practice messages as a client. Never imported by the service."""

import argparse
import asyncio
import json
import os
import re
from time import perf_counter
from urllib.parse import urlsplit
from zipfile import ZipFile

import httpx

from app import app


def facts(text):
    """Screen for missing numbers. This never computes a competition score."""
    compact = re.sub(r"(?<=\d),(?=\d)", "", text)
    return set(re.findall(r"(?<!\w)\d+(?!\w)", compact))


async def run(pack, live=False, quiet=False):
    if urlsplit(os.environ["PRACTICE_URL"]).hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Use a local practice source only")
    with ZipFile(pack) as archive:
        examples = json.loads(archive.read("practice_examples.json"))
    # Only send the practice connection string to the local service.
    target = (
        httpx.AsyncClient(base_url="http://127.0.0.1:8010", timeout=60, trust_env=False)
        if live
        else httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    )
    async with target as client:
        start = perf_counter()
        res = await client.post("/connect", json={"db_url": os.environ["PRACTICE_URL"]})
        elapsed = perf_counter() - start
        assert res.status_code == 200 and elapsed < 60, (res.status_code, elapsed)
        assert set(res.json()) == {"source_id"}
        sid = res.json()["source_id"]
        assert isinstance(sid, str) and sid
        print(f"Connected in {elapsed:.2f}s")
        latencies = []
        correct = 0
        review = []
        for item in examples:
            start = perf_counter()
            result = await client.post(
                "/chat",
                json={
                    "source_id": sid,
                    "session_id": item["session_id"],
                    "message": item["message"],
                },
            )
            duration = perf_counter() - start
            latencies.append(duration)
            assert result.status_code == 200 and duration < 30
            reply = result.json()
            assert set(reply) == {"answer", "handoff"} and type(reply["handoff"]) is bool
            assert isinstance(reply["answer"], str) and 0 < len(reply["answer"]) <= 1000
            assert "application/json" in result.headers["content-type"]
            assert not re.search(r"[*\x60#]", reply["answer"])
            correct += reply["handoff"] == item["handoff"]
            missing = facts(item["expected_answer"]) - facts(reply["answer"])
            if missing or reply["handoff"] != item["handoff"]:
                review.append(item["no"])
            if not quiet or item["no"] in review:
                print(item["no"], item["message"])
                print("Expected", item["expected_answer"])
                print("Returned", reply["answer"])
        print(f"Handoff decisions {correct}/{len(examples)}. Review answer content separately.")
        print("Questions flagged by handoff and numeric checks", review)
        print(f"Slowest chat {max(latencies):.2f}s")
        if correct != len(examples):
            raise AssertionError("Review handoff mismatches")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pack")
    parser.add_argument(
        "--live", action="store_true", help="Use the running loopback API on port 8010"
    )
    args = parser.parse_args()
    asyncio.run(run(args.pack, args.live))
