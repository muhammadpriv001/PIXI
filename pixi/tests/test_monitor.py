"""Acceptance tests for the proactive monitor (PIXI Intelligence Upgrade #5)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import agent, config, db, google, monitor, startup_brief


def _set(key: str, value: str) -> None:
    with db.connect() as conn:
        db.set_setting(conn, key, value)


def _local_ts(year=2026, month=6, day=15, hour=12, minute=0) -> float:
    return datetime(year, month, day, hour, minute).timestamp()


class MonitorTestBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._backups = tempfile.TemporaryDirectory()
        self._old_db = db.DB_PATH
        self._old_backups = config.BACKUPS
        db.DB_PATH = os.path.join(self._tmp.name, "monitor_test.db")
        config.BACKUPS = Path(self._backups.name)
        db.init()
        _set("monitor_enabled", "1")
        _set("monitor_quiet_start", "")
        _set("monitor_quiet_end", "")
        _set("monitor_calendar_lookahead_min", "60")
        _set("monitor_autonomy_level", "1")
        _set("monitor_approved_actions", "[]")
        monitor.set_snapshot_provider(None)

    async def asyncTearDown(self):
        await monitor.stop()
        monitor.set_snapshot_provider(None)
        db.DB_PATH = self._old_db
        config.BACKUPS = self._old_backups
        self._backups.cleanup()
        self._tmp.cleanup()

    def _insert_intention(self, text: str, due_at: int, status: str = "open") -> int:
        with db.connect() as conn:
            cur = conn.execute(
                "insert into intentions(persona_id,text,due_at,status,created_at) values(?,?,?,?,?)",
                ("pixi", text, due_at, status, due_at - 3600),
            )
            return int(cur.lastrowid)


class DeterministicChecksTests(MonitorTestBase):
    async def test_startup_briefing_includes_proactive_notice(self):
        now = _local_ts()
        monitor.notify(
            dedupe_key="brief:1",
            source="intentions",
            reason="Open intention is overdue",
            message="Overdue follow-up: send the report",
            priority="normal",
            ts=now,
        )
        with patch.object(startup_brief, "time_weather_worker", AsyncMock(return_value={
            "ok": True, "text": "It's noon.", "data": {"time": "12:00"}})), \
             patch.object(startup_brief, "connections_worker", return_value={
                 "ok": True, "text": "Google is connected.", "data": {"google": True}}):
            out = await startup_brief.build_briefing(
                persona={"id": "pixi", "name": "Pixi"},
                snapshot={"cpu": 10, "memory": 20},
            )
        self.assertTrue(out["ok"])
        self.assertIn("send the report", out["text"])
        self.assertIn("send the report", out["sections"]["proactive"])
        self.assertEqual(len(out["data"]["proactive"]["notifications"]), 1)

        # No pending notices -> no proactive line.
        monitor.clear_notifications()
        empty = startup_brief.proactive_worker()
        self.assertEqual(empty["text"], "")
        self.assertEqual(empty["data"]["notifications"], [])

    async def test_upcoming_calendar_event_and_duplicate_dedupe(self):
        now = _local_ts()
        start = datetime.fromtimestamp(now + 20 * 60).astimezone().isoformat()
        events = [{
            "id": "evt-1", "summary": "Design review", "start": start,
            "location": "Room 4", "end": "", "link": "https://example.test/evt",
        }]
        with patch.object(google, "connected", return_value=True), \
             patch.object(google, "list_upcoming_events", AsyncMock(return_value=events)):
            first = await monitor.run_once(now=now, checks=["calendar"])
            second = await monitor.run_once(now=now, checks=["calendar"])
        self.assertTrue(first["ok"])
        self.assertEqual(first["checks"]["calendar"]["created"], 1)
        self.assertEqual(first["created"], 1)
        self.assertEqual(second["checks"]["calendar"]["created"], 0)
        items = monitor.list_notifications(status="pending")
        self.assertEqual(len(items), 1)
        n = items[0]
        self.assertEqual(n["source"], "calendar")
        self.assertEqual(n["priority"], "normal")
        self.assertTrue(n["reason"])
        self.assertIn("Design review", n["message"])
        self.assertIn("Room 4", n["message"])
        self.assertGreater(n["created_at"], 0)
        self.assertEqual(n["data"]["event_id"], "evt-1")
        self.assertEqual(n["status"], "pending")

    async def test_calendar_event_outside_lookahead_is_ignored(self):
        now = _local_ts()
        start = datetime.fromtimestamp(now + 5 * 60 * 60).astimezone().isoformat()
        events = [{"id": "evt-far", "summary": "Later", "start": start}]
        with patch.object(google, "connected", return_value=True), \
             patch.object(google, "list_upcoming_events", AsyncMock(return_value=events)):
            out = await monitor.run_once(now=now, checks=["calendar"])
        self.assertEqual(out["created"], 0)
        self.assertEqual(monitor.list_notifications(), [])

    async def test_calendar_check_requests_bounded_window(self):
        now = _local_ts()
        mock_list = AsyncMock(return_value=[])
        with patch.object(google, "connected", return_value=True), \
             patch.object(google, "list_upcoming_events", mock_list):
            await monitor.run_once(now=now, checks=["calendar"])
        mock_list.assert_awaited_once()
        args, kwargs = mock_list.await_args
        self.assertEqual(args[0], 50)
        self.assertEqual(kwargs["time_max"], now + 60 * 60)
        self.assertLessEqual(kwargs["time_min"], now)

    async def test_project_monitoring_dirty_and_unpushed_with_dedupe(self):
        if not shutil.which("git"):
            self.skipTest("git is not installed")
        now = _local_ts()
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            remote = Path(tmp) / "remote.git"
            repo.mkdir()

            def git(cwd, *args):
                proc = subprocess.run(
                    ["git", "-C", str(cwd), *args],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                )
                if proc.returncode != 0:
                    self.fail(f"git {args} failed: {proc.stderr}")
                return proc.stdout.strip()

            git(Path(tmp), "init", "--bare", str(remote))
            git(repo, "init")
            git(repo, "config", "user.name", "PIXI Test")
            git(repo, "config", "user.email", "pixi@example.invalid")
            git(repo, "config", "commit.gpgsign", "false")
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            git(repo, "add", "README.md")
            git(repo, "commit", "-m", "initial")
            git(repo, "remote", "add", "origin", str(remote))
            git(repo, "push", "-u", "origin", "HEAD")
            (repo / "README.md").write_text("hi\nchanged\n", encoding="utf-8")
            git(repo, "add", "README.md")
            git(repo, "commit", "-m", "local only")
            (repo / "notes.txt").write_text("pending\n", encoding="utf-8")

            missing = Path(tmp) / "missing"
            plain = Path(tmp) / "plain"
            plain.mkdir()
            _set("monitor_project_paths", json.dumps([str(repo), str(missing), str(plain)]))

            out = await monitor.run_once(now=now, checks=["projects"])
            self.assertTrue(out["ok"])
            res = out["checks"]["projects"]
            self.assertEqual(res["created"], 2)
            self.assertEqual(res["checked"], 1)
            self.assertEqual(res["skipped_count"], 2)
            items = monitor.list_notifications(source="project")
            self.assertEqual(len(items), 2)
            messages = " ".join(i["message"] for i in items)
            self.assertIn("uncommitted", messages)
            self.assertIn("unpushed", messages)
            self.assertTrue(all(i["data"]["project"] == "repo" for i in items))
            self.assertTrue(all(i["data"]["path"] for i in items))
            self.assertIn("projects", monitor.status()["checks"])
            self.assertIn("github", monitor.status()["checks"])

            # GitHub repository is auto-detected from the origin remote URL.
            git(repo, "remote", "set-url", "origin", "https://github.com/Acme/Widgets.git")
            _set("monitor_github_repos", "[]")
            self.assertIn("Acme/Widgets", monitor.github_repos(include_detected=True))

            again = await monitor.run_once(now=now + 60, checks=["projects"])
            self.assertEqual(again["checks"]["projects"]["created"], 0)
            self.assertEqual(len(monitor.list_notifications(source="project")), 2)

    async def test_project_fetch_updates_behind_state_and_respects_disable(self):
        if not shutil.which("git"):
            self.skipTest("git is not installed")
        now = _local_ts()

        def git(cwd, *args):
            proc = subprocess.run(
                ["git", "-C", str(cwd), *args],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            if proc.returncode != 0:
                self.fail(f"git {args} failed: {proc.stderr}")
            return proc.stdout.strip()

        def make_clones(base: Path):
            remote = base / "remote.git"
            local = base / "local"
            other = base / "other"
            base.mkdir(parents=True)
            git(base, "init", "--bare", str(remote))
            local.mkdir()
            git(local, "init")
            git(local, "config", "user.name", "PIXI Test")
            git(local, "config", "user.email", "pixi@example.invalid")
            git(local, "config", "commit.gpgsign", "false")
            (local / "a.txt").write_text("one\n", encoding="utf-8")
            git(local, "add", "a.txt")
            git(local, "commit", "-m", "initial")
            git(local, "remote", "add", "origin", str(remote))
            git(local, "push", "-u", "origin", "HEAD")
            git(base, "clone", str(remote), str(other))
            git(other, "config", "user.name", "PIXI Test")
            git(other, "config", "user.email", "pixi@example.invalid")
            git(other, "config", "commit.gpgsign", "false")
            (other / "a.txt").write_text("two\n", encoding="utf-8")
            git(other, "add", "a.txt")
            git(other, "commit", "-m", "remote commit")
            git(other, "push")
            return local

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local_fetch = make_clones(base / "fetch_on")
            _set("monitor_project_paths", json.dumps([str(local_fetch)]))
            _set("monitor_git_fetch", "1")
            _set("monitor_git_fetch_interval_sec", "900")
            out = await monitor.run_once(now=now, checks=["projects"])
            res = out["checks"]["projects"]
            self.assertTrue(out["ok"])
            self.assertEqual(res["created"], 1)
            items = monitor.list_notifications(source="project")
            self.assertEqual(len(items), 1)
            self.assertIn("behind", items[0]["message"].lower())
            self.assertEqual(items[0]["data"]["behind"], 1)
            self.assertTrue(items[0]["data"]["upstream"].startswith("origin/"))
            # Fetch is throttled: another sweep within the interval reuses refs.
            git(base / "fetch_on" / "other", "config", "user.name", "PIXI Test")
            (base / "fetch_on" / "other" / "a.txt").write_text("three\n", encoding="utf-8")
            git(base / "fetch_on" / "other", "add", "a.txt")
            git(base / "fetch_on" / "other", "commit", "-m", "second remote commit")
            git(base / "fetch_on" / "other", "push")
            throttled = await monitor.run_once(now=now + 60, checks=["projects"])
            self.assertEqual(throttled["created"], 0)

            # Fetch disabled: local tracking refs stay stale so no behind alert.
            local_off = make_clones(base / "fetch_off")
            _set("monitor_project_paths", json.dumps([str(local_off)]))
            _set("monitor_git_fetch", "0")
            off = await monitor.run_once(now=now, checks=["projects"])
            self.assertTrue(off["ok"])
            self.assertEqual(off["created"], 0)
            self.assertEqual(len(monitor.list_notifications(source="project")), 1)

    async def test_project_monitor_skips_when_no_paths_or_git_missing(self):
        now = _local_ts()
        _set("monitor_project_paths", "[]")
        empty = await monitor.run_once(now=now, checks=["projects"])
        self.assertEqual(empty["checks"]["projects"]["skipped"], "no_projects")

        with tempfile.TemporaryDirectory() as tmp:
            _set("monitor_project_paths", json.dumps([tmp]))
            with patch.object(monitor, "_git", side_effect=FileNotFoundError("git")):
                out = await monitor.run_once(now=now, checks=["projects"])
        self.assertFalse(out["ok"])
        self.assertIn("git", out["checks"]["projects"]["error"])

    async def test_overdue_intention_creates_notification(self):
        now = _local_ts()
        due_id = self._insert_intention("Call the dentist", int(now) - 2 * 3600)
        self._insert_intention("Future follow-up", int(now) + 3600)
        self._insert_intention("Resolved overdue", int(now) - 3600, status="done")
        out = await monitor.run_once(now=now, checks=["intentions"])
        self.assertTrue(out["ok"])
        self.assertEqual(out["checks"]["intentions"]["created"], 1)
        items = monitor.list_notifications(source="intentions")
        self.assertEqual(len(items), 1)
        self.assertIn("Call the dentist", items[0]["message"])
        self.assertIn("overdue", items[0]["message"].lower())
        self.assertEqual(items[0]["data"]["intention_id"], due_id)
        # Re-running does not duplicate.
        again = await monitor.run_once(now=now + 60, checks=["intentions"])
        self.assertEqual(again["created"], 0)
        self.assertEqual(len(monitor.list_notifications()), 1)

    async def test_failed_background_tasks_notify_once(self):
        now = _local_ts()
        # Persisted orchestrator failure.
        with db.connect() as conn:
            conn.execute(
                "insert into orchestrator_tasks(id,data,created_at,updated_at) values(?,?,?,?)",
                ("orch-1", json.dumps({
                    "id": "orch-1", "status": "failed", "persona_id": "pixi",
                    "text": "Summarize emails", "error": "provider timeout",
                }), now, now),
            )
        # Persisted background job failure.
        with db.connect() as conn:
            conn.execute(
                """create table if not exists background_jobs (
                     id text primary key, name text, last_status text,
                     last_error text, last_run integer, updated_at integer)"""
            )
            conn.execute(
                "insert into background_jobs(id,name,last_status,last_error,last_run,updated_at) "
                "values(?,?,?,?,?,?)",
                ("job-1", "nightly-backup", "failed", "disk full", int(now), int(now)),
            )
        character_task = {
            "id": "char-task-1", "target_id": "pixi", "target_name": "Pixi",
            "task": "Open the report", "status": "failed", "error": "window not found",
        }
        with patch.object(agent, "list_tasks", return_value=[character_task]):
            out = await monitor.run_once(now=now, checks=["tasks"])
        self.assertTrue(out["ok"])
        self.assertEqual(out["checks"]["tasks"]["created"], 3)
        items = monitor.list_notifications(source="task")
        self.assertEqual(len(items), 3)
        self.assertTrue(all(i["priority"] == "high" for i in items))
        self.assertTrue(all("failed" in i["message"].lower() for i in items))
        # Same failures on the next sweep are deduplicated.
        with patch.object(agent, "list_tasks", return_value=[character_task]):
            again = await monitor.run_once(now=now + 60, checks=["tasks"])
        self.assertEqual(again["checks"]["tasks"]["created"], 0)
        self.assertEqual(len(monitor.list_notifications(source="task")), 3)

    async def test_agent_failure_hook_creates_notification(self):
        rec = {
            "id": "task-hook-1", "target_id": "nova", "target_name": "Nova",
            "task": "Generate weekly summary", "error": "model unavailable",
        }
        await agent._notify_task_completion(rec, False)
        items = monitor.list_notifications(source="task")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["priority"], "high")
        self.assertIn("Nova", items[0]["message"])
        self.assertEqual(items[0]["data"]["task_id"], "task-hook-1")
        # A successful task must not notify.
        await agent._notify_task_completion({"id": "task-hook-2"}, True)
        self.assertEqual(len(monitor.list_notifications(source="task")), 1)

    async def test_disabled_monitoring_skips_checks_and_notifications(self):
        _set("monitor_enabled", "0")
        with patch.object(google, "connected", return_value=True), \
             patch.object(google, "list_upcoming_events", AsyncMock(side_effect=AssertionError("should not run"))):
            out = await monitor.run_once(now=_local_ts())
        self.assertTrue(out["ok"])
        self.assertFalse(out["enabled"])
        self.assertEqual(out["checks"], {})
        self.assertEqual(out["created"], 0)
        rec, state = monitor.notify(
            dedupe_key="disabled:1", source="system", reason="test", message="hello",
        )
        self.assertIsNone(rec)
        self.assertEqual(state, "disabled")
        self.assertEqual(monitor.list_notifications(status="all"), [])
        self.assertFalse(monitor.status()["enabled"])

    async def test_quiet_hours_suppress_normal_but_not_urgent(self):
        _set("monitor_quiet_start", "22:00")
        _set("monitor_quiet_end", "07:00")
        night = datetime(2026, 1, 10, 23, 15).timestamp()
        self.assertTrue(monitor.in_quiet_hours(night))
        self.assertTrue(monitor.in_quiet_hours(datetime(2026, 1, 11, 6, 59)))
        self.assertFalse(monitor.in_quiet_hours(datetime(2026, 1, 11, 7, 0)))
        self.assertFalse(monitor.in_quiet_hours(datetime(2026, 1, 10, 21, 59)))
        rec, state = monitor.notify(
            dedupe_key="quiet:normal", source="calendar", reason="soon",
            message="Normal notice", priority="normal", ts=night,
        )
        self.assertIsNone(rec)
        self.assertEqual(state, "quiet_hours")
        high, hstate = monitor.notify(
            dedupe_key="quiet:high", source="task", reason="failed",
            message="Urgent notice", priority="high", ts=night,
        )
        self.assertEqual(hstate, "created")
        self.assertIsNotNone(high)
        crit, cstate = monitor.notify(
            dedupe_key="quiet:critical", source="persona", reason="critical",
            message="Critical notice", priority="critical", ts=night,
        )
        self.assertEqual(cstate, "created")
        self.assertIsNotNone(crit)
        # Daytime normal notices pass.
        day = datetime(2026, 1, 10, 12, 0).timestamp()
        day_rec, day_state = monitor.notify(
            dedupe_key="quiet:day", source="system", reason="info",
            message="Day notice", priority="normal", ts=day,
        )
        self.assertEqual(day_state, "created")
        self.assertIsNotNone(day_rec)
        self.assertEqual(len(monitor.list_notifications()), 3)

    async def test_low_priority_never_interrupts(self):
        rec, state = monitor.notify(
            dedupe_key="low:1", source="calendar", reason="fyi",
            message="Low notice", priority="low", ts=_local_ts(),
        )
        self.assertIsNone(rec)
        self.assertEqual(state, "low_priority")
        self.assertEqual(monitor.list_notifications(), [])

    async def test_quiet_hours_non_wrapping_window(self):
        _set("monitor_quiet_start", "09:00")
        _set("monitor_quiet_end", "17:00")
        self.assertTrue(monitor.in_quiet_hours(datetime(2026, 1, 10, 9, 0)))
        self.assertTrue(monitor.in_quiet_hours(datetime(2026, 1, 10, 16, 59)))
        self.assertFalse(monitor.in_quiet_hours(datetime(2026, 1, 10, 17, 0)))
        self.assertFalse(monitor.in_quiet_hours(datetime(2026, 1, 10, 8, 59)))

    async def test_system_low_battery_and_disk(self):
        now = _local_ts()
        monitor.set_snapshot_provider(lambda: {
            "battery": 12, "plugged": False, "disk_free_gb": 2.4,
        })
        out = await monitor.run_once(now=now, checks=["system"])
        self.assertEqual(out["checks"]["system"]["created"], 2)
        items = monitor.list_notifications(source="system")
        self.assertEqual(len(items), 2)
        messages = " ".join(i["message"] for i in items)
        self.assertIn("Battery", messages)
        self.assertIn("disk", messages.lower())
        again = await monitor.run_once(now=now + 60, checks=["system"])
        self.assertEqual(again["checks"]["system"]["created"], 0)

        # Plugged in -> battery alert stops; lower tier generates a new one.
        monitor.set_snapshot_provider(lambda: {
            "battery": 5, "plugged": False, "disk_free_gb": 20,
        })
        third = await monitor.run_once(now=now + 120, checks=["system"])
        self.assertEqual(third["checks"]["system"]["created"], 1)
        monitor.set_snapshot_provider(lambda: {
            "battery": 5, "plugged": True, "disk_free_gb": 20,
        })
        fourth = await monitor.run_once(now=now + 180, checks=["system"])
        self.assertEqual(fourth["checks"]["system"]["created"], 0)

    async def test_github_issues_prs_and_failed_workflows_dedupe(self):
        now = _local_ts()
        _set("monitor_project_paths", "[]")
        _set("monitor_github_repos", json.dumps(["acme/demo"]))
        _set("github_token", "ghp_test_token")
        _set("monitor_autonomy_level", "1")

        async def fake_get(token, path, params=None):
            self.assertEqual(token, "ghp_test_token")
            if path == "/user":
                return {"login": "alice"}
            if path == "/repos/acme/demo/issues":
                self.assertEqual(params.get("assignee"), "alice")
                return [
                    {"number": 7, "title": "Fix login bug",
                     "html_url": "https://github.com/acme/demo/issues/7",
                     "created_at": "2026-06-15T05:00:00Z",
                     "updated_at": "2026-06-15T06:00:00Z"},
                    {"number": 8, "title": "A PR, not an issue",
                     "pull_request": {"url": "x"},
                     "created_at": "2026-06-15T05:00:00Z"},
                ]
            if path == "/repos/acme/demo/pulls":
                return [
                    {"number": 9, "title": "Add tests",
                     "html_url": "https://github.com/acme/demo/pull/9",
                     "head": {"sha": "abc123"},
                     "requested_reviewers": [{"login": "alice"}],
                     "updated_at": "2026-06-15T06:00:00Z"},
                    {"number": 10, "title": "Someone else's review",
                     "html_url": "https://github.com/acme/demo/pull/10",
                     "head": {"sha": "def456"},
                     "requested_reviewers": [{"login": "bob"}],
                     "updated_at": "2026-06-15T06:00:00Z"},
                ]
            if path == "/repos/acme/demo/actions/runs":
                return {"workflow_runs": [
                    {"id": 55, "name": "CI", "head_branch": "main",
                     "conclusion": "failure",
                     "created_at": "2026-06-15T05:00:00Z",
                     "html_url": "https://github.com/acme/demo/actions/runs/55",
                     "run_attempt": 1},
                    {"id": 56, "name": "Old failure", "head_branch": "main",
                     "conclusion": "failure",
                     "created_at": "2026-01-01T00:00:00Z",
                     "html_url": "https://github.com/acme/demo/actions/runs/56"},
                ]}
            self.fail(f"unexpected GitHub path {path}")

        with patch.object(monitor, "_github_api_get", fake_get):
            first = await monitor.run_once(now=now, checks=["github"])
            second = await monitor.run_once(now=now + 60, checks=["github"])
        self.assertTrue(first["ok"])
        self.assertEqual(first["checks"]["github"]["created"], 3)
        self.assertEqual(second["checks"]["github"]["created"], 0)
        items = monitor.list_notifications(source="github")
        self.assertEqual(len(items), 3)
        kinds = {i["data"]["kind"] for i in items}
        self.assertEqual(kinds, {"issue", "pull", "workflow"})
        workflow = next(i for i in items if i["data"]["kind"] == "workflow")
        self.assertEqual(workflow["priority"], "high")
        self.assertIn("CI", workflow["message"])
        issue = next(i for i in items if i["data"]["kind"] == "issue")
        self.assertEqual(issue["priority"], "normal")
        self.assertIn("Fix login bug", issue["message"])
        pull = next(i for i in items if i["data"]["kind"] == "pull")
        self.assertIn("#9", pull["message"])
        self.assertTrue(all(i["data"]["url"].startswith("https://github.com/") for i in items))

    async def test_github_unconfigured_and_unavailable_are_handled(self):
        now = _local_ts()
        _set("monitor_project_paths", "[]")
        _set("monitor_github_repos", json.dumps(["acme/demo"]))
        with db.connect() as conn:
            conn.execute("delete from settings where key='github_token'")
        with patch.dict(os.environ, {"GITHUB_TOKEN": "", "PIXI_GITHUB_TOKEN": ""}):
            no_token = await monitor.run_once(now=now, checks=["github"])
        self.assertTrue(no_token["ok"])
        self.assertEqual(no_token["checks"]["github"]["skipped"], "not_configured")

        _set("github_token", "ghp_test_token")
        with patch.object(monitor, "_github_api_get",
                          AsyncMock(side_effect=RuntimeError("rate limit exceeded"))):
            failed = await monitor.run_once(now=now, checks=["github"])
        self.assertFalse(failed["ok"])
        self.assertIn("rate limit exceeded", failed["checks"]["github"]["error"])
        self.assertEqual(failed["created"], 0)
        self.assertFalse(monitor.status()["checks"]["github"]["last_ok"])

    async def test_github_url_automation_scopes_validate_urls(self):
        _set("monitor_autonomy_level", "3")
        _set("monitor_approved_actions", json.dumps([
            "github.issues", "github.pulls", "github.actions", "github.repo",
        ]))
        fake_exec = AsyncMock(return_value={"ok": True, "opened": "url"})
        with patch("app.tools.execute", fake_exec):
            ok = await monitor.execute_approved_automation(
                "github.issues", url="https://github.com/acme/demo/issues/7",
            )
            bad_host = await monitor.execute_approved_automation(
                "github.pulls", url="https://example.com/acme/demo/pull/9",
            )
            bad_scheme = await monitor.execute_approved_automation(
                "github.actions", url="http://github.com/acme/demo/actions/runs/55",
            )
        self.assertTrue(ok["ok"])
        fake_exec.assert_awaited_once_with(
            "open_app", {"target": "https://github.com/acme/demo/issues/7"},
            persona_id="pixi", auto_approve=False,
        )
        self.assertFalse(bad_host["ok"])
        self.assertFalse(bad_scheme["ok"])
        self.assertEqual(monitor.action_for_notification({
            "source": "github", "data": {"kind": "pull", "url": "https://github.com/a/b/pull/1"},
        }), "github.pulls")
        self.assertEqual(monitor.action_for_notification({
            "source": "github", "data": {"kind": "workflow", "url": "https://github.com/a/b/actions/runs/1"},
        }), "github.actions")

    async def test_external_integration_unavailable_is_handled(self):
        now = _local_ts()
        with patch.object(google, "connected", return_value=True), \
             patch.object(google, "list_upcoming_events", AsyncMock(side_effect=RuntimeError("network down"))):
            first = await monitor.run_once(now=now, checks=["calendar"])
            second = await monitor.run_once(now=now + 60, checks=["calendar"])
        self.assertFalse(first["ok"])
        self.assertFalse(first["checks"]["calendar"]["ok"])
        self.assertIn("network down", first["checks"]["calendar"]["error"])
        self.assertIn("network down", first["checks"]["calendar"]["error"].lower())
        self.assertEqual(first["created"], 0)
        state = monitor.status()["checks"]["calendar"]
        self.assertEqual(state["last_ok"], False)
        self.assertEqual(state["failure_count"], 2)
        self.assertIn("network down", state["last_error"])

        # Not connected is a clean, non-error skip.
        with patch.object(google, "connected", return_value=False):
            skipped = await monitor.run_once(now=now, checks=["calendar"])
        self.assertTrue(skipped["ok"])
        self.assertEqual(skipped["checks"]["calendar"]["skipped"], "not_connected")

        # A failing system snapshot provider must not crash the sweep.
        monitor.set_snapshot_provider(lambda: (_ for _ in ()).throw(RuntimeError("no sensors")))
        sys_out = await monitor.run_once(now=now, checks=["system"])
        self.assertTrue(sys_out["ok"])
        self.assertEqual(sys_out["checks"]["system"]["skipped"], "no_snapshot")

    async def test_notification_acknowledge_and_dismiss(self):
        now = _local_ts()
        first, _s1 = monitor.notify(
            dedupe_key="ack:1", source="intentions", reason="overdue",
            message="First", priority="normal", ts=now,
        )
        second, _s2 = monitor.notify(
            dedupe_key="ack:2", source="system", reason="low disk",
            message="Second", priority="normal", ts=now,
        )
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        acked = monitor.acknowledge_notification(first["id"])
        self.assertEqual(acked["status"], "acknowledged")
        self.assertTrue(acked["acknowledged"])
        self.assertIsNotNone(acked["acknowledged_at"])
        dismissed = monitor.dismiss_notification(second["id"])
        self.assertEqual(dismissed["status"], "dismissed")
        self.assertTrue(dismissed["dismissed"])
        self.assertIsNotNone(dismissed["dismissed_at"])
        self.assertEqual(monitor.list_notifications(status="pending"), [])
        self.assertEqual(len(monitor.list_notifications(status="all")), 2)
        self.assertEqual(monitor.pending_count(), 0)
        # Missing IDs are handled.
        self.assertIsNone(monitor.acknowledge_notification("missing"))
        self.assertIsNone(monitor.dismiss_notification("missing"))

    async def test_monitor_restart_persists_state_and_deduplicates(self):
        now = _local_ts()
        intention_id = self._insert_intention("Renew passport", int(now) - 3600)
        first = await monitor.run_once(now=now, checks=["intentions"])
        self.assertEqual(first["created"], 1)
        last_run = monitor.status()["last_run"]
        self.assertEqual(last_run["ts"], int(now))
        check_state = monitor.status()["checks"]["intentions"]
        self.assertEqual(check_state["last_run"], int(now))
        self.assertTrue(check_state["last_ok"])

        # Simulate a monitor restart: fresh service instance, same database.
        restarted = monitor.MonitorService()
        self.assertFalse(restarted.is_running())
        self.assertTrue(await restarted.start())
        self.assertTrue(restarted.is_running())
        await asyncio.sleep(0.05)
        self.assertTrue(await restarted.stop())
        self.assertFalse(restarted.is_running())

        # Last-run timestamps survived and the same overdue intention is not re-sent.
        self.assertIn("last_run", monitor.status())
        second = await monitor.run_once(now=now + 60, checks=["intentions"])
        self.assertEqual(second["created"], 0)
        self.assertEqual(len(monitor.list_notifications()), 1)
        self.assertEqual(monitor.list_notifications()[0]["data"]["intention_id"], intention_id)

    async def test_service_start_stop_restart_and_status(self):
        fake_run = AsyncMock(return_value={"ok": True, "enabled": True, "checks": {}, "created": 0})
        with patch.object(monitor, "run_once", fake_run):
            self.assertTrue(await monitor.start())
            self.assertTrue(monitor.is_running())
            self.assertTrue(monitor.status()["running"])
            # Starting twice is a no-op, not a duplicate loop.
            self.assertFalse(await monitor.start())
            await asyncio.sleep(0.02)
            await monitor.stop()
            self.assertFalse(monitor.is_running())
            self.assertFalse(monitor.status()["running"])
            # Restart works cleanly.
            self.assertTrue(await monitor.start())
            await asyncio.sleep(0.02)
            await monitor.stop()
            self.assertFalse(monitor.is_running())
        self.assertGreaterEqual(fake_run.await_count, 2)

    async def test_autonomy_levels_and_approved_automation(self):
        now = _local_ts()
        executor = AsyncMock(return_value={"opened": True})

        # Level 1: inform only.
        _set("monitor_autonomy_level", "1")
        rec, _ = monitor.notify(
            dedupe_key="auto:1", source="calendar", reason="soon",
            message="Event soon", ts=now,
        )
        self.assertEqual(rec["data"]["autonomy_level"], 1)
        self.assertEqual(rec["data"]["autonomy_mode"], "inform")
        self.assertNotIn("suggested_action", rec["data"])
        res = await monitor.execute_approved_automation("calendar.prep", executor)
        self.assertFalse(res["ok"])
        executor.assert_not_awaited()

        # Level 2: recommend, still requires user approval.
        _set("monitor_autonomy_level", "2")
        rec2, _ = monitor.notify(
            dedupe_key="auto:2", source="task", reason="failed",
            message="Task failed", ts=now,
        )
        self.assertEqual(rec2["data"]["autonomy_level"], 2)
        self.assertEqual(rec2["data"]["autonomy_mode"], "recommend")
        self.assertTrue(rec2["data"]["suggested_action"])
        res = await monitor.execute_approved_automation("calendar.prep", executor)
        self.assertFalse(res["ok"])
        executor.assert_not_awaited()

        # Level 3 without explicit allow-list: still blocked.
        _set("monitor_autonomy_level", "3")
        res = await monitor.execute_approved_automation("calendar.prep", executor)
        self.assertFalse(res["ok"])
        self.assertIn("not explicitly approved", res["error"])
        executor.assert_not_awaited()

        # Level 3 with allow-list: delegated to the existing tool/approval executor.
        _set("monitor_approved_actions", json.dumps(["calendar.prep"]))
        res = await monitor.execute_approved_automation("calendar.prep", executor, "morning")
        self.assertTrue(res["ok"])
        self.assertEqual(res["result"], {"opened": True})
        executor.assert_awaited_once_with("morning")

        # Other scopes remain blocked.
        res = await monitor.execute_approved_automation("email.send", executor)
        self.assertFalse(res["ok"])
        executor.assert_awaited_once()

        # Executor failures are reported cleanly.
        _set("monitor_approved_actions", json.dumps(["calendar.prep", "email.send"]))
        failing = AsyncMock(side_effect=RuntimeError("approval denied"))
        res = await monitor.execute_approved_automation("email.send", failing)
        self.assertFalse(res["ok"])
        self.assertIn("approval denied", res["error"])

    async def test_builtin_automation_routes_through_tools_policy(self):
        _set("monitor_autonomy_level", "3")
        _set("monitor_approved_actions", json.dumps(["calendar.open", "project.open"]))
        fake_exec = AsyncMock(return_value={"ok": True, "opened": "calendar"})
        with patch("app.tools.execute", fake_exec):
            res = await monitor.execute_approved_automation("calendar.open")
        self.assertTrue(res["ok"])
        fake_exec.assert_awaited_once_with(
            "open_app", {"target": "https://calendar.google.com/"},
            persona_id="pixi", auto_approve=False,
        )

        # Tool refusal / user denial propagates as a failed automation.
        denied = AsyncMock(return_value={
            "ok": False, "cancelled": True, "reason": "User denied the action.",
        })
        with patch("app.tools.execute", denied):
            res = await monitor.execute_approved_automation("calendar.open")
        self.assertFalse(res["ok"])
        self.assertIn("denied", res["error"])
        self.assertIn("result", res)

        # project.open only accepts folders from the watched project list.
        with tempfile.TemporaryDirectory() as tmp:
            watched = Path(tmp) / "watched"
            other = Path(tmp) / "other"
            watched.mkdir()
            other.mkdir()
            _set("monitor_project_paths", json.dumps([str(watched)]))
            ok_exec = AsyncMock(return_value={"ok": True, "opened": str(watched)})
            with patch("app.tools.execute", ok_exec):
                good = await monitor.execute_approved_automation("project.open", path=str(watched))
                bad = await monitor.execute_approved_automation("project.open", path=str(other))
            self.assertTrue(good["ok"])
            ok_exec.assert_awaited_once_with(
                "open_app", {"target": str(watched)}, persona_id="pixi", auto_approve=False,
            )
            self.assertFalse(bad["ok"])
            self.assertIn("watched project", bad["error"])

    async def test_level3_notification_triggers_allowlisted_automation_once(self):
        now = _local_ts()
        _set("monitor_autonomy_level", "3")
        _set("monitor_approved_actions", json.dumps(["calendar.open"]))
        fake_exec = AsyncMock(return_value={"ok": True, "opened": "calendar"})
        with patch("app.tools.execute", fake_exec):
            rec, state = await monitor.notify_async(
                dedupe_key="automation:event:1", source="calendar",
                reason="Calendar event starting soon", message="Event soon",
                priority="normal", ts=now,
            )
            self.assertEqual(state, "created")
            self.assertIsNotNone(rec)
            self.assertTrue(rec["data"]["automation"]["ok"])
            self.assertEqual(rec["data"]["automation"]["action"], "calendar.open")
            fake_exec.assert_awaited_once()
            stored = monitor.get_notification(rec["id"])
            self.assertTrue(stored["data"]["automation"]["ok"])
            # Repeated finding is deduplicated and must not re-run automation.
            dup, dstate = await monitor.notify_async(
                dedupe_key="automation:event:1", source="calendar",
                reason="Calendar event starting soon", message="Event soon",
                priority="normal", ts=now,
            )
            self.assertEqual(dstate, "duplicate")
            self.assertEqual(fake_exec.await_count, 1)

        # Level 1/2 never triggers automation even when a scope is listed.
        _set("monitor_autonomy_level", "2")
        with patch("app.tools.execute", AsyncMock()) as no_exec:
            await monitor.notify_async(
                dedupe_key="automation:event:2", source="calendar",
                reason="Calendar event starting soon", message="Another event",
                priority="normal", ts=now,
            )
            no_exec.assert_not_awaited()


class MonitorApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import main as main_mod
        cls.main = main_mod
        cls.client = TestClient(main_mod.app)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._backups = tempfile.TemporaryDirectory()
        self._old_db = db.DB_PATH
        self._old_backups = config.BACKUPS
        db.DB_PATH = os.path.join(self._tmp.name, "monitor_api.db")
        config.BACKUPS = Path(self._backups.name)
        db.init()
        _set("monitor_enabled", "1")
        _set("monitor_quiet_start", "")
        _set("monitor_quiet_end", "")
        _set("monitor_approved_actions", "[]")

    def tearDown(self):
        db.DB_PATH = self._old_db
        config.BACKUPS = self._old_backups
        self._backups.cleanup()
        self._tmp.cleanup()

    def test_notification_endpoints_and_settings(self):
        rec, _ = monitor.notify(
            dedupe_key="api:1", source="intentions", reason="overdue",
            message="Follow up on invoice", priority="normal", ts=_local_ts(),
        )
        resp = self.client.get("/api/monitor/notifications?status=pending")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["pending"], 1)
        self.assertEqual(body["notifications"][0]["id"], rec["id"])

        ack = self.client.post(f"/api/monitor/notifications/{rec['id']}/ack")
        self.assertEqual(ack.status_code, 200)
        self.assertEqual(ack.json()["notification"]["status"], "acknowledged")
        self.assertEqual(self.client.get("/api/monitor/notifications").json()["pending"], 0)

        second, _ = monitor.notify(
            dedupe_key="api:2", source="system", reason="disk",
            message="Low disk", priority="normal", ts=_local_ts(),
        )
        dismiss = self.client.post(f"/api/monitor/notifications/{second['id']}/dismiss")
        self.assertEqual(dismiss.status_code, 200)
        self.assertEqual(dismiss.json()["notification"]["status"], "dismissed")
        self.assertEqual(self.client.post("/api/monitor/notifications/nope/ack").status_code, 404)
        self.assertEqual(self.client.post("/api/monitor/notifications/nope/dismiss").status_code, 404)

        status = self.client.get("/api/monitor/status").json()
        self.assertTrue(status["ok"])
        self.assertIn("quiet_hours", status)
        self.assertEqual(status["autonomy_level"], 1)
        self.assertIn("calendar", status["checks"])

        saved = self.client.post("/api/settings", json={
            "monitor_enabled": False,
            "monitor_interval_sec": 1,
            "monitor_calendar_lookahead_min": 5000,
            "monitor_quiet_start": "21:30",
            "monitor_quiet_end": "06:15",
            "monitor_autonomy_level": 9,
            "monitor_project_paths": "C:\\Projects\\One\nC:\\Projects\\Two",
            "monitor_approved_actions": "calendar.open, bogus.scope, project.open",
            "monitor_git_fetch": False,
            "monitor_git_fetch_interval_sec": 1,
            "monitor_github_repos": "Acme/Demo\nhttps://github.com/Other/Repo",
            "github_token": "ghp_test_token",
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        st = self.client.get("/api/state").json()["settings"]
        self.assertFalse(st["monitor_enabled"])
        self.assertEqual(st["monitor_interval_sec"], 5)
        self.assertEqual(st["monitor_calendar_lookahead_min"], 1440)
        self.assertEqual(st["monitor_quiet_start"], "21:30")
        self.assertEqual(st["monitor_quiet_end"], "06:15")
        self.assertEqual(st["monitor_autonomy_level"], 3)
        self.assertEqual(st["monitor_project_paths"], "C:\\Projects\\One\nC:\\Projects\\Two")
        self.assertEqual(st["monitor_approved_actions"], "calendar.open, project.open")
        self.assertEqual(st["monitor_available_actions"], [
            "calendar.open", "github.actions", "github.issues", "github.pulls",
            "github.repo", "project.open",
        ])
        self.assertFalse(st["monitor_git_fetch"])
        self.assertEqual(st["monitor_git_fetch_interval_sec"], 60)
        self.assertEqual(st["monitor_github_repos"], "Acme/Demo\nOther/Repo")
        self.assertTrue(st["github_token_set"])
        self.assertEqual(st["github_token"], "")
        mon_status = self.client.get("/api/monitor/status").json()
        self.assertEqual(mon_status["approved_actions"], ["calendar.open", "project.open"])
        self.assertEqual(mon_status["project_paths"], ["C:\\Projects\\One", "C:\\Projects\\Two"])
        self.assertEqual(mon_status["github_repos"], ["Acme/Demo", "Other/Repo"])
        self.assertTrue(mon_status["github_configured"])
        self.assertFalse(mon_status["git_fetch"])
        self.assertIn("calendar.open", mon_status["available_actions"])
        self.assertIn("github.issues", mon_status["available_actions"])

        bad = self.client.post("/api/settings", json={"monitor_quiet_start": "not-a-time"})
        self.assertEqual(bad.status_code, 400)

        # Manual run respects the disabled flag.
        run = self.client.post("/api/monitor/run").json()
        self.assertFalse(run["enabled"])

    def test_startup_briefing_endpoint_includes_proactive_section(self):
        with patch.object(self.main.monitor, "list_notifications", return_value=[{
            "id": "n1", "message": "Overdue follow-up: call Alex",
            "reason": "overdue", "source": "intentions", "priority": "normal",
        }]), \
             patch.object(self.main.startup_brief, "connections_worker", return_value={
                 "ok": True, "text": "Google is connected.", "data": {}}), \
             patch.object(self.main.startup_brief, "time_weather_worker", AsyncMock(return_value={
                 "ok": True, "text": "It's noon.", "data": {}})), \
             patch.object(self.main, "_SYSTEM_CACHE", {"ts": 1, "data": {"cpu": 5, "memory": 10}}):
            resp = self.client.get("/api/greeting/startup")
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertIn("call Alex", body["text"])
        self.assertIn("call Alex", body["sections"]["proactive"])


class ShutdownTests(MonitorTestBase):
    async def test_clean_shutdown_stops_monitor_and_persona_loop(self):
        from app import main as main_mod
        fake_run = AsyncMock(return_value={"ok": True, "enabled": True, "checks": {}})
        with patch.object(monitor, "run_once", fake_run):
            await monitor.start()
            self.assertTrue(monitor.is_running())
            dummy_persona = asyncio.create_task(asyncio.sleep(60))
            main_mod._PERSONA_MONITOR_TASK = dummy_persona
            with patch.object(main_mod.monitor, "stop", AsyncMock()) as stop_mock, \
                 patch.object(main_mod.agent_s, "stop_all", AsyncMock()), \
                 patch.object(main_mod.freefall, "is_active", return_value=False), \
                 patch.object(main_mod.whatsapp, "stop_scheduler", AsyncMock()), \
                 patch.object(main_mod.whatsapp_bridge, "stop", AsyncMock()), \
                 patch.object(main_mod.whatsapp_ws_server, "stop", AsyncMock()), \
                 patch.object(main_mod.tools, "stop_cleanup_task", AsyncMock()):
                await main_mod._shutdown()
            stop_mock.assert_awaited_once()
            self.assertTrue(dummy_persona.cancelled() or dummy_persona.done())
            self.assertIsNone(main_mod._PERSONA_MONITOR_TASK)
        # Stop the service that was mocked above, then verify a clean restart.
        await monitor.stop()
        self.assertTrue(await monitor.start())
        await asyncio.sleep(0.02)
        self.assertTrue(await monitor.stop())
        self.assertFalse(monitor.is_running())


class MigrationTests(unittest.TestCase):
    def test_v3_migration_from_v2_and_idempotent(self):
        tmp = tempfile.TemporaryDirectory()
        backups = tempfile.TemporaryDirectory()
        old_db = db.DB_PATH
        old_backups = config.BACKUPS
        try:
            db.DB_PATH = os.path.join(tmp.name, "legacy_v2.db")
            config.BACKUPS = Path(backups.name)
            # Build a full database, then strip the v3 objects and records to
            # represent a pre-proactive-monitor (schema v2) install.
            db.init()
            with db.connect() as conn:
                conn.execute("drop table if exists monitor_notifications")
                conn.execute("drop table if exists monitor_state")
                conn.execute("delete from schema_migrations where version >= 3")
            db.init()
            with db.connect() as conn:
                tables = {r["name"] for r in conn.execute(
                    "select name from sqlite_master where type='table'"
                ).fetchall()}
                version = conn.execute(
                    "select max(version) from schema_migrations"
                ).fetchone()[0]
                rows = conn.execute(
                    "select version from schema_migrations where version=3"
                ).fetchall()
                cols = {r["name"] for r in conn.execute(
                    "pragma table_info(monitor_notifications)"
                ).fetchall()}
            self.assertEqual(version, db.SCHEMA_VERSION)
            self.assertEqual(len(rows), 1)
            self.assertIn("monitor_notifications", tables)
            self.assertIn("monitor_state", tables)
            self.assertTrue({"id", "dedupe_key", "reason", "message", "priority",
                             "source", "status", "created_at", "acknowledged_at",
                             "dismissed_at"} <= cols)
            # Re-running init is safe and does not duplicate migration rows.
            db.init()
            with db.connect() as conn:
                count = conn.execute(
                    "select count(*) from schema_migrations where version=3"
                ).fetchone()[0]
            self.assertEqual(count, 1)

            # The migration step itself is idempotent.
            mem = sqlite3.connect(":memory:")
            try:
                db._migrate_v3_monitoring(mem)
                db._migrate_v3_monitoring(mem)
                names = {r[0] for r in mem.execute(
                    "select name from sqlite_master where type='table'"
                ).fetchall()}
                self.assertIn("monitor_notifications", names)
                self.assertIn("monitor_state", names)
            finally:
                mem.close()
        finally:
            db.DB_PATH = old_db
            config.BACKUPS = old_backups
            backups.cleanup()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
