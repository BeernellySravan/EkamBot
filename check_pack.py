"""Send official practice messages as a client. Never imported by the service."""
import argparse
import json
import os
from time import perf_counter
from zipfile import ZipFile

from fastapi.testclient import TestClient

from app import app


def run(pack):
    with ZipFile(pack) as archive:
        examples = json.loads(archive.read("practice_examples.json"))
    with TestClient(app) as client:
        start = perf_counter()
        res = client.post("/connect", json={"db_url":os.environ["PRACTICE_URL"]})
        elapsed = perf_counter()-start
        assert res.status_code == 200 and elapsed < 60, (res.status_code,elapsed)
        assert set(res.json()) == {"source_id"}
        sid = res.json()["source_id"]
        assert isinstance(sid,str) and sid
        print(f"Connected in {elapsed:.2f}s")
        latencies = []
        correct = 0
        for item in examples:
            start = perf_counter()
            result = client.post("/chat",json={
                "source_id":sid,"session_id":item["session_id"],"message":item["message"]})
            duration = perf_counter()-start
            latencies.append(duration)
            assert result.status_code==200 and duration<30
            reply = result.json()
            assert set(reply)=={"answer","handoff"} and type(reply["handoff"]) is bool
            assert isinstance(reply["answer"],str) and 0<len(reply["answer"])<=1000
            correct += reply["handoff"]==item["handoff"]
            print(item["no"],item["message"])
            print("Expected",item["expected_answer"])
            print("Returned",reply["answer"])
        print(f"Handoff decisions {correct}/{len(examples)}. Review answer content separately.")
        print(f"Slowest chat {max(latencies):.2f}s")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pack")
    run(parser.parse_args().pack)
