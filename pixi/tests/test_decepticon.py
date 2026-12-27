from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class DecepticonStoreTests(unittest.TestCase):
    def test_scope_fingerprint_changes_and_approval_binds(self):
        from app.decepticon import store

        rec = store._base_record(store.MODE_REDTEAM, "Test", "Do it", targets=["https://example.com"], out_of_scope=["https://example.com/admin"], scan_mode="standard")
        fp1 = store.scope_fingerprint(rec)
        rec2 = dict(rec)
        rec2["targets"] = ["https://other.example"]
        fp2 = store.scope_fingerprint(rec2)
        self.assertNotEqual(fp1, fp2)
        self.assertFalse(store.approval_valid(rec))
        rec["status"] = "approved"
        rec["approval"] = {"approved": True, "fingerprint": fp1}
        rec["scope_fingerprint"] = fp1
        self.assertTrue(store.approval_valid(rec))
        # changing scope invalidates approval
        rec["targets"] = ["https://evil.example"]
        self.assertFalse(store.approval_valid(rec))

    def test_local_paths_rejected_as_targets(self):
        from app.decepticon import store
        with self.assertRaises(ValueError):
            store.validate_targets(["C:/Windows/System32"])
        with self.assertRaises(ValueError):
            store.validate_targets(["/etc/passwd"])
        self.assertEqual(store.validate_targets(["https://example.com", "10.0.0.1/24"]), ["https://example.com", "10.0.0.1/24"])


class DecepticonFindingsTests(unittest.TestCase):
    def test_collect_findings_from_markdown(self):
        from app.decepticon.findings import collect_findings
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            fdir = ws / "findings"
            fdir.mkdir()
            (fdir / "critical_001_sql-injection.md").write_text(
                "# SQL Injection\n\nVerified by reproducing the query.\n\n## Evidence\n- request/response captured\n",
                encoding="utf-8",
            )
            (fdir / "low_002_banner.md").write_text("# Server Banner\n\nInformational banner disclosure.\n", encoding="utf-8")
            res = collect_findings(ws)
        self.assertTrue(res["available"])
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["by_severity"]["critical"], 1)
        self.assertEqual(res["verified_count"], 1)
        self.assertEqual(res["findings"][0]["severity"], "critical")
        self.assertTrue(res["findings"][0]["verified"])

    def test_collect_findings_skips_yaml_frontmatter_and_copies_engine_report(self):
        from app.decepticon import findings, paths
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = root / "ws" / "pixi-test"
            (ws / "findings").mkdir(parents=True)
            (ws / "findings" / "info_observations.md").write_text(
                "---\nschema_version: 2\ndocument_type: information_log\n---\n\n"
                "# INFO-01 ? Observations\n\nNo exploitable vulnerabilities were found.\n",
                encoding="utf-8",
            )
            (ws / "report").mkdir()
            (ws / "report" / "security-assessment-report.md").write_text(
                "# Assessment Report\n\nBody of the report.\n", encoding="utf-8"
            )
            res = findings.collect_findings(ws)
            self.assertEqual(res["count"], 1)
            self.assertEqual(res["findings"][0]["summary"], "No exploitable vulnerabilities were found.")
            rec = {"id": "pixi-test", "title": "T", "mode": "redteam", "status": "done",
                   "targets": ["https://example.com"]}
            with patch.object(paths, "reports_dir", return_value=root / "reports"):
                rep = findings.write_report(rec, res, [], workspace_dir=ws)
            self.assertTrue(rep["ok"])
            self.assertTrue(Path(rep["engine_report"]).is_file())
            self.assertIn("Body of the report", Path(rep["engine_report"]).read_text(encoding="utf-8"))
            self.assertIn("decepticon-report.md", Path(rep["markdown"]).read_text(encoding="utf-8"))


