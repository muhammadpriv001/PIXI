"""Tests for PIXI's orchestrator layer (classification, lifecycle, specialists,
verification, approvals and cancellation)."""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from app import orchestrator


class BaseOrchTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app import db

        self._tmp = tempfile.TemporaryDirectory()
        self._old_db = db.DB_PATH
        db.DB_PATH = os.path.join(self._tmp.name, "test_pixi.db")
        db.init()
        orchestrator._TASKS.clear()

    def tearDown(self):
        from app import db

        db.DB_PATH = self._old_db
        self._tmp.cleanup()
        orchestrator._TASKS.clear()

    def _patch_handlers(self):
        """Stop the existing direct handlers from running during chat tests."""
        from app import agent

        return (
            patch.object(agent.whatsapp, "maybe_handle", AsyncMock(return_value=None)),
            patch.object(agent.spotify, "maybe_handle", AsyncMock(return_value=None)),
            patch.object(agent, "_maybe_context", AsyncMock(return_value="")),
        )


class ClassificationTests(unittest.TestCase):
    def test_categories_and_routes(self):
        cases = {
            "hello": ("conversation", "chat"),
            "Open Chrome": ("pc_control", "pc_control"),
            "Open Chrome and search for the latest NASA Earth science missions.":
                ("multi_step_task", "task"),
            "what do you remember about my project": ("memory", "task"),
            "what is on my calendar tomorrow": ("calendar", "task"),
            "check my email": ("email", "task"),
            "play some music": ("media", "spotify"),
            "navigate to a cafe nearby": ("ar", "task"),
            "what is the system info": ("system_information", "task"),
            "research the latest on mars": ("research", "task"),
            "open it": ("clarification_required", "chat"),
        }
        for text, (category, route) in cases.items():
            with self.subTest(text=text):
                d = orchestrator.classify_request(text)
                self.assertEqual(d["category"], category)
                self.assertEqual(d["route"], route)

    def test_composite_plan_is_orchestrated(self):
        d = orchestrator.classify_request(
            "Open Chrome and search for the latest NASA Earth science missions."
        )
        self.assertTrue(d["orchestrated"])
        self.assertEqual(d["meta"]["app"], "Chrome")
        self.assertIn("NASA", d["meta"]["query"])

    def test_reasoning_tiers(self):
        self.assertEqual(orchestrator.select_reasoning("hello", "conversation")["tier"], "light")
        self.assertEqual(
            orchestrator.select_reasoning("thanks", "conversation")["reasoning_effort"], "low"
        )
        self.assertEqual(
            orchestrator.select_reasoning("research the latest on mars", "research")["tier"],
            "capable",
        )
        self.assertEqual(
            orchestrator.select_reasoning("open it", "clarification_required",
                                          needs_clarification=True)["tier"],
            "capable",
        )

    def test_select_reasoning_does_not_probe_models(self):
        with patch("app.model_profiles.probe_local_async", side_effect=AssertionError("probed")), \
             patch("app.model_profiles.probe_local", side_effect=AssertionError("probed")):
            out = orchestrator.select_reasoning("hello", "conversation")
        self.assertEqual(out["tier"], "light")


