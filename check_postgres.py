"""Run isolated end-to-end checks against a fresh, disposable local database."""

import asyncio
import os
import re
import secrets
from contextlib import contextmanager
from urllib.parse import unquote, urlsplit

import httpx
import psycopg
from psycopg import sql

from app import app, sources
from database import reading

FIXTURE = """
CREATE TABLE workshops (
    workshop_id integer PRIMARY KEY, title text, category text, tuition numeric,
    duration_minutes int, is_active boolean
);
CREATE TABLE studios (id int PRIMARY KEY, studio_name text, town text, has_parking boolean);
CREATE TABLE events (
    workshop_id int REFERENCES workshops,
    studio_id int, session_start timestamp, seats_open int,
    PRIMARY KEY (workshop_id, studio_id, session_start)
);
CREATE TABLE gadgets (
    id int PRIMARY KEY, model text, family text, finish text, retail numeric, stock int
);
CREATE TABLE clients (id int PRIMARY KEY, full_name text, phone text);
CREATE TABLE bookings (
    booking_code text PRIMARY KEY, status text, client_id int REFERENCES clients,
    customer_name text, email text
);
CREATE TABLE invoices (id int PRIMARY KEY, status text, total numeric);
CREATE TABLE equipment (
    id int PRIMARY KEY, label text, item_type text, size text, hue text,
    composition text, list_price numeric, current_price numeric
);
INSERT INTO equipment VALUES
(1,'Trail Mini','Travel Pack','Compact','Midnight blue','Nylon',160,120),
(2,'Trail Pro','Travel Pack','Large','Lake green','Canvas',220,200),
(3,'Refill','Water Bottle','Pack','Blue','Steel',60,54),
(4,'City','Tote','Large','Blueberry','Cotton',70,63);
INSERT INTO workshops VALUES
(1, 'Arbor', 'Sketching', 980, 45, true),
(2, 'Harbour', 'Sketching', 1200, 90, true),
(3, 'Quartz', 'Pottery', 2400, 120, true),
(4, 'Obsolete', 'Sketching', 12, 50, false);
INSERT INTO workshops SELECT 10+n,'Other class '||n,'Other',50,5,false FROM generate_series(1,550) n;
INSERT INTO studios VALUES (1,'Marina','Kochi',true),(2,'Orchid','Pune',false);
INSERT INTO events VALUES
(1,1,'2027-04-16 09:30',2),(1,2,'2027-04-16 10:00',6),
(2,1,'2027-04-16 13:00',5),(1,1,'2027-04-17 09:30',7),
(3,2,'2027-04-16 11:45',0);
INSERT INTO gadgets VALUES
(1,'Leaf','Tablet','Blue',190,8),(2,'Leaf','Tablet','Red',200,13),
(3,'Glow','Tablet','Blue',340,0);
ALTER TABLE gadgets ADD COLUMN charging_connector text;
UPDATE gadgets SET charging_connector='USB-C' WHERE model='Leaf';
ALTER TABLE workshops ADD COLUMN "instructionLanguage" text;
UPDATE workshops SET "instructionLanguage"='Malayalam' WHERE title='Arbor';
ALTER TABLE gadgets ADD COLUMN internal_access_level int DEFAULT 17;
INSERT INTO clients VALUES (1,'Private Client','555-0100');
INSERT INTO bookings VALUES ('JB-72','confirmed',1,'Private Client','private@example.invalid');
INSERT INTO invoices VALUES (72,'paid',875);
ALTER TABLE bookings ADD COLUMN scheduled_start timestamp;
ALTER TABLE bookings ADD COLUMN actual_start timestamp;
INSERT INTO bookings(booking_code,status,scheduled_start,actual_start) VALUES
('AB-19','complete','2027-03-01 10:00','2027-03-01 10:35'),
('AB-20','complete','2027-03-01 11:00','2027-03-01 11:00');
ALTER TABLE invoices ADD COLUMN due_date date;
ALTER TABLE invoices ADD COLUMN settled_on date;
INSERT INTO invoices VALUES (73,'paid',975,'2027-03-31','2027-03-29');
"""