class DecepticonRuntimeTests(unittest.TestCase):
    def test_compose_builder_is_target_blind_and_lightweight(self):
        from app.decepticon.runtime import build_compose_dict

        base = {
            "services": {
                "litellm": {"image": "litellm"},
                "postgres": {"image": "postgres:16-alpine", "ports": ["5432:5432"], "volumes": ["postgres_data:/var/lib/postgresql/data"]},
                "quantum-db-init": {"build": {"context": "."}, "depends_on": {"postgres": {"condition": "service_healthy"}}},
                "neo4j": {"image": "neo4j", "ports": ["7474:7474", "7687:7687"]},
                "sandbox": {"image": "sandbox", "volumes": ["${DECEPTICON_ENGAGEMENT_WORKSPACE}:/workspace"], "networks": ["sandbox-net"]},
                "openshell-gateway-init": {"image": "gateway", "profiles": ["openshell"], "volumes": [{"type": "bind", "source": "${OPENSHELL_DATA_DIR:-/var/lib/openshell}", "target": "${OPENSHELL_DATA_DIR:-/var/lib/openshell}"}]},
                "openshell-gateway": {"image": "gateway", "profiles": ["openshell"], "ports": ["127.0.0.1:8080:8080"], "depends_on": {"openshell-gateway-init": {"condition": "service_completed_successfully"}}, "volumes": ["${OPENSHELL_DATA_DIR:-/var/lib/openshell}:${OPENSHELL_DATA_DIR:-/var/lib/openshell}", "${OPENSHELL_COMPUTE_SOCK:-/var/run/docker.sock}:${OPENSHELL_COMPUTE_SOCK:-/var/run/docker.sock}", "${OPENSHELL_GATEWAY_TOML:-./containers/openshell/gateway.docker.toml}:/etc/openshell/gateway.toml:ro"], "networks": ["decepticon-net"], "userns_mode": "${OPENSHELL_GATEWAY_USERNS:-host}"},
                "langgraph": {
                    "build": {"context": "."},
                    "ports": ["127.0.0.1:${LANGGRAPH_PORT:-2024}:2024"],
                    "volumes": ["${DECEPTICON_ENGAGEMENT_WORKSPACE:-${DECEPTICON_HOME:-~/.decepticon}/workspace}:/workspace", "langgraph_data:/workspace/.decepticon"],
                    "environment": {"DECEPTICON_QUANTUM_MODEL_BASE_URL": "http://litellm:4000/v1"},
                    "depends_on": {"litellm": {"condition": "service_healthy"}, "postgres": {"condition": "service_healthy"}},
                    "secrets": ["decepticon_litellm_key"],
                },
                "cli": {"image": "should-not-survive"},
                "skillogy": {"image": "should-not-survive"},
            },
            "volumes": {"postgres_data": None, "langgraph_data": None, "neo4j_data": None, "neo4j_logs": None, "sliver_data": None},
            "networks": {"decepticon-net": {"driver": "bridge"}, "sandbox-net": {"driver": "bridge"}},
        }
        out = build_compose_dict(base, repo_dir="/repo", workspace_root="/host/ws", token_file="/host/token.txt", langgraph_port=2024, bridge_target="host.docker.internal:8765")
        svcs = out["services"]
        self.assertEqual(set(svcs.keys()), {"litellm", "postgres", "quantum-db-init", "neo4j", "sandbox", "openshell-gateway-init", "openshell-gateway", "langgraph"})
        # OpenShell gateway is required by current Decepticon main and must be active.
        self.assertNotIn("profiles", svcs["openshell-gateway"])
        self.assertNotIn("profiles", svcs["openshell-gateway-init"])
        self.assertNotIn("userns_mode", svcs["openshell-gateway"])
        env_lg = svcs["langgraph"]["environment"]
        self.assertEqual(env_lg["DECEPTICON_OPENSHELL_ENDPOINT"], "openshell-gateway:8080")
        self.assertIn("openshell-gateway", svcs["langgraph"]["depends_on"])
        # No host ports exposed for internal DBs.
        self.assertNotIn("ports", svcs["postgres"])
        self.assertNotIn("ports", svcs["neo4j"])
        # Langgraph points to the local PIXI bridge, not real LiteLLM.
        env = svcs["langgraph"]["environment"]
        self.assertEqual(env["DECEPTICON_QUANTUM_MODEL_BASE_URL"], "http://litellm:4000/v1")
        self.assertEqual(env["DECEPTICON_QUANTUM_MODEL_ROUTE_MODE"], "litellm")
        self.assertEqual(env["DECEPTICON_FORCED_MODEL"], "noca-chain")
        self.assertIn("host.docker.internal:8765", svcs["litellm"]["command"][-1])
        # Only the dedicated workspace is mounted (path resolves differently on Windows).
        ws_mounts = [str(v) for v in svcs["langgraph"]["volumes"] if str(v).endswith(":/workspace")]
        sb_mounts = [str(v) for v in svcs["sandbox"]["volumes"] if str(v).endswith(":/workspace")]
        self.assertEqual(len(ws_mounts), 1)
        self.assertEqual(len(sb_mounts), 1)
        self.assertTrue(ws_mounts[0].replace("\\", "/").endswith("/host/ws:/workspace") or "ws" in ws_mounts[0])
        joined = json.dumps(svcs)
        self.assertNotIn("D:/", joined)
        self.assertNotIn("PIXI", joined.replace("PIXI_LLM_BRIDGE_TARGET", ""))  # no PIXI paths leaked
        # build: blocks removed (use published images).
        self.assertNotIn("build", svcs["langgraph"])
        self.assertNotIn("build", svcs["quantum-db-init"])