class LifecycleTests(BaseOrchTest):
    async def test_route_request_skips_llm_for_clear_greeting(self):
        decider = AsyncMock(return_value="task")
        route = await orchestrator.route_request("hello", llm_decider=decider)
        self.assertEqual(route, "chat")
        decider.assert_not_awaited()

    async def test_route_request_uses_llm_when_uncertain(self):
        decider = AsyncMock(return_value="task")
        route = await orchestrator.route_request("frobnicate the widget", llm_decider=decider)
        self.assertEqual(route, "task")
        decider.assert_awaited_once()

    async def test_plan_request_records_status_and_plan(self):
        plan = await orchestrator.plan_request("what is on my calendar", persona_id="pixi")
        self.assertEqual(plan["category"], "calendar")
        self.assertTrue(plan["plan"])
        task = orchestrator.get_task(plan["task_id"])
        self.assertIsNotNone(task)
        self.assertEqual(task["status"], "planning")
        self.assertEqual(task["action_state"], "planned")

    async def test_cancel_before_execution_prevents_running(self):
        task = orchestrator._create_task("research the latest on mars", "pixi")
        decision = await orchestrator.plan_request("research the latest on mars", persona_id="pixi",
                                                   task=task)
        cancelled = orchestrator.cancel_task(task["id"])
        self.assertTrue(cancelled["ok"])
        runner = AsyncMock(return_value={"ok": True, "output": "should not run"})
        out = await orchestrator.execute_decision(
            decision, handlers={"research_runner": runner}
        )
        runner.assert_not_awaited()
        self.assertEqual(out["status"], "cancelled")
        self.assertEqual(out["action_state"], "cancelled")
        self.assertFalse(out["verified"])

    async def test_cancel_during_execution_stops_completion(self):
        task = orchestrator._create_task(
            "Open Chrome and search for the latest NASA Earth science missions.", "pixi"
        )
        decision = await orchestrator.plan_request(
            "Open Chrome and search for the latest NASA Earth science missions.",
            persona_id="pixi", task=task,
        )
        async def fake_research(prompt, profile=""):
            orchestrator.cancel_task(task["id"], "User cancelled mid-task.")
            return {"ok": True, "output": "NASA results"}
        with patch("app.freefall.available", return_value=True), \
             patch("app.agent_s.available", return_value=False), \
             patch("app.freefall.run_task", AsyncMock(return_value={
                 "ok": True, "app": {"name": "Chrome"}})):
            out = await orchestrator.execute_decision(
                decision, handlers={"research_runner": fake_research}
            )
        self.assertEqual(out["status"], "cancelled")
        self.assertEqual(out["action_state"], "cancelled")
        self.assertIn("cancel", out["reply"].lower())


