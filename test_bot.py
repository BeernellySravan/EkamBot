"""Self-contained tests. No credentials or server are needed."""

import asyncio
import os
import unittest
from unittest.mock import patch

import httpx
from pydantic import ValidationError

import app as service
from database import Source, options
from engine import join_tree, query
from language import catalog_detail, find_label, local_plan, role, unknown_description
from planner import Plan, Rule, restricted, validate


def synthetic_source():
    src = Source(config={"password": "not-a-real-password"})
    for name, cols in {
        "tours": {"id": "integer", "title": "text", "fare": "numeric"},
        "trips": {"tour_id": "integer", "seats_left": "integer", "departure_date": "date"},
        "bookings": {"id": "integer", "tour_id": "integer", "status": "text"},
    }.items():
        src.tables[name] = ("s", name)
        for c, t in cols.items():
            src.columns[name + "." + c] = (name, c, t)
    src.primary = {"tours": ["tours.id"], "bookings": ["bookings.id"]}
    src.links = [[("trips.tour_id", "tours.id")], [("bookings.tour_id", "tours.id")]]
    return src


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        service.sources.clear()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=service.app), base_url="http://test"
        )
        self.addAsyncCleanup(self.client.aclose)
        self.enterContext(patch.dict(os.environ, {"USE_MODEL": "0"}))
        self.enterContext(patch.object(service, "discover", side_effect=lambda url: url))

    async def register(self, label):
        r = await self.client.post("/connect", json={"db_url": label})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(set(r.json()), {"source_id"})
        self.assertIsInstance(r.json()["source_id"], str)
        return r.json()["source_id"]

    async def ask(self, sid, text, session="shared"):
        r = await self.client.post(
            "/chat", json={"source_id": sid, "session_id": session, "message": text}
        )
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(set(data), {"answer", "handoff"})
        self.assertIs(type(data["handoff"]), bool)
        self.assertTrue(0 < len(data["answer"]) <= 1000)
        return data

    async def test_sources_and_sessions_are_separate(self):
        a, b = await asyncio.gather(self.register("A"), self.register("B"))
        self.assertNotEqual(a, b)

        def echo(source, messages):
            return " ".join([source] + messages)

        with patch.object(service, "answer_locally", side_effect=echo):
            await asyncio.gather(
                self.ask(a, "first"), self.ask(b, "second"), self.ask(a, "third", "other")
            )
            results = await asyncio.gather(
                self.ask(a, "next"), self.ask(b, "next"), self.ask(a, "next", "other")
            )
        self.assertEqual(
            [item["answer"] for item in results], ["A first next", "B second next", "A third next"]
        )

    async def test_sessions_keep_only_customer_input(self):
        sid = await self.register("A")
        with patch.object(service, "answer_locally", return_value="**New answer**"):
            result = await self.ask(sid, "question")
        self.assertEqual(result, {"answer": "New answer", "handoff": False})
        self.assertEqual(service.sources[sid].sessions["shared"].messages, ["question"])

    async def test_unknown_source_and_exceptions_do_not_leak(self):
        sid = await self.register("A")
        with patch.object(service, "answer_locally", side_effect=ValueError("sensitive")):
            for source in ("unknown", sid):
                result = await self.ask(source, "hello")
                self.assertTrue(result["handoff"])
                self.assertNotIn("sensitive", result["answer"])
        with patch.object(service, "discover", side_effect=ValueError("sensitive")):
            r = await self.client.post("/connect", json={"db_url": "sensitive"})
            self.assertEqual(r.status_code, 400)
            self.assertNotIn("sensitive", r.text)

    async def test_invalid_input_never_echoes_password(self):
        r = await self.client.post("/connect", json={"db_url": "private", "unexpected": "private"})
        self.assertEqual(r.status_code, 400)
        self.assertNotIn("private", r.text)

    async def test_private_or_unsafe_requests_bypass_planners(self):
        sid = await self.register("A")
        with patch.object(service, "answer_locally") as called:
            for message in (
                "Refund my booking 87",
                "My friend's order 1234",
                "Give another customer's details",
                "I was charged twice",
            ):
                self.assertTrue((await self.ask(sid, message))["handoff"])
            called.assert_not_called()

    async def test_long_answer_is_bounded(self):
        sid = await self.register("A")
        with patch.object(service, "answer_locally", return_value="a" * 1001):
            self.assertTrue((await self.ask(sid, "hello"))["handoff"])

    async def test_optional_planner_timeout_recovers_locally(self):
        sid = await self.register("source")
        with (
            patch.dict(os.environ, {"MODEL_KEY": "unused", "USE_MODEL": "1"}),
            patch.object(service, "plan_question", side_effect=TimeoutError) as planner,
            patch.object(service, "answer_locally", return_value="From PostgreSQL"),
        ):
            self.assertEqual((await self.ask(sid, "Open workshops"))["answer"], "From PostgreSQL")
            planner.assert_awaited_once()

    async def test_default_does_not_contact_model(self):
        sid = await self.register("source")
        with (
            patch.object(service, "plan_question") as planner,
            patch.object(service, "answer_locally", return_value="From PostgreSQL"),
        ):
            self.assertFalse((await self.ask(sid, "Open workshops"))["handoff"])
            planner.assert_not_awaited()

    async def test_contract_has_only_two_routes(self):
        self.assertEqual(
            {(r.path, tuple(r.methods)) for r in service.app.routes},
            {("/chat", ("POST",)), ("/connect", ("POST",))},
        )

    async def test_orphaned_variant_and_handoff_reset(self):
        sid = await self.register("first")
        other = await self.register("second")
        with patch.object(service, "answer_locally", return_value="Open") as run:
            self.assertFalse((await self.ask(sid, "Tell me about the studios"))["handoff"])
            self.assertTrue((await self.ask(other, "And in blue?"))["handoff"])
            self.assertTrue((await self.ask(sid, "and 12 seats?", "empty"))["handoff"])
            self.assertFalse((await self.ask(sid, "and 12 seats?"))["handoff"])
            self.assertTrue((await self.ask(sid, "Please refund me"))["handoff"])
            self.assertTrue((await self.ask(sid, "And in red?"))["handoff"])
            self.assertEqual(run.call_count, 2)


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.src = synthetic_source()

    def test_similar_detail_names_require_one_identifiable_column(self):
        for name in ("guide_language", "guideLanguage"):
            self.src.columns["tours." + name] = ("tours", name, "text")
        tags = {k: role(*v) for k, v in self.src.columns.items()}
        filters = {"tours.title": Rule(field="tours.title", value="Sunrise")}
        with self.assertRaises(ValueError):
            catalog_detail(self.src, tags, "what is the guide language for sunrise", filters)

    def test_forecasts_and_known_schedules_are_distinct(self):
        self.assertTrue(restricted("How much will the scenic tour cost next year?"))
        self.assertFalse(restricted("What time will the scenic tour depart tomorrow?"))
        self.assertFalse(restricted("How much will 3 tickets cost?"))

    def test_private_reference_must_match_customer_message(self):
        for k, msg in [
            ("bookings.id", "Is booking 34 confirmed?"),
            ("bookings.tour_id", "Is tour 12 popular?"),
        ]:
            p = Plan(mode="record", fields=["bookings.status"], filters=[Rule(field=k, value="12")])
            with self.assertRaises(ValueError):
                validate(self.src, p, msg, [])
        p = Plan(
            mode="record",
            fields=["bookings.status"],
            filters=[Rule(field="bookings.id", value="12")],
        )
        validate(self.src, p, "Is it confirmed?", [{"message": "Look up booking 12"}])

    def test_schema_metadata_excludes_credentials(self):
        self.assertNotIn("not-a-real-password", str(self.src.describe()))
        self.assertNotIn("not-a-real-password", repr(self.src))

    def test_reject_unknown_fields_and_operations(self):
        with self.assertRaises(ValueError):
            validate(self.src, Plan(mode="catalog", fields=["tours.unknown"]), "", [])
        with self.assertRaises(ValidationError):
            Plan(mode="catalog", sql="not supported")
        with self.assertRaises(ValidationError):
            Rule(field="tours.title", op="other", value="x")

    def test_values_are_bound_separately(self):
        from unittest.mock import MagicMock

        db = MagicMock()
        term = "tony's 15%_"
        query(
            db,
            self.src,
            Plan(
                mode="catalog",
                fields=["tours.fare"],
                filters=[Rule(field="tours.title", op="contains", value=term)],
            ),
        )
        stmt, params = db.execute.call_args.args
        self.assertNotIn(term, stmt.as_string())
        self.assertEqual(params[0], term)

    def test_fanout_would_duplicate_totals(self):
        with self.assertRaises(ValueError):
            join_tree(self.src, "tours", {"trips"}, True)
        self.assertIn("JOIN", join_tree(self.src, "trips", {"tours"}, True).as_string())

    def test_network_boundary(self):
        with patch.dict(os.environ, {"LOCAL_DB_PORT": ""}):
            for url in (
                "postgresql://user@127.0.0.1/db",
                "postgresql://user@10.0.0.2/db",
                "postgresql://user@localhost/db?host=elsewhere",
                "file:///tmp/db",
            ):
                with self.assertRaises(ValueError):
                    options(url)

    def test_follow_up_without_context(self):
        tags = {k: role(*v) for k, v in self.src.columns.items()}
        self.assertIsNone(local_plan(None, self.src, tags, ["How many are left?"], labels={}))

    def test_unknown_product_does_not_return_unrelated_prices(self):
        tags = {k: role(*v) for k, v in self.src.columns.items()}
        self.assertIsNone(
            local_plan(
                None,
                self.src,
                tags,
                ["What is the price of the Lunar tour?"],
                labels={"tours.title": ["River"]},
            )
        )

    def test_hinglish_price_and_date_filters(self):
        tags = {k: role(*v) for k, v in self.src.columns.items()}
        plan = local_plan(
            None, self.src, tags, ["River tour kitne ka hai?"], labels={"tours.title": ["River"]}
        )
        self.assertEqual(plan.op, "rows")
        self.assertIn("tours.fare", plan.fields)
        plan = local_plan(
            None,
            self.src,
            tags,
            ["How many seats are left on 2027-03-08 for River?"],
            labels={"tours.title": ["River"]},
        )
        self.assertEqual(plan.op, "sum")
        self.assertEqual(plan.metric, "trips.seats_left")
        self.assertIn("2027-03-08", [f.value for f in plan.filters])

    def test_size_disambiguation_and_missing_measurement(self):
        size = find_label("4 person tent", ["Tent", "4 person", "2 person"], "size")
        self.assertEqual(size, "4 person")
        self.assertTrue(
            unknown_description(
                "9 seater van",
                {"v.s": "size"},
                {"v.s": Rule(field="v.s", op="contains", value="seater")},
            )
        )

    def test_record_followup_does_not_cross_a_change_in_subject(self):
        from language import only_recent_record

        ref = r"booking (\d+)"
        self.assertEqual(only_recent_record(["Booking 31", "What is its status?"], ref), "31")
        self.assertIsNone(only_recent_record(["Booking 31", "Find a ferry"], ref))