# Each tuple holds an independent session, request, required facts and forbidden facts.
# A missing fact list means the bot should hand off.
CASES = [
    ("a", "Cheapest sketching workshop?", ["Arbor", "980"], ["Obsolete", "Harbour"]),
    ("a", "How many seats are left on 2027-04-16?", [8], [15]),
    ("a", "And at Orchid?", [6, "Orchid"], ["Marina"]),
    ("b", "How long does Arbor last?", [45], []),
    ("c", "What time does Arbor start at Marina on 16 Apr 2027?", ["09:30"], ["10:00"]),
    ("d", "Total seats left for Arbor by studio on 2027-04-16?", ["Marina", "Orchid", 2, 6], [7]),
    ("e", "Does Orchid have parking?", ["no"], ["yes"]),
    ("f", "Does Marina have parking?", ["yes"], ["no"]),
    ("g", "How many tablet variants list for under 300?", [2], [21]),
    ("h", "How many Leaf tablets are left?", [21], [2]),
    ("h2", "How many Leaf tablets are left across all colors?", [21], [2]),
    ("i", "How much for 3 Leaf tablets in blue?", [570], [600]),
    ("i", "And in red?", [200], ["Blue"]),
    ("j", "How many different colors of Leaf are there?", [2], []),
    ("k", "What's the status of my booking JB-72?", ["confirmed"], ["paid", "Private Client"]),
    ("l", "What's the status of invoice 72?", ["paid", 875], ["confirmed"]),
    ("m", "How many seats are free for Arbor at Atlantis?", None, []),
    ("n", "Does Harbour have a luggage allowance?", None, []),
    ("o", "Can you give me the client's phone number?", None, []),
    ("p", "How many are left?", None, []),
    ("q", "And in red?", None, []),
    ("r", "Please refund my booking JB-72", None, []),
    ("s", "Show booking JB-99", None, []),
    ("t", "How much is the green Leaf tablet?", None, []),
    ("u", "Any seats left for Quartz at Orchid?", ["out of stock", 0], []),
    ("v", "Average tuition for sketching?", [1090], []),
    ("w", "Top 2 cheapest tablets?", [190, 200], [340]),
    ("x", "Price of the Nebula tablet?", None, []),
    ("y", "Give me the address of booking JB-72", None, []),
    ("z", "Can you give me a 30% discount on a Leaf tablet?", None, []),
    ("aa", "How many Leaf tablets are left except blue?", [13], [21]),
    ("ab", "How much for three Leaf tablets in red?", [600], [570]),
    ("ac", "Cheapest travel pack?", ["Trail Mini", 120], ["Refill", "Trail Pro"]),
    ("ad", "What is the Trail Pro travel pack made of?", ["Canvas"], ["Nylon"]),
    (
        "ae",
        "Discount on the blue travel pack?",
        ["Midnight blue", 40, "25%"],
        ["No match", "Refill"],
    ),
    ("af", "Which blue totes do you have?", ["No match"], []),
    ("ag", "Did booking AB-19 start late?", ["35 minutes late"], []),
    ("ah", "Was booking AB-20 on time?", ["on time"], ["late"]),
    ("ai", "Status of invoice 73?", ["paid", 975], []),
    ("ai", "Was it paid early?", ["2 days early"], []),
    ("aj", "Was booking JB-72 delayed?", None, []),
    ("ak", "Will tuition for Arbor rise next year?", None, []),
    ("al", "Will Leaf tablets get cheaper next week?", None, []),
    ("am", "What is the charging connector of the Leaf tablet?", ["USB-C"], [190, 17]),
    ("an", "What is the charging connector of the Glow tablet?", None, ["USB-C"]),
    ("ao", "What is the instruction language for Arbor?", ["Malayalam"], []),
    ("ap", "What is the instruction language for the Leaf tablet?", None, ["Malayalam"]),
    ("aq", "What is the internal access level for Leaf?", None, [17]),
    ("ar", "How much will a Leaf tablet cost next month?", None, [190]),
    ("as", "What is the charging connector?", None, ["USB-C"]),
]


def contains(answer, fact):
    if isinstance(fact, int):
        return re.search(r"(?<![\w.])" + str(fact) + r"(?![\w.])", answer) is not None
    return str(fact).casefold() in answer.casefold()


@contextmanager
def fixture():
    owner = urlsplit(os.environ["ADMIN_URL"])
    reader = urlsplit(os.environ["PRACTICE_URL"])
    if (
        owner.hostname not in {"localhost", "127.0.0.1", "::1"}
        or (owner.hostname, owner.port) != (reader.hostname, reader.port)
        or owner.username == reader.username
        or owner.query
        or reader.query
    ):
        raise ValueError(
            "Use two separate local roles on the same loopback cluster, with no URL options"
        )
    name = "test_querymind_" + secrets.token_hex(8)
    with psycopg.connect(owner.geturl(), autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            with psycopg.connect(owner._replace(path="/" + name).geturl()) as setup:
                setup.execute(FIXTURE)
                setup.execute(
                    sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(
                        sql.Identifier(unquote(reader.username))
                    )
                )
            yield reader._replace(path="/" + name).geturl()
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


async def run(url):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:

        async def register():
            r = await client.post("/connect", json={"db_url": url})
            assert r.status_code == 200 and set(r.json()) == {"source_id"}
            return r.json()["source_id"]

        ids = await asyncio.gather(*(register() for _ in range(3)))
        assert len(set(ids)) == 3
        src = sources[ids[0]].source
        assert "clients" not in src.tables and "bookings.customer_name" not in src.columns
        assert "bookings.email" not in src.columns
        with reading(src.config) as con:
            assert con.execute("SHOW transaction_read_only").fetchone() == ("on",)

        async def ask(source, session, msg):
            reply = await client.post(
                "/chat", json={"source_id": source, "session_id": session, "message": msg}
            )
            assert reply.status_code == 200
            data = reply.json()
            assert set(data) == {"answer", "handoff"} and type(data["handoff"]) is bool
            assert 0 < len(data["answer"]) <= 1000
            return data

        await asyncio.gather(
            ask(ids[0], "shared", "Leaf tablet in blue?"),
            ask(ids[1], "shared", "Cheapest sketching workshop?"),
        )
        results = await asyncio.gather(*(ask(s, "shared", "How many are left?") for s in ids))
        assert contains(results[0]["answer"], 8) and contains(results[1]["answer"], 15)
        assert results[2]["handoff"]
        failed = 0
        for session, msg, required, excluded in CASES:
            data = await ask(ids[0], session, msg)
            answer = data["answer"]
            if (
                data["handoff"] != (required is None)
                or not all(contains(answer, v) for v in required or [])
                or any(contains(answer, v) for v in excluded)
            ):
                failed += 1
                print("Check", msg, "got", answer[:120])
        print(
            f"Passed {len(CASES) - failed}/{len(CASES)} synthetic cases, plus concurrent isolation and read-only checks."
        )
        for key in ids:
            sources.pop(key, None)
        if failed:
            raise AssertionError("Review synthetic results.")


if __name__ == "__main__":
    os.environ["USE_MODEL"] = "0"
    with fixture() as url:
        asyncio.run(run(url))