class ChatAcceptanceTests(BaseOrchTest):
    def setUp(self):
        super().setUp()
        self.p1, self.p2, self.p3 = self._patch_handlers()
        for p in (self.p1, self.p2, self.p3):
            p.start()

    def tearDown(self):
        for p in (self.p1, self.p2, self.p3):
            p.stop()
        super().tearDown()

    async def test_ordinary_conversation(self):
        from app import agent

        with patch.object(agent, "_run_opencode_prompt", AsyncMock(return_value={
            "ok": True, "output": "Hello! How can I help you today?", "model": "test-model",
        })):
            res = await agent.respond("hello")
        self.assertEqual(res["reply"], "Hello! How can I help you today?")
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["action_state"], "verified_completed")
        self.assertTrue(res["verified"])
        self.assertTrue(res["task_id"])
        self.assertEqual(res["category"], "conversation")

    async def test_pc_control_request(self):
        from app import agent, tools

        with patch("app.freefall.available", return_value=True), \
             patch.object(tools, "execute", AsyncMock(return_value={
                 "ok": True, "result": "Chrome is open", "steps": ["launched Chrome"],
                 "engine": "freefall", "provider": "pixi-gui",
             })) as exec_mock:
            res = await agent.respond("Open Chrome")
        exec_mock.assert_awaited_once()
        self.assertIn("Chrome is open", res["reply"])
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["action_state"], "verified_completed")
        self.assertTrue(res["verified"])
        self.assertEqual(res["category"], "pc_control")

    async def test_memory_recall_request(self):
        from app import agent, memory

        saved = memory.remember("pixi", "My favorite color is teal")
        self.assertTrue(saved)
        res = await agent.respond("what do you remember about my favorite color")
        self.assertEqual(res["category"], "memory")
        self.assertIn("teal", res["reply"])
        self.assertEqual(res["action_state"], "verified_completed")
        self.assertTrue(res["verified"])

    async def test_calendar_request(self):
        from app import agent, google

        with patch.object(google, "connected", return_value=True), \
             patch.object(google, "list_upcoming_events", AsyncMock(return_value=[
                 {"summary": "Dentist", "start": "2026-12-22T10:00", "location": "Clinic"},
             ])):
            res = await agent.respond("what is on my calendar")
        self.assertEqual(res["category"], "calendar")
        self.assertIn("Dentist", res["reply"])
        self.assertEqual(res["action_state"], "verified_completed")
        self.assertTrue(res["verified"])

    async def test_ambiguous_request_requires_clarification(self):
        from app import agent, tools

        with patch.object(tools, "execute", AsyncMock()) as exec_mock:
            res = await agent.respond("open it")
        exec_mock.assert_not_awaited()
        self.assertEqual(res["action_state"], "clarification_required")
        self.assertEqual(res["status"], "awaiting_confirmation")
        self.assertFalse(res["verified"])
        self.assertTrue(res["reply"].strip())
        self.assertEqual(res["category"], "clarification_required")

    async def test_multi_step_task_success(self):
        from app import agent

        calls: list[str] = []

        async def fake_open(task, *, task_id=""):
            calls.append("open")
            return {"ok": True, "app": {"name": "Chrome"}, "steps": ["launched Chrome"]}

        async def fake_research(prompt, **kwargs):
            calls.append("research")
            return {"ok": True, "output": "NASA Earth science missions include PACE and SWOT.",
                    "model": "test-model"}

        with patch("app.freefall.available", return_value=True), \
             patch("app.agent_s.available", return_value=False), \
             patch("app.freefall.run_task", side_effect=fake_open), \
             patch.object(agent, "_run_opencode_prompt", side_effect=fake_research):
            res = await agent.respond(
                "Open Chrome and search for the latest NASA Earth science missions."
            )
        self.assertEqual(calls, ["open", "research"])
        self.assertEqual(res["category"], "multi_step_task")
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["action_state"], "verified_completed")
        self.assertTrue(res["verified"])
        self.assertIn("Chrome", res["reply"])
        self.assertIn("PACE and SWOT", res["reply"])
        steps = res["orchestration"]["plan"]
        self.assertEqual(steps[0]["status"], "completed")
        self.assertEqual(steps[1]["status"], "completed")

    async def test_multi_step_failed_step_is_reported_honestly(self):
        from app import agent

        research = AsyncMock(return_value={"ok": True, "output": "should not run"})
        with patch("app.freefall.available", return_value=True), \
             patch("app.agent_s.available", return_value=False), \
             patch("app.freefall.run_task", AsyncMock(return_value={
                 "ok": False, "error": "Chrome failed to open"})), \
             patch.object(agent, "_run_opencode_prompt", research):
            res = await agent.respond(
                "Open Chrome and search for the latest NASA Earth science missions."
            )
        research.assert_not_awaited()
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["action_state"], "attempted_failed")
        self.assertFalse(res["verified"])
        self.assertIn("Chrome failed to open", res["reply"])
        self.assertNotIn("PACE", res["reply"])
        self.assertEqual(res["orchestration"]["plan"][1]["status"], "skipped")

    async def test_failed_tool_execution(self):
        from app import agent, tools

        with patch("app.freefall.available", return_value=True), \
             patch.object(tools, "execute", AsyncMock(return_value={
                 "ok": False, "error": "click failed", "engine": "freefall",
             })):
            res = await agent.respond("Open Chrome")
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["action_state"], "attempted_failed")
        self.assertFalse(res["verified"])
        self.assertIn("click failed", res["reply"])
        self.assertIn("click failed", res["error"])

    async def test_model_provider_failure(self):
        from app import agent

        with patch.object(agent, "_run_opencode_prompt", AsyncMock(return_value={
            "ok": False, "error": "all providers failed",
        })):
            res = await agent.respond("research the latest on mars")
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["action_state"], "attempted_failed")
        self.assertFalse(res["verified"])
        self.assertIn("all providers failed", res["reply"])

    async def test_task_requiring_approval_denied(self):
        from app import agent, tools

        with patch.object(tools, "request_approval", AsyncMock(
                return_value=(False, "denied"))) as approval, \
             patch.object(tools, "execute", AsyncMock()) as exec_mock:
            res = await agent.respond("Open Chrome and delete my saved passwords file")
        approval.assert_awaited_once()
        exec_mock.assert_not_awaited()
        self.assertEqual(res["status"], "cancelled")
        self.assertEqual(res["action_state"], "cancelled")
        self.assertFalse(res["verified"])
        self.assertIn("approval", res["reply"].lower())

    async def test_task_requiring_approval_approved(self):
        from app import agent, tools

        with patch.object(tools, "request_approval", AsyncMock(
                return_value=(True, "approved"))) as approval, \
             patch.object(tools, "execute", AsyncMock(return_value={
                 "ok": True, "result": "Deleted the requested file",
                 "steps": ["removed file"], "engine": "freefall",
             })):
            res = await agent.respond("Open Chrome and delete my saved passwords file")
        approval.assert_awaited_once()
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["action_state"], "verified_completed")
        self.assertTrue(res["verified"])

    async def test_approval_plan_sits_in_awaiting_confirmation(self):
        plan = await orchestrator.plan_request(
            "Open Chrome and delete my saved passwords file", persona_id="pixi"
        )
        self.assertTrue(plan["requires_approval"])
        task = orchestrator.get_task(plan["task_id"])
        self.assertEqual(task["status"], "awaiting_confirmation")
        self.assertEqual(task["action_state"], "planned")

    async def test_claimed_success_without_evidence_is_not_verified(self):
        from app import agent, tools

        with patch("app.freefall.available", return_value=True), \
             patch.object(tools, "execute", AsyncMock(return_value={"ok": True})):
            res = await agent.respond("Open Chrome")
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["action_state"], "attempted_failed")
        self.assertFalse(res["verified"])


