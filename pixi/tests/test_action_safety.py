"""Acceptance tests for action verification, permissions, audit and voice safety.

Covers Prompt 6: risk categories, allow/ask/deny, bound + expiring approvals,
stronger confirmation for high-risk actions, independent verification of tool
outcomes, redacted audit logging, and voice replay protection.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app import config, db, policy, tools, verification


class ActionSafetyBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db = db.DB_PATH
        self._old_backups = config.BACKUPS
        db.DB_PATH = os.path.join(self._tmp.name, "action_safety.db")
        db.init()
        verification.reset_voice_replay_cache()
        tools._PENDING.clear()
        self.work = Path(self._tmp.name) / "work"
        self.work.mkdir(parents=True, exist_ok=True)

    async def asyncTearDown(self):
        tools._PENDING.clear()
        verification.reset_voice_replay_cache()
        db.DB_PATH = self._old_db
        config.BACKUPS = self._old_backups
        self._tmp.cleanup()

    def _runs(self) -> list[dict]:
        with db.connect() as conn:
            rows = conn.execute("select * from tool_runs order by id").fetchall()
        return [dict(r) for r in rows]

    async def _wait_pending(self, count: int = 1, timeout: float = 3.0) -> list[dict]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            pending = tools.pending_approvals()
            if len(pending) >= count:
                return pending
            await asyncio.sleep(0.01)
        return tools.pending_approvals()


class RiskClassificationTests(unittest.TestCase):
    def test_explicit_risk_categories(self):
        cases = {
            "Get-ChildItem C:\\Users": policy.RISK_READ_ONLY,
            "Set-Content -Path out.txt -Value hi": policy.RISK_REVERSIBLE,
            "Remove-Item -LiteralPath out.txt": policy.RISK_DESTRUCTIVE,
            "netsh advfirewall set allprofiles state off": policy.RISK_SECURITY_SENSITIVE,
            "Start-Process cmd -Verb RunAs": policy.RISK_SECURITY_SENSITIVE,
            "winget install --id Foo.Bar": policy.RISK_SYSTEM_MODIFICATION,
        }
        for command, expected in cases.items():
            with self.subTest(command=command):
                self.assertEqual(policy.command_risk(command), expected)

    def test_tool_risk_categories_and_high_risk_flag(self):
        self.assertEqual(policy.tool_risk("read_file", {"path": "x"}), policy.RISK_READ_ONLY)
        self.assertEqual(policy.tool_risk("write_file", {"path": "x"}), policy.RISK_REVERSIBLE)
        self.assertEqual(policy.tool_risk("whatsapp_send", {"to": "a", "message": "b"}),
                         policy.RISK_FINANCIAL_EXTERNAL)
        self.assertEqual(policy.tool_risk("pc_control", {"task": "delete the old folder"}),
                         policy.RISK_DESTRUCTIVE)
        self.assertTrue(policy.is_high_risk(policy.RISK_DESTRUCTIVE))
        self.assertTrue(policy.is_high_risk(policy.RISK_SECURITY_SENSITIVE))
        self.assertTrue(policy.is_high_risk(policy.RISK_FINANCIAL_EXTERNAL))
        self.assertTrue(policy.is_high_risk(policy.RISK_SYSTEM_MODIFICATION))
        self.assertFalse(policy.is_high_risk(policy.RISK_READ_ONLY))
        self.assertFalse(policy.is_high_risk(policy.RISK_REVERSIBLE))

    def test_allowed_ask_and_deny_decisions_are_preserved(self):
        self.assertEqual(tools.classify_action("read_file", {"path": str(config.HOME)})[0], "allow")
        self.assertEqual(tools.classify_action("write_file", {"path": "new.txt"})[0], "ask")
        self.assertEqual(tools.classify_action(
            "run_powershell", {"command": "format-volume -driveletter C"})[0], "deny")
        self.assertEqual(tools.classify_action(
            "whatsapp_send", {"to": "x", "message": "hi"})[0], "ask")


class VerificationTests(ActionSafetyBase):
    async def test_read_only_command_is_allowed_and_verified(self):
        res = await tools.execute(
            "run_powershell", {"command": "Get-Date -Format yyyy-MM-dd"}, auto_approve=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["tool"], "run_powershell")
        self.assertEqual(res["status"], verification.VERIFIED)
        self.assertEqual(res["permission"], "allow")
        self.assertEqual(res["risk"], policy.RISK_READ_ONLY)
        self.assertTrue(res["verification"]["verified"])
        for key in ("ok", "tool", "action", "status", "output", "error",
                    "verification", "started_at", "finished_at", "request_id"):
            self.assertIn(key, res)
        runs = self._runs()
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["permission"], "allow")
        self.assertEqual(runs[0]["verification_status"], verification.VERIFIED)
        self.assertTrue(runs[0]["request_id"])
        self.assertIsNotNone(runs[0]["finished_at"])

    async def test_file_creation_is_verified_by_readback(self):
        target = self.work / "created.txt"
        res = await tools.execute(
            "write_file", {"path": str(target), "content": "hello pixi"}, auto_approve=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["status"], verification.VERIFIED)
        self.assertEqual(res["risk"], policy.RISK_REVERSIBLE)
        self.assertTrue(target.exists())
        self.assertEqual(target.read_text(encoding="utf-8"), "hello pixi")

        ps_target = self.work / "created-ps.txt"
        res2 = await tools.execute(
            "run_powershell",
            {"command": f"Set-Content -LiteralPath '{ps_target}' -Value 'from ps'"},
            auto_approve=True,
        )
        self.assertTrue(res2["ok"], res2)
        self.assertEqual(res2["status"], verification.VERIFIED)
        self.assertEqual(ps_target.read_text(encoding="utf-8").strip(), "from ps")

    async def test_file_deletion_is_destructive_and_verified(self):
        target = self.work / "delete-me.txt"
        target.write_text("bye", encoding="utf-8")
        res = await tools.execute(
            "run_powershell",
            {"command": f"Remove-Item -LiteralPath '{target}'"},
            auto_approve=True,
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["status"], verification.VERIFIED)
        self.assertEqual(res["permission"], "ask")
        self.assertEqual(res["risk"], policy.RISK_DESTRUCTIVE)
        self.assertFalse(target.exists())

    async def test_software_install_not_falsely_verified(self):
        probe = {"ok": False, "code": 1, "stdout": "", "stderr": "unavailable",
                 "unavailable": True}
        with patch.object(tools, "_run_shell", return_value={
                "ok": True, "code": 0, "stdout": "Successfully installed", "stderr": "",
                "seconds": 0.1}), \
             patch.object(verification, "_run_probe", return_value=probe):
            res = await tools.execute(
                "run_powershell",
                {"command": "winget install --id Example.Package --exact"},
                auto_approve=True,
            )
        self.assertEqual(res["permission"], "ask")
        self.assertEqual(res["risk"], policy.RISK_SYSTEM_MODIFICATION)
        self.assertFalse(res["ok"])
        self.assertTrue(res["raw_ok"])
        self.assertEqual(res["status"], verification.UNCERTAIN)
        self.assertEqual(res["verification"]["status"], verification.UNCERTAIN)

    async def test_admin_command_is_high_risk_and_not_unverified_success(self):
        with patch.object(tools, "_run_shell", return_value={
                "ok": True, "code": 0, "stdout": "", "stderr": "", "seconds": 0.1}):
            res = await tools.execute(
                "run_powershell",
                {"command": "Start-Process cmd -Verb RunAs"},
                auto_approve=True,
            )
        self.assertEqual(res["permission"], "ask")
        self.assertEqual(res["risk"], policy.RISK_SECURITY_SENSITIVE)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], verification.UNCERTAIN)

    async def test_denied_command_never_runs_even_with_auto_approve(self):
        with patch.object(tools, "_run_shell") as shell:
            res = await tools.execute(
                "run_powershell",
                {"command": "format-volume -driveletter C", "approved": True,
                 "auto_approve": True},
                auto_approve=True,
            )
        shell.assert_not_called()
        self.assertFalse(res["ok"])
        self.assertTrue(res["blocked"])
        self.assertEqual(res["status"], verification.NOT_EXECUTED)
        self.assertEqual(res["permission"], "deny")
        runs = self._runs()
        self.assertEqual(runs[-1]["decision"], "deny")
        self.assertEqual(runs[-1]["status"], verification.NOT_EXECUTED)
        self.assertEqual(runs[-1]["verification_status"], verification.NOT_EXECUTED)

    async def test_handler_claims_success_but_action_failed(self):
        target = self.work / "never-written.txt"
        fake_dispatch = AsyncMock(return_value={
            "ok": True, "path": str(target), "bytes": 5})
        with patch.object(tools, "_dispatch", fake_dispatch):
            res = await tools.execute(
                "write_file", {"path": str(target), "content": "hello"}, auto_approve=True)
        self.assertFalse(res["ok"])
        self.assertTrue(res["raw_ok"])
        self.assertEqual(res["status"], verification.FAILED)
        self.assertFalse(res["verification"]["verified"])
        self.assertEqual(self._runs()[-1]["verification_status"], verification.FAILED)

    async def test_verification_unavailable_is_uncertain_never_success(self):
        fake_dispatch = AsyncMock(return_value={"ok": True, "opened": "NotARealApp"})
        with patch.object(tools, "_dispatch", fake_dispatch), \
             patch.object(verification, "_process_names", return_value=None), \
             patch.object(verification, "_OPEN_APP_WAIT", 0.0):
            res = await tools.execute(
                "open_app", {"target": "NotARealApp"}, auto_approve=True)
        self.assertFalse(res["ok"])
        self.assertTrue(res["raw_ok"])
        self.assertEqual(res["status"], verification.UNCERTAIN)
        self.assertEqual(res["verification"]["status"], verification.UNCERTAIN)

    def test_desktop_verification_uses_engine_evidence(self):
        no_evidence = verification.verify_desktop_result(
            {"ok": True, "engine": "freefall", "result": "", "steps": []})
        self.assertEqual(no_evidence["status"], verification.UNCERTAIN)
        with_evidence = verification.verify_desktop_result(
            {"ok": True, "engine": "freefall", "result": "Opened app",
             "steps": ["clicked Open"]})
        self.assertEqual(with_evidence["status"], verification.VERIFIED)
        failed = verification.verify_desktop_result(
            {"ok": False, "engine": "agent_s3", "error": "boom"})
        self.assertEqual(failed["status"], verification.FAILED)


class ApprovalTests(ActionSafetyBase):
    async def test_rejected_approval_is_not_executed(self):
        target = self.work / "rejected.txt"
        task = asyncio.create_task(tools.execute(
            "write_file", {"path": str(target), "content": "nope"}))
        pending = await self._wait_pending()
        aid = pending[0]["id"]
        self.assertTrue(tools.resolve_approval(aid, False))
        res = await task
        self.assertFalse(res["ok"])
        self.assertTrue(res["cancelled"])
        self.assertEqual(res["status"], verification.NOT_EXECUTED)
        self.assertEqual(res["approval_status"], "denied")
        self.assertFalse(target.exists())

    async def test_expired_approval_is_not_executed(self):
        ok, status = await tools.request_approval(
            "run_powershell", {"command": "Remove-Item foo"}, "delete", timeout=0.05,
            risk=policy.RISK_DESTRUCTIVE,
        )
        self.assertFalse(ok)
        self.assertEqual(status, "expired")
        with db.connect() as conn:
            row = conn.execute(
                "select status from approvals where tool='run_powershell' order by rowid desc limit 1"
            ).fetchone()
        self.assertEqual(row["status"], "expired")

        with patch.object(tools, "request_approval",
                          AsyncMock(return_value=(False, "expired"))):
            res = await tools.execute(
                "run_powershell", {"command": "Remove-Item foo"}, auto_approve=False)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], verification.NOT_EXECUTED)
        self.assertEqual(res["approval_status"], "expired")

    async def test_high_risk_approval_requires_stronger_confirmation_and_binds_args(self):
        target_a = self.work / "delete-a.txt"
        target_b = self.work / "delete-b.txt"
        target_a.write_text("a", encoding="utf-8")
        target_b.write_text("b", encoding="utf-8")
        task_a = asyncio.create_task(tools.execute(
            "run_powershell", {"command": f"Remove-Item -LiteralPath '{target_a}'"}))
        pending = await self._wait_pending(1)
        aid_a = pending[0]["id"]
        self.assertEqual(pending[0]["risk"], policy.RISK_DESTRUCTIVE)

        # Missing or wrong confirmation never approves a destructive action.
        self.assertFalse(tools.resolve_approval(aid_a, True))
        self.assertFalse(tools.resolve_approval(aid_a, True, confirmation="WRONG"))
        self.assertFalse(task_a.done())

        # A separate action with different arguments gets its own approval.
        task_b = asyncio.create_task(tools.execute(
            "run_powershell", {"command": f"Remove-Item -LiteralPath '{target_b}'"}))
        pending = await self._wait_pending(2)
        ids = {p["id"] for p in pending}
        self.assertIn(aid_a, ids)
        self.assertEqual(len(ids), 2)
        aid_b = next(x for x in ids if x != aid_a)

        # Approve only A with its exact per-approval phrase.
        phrase_a = verification.confirmation_phrase(aid_a)
        self.assertTrue(tools.resolve_approval(aid_a, True, confirmation=phrase_a))
        res_a = await task_a
        self.assertTrue(res_a["ok"], res_a)
        self.assertEqual(res_a["status"], verification.VERIFIED)
        self.assertFalse(target_a.exists())
        # B still needs its own approval and was not authorized by A.
        self.assertFalse(task_b.done())
        self.assertTrue(target_b.exists())
        self.assertFalse(tools.resolve_approval(aid_b, True, confirmation=phrase_a))
        self.assertTrue(tools.resolve_approval(
            aid_b, True, confirmation=verification.confirmation_phrase(aid_b)))
        res_b = await task_b
        self.assertTrue(res_b["ok"], res_b)
        self.assertFalse(target_b.exists())

    async def test_pin_replaces_typed_phrase_when_configured(self):
        import hashlib

        digest = "pixi::" + hashlib.sha256(b"2468").hexdigest()
        with db.connect() as conn:
            db.set_setting(conn, "pin_hash", digest)
        ok_conf, method = verification.verify_confirmation(
            "abcd1234", policy.RISK_DESTRUCTIVE, confirmation="CONFIRM CD1234")
        self.assertFalse(ok_conf)
        ok_conf, method = verification.verify_confirmation(
            "abcd1234", policy.RISK_DESTRUCTIVE, confirmation="2468")
        self.assertTrue(ok_conf)
        self.assertEqual(method, "pin")
        ok_conf, method = verification.verify_confirmation(
            "abcd1234", policy.RISK_REVERSIBLE, confirmation="")
        self.assertTrue(ok_conf)
        self.assertEqual(method, "not_required")

    async def test_llm_supplied_approval_fields_are_ignored(self):
        target = self.work / "ignored.txt"
        with patch.object(tools, "request_approval",
                          AsyncMock(return_value=(False, "denied"))) as req:
            res = await tools.execute(
                "write_file",
                {"path": str(target), "content": "x", "approved": True,
                 "approval_id": "fake", "confirmation": "CONFIRM FAKE00"},
                auto_approve=False,
            )
        req.assert_awaited_once()
        self.assertFalse(res["ok"])
        self.assertFalse(target.exists())


class AuditAndVoiceTests(ActionSafetyBase):
    async def test_audit_redacts_secrets_and_records_full_fields(self):
        res = await tools.execute(
            "run_powershell",
            {
                "command": "format-volume -driveletter C password=hunter2 "
                           "token=ghp_abcdefghijklmnopqrstuvwxyz123456",
                "api_key": "super-secret-key",
                "cwd": str(self.work),
            },
            auto_approve=True,
        )
        self.assertFalse(res["ok"])
        runs = self._runs()
        self.assertEqual(len(runs), 1)
        row = runs[0]
        self.assertNotIn("hunter2", row["args"])
        self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz123456", row["args"])
        self.assertNotIn("super-secret-key", row["args"])
        self.assertTrue(row["request_id"])
        self.assertEqual(row["tool"], "run_powershell")
        self.assertEqual(row["permission"], "deny")
        self.assertEqual(row["risk"], policy.RISK_DESTRUCTIVE)
        self.assertEqual(row["approval_status"], "denied")
        self.assertEqual(row["status"], verification.NOT_EXECUTED)
        self.assertEqual(row["verification_status"], verification.NOT_EXECUTED)
        self.assertIsNotNone(row["started_at"])
        self.assertIsNotNone(row["finished_at"])

    async def test_approval_records_redact_secrets_and_bind_fingerprint(self):
        args = {"path": str(self.work / "secret.txt"),
                "content": "password=hunter2 token=ghp_abcdefghijklmnopqrstuvwxyz123456"}
        task = asyncio.create_task(tools.execute("write_file", args))
        pending = await self._wait_pending()
        self.assertTrue(pending)
        stored = pending[0]
        self.assertNotIn("hunter2", stored["args"])
        self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz123456", stored["args"])
        with db.connect() as conn:
            row = conn.execute(
                "select fingerprint, risk from approvals where id=?", (stored["id"],)
            ).fetchone()
        self.assertEqual(row["fingerprint"],
                         verification.action_fingerprint("write_file", args))
        self.assertEqual(row["risk"], policy.RISK_REVERSIBLE)
        tools.resolve_approval(stored["id"], False)
        await task

    async def test_voice_replay_is_not_proof_of_identity(self):
        verification.reset_voice_replay_cache()
        clip = b"fresh-voice-sample-bytes"
        self.assertFalse(verification.voice_replay_suspected(clip))
        verification.note_voice_sample(clip)
        self.assertTrue(verification.voice_replay_suspected(clip))
        self.assertFalse(verification.voice_replay_suspected(clip + b"2"))

    async def test_voice_verify_endpoint_blocks_replayed_recording(self):
        from fastapi.testclient import TestClient
        from app import main as main_mod

        client = TestClient(main_mod.app)
        prepared = {"ok": True, "normalized_wav": b"norm", "wav": b"norm"}
        with patch.object(main_mod.audio_mod, "process_audio", return_value=prepared), \
             patch.object(main_mod.voice, "verify",
                          return_value={"ok": True, "speaker": "owner",
                                        "score": 5.0, "scores": []}), \
             patch.object(main_mod.voice, "any_voice", return_value=True):
            first = client.post(
                "/api/voice/verify",
                files={"audio": ("a.wav", b"same-recording-bytes", "audio/wav")},
            ).json()
            second = client.post(
                "/api/voice/verify",
                files={"audio": ("a.wav", b"same-recording-bytes", "audio/wav")},
            ).json()
        self.assertTrue(first["ok"], first)
        self.assertIn("token", first)
        self.assertFalse(second["ok"])
        self.assertEqual(second["reason"], "replay_suspected")

    def test_init_upgrades_legacy_v3_tool_runs_without_request_id(self):
        legacy = self.work / "legacy-v3.db"
        conn = sqlite3.connect(legacy)
        conn.executescript(
            """
            create table tool_runs (
              id integer primary key,
              tool text not null,
              args text not null default '{}',
              decision text not null default 'allow',
              status text not null default 'running',
              output text not null default '',
              created_at integer not null
            );
            create table approvals (
              id text primary key,
              tool text not null,
              args text not null default '{}',
              reason text not null default '',
              status text not null default 'pending',
              created_at integer not null,
              decided_at integer
            );
            create table schema_migrations (
              version integer primary key,
              applied_at integer not null,
              note text not null default ''
            );
            insert into schema_migrations(version, applied_at, note)
              values (1, 0, ''), (2, 0, ''), (3, 0, '');
            """
        )
        conn.commit()
        conn.close()
        with patch.object(db, "DB_PATH", legacy):
            db.init()
        conn = sqlite3.connect(legacy)
        try:
            run_cols = {r[1] for r in conn.execute("pragma table_info(tool_runs)")}
            appr_cols = {r[1] for r in conn.execute("pragma table_info(approvals)")}
            version = conn.execute(
                "select max(version) from schema_migrations"
            ).fetchone()[0]
            indexes = {r[1] for r in conn.execute("pragma index_list(tool_runs)")}
        finally:
            conn.close()
        for col in ("request_id", "permission", "risk", "verification_status",
                    "started_at", "finished_at"):
            self.assertIn(col, run_cols)
        for col in ("risk", "fingerprint", "expires_at", "confirmed_at"):
            self.assertIn(col, appr_cols)
        self.assertEqual(version, db.SCHEMA_VERSION)
        self.assertIn("tool_runs_request", indexes)

    def test_migration_v4_is_idempotent_and_has_audit_columns(self):
        with db.connect() as conn:
            db._migrate_v4_action_audit(conn)
            db._migrate_v4_action_audit(conn)
            run_cols = {r["name"] for r in conn.execute("pragma table_info(tool_runs)")}
            appr_cols = {r["name"] for r in conn.execute("pragma table_info(approvals)")}
        for col in ("request_id", "permission", "risk", "approval_id", "approval_status",
                    "execution_result", "verification", "verification_status", "error",
                    "started_at", "finished_at"):
            self.assertIn(col, run_cols)
        for col in ("risk", "fingerprint", "expires_at", "confirmed_at", "confirmed_by"):
            self.assertIn(col, appr_cols)


if __name__ == "__main__":
    unittest.main()
