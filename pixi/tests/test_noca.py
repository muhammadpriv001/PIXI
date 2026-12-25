"""Unit tests for NVIDIA NOCA automation integration and second-desktop isolation."""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import agent_s, automation, config, freefall, noca, noca_provider, tools, verification


class NocaConfigAndAvailabilityTests(unittest.TestCase):
    def test_legacy_engines_disabled_by_default(self):
        with patch.object(config, "LEGACY_AUTOMATION_FALLBACK", False):
            self.assertFalse(freefall.available())
            self.assertFalse(agent_s.available())

    def test_api_configured_rejects_placeholders(self):
        with patch.object(noca_provider, "available", return_value=False), \
             patch.object(config, "NOCA_API_BASE_URL", "https://api.openai.com/v1"), \
             patch.object(config, "NOCA_API_KEY", "YOUR_NOCA_API_KEY_HERE"), \
             patch.object(config, "NOCA_MODEL", "gpt-4.1"):
            self.assertFalse(noca.api_configured())

        with patch.object(noca_provider, "available", return_value=False), \
             patch.object(config, "NOCA_API_BASE_URL", "https://api.openai.com/v1"), \
             patch.object(config, "NOCA_API_KEY", "sk-real-key"), \
             patch.object(config, "NOCA_MODEL", "gpt-4.1"):
            self.assertTrue(noca.api_configured())

    def test_noca_provider_chain_orders_and_cools_down(self):
        noca_provider.reset_cooldowns()
        with patch.object(config, "OPENROUTER_API_KEY", "or-key"), \
             patch.object(config, "GROQ_API_KEY", "gsk-key"), \
             patch.object(config, "GROQ_BASE_URL", "https://api.groq.com/openai/v1"), \
             patch.object(config, "NVIDIA_API_KEY", ""), \
             patch.object(config, "GEMINI_API_KEY", ""), \
             patch.object(config, "NOCA_API_KEY", ""), \
             patch.object(config, "NOCA_MODEL", "openrouter/google/gemma-4-31b-it:free"), \
             patch.object(config, "NOCA_MODELS", [
                 "openrouter/google/gemma-4-31b-it:free",
                 "nvidia/nvidia/nemotron-3.5-super-vl",
                 "groq/meta-llama/llama-4-scout-17b-16e-instruct",
             ]):
            chain = noca_provider.configured_chain()
            specs = [c["spec"] for c in chain]
            self.assertEqual(specs, [
                "openrouter/google/gemma-4-31b-it:free",
                "groq/meta-llama/llama-4-scout-17b-16e-instruct",
            ])
            # Cooling down the first model moves it behind the healthy fallback
            noca_provider._mark_cooldown("openrouter/google/gemma-4-31b-it:free", 429)
            cands = noca_provider._candidates({"model": "noca-chain", "messages": []})
            self.assertEqual(cands[0][3], "groq:meta-llama/llama-4-scout-17b-16e-instruct")
            self.assertEqual(cands[1][3], "openrouter:google/gemma-4-31b-it:free")
        noca_provider.reset_cooldowns()

    def test_noca_provider_supports_opencode_and_kilo_keys(self):
        noca_provider.reset_cooldowns()
        with patch.object(config, "OPENCODE_API_KEY", "oc-key"), \
             patch.object(config, "OPENCODE_BASE_URL", "https://opencode.ai/zen/v1"), \
             patch.object(config, "KILO_API_KEY", "kilo-key"), \
             patch.object(config, "KILO_BASE_URL", "https://api.kilo.ai/api/gateway"), \
             patch.object(config, "OPENROUTER_API_KEY", ""), \
             patch.object(config, "GROQ_API_KEY", ""), \
             patch.object(config, "NVIDIA_API_KEY", ""), \
             patch.object(config, "GEMINI_API_KEY", ""), \
             patch.object(config, "NOCA_API_KEY", ""), \
             patch.object(noca_provider, "_auth_json_key", return_value=""), \
             patch.object(config, "NOCA_MODEL", "opencode/nemotron-3.5-super-vl-free"), \
             patch.object(config, "NOCA_MODELS", [
                 "opencode/nemotron-3.5-super-vl-free",
                 "kilo/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
             ]):
            cands = noca_provider._candidates({"model": "noca-chain", "messages": []})
            self.assertEqual(len(cands), 2)
            self.assertEqual(cands[0][0], "https://opencode.ai/zen/v1/chat/completions")
            self.assertEqual(cands[0][3], "opencode:nemotron-3.5-super-vl-free")
            self.assertEqual(cands[1][0], "https://api.kilo.ai/api/gateway/chat/completions")
            self.assertEqual(cands[1][3], "kilo:nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free")
        noca_provider.reset_cooldowns()

    def test_write_agent_toml_omits_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            tls = {"ca": tmp_path / "ca.pem"}
            with patch.object(noca_provider, "available", return_value=True), \
                 patch.object(config, "PORT", 8765), \
                 patch.object(config, "NOCA_STATE_DIR", tmp_path), \
                 patch.object(config, "NOCA_API_KEY", "super-secret-key"), \
                 patch.object(config, "NOCA_API_MODE", "chat"), \
                 patch.object(config, "NOCA_COMPUTER_PORT", 18000), \
                 patch.object(config, "NOCA_BROWSER_PORT", 18001), \
                 patch.object(config, "NOCA_TERMINAL_PORT", 18002), \
                 patch.object(config, "NOCA_MAX_STEPS", 25):
                toml_path = noca._write_agent_toml(tls)
                content = toml_path.read_text(encoding="utf-8")
                self.assertIn('model = "noca-chain"', content)
                self.assertIn('base_url = "http://127.0.0.1:8765/api/noca/v1"', content)
                self.assertIn("computer_use_port = 18000", content)
                self.assertIn("max_steps = 25", content)
                self.assertNotIn("super-secret-key", content)

    def test_verify_desktop_result_accepts_noca(self):
        ok_res = verification.verify_desktop_result({
            "ok": True,
            "engine": "noca",
            "result": "Saved hello.txt on Monitor 2",
            "steps": ["Opened Notepad", "Typed hello", "Saved file"],
        })
        self.assertEqual(ok_res["status"], verification.VERIFIED)

        no_ev = verification.verify_desktop_result({
            "ok": True,
            "engine": "noca",
            "result": "",
            "steps": [],
        })
        self.assertEqual(no_ev["status"], verification.UNCERTAIN)

    def test_second_desktop_instruction_mentions_monitor_2(self):
        fake_displays = {
            "displays": [
                {"index": 0, "primary": True, "bounds": [0, 0, 1920, 1080], "work": [0, 0, 1920, 1040]},
                {"index": 1, "primary": False, "bounds": [1920, 0, 3840, 1080], "work": [1920, 0, 3840, 1040]},
            ],
            "primary": {"index": 0, "primary": True, "bounds": [0, 0, 1920, 1080], "work": [0, 0, 1920, 1040]},
            "secondary": {"index": 1, "primary": False, "bounds": [1920, 0, 3840, 1080], "work": [1920, 0, 3840, 1040]},
            "has_secondary": True,
            "automation_target": {"index": 1, "primary": False, "bounds": [1920, 0, 3840, 1080], "work": [1920, 0, 3840, 1040]},
        }
        with patch.object(automation, "desktop_displays", return_value=fake_displays):
            inst = automation.second_desktop_instruction("desktop automation")
            self.assertIn("Monitor 1", inst)
            self.assertIn("Monitor 2", inst)
            self.assertIn("1920..3840", inst)
            self.assertEqual(automation.secondary_desktop_bounds(), (1920, 0, 3840, 1080))


class NocaExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_task_executes_noca_cli_and_parses_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_bin = tmp_path / "noca-agent.exe"
            fake_bin.write_text("", encoding="utf-8")
            fake_ca = tmp_path / "ca.pem"
            fake_ca.write_text("CERT", encoding="utf-8")

            fake_proc = MagicMock()
            fake_proc.returncode = 0
            fake_proc.pid = 99999
            payload = json.dumps({
                "status": "succeeded",
                "result": {"conclusion": "Created report.txt on Monitor 2."},
            }).encode("utf-8")
            fake_proc.communicate = AsyncMock(return_value=(payload, b""))

            with patch.object(config, "NOCA_ENABLED", True), \
                 patch.object(config, "NOCA_STATE_DIR", tmp_path), \
                 patch.object(config, "NOCA_API_BASE_URL", "https://example.test/v1"), \
                 patch.object(config, "NOCA_API_KEY", "sk-test"), \
                 patch.object(config, "NOCA_MODEL", "gpt-4.1"), \
                 patch.object(config, "NOCA_APPROVE_TOOLS", True), \
                 patch.object(noca, "agent_executable", return_value=fake_bin), \
                 patch.object(noca, "ensure_controllers", AsyncMock(return_value={"ok": True, "tls": {"ca": fake_ca}, "token": "tok-123"})), \
                 patch.object(noca, "_request_second_desktop_view", AsyncMock(return_value={"ok": True})), \
                 patch.object(noca, "_poll_noca_events", AsyncMock(return_value=None)), \
                 patch("asyncio.create_subprocess_exec", AsyncMock(return_value=fake_proc)) as exec_mock:
                res = await noca.run_task("Create report.txt", task_id="t1")

            self.assertTrue(res["ok"])
            self.assertEqual(res["engine"], "noca")
            self.assertIn("Created report.txt", res["result"])
            called_args = exec_mock.call_args[0]
            self.assertEqual(called_args[0], str(fake_bin))
            self.assertIn("run", called_args)
            self.assertIn("--approve-tools", called_args)

    async def test_tools_pc_control_prefers_noca(self):
        with patch.object(noca, "available", return_value=True), \
             patch.object(noca, "run_task", AsyncMock(return_value={
                 "ok": True,
                 "result": "Opened Calculator on Monitor 2",
                 "steps": ["Opened Calculator"],
                 "model": "gpt-4.1",
                 "engine": "noca",
             })) as run_mock:
            out = await tools.execute("pc_control", {"task": "Open Calculator"}, persona_id="pixi", auto_approve=True)
        run_mock.assert_awaited_once()
        self.assertTrue(out["ok"])
        self.assertEqual(out["engine"], "noca")


if __name__ == "__main__":
    unittest.main()