class OrchestratorPersistenceTests(BaseOrchTest):
    async def test_tasks_persist_across_restart(self):
        task = orchestrator._create_task("what is on my calendar", "pixi")
        await orchestrator.plan_request("what is on my calendar", persona_id="pixi",
                                        task=task)
        # Simulate a restart: in-memory registry is empty, then restored.
        orchestrator._TASKS.clear()
        loaded = orchestrator.restore_tasks()
        self.assertGreaterEqual(loaded, 1)
        restored = orchestrator.get_task(task["id"])
        self.assertIsNotNone(restored)
        self.assertEqual(restored["status"], "planning")
        self.assertTrue(restored["plan"])
        listed = orchestrator.list_tasks()
        self.assertTrue(any(t["id"] == task["id"] for t in listed))

    async def test_cancelled_status_persists(self):
        task = orchestrator._create_task("research the latest on mars", "pixi")
        cancelled = orchestrator.cancel_task(task["id"], "User cancelled.")
        self.assertTrue(cancelled["ok"])
        orchestrator._TASKS.clear()
        orchestrator.restore_tasks()
        restored = orchestrator.get_task(task["id"])
        self.assertIsNotNone(restored)
        self.assertEqual(restored["status"], "cancelled")
        self.assertTrue(restored["cancelled"])
        self.assertEqual(restored["cancel_reason"], "User cancelled.")

    async def test_completed_task_persists_verified_result(self):
        task = orchestrator._create_task("what is the system info", "pixi")
        orchestrator.complete_request(
            task["id"], ok=True, reply="CPU usage is low.", tool="system",
            verified=True, checks=[{"check": "handler_completed", "ok": True}],
        )
        orchestrator._TASKS.clear()
        orchestrator.restore_tasks()
        restored = orchestrator.get_task(task["id"])
        self.assertEqual(restored["status"], "completed")
        self.assertEqual(restored["action_state"], "verified_completed")
        self.assertTrue(restored["result"]["verified"])
        self.assertEqual(restored["result"]["reply"], "CPU usage is low.")


if __name__ == "__main__":
    unittest.main()