class DecepticonRoeTests(unittest.TestCase):
    def test_materialize_roe_normalizes_scope_and_never_overwrites(self):
        from app.decepticon import paths, runtime
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with patch.object(paths, "workspace_root", return_value=root / "ws"):
                res = runtime.materialize_roe(
                    "pixi-1", ["https://example.com/path", "https://example.com/"],
                    ["https://admin.example.com/x"],
                )
                self.assertTrue(res["ok"])
                roe_path = root / "ws" / "pixi-1" / "plan" / "roe.json"
                roe = json.loads(roe_path.read_text(encoding="utf-8"))
                self.assertEqual(roe["machine_enforcement"]["in_scope"], ["example.com"])
                self.assertEqual(roe["machine_enforcement"]["out_of_scope"], ["admin.example.com"])
                roe_path.write_text('{"keep": true}', encoding="utf-8")
                res2 = runtime.materialize_roe("pixi-1", ["https://other.example"])
                self.assertTrue(res2["ok"])
                self.assertEqual(json.loads(roe_path.read_text(encoding="utf-8")), {"keep": True})
                self.assertFalse(runtime.materialize_roe("../escape", ["https://example.com"])["ok"])
                self.assertFalse(runtime.materialize_roe("pixi-2", [])["ok"])

    def test_sync_sandbox_workspace_validates_and_copies(self):
        from app.decepticon import runtime
        self.assertFalse(runtime.sync_sandbox_workspace("../bad", "x")["ok"])
        with tempfile.TemporaryDirectory() as td:
            calls = []

            def fake_run(cmd, timeout=0):
                calls.append(cmd)
                if cmd[1] == "ps":
                    return {"ok": True, "stdout": "sandbox-a\nsandbox-b\n"}
                if cmd[1] == "exec":
                    return {"ok": cmd[2] == "sandbox-b"}
                if cmd[1] == "cp":
                    return {"ok": True, "stdout": ""}
                return {"ok": False}

            with patch.object(runtime, "docker_executable", return_value="docker"), \
                 patch.object(runtime, "_run_subprocess", side_effect=fake_run):
                res = runtime.sync_sandbox_workspace("pixi-1", td)
            self.assertTrue(res["ok"])
            self.assertEqual(res["container"], "sandbox-b")
            cp = [c for c in calls if c[1] == "cp"]
            self.assertEqual(len(cp), 1)
            self.assertEqual(cp[0][2], "sandbox-b:/workspace/pixi-1/.")


class DecepticonPublicWebImageTests(unittest.TestCase):
    def test_builds_when_missing_and_skips_when_present(self):
        from app.decepticon import paths, runtime
        calls = []

        def fake_run(cmd, timeout=0):
            calls.append(cmd)
            if "image" in cmd:
                return {"ok": False}
            return {"ok": True, "stdout": "built"}

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "containers").mkdir()
            (repo / "containers" / "public-web.Dockerfile").write_text("FROM scratch", encoding="utf-8")
            with patch.object(paths, "repo_dir", return_value=repo), \
                 patch.object(runtime, "docker_executable", return_value="docker"), \
                 patch.object(runtime, "_run_subprocess", side_effect=fake_run):
                res = runtime._ensure_public_web_image()
        self.assertTrue(res["ok"])
        self.assertTrue(res["built"])
        build = [c for c in calls if "build" in c]
        self.assertEqual(len(build), 1)
        self.assertIn("decepticon-public-web:local", build[0])
        self.assertEqual(build[0][build[0].index("-f") + 1],
                         str(repo / "containers" / "public-web.Dockerfile"))

        calls.clear()
        def present(cmd, timeout=0):
            calls.append(cmd)
            return {"ok": True}
        with patch.object(runtime, "docker_executable", return_value="docker"), \
             patch.object(runtime, "_run_subprocess", side_effect=present):
            res2 = runtime._ensure_public_web_image()
        self.assertTrue(res2["ok"])
        self.assertFalse(res2["built"])
        self.assertFalse(any("build" in c for c in calls))

    def test_up_wires_public_web_image_non_fatally(self):
        from app.decepticon import runtime
        calls = []
        with patch.object(runtime, "docker_available", return_value=True), \
             patch.object(runtime, "prepare_stack", return_value={"ok": True}), \
             patch.object(runtime, "_ensure_sandbox_image", return_value={"ok": True}), \
             patch.object(runtime, "_ensure_public_web_image", return_value={"ok": False, "error": "offline"}), \
             patch.object(runtime, "_compose", side_effect=lambda *a, **k: calls.append(a) or {"ok": True}), \
             patch.object(runtime, "_wait_gateway_ready", return_value=True), \
             patch.object(runtime, "_wait_langgraph_ready", return_value=True), \
             patch.object(runtime, "status", return_value={"ok": True}):
            res = runtime.up()
        self.assertTrue(res["ok"])
        self.assertEqual(res["public_web_image"], {"ok": False, "error": "offline"})
        self.assertTrue(calls)