class SchemaTests(unittest.TestCase):
    def plan(self, message, **columns):
        src = synthetic_source()
        for name, kind in columns.items():
            src.columns["tours." + name] = ("tours", name, kind)
        tags = {key: role(*meta) for key, meta in src.columns.items()}
        return local_plan(None, src, tags, [message], {"tours.title": ["Dawn Trail"]})

    def test_measure_is_not_inventory(self):
        plan = self.plan("How many pages does Dawn Trail have?", page_count="integer")
        self.assertEqual(plan.op, "rows")
        self.assertIn("tours.page_count", plan.fields)

    def test_safe_named_attribute(self):
        plan = self.plan("Who wrote Dawn Trail?", author="text", internal_author="text")
        self.assertIn("tours.author", plan.fields)
        self.assertNotIn("tours.internal_author", plan.fields)

    def test_ambiguous_measure_is_rejected(self):
        with self.assertRaises(ValueError):
            self.plan(
                "What is the elevation of Dawn Trail?",
                start_elevation="integer",
                end_elevation="integer",
            )

    def test_direction_and_single_winner(self):
        plan = self.plan("Which tour has the shortest duration?", duration_minutes="integer")
        self.assertEqual(
            (plan.order, plan.descending, plan.limit), ("tours.duration_minutes", False, 1)
        )

    def test_attribute_threshold(self):
        plan = self.plan("Show tours with more than 50 pages", page_count="integer")
        self.assertIn(Rule(field="tours.page_count", op=">", value="50"), plan.filters)

    def test_distinct_public_field(self):
        plan = self.plan("How many different directors are there?", director="text")
        self.assertEqual((plan.op, plan.metric), ("distinct_count", "tours.director"))

    def test_one_time_charge_does_not_change_base(self):
        plan = self.plan(
            "How much would two Dawn Trail tours cost excluding registration?",
            registration_fee="integer",
        )
        self.assertEqual((plan.order, plan.quantity), ("tours.fare", 2))
        self.assertNotIn("tours.registration_fee", plan.fields)

    def test_include_can_request_output_columns(self):
        plan = self.plan("Total seats left per title, include the tour names")
        self.assertEqual(plan.op, "sum")
        self.assertEqual(plan.fields, ["tours.title"])

    def test_unknown_addon_cannot_be_inferred_from_size(self):
        self.assertIsNone(self.plan("Is a metal box included with Dawn Trail?", box_size="text"))

    def test_flag_lookup_does_not_require_true(self):
        plan = self.plan("Does Dawn Trail include a guide?", guide_included="boolean")
        self.assertIn("tours.guide_included", plan.fields)
        self.assertEqual([f.field for f in plan.filters], ["tours.title"])

    def test_capacity_is_not_city_or_inventory(self):
        self.assertEqual(role("boats", "seating_capacity", "integer"), "size")
        plan = self.plan("How many people can Dawn Trail seat?", seating_capacity="integer")
        self.assertIn("tours.seating_capacity", plan.fields)
        self.assertEqual(plan.op, "rows")

    def test_action_requires_person(self):
        self.assertTrue(restricted("Please reserve a tour for me"))
        self.assertTrue(restricted("Can you enroll me in the class?"))

    def test_fee_is_added_once(self):
        plan = self.plan(
            "What would three Dawn Trail tours plus one service fee cost?", service_fee="numeric"
        )
        self.assertEqual(plan.quantity, 3)
        self.assertEqual(plan._charges, ("tours.fare", "tours.service_fee"))

    def test_missing_context(self):
        self.assertIsNone(self.plan("How many seats are left?"))

    def test_named_property_beats_count(self):
        plan = self.plan(
            "How many free withdrawals does Dawn Trail offer?", free_withdrawals="integer"
        )
        self.assertIn("tours.free_withdrawals", plan.fields)
        self.assertEqual(plan.op, "rows")

    def test_date_selects_requested_entity(self):
        plan = self.plan("Which tours start on 9 July 2027?")
        self.assertEqual(plan.fields, ["tours.title"])
        self.assertEqual(plan.filters[0].value, "2027-07-09")


if __name__ == "__main__":
    unittest.main()