class DecepticonBrainFallbackTests(unittest.TestCase):
    def test_fallback_extracts_targets_and_proposes(self):
        from app.decepticon.brain import local_fallback_decision
        d = local_fallback_decision("run a red team test on https://demo.example.com and api.example.com", [])
        self.assertEqual(d["action"], "propose_redteam")
        self.assertIn("https://demo.example.com", d["targets"])

    def test_fallback_approves_pending(self):
        from app.decepticon.brain import local_fallback_decision
        records = [{"id": "pixi-1", "status": "awaiting_approval", "mode": "redteam"}]
        d = local_fallback_decision("approve it and run it", records)
        self.assertEqual(d["action"], "approve")
        self.assertEqual(d["engagement_id"], "pixi-1")
        self.assertTrue(d["execute"])


class DecepticonFollowupContextTests(unittest.TestCase):
    def test_history_engagement_id_beats_newer_running_record(self):
        from app.decepticon import brain
        newer = {"id": "pixi-20261227-140000-aaaaaa", "status": "running", "findings_count": 0}
        older = {"id": "pixi-20261227-135050-3e594d", "status": "done", "findings_count": 2}
        records = [newer, older]
        with patch.object(brain.store, "load_record", side_effect=lambda eid: {"id": eid} if eid in (newer["id"], older["id"]) else None):
            eid = brain._resolve_target_id(
                {"action": "findings", "engagement_id": ""}, records,
                history_ids=["pixi-20261227-135050-3e594d"], prefer_findings=True,
            )
        self.assertEqual(eid, "pixi-20261227-135050-3e594d")

    def test_prefer_findings_without_history(self):
        from app.decepticon import brain
        records = [
            {"id": "pixi-20261227-140303-a254e8", "status": "running", "findings_count": 0},
            {"id": "pixi-20261227-134751-1170a7", "status": "running", "findings_count": 0},
            {"id": "pixi-20261227-135050-3e594d", "status": "done", "findings_count": 2,
             "report": {"markdown": "findings.md"}},
        ]
        eid = brain._resolve_target_id({"action": "findings"}, records, prefer_findings=True)
        self.assertEqual(eid, "pixi-20261227-135050-3e594d")

    def test_explanation_is_grounded_in_finding_files(self):
        import asyncio
        from app.decepticon import brain

        result = {
            "engagement_id": "pixi-1", "status": "done",
            "findings": {
                "available": True, "count": 1, "verified_count": 0, "by_severity": {"info": 1},
                "findings": [{"severity": "info", "title": "Observations", "verified": False,
                              "verification": "unverified", "summary": "No exploitable issue",
                              "evidence": [], "file": ""}],
            },
            "report": {},
        }

        captured = {}

        async def fake_complete(system, user, **kw):
            captured["system"] = system
            captured["user"] = user
            return "Those two entries are informational notes, not confirmed vulnerabilities."

        with patch.object(brain.grok, "complete_text", side_effect=fake_complete):
            reply = asyncio.run(brain._explain_findings(
                "can you explain the 2 findings like what exactly is breaking this website?",
                result, persona={"id": "decepticon"}, history=[{"role": "assistant", "text": "Engagement pixi-1 finished"}],
            ))
        self.assertIn("informational notes", reply)
        self.assertIn("No exploitable issue", captured["user"])
        self.assertIn("zero exploitable", captured["system"].lower())


class DecepticonProxyAuthTests(unittest.TestCase):
    def test_loopback_allowed_token_required_for_bridge(self):
        from app.decepticon.proxy import authorize
        self.assertTrue(authorize("127.0.0.1", [], "secret"))
        self.assertFalse(authorize("172.18.0.5", [], "secret"))
        self.assertFalse(authorize("172.18.0.5", ["wrong"], "secret"))
        self.assertTrue(authorize("172.18.0.5", ["Bearer secret"], "secret"))
        self.assertTrue(authorize("172.18.0.5", ["secret"], "secret"))


class DecepticonApprovalGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_execute_refuses_without_approval(self):
        from app.decepticon import engagements, store, paths
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with patch.object(paths, "runtime_root", return_value=root):
                rec = store.propose_redteam(title="t", targets=["https://example.com"], instruction="test scope", out_of_scope=[], requested_by="op")
                res = await engagements.execute_engagement(rec["id"])
                self.assertFalse(res["ok"])
                self.assertIn("not approved", res["error"].lower())


if __name__ == "__main__":
    unittest.main()
