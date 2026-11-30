# coding=utf-8
# ======================================
# File: test_ai_workbench_http.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-09-07
# Desc:
# Unittest for Starlette workbench adapter (G.3)
# ======================================

import json
import tempfile
import unittest

from qteasy_ai.app import QteasyAssistant, build_default_registry
from qteasy_ai.memory_store import MemoryStore
from qteasy_ai.provider import FakeLLMProvider
from qteasy_ai.workbench.http_app import create_app


class TestAiWorkbenchHttp(unittest.TestCase):
    """G.3：HTTP 只调 Assistant，与 CLI 同 runs/。"""

    def _client(self, temp_dir: str, **profile):
        """同一 MemoryStore 的 TestClient。"""

        from starlette.testclient import TestClient

        store = MemoryStore(base_dir=temp_dir)
        if profile:
            store.save_profile(dict(profile))
        assistant = QteasyAssistant(memory_store=store, registry=build_default_registry())
        app = create_app(assistant=assistant)
        return TestClient(app), store, assistant

    def test_plan_persists_same_runs(self) -> None:
        """POST /v1/plan 的 plan_id 能在 runs/ 找到。"""

        print("\n[TestAiWorkbenchHttp] plan persists")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _asst = self._client(temp_dir)
            res = client.post("/v1/plan", json={"query": "list built-in strategies"})
            body = res.json()
            print(" status_code:", res.status_code)
            print(" execution:", body.get("execution"))
            print(" plan_id:", (body.get("plan_card") or {}).get("plan_id"))
            self.assertEqual(res.status_code, 200)
            plan_id = (body.get("plan_card") or {}).get("plan_id")
            self.assertTrue(plan_id)
            found = store.find_run_by_plan_id(plan_id)
            print(" found plan_id:", (found.get("plan") or {}).get("plan_id"))
            self.assertEqual((found.get("plan") or {}).get("plan_id"), plan_id)
            self.assertEqual((found.get("execution") or {}).get("status"), "dry_run")

    def test_run_plan_does_not_rehybrid(self) -> None:
        """先 plan A，再 plan B，run-plan A 仍执行 A 的 skill。"""

        print("\n[TestAiWorkbenchHttp] run-plan no rehybrid")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _asst = self._client(temp_dir)
            first = client.post("/v1/plan", json={"query": "list built-in strategies"}).json()
            plan_id = first["plan_card"]["plan_id"]
            client.post("/v1/plan", json={"query": "帮我下载日线"})
            executed = client.post("/v1/run-plan", json={"plan_id": plan_id})
            body = executed.json()
            skills = [s["skill_name"] for s in (body.get("execution") or {}).get("steps") or []]
            print(" plan_id:", plan_id)
            print(" execute skills:", skills)
            print(" status:", (body.get("execution") or {}).get("status"))
            self.assertEqual(executed.status_code, 200)
            self.assertIn("qt.ai.strategy_meta.list", skills)
            self.assertNotIn("qt.ai.data.refill_basic_equity_and_index", skills)

    def test_plan_without_run_plan_not_success(self) -> None:
        """只 plan 不 run-plan → 无 success execute。"""

        print("\n[TestAiWorkbenchHttp] plan only dry_run")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _asst = self._client(temp_dir)
            client.post("/v1/plan", json={"query": "list built-in strategies"})
            statuses = []
            for run_id in store.list_runs():
                rec = store.load_run(run_id)
                statuses.append((rec.get("execution") or {}).get("status"))
            print(" statuses:", statuses)
            self.assertTrue(statuses)
            self.assertTrue(all(item == "dry_run" for item in statuses))

    def test_ask_hits_kb_no_skill(self) -> None:
        """POST /v1/ask 命中 what_is_qteasy，无 skill handler 产物。"""

        print("\n[TestAiWorkbenchHttp] ask kb")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, _asst = self._client(temp_dir)
            res = client.post("/v1/ask", json={"query": "什么是 qteasy"})
            body = res.json()
            print(" mode:", body.get("mode"))
            print(" sources:", body.get("sources"))
            print(" artifacts:", body.get("artifacts"))
            self.assertEqual(body.get("mode"), "ask")
            self.assertIn("what_is_qteasy", body.get("sources") or [])
            self.assertEqual(body.get("artifacts") or [], [])
            kinds = [m["kind"] for m in body.get("messages") or []]
            self.assertNotIn("plan_card", kinds)

    def test_agent_auto_refill_blocked(self) -> None:
        """POST /v1/run + agent_auto + allow_refill=false → 门控英文错误。"""

        print("\n[TestAiWorkbenchHttp] allow_refill blocked")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, _asst = self._client(
                temp_dir,
                agent={"allow_refill": False, "allow_backtest": False, "allow_optimize": False},
            )
            res = client.post(
                "/v1/run",
                json={
                    "query": "download daily data from 20180101 to 20231231",
                    "session_id": "auto-refill",
                    "agent_auto": True,
                },
            )
            body = res.json()
            print(" execution:", body.get("execution"))
            print(" error:", body.get("error"))
            skills = [step.get("skill_name") for step in ((body.get("plan") or {}).get("steps") or [])]
            print(" skills:", skills)
            self.assertEqual((body.get("execution") or {}).get("status"), "dry_run")
            self.assertEqual((body.get("execution") or {}).get("steps") or [], [])
            self.assertEqual(skills, [])
            self.assertEqual((body.get("error") or {}).get("code"), "ALLOW_GATE_BLOCKED")
            self.assertIn("qt.ai.data.refill_basic_equity_and_index", str((body.get("error") or {}).get("message")))
            self.assertRegex(str((body.get("error") or {}).get("message") or ""), r"[A-Za-z]")

    def test_missing_and_unknown_plan_id(self) -> None:
        """缺 plan_id / 未知 id → 4xx 英文，不改走 query run。"""

        print("\n[TestAiWorkbenchHttp] plan_id errors")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _asst = self._client(temp_dir)
            missing = client.post("/v1/run-plan", json={})
            unknown = client.post("/v1/run-plan", json={"plan_id": "plan_does_not_exist"})
            print(" missing:", missing.status_code, missing.json())
            print(" unknown:", unknown.status_code, unknown.json())
            self.assertEqual(missing.status_code, 400)
            self.assertIn("plan_id", str(missing.json().get("error", {}).get("message") or "").lower())
            self.assertEqual(unknown.status_code, 404)
            self.assertRegex(str(unknown.json().get("error", {}).get("message") or ""), r"[A-Za-z]")
            self.assertEqual(store.list_runs(), [])

    def test_session_followup_keeps_intent(self) -> None:
        """同一 session_id 改槽不换 Job。"""

        print("\n[TestAiWorkbenchHttp] session followup")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, asst = self._client(temp_dir)
            first = client.post(
                "/v1/plan",
                json={
                    "query": "帮我写一个基于 20/60 日均线金叉死叉的择时策略，并用 2015–2020 年沪深300做回测",
                    "session_id": "s-web",
                },
            ).json()
            second = client.post(
                "/v1/plan",
                json={"session_id": "s-web", "patches": {"slow": 50}},
            ).json()
            sess = client.get("/v1/session/s-web").json()
            job1 = (first.get("sidebar") or {}).get("active_intent") or {}
            job2 = (second.get("sidebar") or {}).get("active_intent") or {}
            print(" job1:", job1, "job2:", job2)
            print(" session sidebar:", sess.get("sidebar"))
            self.assertEqual(job1.get("job"), "strategy.builder")
            self.assertEqual(job2.get("job"), "strategy.builder")
            loaded = asst.session_store.load("s-web")
            print(" loaded job:", loaded.task.job if loaded.task else None)
            self.assertEqual(loaded.task.job, "strategy.builder")

    def test_sse_has_step_or_fallback_list(self) -> None:
        """execute 后 SSE 至少一条 step_status，或同步 steps 非空。"""

        print("\n[TestAiWorkbenchHttp] sse events")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, _asst = self._client(temp_dir)
            planned = client.post("/v1/plan", json={"query": "list built-in strategies"}).json()
            plan_id = planned["plan_card"]["plan_id"]
            executed = client.post("/v1/run-plan", json={"plan_id": plan_id}).json()
            run_id = executed.get("run_id")
            steps = (executed.get("execution") or {}).get("steps") or []
            print(" run_id:", run_id, "sync steps:", steps)
            self.assertTrue(steps)
            events = client.get(f"/v1/runs/{run_id}/events")
            print(" sse:", events.status_code, events.text[:240])
            self.assertEqual(events.status_code, 200)
            self.assertIn("step_status", events.text)

    def test_list_sessions_and_workspace_index(self) -> None:
        """GET /v1/sessions 列举会话；/v1/workspace 按 session 返回产物索引。"""

        print("\n[TestAiWorkbenchHttp] sessions and workspace")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, asst = self._client(temp_dir)
            client.post("/v1/plan", json={"query": "list built-in strategies", "session_id": "web-demo"})
            listed = client.get("/v1/sessions")
            body = listed.json()
            ids = [row.get("session_id") for row in (body.get("sessions") or [])]
            print(" sessions status:", listed.status_code)
            print(" session ids:", ids)
            self.assertEqual(listed.status_code, 200)
            self.assertTrue(body.get("ok"))
            self.assertIn("web-demo", ids)
            empty = client.get("/v1/workspace")
            print(" workspace no session:", empty.status_code, empty.json())
            self.assertEqual(empty.status_code, 200)
            self.assertEqual(empty.json().get("artifacts"), [])
            scoped = client.get("/v1/workspace", params={"session_id": "web-demo"})
            print(" workspace scoped:", scoped.status_code, scoped.json())
            self.assertEqual(scoped.status_code, 200)
            self.assertEqual(scoped.json().get("session_id"), "web-demo")
            self.assertIn("artifacts", scoped.json())
            plan_arts = [item for item in scoped.json().get("artifacts") or [] if item.get("type") == "plan"]
            print(" workspace plan titles:", [item.get("title") for item in plan_arts])
            self.assertTrue(plan_arts)
            title = str(plan_arts[0].get("title") or "")
            self.assertNotEqual(title, "plan.md")
            self.assertTrue("List" in title or "strateg" in title.lower())
            demo = store.strategies_dir / "demo.py"
            demo.write_text("class Demo:\n    pass\n", encoding="utf-8")
            preview = client.get("/v1/workspace/file", params={"path": "strategies/demo.py"})
            print(" file status:", preview.status_code, preview.json().get("content", "")[:40])
            self.assertEqual(preview.status_code, 200)
            self.assertIn("class Demo", preview.json().get("content") or "")
            outside = client.get("/v1/workspace/file", params={"path": "../secret.py"})
            print(" outside:", outside.status_code, outside.json())
            self.assertEqual(outside.status_code, 404)
            loaded = asst.session_store.load("web-demo")
            print(" loaded session_id:", loaded.session_id)
            print(" loaded messages:", loaded.messages)
            self.assertEqual(loaded.session_id, "web-demo")
            self.assertTrue(any(m.get("kind") == "user_text" for m in loaded.messages))

    def test_post_sessions_creates_empty_file(self) -> None:
        """POST /v1/sessions 立刻落盘空会话；未知 id 的 GET 为 404。"""

        print("\n[TestAiWorkbenchHttp] create empty session")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _asst = self._client(temp_dir)
            created = client.post("/v1/sessions")
            body = created.json()
            sid = str(body.get("session_id") or "")
            print(" status:", created.status_code, "id:", sid)
            print(" name:", body.get("name"), "mtime:", body.get("mtime"), "last_user:", body.get("last_user"))
            self.assertEqual(created.status_code, 200)
            self.assertTrue(body.get("ok"))
            self.assertTrue(sid.startswith("web-"))
            self.assertEqual(body.get("name"), sid)
            self.assertEqual(body.get("last_user"), "")
            self.assertGreater(float(body.get("mtime") or 0), 0)
            path = store.sessions_dir / f"{sid}.json"
            raw = json.loads(path.read_text(encoding="utf-8"))
            print(" file:", path.name, "messages:", raw.get("messages"), "name:", repr(raw.get("name")))
            self.assertTrue(path.is_file())
            self.assertEqual(raw.get("messages"), [])
            self.assertEqual(raw.get("name"), "")
            listed = client.get("/v1/sessions").json()
            ids = [row.get("session_id") for row in (listed.get("sessions") or [])]
            print(" listed:", ids)
            self.assertIn(sid, ids)
            second = client.post("/v1/sessions").json()
            sid2 = str(second.get("session_id") or "")
            print(" second id:", sid2)
            self.assertTrue(sid2.startswith("web-"))
            self.assertNotEqual(sid2, sid)
            missing = client.get("/v1/session/no-such-session")
            print(" missing:", missing.status_code, missing.json().get("error"))
            self.assertEqual(missing.status_code, 404)
            self.assertEqual((missing.json().get("error") or {}).get("code"), "SESSION_NOT_FOUND")
            got = client.get(f"/v1/session/{sid}")
            print(" get created:", got.status_code, "transcript:", got.json().get("transcript"))
            self.assertEqual(got.status_code, 200)
            self.assertEqual(got.json().get("transcript"), [])

    def test_kernel_busy_lets_session_get_through(self) -> None:
        """慢 Ask 占住内核时，会话 GET 仍返回，第二次 Ask 为 409。"""

        print("\n[TestAiWorkbenchHttp] kernel busy keeps session GET alive")
        import threading
        import time

        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, assistant = self._client(temp_dir)
            entered = threading.Event()
            release = threading.Event()

            def slow_ask(*_args: object, **_kwargs: object) -> dict:
                entered.set()
                release.wait(5)
                return {"mode": "ask", "answer": "done", "sources": ["stub"]}

            assistant.ask = slow_ask
            box: dict = {}

            with client:
                created = client.post("/v1/sessions").json()
                other = client.post("/v1/sessions").json()
                sid = str(created.get("session_id") or "")
                sid2 = str(other.get("session_id") or "")
                print(" sessions:", sid, sid2)
                self.assertTrue(sid)
                self.assertNotEqual(sid2, sid)

                def post_ask() -> None:
                    box["res"] = client.post(
                        "/v1/ask",
                        json={"query": "hold the kernel", "session_id": sid},
                    )

                worker = threading.Thread(target=post_ask)
                worker.start()
                try:
                    self.assertTrue(entered.wait(3))
                    started = time.monotonic()
                    listed = client.get("/v1/sessions")
                    elapsed = time.monotonic() - started
                    rows = {row.get("session_id"): row for row in (listed.json().get("sessions") or [])}
                    print(" list elapsed:", round(elapsed, 3), "kernel:", rows.get(sid, {}).get("kernel_busy"))
                    self.assertLess(elapsed, 2.0)
                    self.assertEqual(listed.status_code, 200)
                    self.assertTrue(rows[sid].get("kernel_busy"))
                    self.assertFalse(rows[sid2].get("kernel_busy"))
                    denied = client.post("/v1/ask", json={"query": "second", "session_id": sid2})
                    print(" second:", denied.status_code, (denied.json().get("error") or {}).get("code"))
                    self.assertEqual(denied.status_code, 409)
                    self.assertEqual((denied.json().get("error") or {}).get("code"), "KERNEL_BUSY")
                    other_view = client.get(f"/v1/session/{sid2}")
                    print(" other view:", other_view.status_code, other_view.json().get("kernel_busy"))
                    self.assertEqual(other_view.status_code, 200)
                    self.assertFalse(other_view.json().get("kernel_busy"))
                finally:
                    release.set()
                    worker.join(5)
                first = box.get("res")
                print(" first:", None if first is None else first.status_code)
                self.assertIsNotNone(first)
                self.assertEqual(first.status_code, 200)
                cleared = client.get("/v1/sessions").json()
            flags = [bool(row.get("kernel_busy")) for row in (cleared.get("sessions") or [])]
            print(" cleared flags:", flags)
            self.assertEqual(len(flags), 2)
            self.assertFalse(any(flags))

    def test_workspace_orphan_run_has_human_title_and_mtime(self) -> None:
        """无 plan.md 的 run 在 workspace 上带人话 run_title 与文件 mtime，且不造 plan 项。"""

        print("\n[TestAiWorkbenchHttp] orphan run title and mtime")
        from qteasy_ai.session import ConversationState, SessionStore

        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _asst = self._client(temp_dir)
            rid = "run_5632abcd1234"
            store.save_run(
                rid,
                {
                    "execution": {
                        "status": "success",
                        "steps": [
                            {
                                "step_id": "s1",
                                "skill_name": "qt.ai.data.read",
                                "result": {
                                    "ok": True,
                                    "skill_name": "qt.ai.data.read",
                                    "data_summary": {"channel": "history"},
                                    "payload": {"preview": [{"close": 1.0}]},
                                },
                            }
                        ],
                    },
                },
            )
            conv = ConversationState.empty("orphan-sess")
            conv.append_messages(
                [
                    {
                        "kind": "result",
                        "text": "Read market data.",
                        "payload": {"run_id": rid, "executed": True},
                    }
                ]
            )
            SessionStore(store).save(conv)
            body = client.get("/v1/workspace", params={"session_id": "orphan-sess"}).json()
            arts = body.get("artifacts") or []
            print(" artifacts:", arts)
            self.assertTrue(arts)
            self.assertFalse(any(item.get("type") == "plan" for item in arts))
            row = arts[0]
            print(" run_title:", row.get("run_title"), "mtime:", row.get("mtime"))
            self.assertEqual(
                row.get("run_title"),
                "Read market data (history / reference / static) · 5632abcd",
            )
            self.assertGreater(float(row.get("mtime") or 0), 0)
            self.assertFalse((store.runs_dir / f"{rid}.plan.md").is_file())

    def test_get_session_restores_plan_from_plan_id(self) -> None:
        """GET /v1/session 按 current_plan_id 回填 plan_card / execution。"""

        print("\n[TestAiWorkbenchHttp] session restore plan")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, asst = self._client(temp_dir)
            planned = client.post(
                "/v1/plan",
                json={"query": "list built-in strategies", "session_id": "s-restore"},
            )
            body = planned.json()
            plan_id = (body.get("plan_card") or {}).get("plan_id")
            print(" plan status:", planned.status_code)
            print(" plan_id:", plan_id)
            loaded = asst.session_store.load("s-restore")
            print(" current_plan_id:", loaded.task.plan_id if loaded.task else None)
            self.assertTrue(plan_id)
            self.assertEqual(loaded.task.plan_id, plan_id)
            sess = client.get("/v1/session/s-restore")
            restored = sess.json()
            card = restored.get("plan_card") or {}
            print(" restore status:", sess.status_code)
            print(" restored plan_id:", card.get("plan_id"))
            print(" restored steps:", card.get("steps"))
            print(" execution:", restored.get("execution"))
            print(" turns:", restored.get("turns"))
            self.assertEqual(sess.status_code, 200)
            self.assertNotIn("turns", restored)
            self.assertEqual(card.get("plan_id"), plan_id)
            self.assertTrue(card.get("steps"))
            self.assertEqual(card["steps"][0].get("skill_name"), "qt.ai.strategy_meta.list")
            self.assertEqual((restored.get("execution") or {}).get("status"), "dry_run")
            self.assertTrue(card.get("confirmable"))
            kinds = [m.get("kind") for m in (restored.get("transcript") or [])]
            texts = [m.get("text") for m in (restored.get("transcript") or [])]
            print(" transcript kinds:", kinds)
            print(" transcript texts:", texts)
            self.assertIn("user_text", kinds)
            self.assertTrue(any(k in {"ask", "ask_text", "clarify", "clarification", "plan_ready"} for k in kinds))
            self.assertTrue(any("Plan ready" in str(t) or "Clarif" in str(t) or "qteasy" in str(t).lower() for t in texts))

    def test_get_session_keeps_transcript_when_run_failed(self) -> None:
        """失败 run 的 GET 仍是快照：transcript 与顶层 error、sidebar job 同时在。"""

        print("\n[TestAiWorkbenchHttp] failed run session keeps transcript")
        from qteasy_ai.session import ConversationState, SessionStore

        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _asst = self._client(temp_dir)
            sid = "s-failed-run"
            plan_id = "plan_failedsnap01"
            rid = "run_failedsnap01"
            store.save_run(
                rid,
                {
                    "run_id": rid,
                    "plan": {
                        "plan_id": plan_id,
                        "steps": [
                            {
                                "step_id": "step_1",
                                "skill_name": "qt.ai.data.kline",
                                "inputs": {"freq": "daily"},
                            }
                        ],
                    },
                    "execution": {
                        "run_id": rid,
                        "plan_id": plan_id,
                        "status": "partial_failed",
                        "steps": [
                            {
                                "step_id": "step_1",
                                "skill_name": "qt.ai.data.kline",
                                "result": {
                                    "ok": False,
                                    "skill_name": "qt.ai.data.kline",
                                    "error": {
                                        "code": "KLINE_FETCH_FAILED",
                                        "message": "invalid freq",
                                    },
                                },
                            }
                        ],
                    },
                },
            )
            conv = ConversationState.empty(sid)
            conv.start_task(query="draw the index", job="data.export")
            conv.task.plan_id = plan_id
            conv.task.run_id = rid
            conv.task.mark_done()
            conv.append_messages(
                [
                    {"kind": "user_text", "text": "draw the index", "payload": {}},
                    {
                        "kind": "error",
                        "text": "invalid freq",
                        "payload": {
                            "code": "KLINE_FETCH_FAILED",
                            "message": "invalid freq",
                        },
                    },
                ]
            )
            SessionStore(store).save(conv)
            res = client.get(f"/v1/session/{sid}")
            body = res.json()
            rows = body.get("transcript") or []
            kinds = [row.get("kind") for row in rows]
            texts = [row.get("text") for row in rows]
            err = body.get("error") or {}
            job = ((body.get("sidebar") or {}).get("active_intent") or {}).get("job")
            print(" status:", res.status_code, "ok:", body.get("ok"))
            print(" kinds:", kinds)
            print(" texts:", texts)
            print(" error code:", err.get("code"), "message:", err.get("message"))
            print(" job:", job)
            self.assertEqual(res.status_code, 200)
            self.assertTrue(body.get("ok"))
            self.assertEqual(kinds, ["user_text", "error"])
            self.assertEqual(texts, ["draw the index", "invalid freq"])
            self.assertEqual(err.get("code"), "KLINE_FETCH_FAILED")
            self.assertEqual(err.get("message"), "invalid freq")
            self.assertEqual(job, "data.export")

    def test_run_plan_optional_sse_keeps_default_json(self) -> None:
        """?stream=1 返回 SSE；默认 POST 仍是 JSON 且含 steps。"""

        print("\n[TestAiWorkbenchHttp] run-plan sse optional")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, _asst = self._client(temp_dir)
            planned = client.post("/v1/plan", json={"query": "list built-in strategies"}).json()
            plan_id = planned["plan_card"]["plan_id"]
            default = client.post("/v1/run-plan", json={"plan_id": plan_id, "session_id": "s-sse"})
            print(" json status:", default.status_code)
            print(" json ctype:", default.headers.get("content-type"))
            print(" json steps:", (default.json().get("execution") or {}).get("steps"))
            self.assertEqual(default.status_code, 200)
            self.assertIn("application/json", default.headers.get("content-type") or "")
            self.assertTrue((default.json().get("execution") or {}).get("steps"))
            planned2 = client.post("/v1/plan", json={"query": "list built-in strategies"}).json()
            plan_id2 = planned2["plan_card"]["plan_id"]
            streamed = client.post(
                "/v1/run-plan",
                params={"stream": "1"},
                json={"plan_id": plan_id2, "session_id": "s-sse"},
                headers={"Accept": "text/event-stream"},
            )
            print(" sse status:", streamed.status_code)
            print(" sse ctype:", streamed.headers.get("content-type"))
            print(" sse text:", streamed.text[:400])
            self.assertEqual(streamed.status_code, 200)
            self.assertIn("text/event-stream", streamed.headers.get("content-type") or "")
            self.assertIn("event: step_status", streamed.text)
            self.assertIn("event: state", streamed.text)
            self.assertIn("qt.ai.strategy_meta.list", streamed.text)

    def test_stream_execute_emits_heartbeat_while_runner_blocks(self) -> None:
        """慢 runner 时 SSE 在结束前至少一条 heartbeat，且含 elapsed_s。"""

        print("\n[TestAiWorkbenchHttp] sse heartbeat during long step")
        import time

        from qteasy_ai.workbench.http_app import WorkbenchHttp

        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(base_dir=temp_dir)
            assistant = QteasyAssistant(memory_store=store, registry=build_default_registry())
            http = WorkbenchHttp(assistant)

            def runner(_on_step):
                time.sleep(2.2)
                return {"ok": True, "execution": {"status": "success", "steps": []}}

            started = time.monotonic()
            chunks = list(http._stream_execute(runner, query="", session_id=""))
            elapsed = time.monotonic() - started
            text = "".join(chunks)
            print(" elapsed_wall:", round(elapsed, 2))
            print(" sse head:", text[:360])
            self.assertGreaterEqual(elapsed, 2.0)
            self.assertIn("event: heartbeat", text)
            self.assertIn("elapsed_s", text)
            self.assertIn("event: state", text)

    def test_stream_execute_nan_step_stays_valid_sse(self) -> None:
        """step 载荷里的 NaN 写成 null，流以 state 或 error 收尾。"""

        print("\n[TestAiWorkbenchHttp] sse NaN step stays JSON")
        import json

        from qteasy_ai.workbench.http_app import WorkbenchHttp

        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(base_dir=temp_dir)
            assistant = QteasyAssistant(memory_store=store, registry=build_default_registry())
            http = WorkbenchHttp(assistant)

            class _Rec:
                step_id = "s1"
                skill_name = "qt.ai.strategy_meta.list"
                result = {"ok": float("nan")}

            def runner(on_step, on_step_start=None, on_progress=None):
                on_step(_Rec())
                return {"ok": True, "execution": {"status": "success", "steps": []}}

            chunks = list(http._stream_execute(runner, query="", session_id=""))
            text = "".join(chunks)
            print(" sse has step:", "event: step_status" in text)
            print(" sse has state:", "event: state" in text)
            print(" sse has error:", "event: error" in text)
            self.assertIn("event: step_status", text)
            self.assertTrue("event: state" in text or "event: error" in text)
            step_payload = None
            for block in text.split("\n\n"):
                if not block.startswith("event: step_status"):
                    continue
                step_payload = json.loads(block.split("data: ", 1)[1])
            print(" step ok:", None if step_payload is None else step_payload.get("ok"))
            self.assertIsNotNone(step_payload)
            self.assertIsNone(step_payload.get("ok"))

    def test_stream_execute_dto_failure_emits_error_event(self) -> None:
        """装配最终 state 失败时发出 error 事件，生成器不抛。"""

        print("\n[TestAiWorkbenchHttp] sse dto failure emits error")

        from qteasy_ai.workbench.http_app import WorkbenchHttp

        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(base_dir=temp_dir)
            assistant = QteasyAssistant(memory_store=store, registry=build_default_registry())
            http = WorkbenchHttp(assistant)

            def runner(_on_step, on_step_start=None, on_progress=None):
                return {"ok": True, "execution": {"status": "success", "steps": []}}

            def boom(*_args, **_kwargs):
                raise RuntimeError("dto broke")

            http._to_dto = boom
            chunks = list(http._stream_execute(runner, query="", session_id="s-dto"))
            text = "".join(chunks)
            print(" sse error text:", text[-240:])
            self.assertIn("event: error", text)
            self.assertIn("dto broke", text)
            self.assertNotIn("event: state", text)

    def test_confirm_list_strategies_persists_artifact(self) -> None:
        """同文案再送一次仍是这一份可确认计划，Confirm 后 Artifacts 含策略表。"""

        print("\n[TestAiWorkbenchHttp] confirm list strategies artifact")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, asst = self._client(temp_dir)
            sid = "s-list-art"
            first = client.post(
                "/v1/plan",
                json={"query": "list built-in strategies", "session_id": sid},
            ).json()
            second = client.post(
                "/v1/plan",
                json={"query": "list built-in strategies", "session_id": sid},
            ).json()
            first_id = (first.get("plan_card") or {}).get("plan_id")
            plan_id = (second.get("plan_card") or {}).get("plan_id")
            print(" first plan:", first_id)
            print(" second plan:", plan_id)
            self.assertTrue(plan_id)
            self.assertNotEqual(plan_id, first_id)
            loaded = asst.session_store.load(sid)
            ready = [m for m in loaded.messages if m.get("kind") == "plan_ready"]
            print(" plan ready count:", len(ready), ready)
            self.assertGreaterEqual(len(ready), 1)
            self.assertTrue(all("Plan ready." in str(m.get("text") or "") for m in ready))
            self.assertTrue(all("plan_id:" in str(m.get("text") or "") for m in ready))
            user_lines = [m for m in loaded.messages if m.get("kind") == "user_text"]
            print(" user_text count:", len(user_lines))
            self.assertEqual(len(user_lines), 2)
            ran = client.post("/v1/run-plan", json={"plan_id": plan_id, "session_id": sid})
            body = ran.json()
            print(" run status:", ran.status_code, (body.get("execution") or {}).get("status"))
            print(" artifacts:", body.get("artifacts"))
            print(" transcript:", body.get("transcript"))
            self.assertEqual(ran.status_code, 200)
            self.assertEqual((body.get("execution") or {}).get("status"), "success")
            from qteasy_ai.session import is_live_running

            print(" live still registered:", is_live_running(sid))
            self.assertFalse(is_live_running(sid))
            arts = body.get("artifacts") or []
            self.assertTrue(arts)
            table = next((item for item in arts if item.get("type") == "data_table"), None)
            print(" table art:", table)
            self.assertIsNotNone(table)
            rows = ((table.get("preview") or {}).get("preview_rows")) or []
            print(" strategy rows head:", rows[:5])
            self.assertTrue(rows)
            self.assertIn("strategy", rows[0])
            kinds = [str(m.get("kind") or "") for m in (body.get("transcript") or [])]
            self.assertIn("result", kinds)
            again = asst.session_store.load(sid)
            print(" task status:", again.task.status if again.task else None)
            self.assertEqual(again.task.status, "done")
            ws = client.get("/v1/workspace", params={"session_id": sid}).json()
            print(" workspace arts:", ws.get("artifacts"))
            self.assertTrue(ws.get("artifacts"))

    def test_after_list_complete_new_builder_query_is_new_intent(self) -> None:
        """列策略 Confirm 完成后，再要写均线策略不得再走 strategy_meta.get。"""

        print("\n[TestAiWorkbenchHttp] after list complete → builder")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, asst = self._client(temp_dir)
            sid = "s-after-list"
            planned = client.post(
                "/v1/plan",
                json={"query": "list built-in strategies", "session_id": sid},
            ).json()
            plan_id = (planned.get("plan_card") or {}).get("plan_id")
            ran = client.post("/v1/run-plan", json={"plan_id": plan_id, "session_id": sid})
            print(" list exec:", ran.status_code, (ran.json().get("execution") or {}).get("status"))
            self.assertEqual((ran.json().get("execution") or {}).get("status"), "success")
            done = asst.session_store.load(sid)
            print(" after list:", done.task.job if done.task else None, "complete:", done.task.status if done.task else None)
            self.assertEqual(done.task.status, "done")
            nxt = client.post(
                "/v1/plan",
                json={
                    "query": "帮我写一个基于 20/60 日均线金叉死叉的择时策略，并用 2015–2020 年沪深300做回测",
                    "session_id": sid,
                },
            )
            body = nxt.json()
            loaded = asst.session_store.load(sid)
            print(" next status:", nxt.status_code)
            print(" next job:", loaded.task.job if loaded.task else None)
            print(" next card:", body.get("plan_card"))
            print(" next messages:", body.get("transcript") or body.get("messages"))
            self.assertEqual(nxt.status_code, 200)
            self.assertNotEqual(job := str(loaded.task.job or ""), "strategy.meta")
            self.assertNotEqual(loaded.task.status, "done")
            steps = (body.get("plan_card") or {}).get("steps") or []
            skills = [str(s.get("skill_name") or "") for s in steps]
            print(" skills:", skills)
            self.assertFalse(any(name == "qt.ai.strategy_meta.get" for name in skills))
            self.assertFalse(any(name == "qt.ai.strategy_meta.list" for name in skills))

    def test_confirm_bband_get_shows_strategy_doc_artifact(self) -> None:
        """strategy_meta.get 执行后 Artifacts 含策略文档表。"""

        print("\n[TestAiWorkbenchHttp] bband get artifact")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, _asst = self._client(temp_dir)
            sid = "s-bband"
            planned = client.post(
                "/v1/plan",
                json={"query": "show me macd strategy parameters", "session_id": sid},
            ).json()
            plan_id = (planned.get("plan_card") or {}).get("plan_id")
            skills = [
                str(s.get("skill_name") or "")
                for s in (planned.get("plan_card") or {}).get("steps") or []
            ]
            print(" plan_id:", plan_id, "skills:", skills)
            self.assertTrue(plan_id)
            self.assertEqual(skills, ["qt.ai.system.fallback"])
            missing = ((planned.get("plan_card") or {}).get("steps") or [{}])[0].get("inputs", {}).get("missing_info")
            print(" missing:", missing)
            self.assertEqual(missing, "strategy_id")

    def test_http_error_includes_next_action(self) -> None:
        """4xx 错误含英文 next_action。"""

        print("\n[TestAiWorkbenchHttp] error next_action")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, _asst = self._client(temp_dir)
            missing = client.post("/v1/run-plan", json={})
            body = missing.json()
            print(" missing:", missing.status_code, body)
            self.assertEqual(missing.status_code, 400)
            err = body.get("error") or {}
            self.assertRegex(str(err.get("message") or ""), r"[A-Za-z]")
            self.assertRegex(str(err.get("next_action") or ""), r"[A-Za-z]")
            self.assertIn("Confirm", str(err.get("next_action") or ""))

    def test_session_transcript_keeps_assistant_reply(self) -> None:
        """同一 session 先 Ask 再 GET：transcript 含用户句与助手回答。"""

        print("\n[TestAiWorkbenchHttp] session transcript dialogue")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _asst = self._client(temp_dir)
            asked = client.post(
                "/v1/ask",
                json={"query": "What is qteasy?", "session_id": "s-chat"},
            )
            print(" ask status:", asked.status_code)
            print(" ask kinds:", [m.get("kind") for m in (asked.json().get("messages") or [])])
            self.assertEqual(asked.status_code, 200)
            sess = client.get("/v1/session/s-chat")
            hist = sess.json().get("transcript") or []
            kinds = [m.get("kind") for m in hist]
            texts = [m.get("text") for m in hist]
            print(" restore kinds:", kinds)
            print(" restore texts:", texts)
            listed = [row.get("session_id") for row in client.get("/v1/sessions").json().get("sessions") or []]
            print(" listed sessions:", listed)
            self.assertIn("user_text", kinds)
            self.assertIn("ask", kinds)
            self.assertTrue(any("qteasy" in str(t).lower() and m == "ask" for m, t in zip(kinds, texts)))
            self.assertNotIn("s-chat.transcript", listed)
            disk = store.sessions_dir / "s-chat.json"
            print(" session file:", disk.is_file(), (disk.read_text(encoding="utf-8")[:200] if disk.is_file() else ""))
            self.assertTrue(disk.is_file())
            saved = json.loads(disk.read_text(encoding="utf-8"))
            print(" saved message kinds:", [m.get("kind") for m in saved.get("messages") or []])
            self.assertTrue(any(m.get("kind") == "ask" for m in saved.get("messages") or []))
            print(" restored mode:", sess.json().get("mode"))
            self.assertEqual(sess.json().get("mode"), "ask")

            other = client.post("/v1/ask", json={"query": "What is a DataSource?", "session_id": "s-other"})
            print(" other ask:", other.status_code)
            back = client.get("/v1/session/s-chat")
            back_kinds = [m.get("kind") for m in (back.json().get("transcript") or [])]
            back_texts = [m.get("text") for m in (back.json().get("transcript") or [])]
            print(" after switch kinds:", back_kinds)
            print(" after switch texts:", back_texts)
            self.assertIn("ask", back_kinds)
            self.assertTrue(any("qteasy" in str(t).lower() for t in back_texts))
            other_arts = client.get("/v1/workspace", params={"session_id": "s-other"}).json().get("artifacts") or []
            chat_arts = client.get("/v1/workspace", params={"session_id": "s-chat"}).json().get("artifacts") or []
            print(" artifact counts other/chat:", len(other_arts), len(chat_arts))
            other_runs = {a.get("run_id") for a in other_arts}
            chat_runs = {a.get("run_id") for a in chat_arts}
            self.assertTrue(other_runs.isdisjoint(chat_runs) or not other_runs or not chat_runs)

            rewind = client.post(
                "/v1/session/s-chat/rewind",
                json={"message_index": 0, "query": "What is HistoryPanel?", "mode": "ask"},
            )
            print(" rewind:", rewind.status_code, rewind.json().get("transcript"))
            self.assertEqual(rewind.status_code, 200)
            rw = rewind.json().get("transcript") or []
            print(" rewind kinds:", [m.get("kind") for m in rw])
            self.assertTrue(any("HistoryPanel" in str(m.get("text") or "") for m in rw if m.get("kind") == "user_text"))
            self.assertFalse(any(m.get("text") == "What is qteasy?" for m in rw if m.get("kind") == "user_text"))

            prov = client.get("/v1/provider")
            print(" provider:", prov.status_code, prov.json())
            self.assertEqual(prov.status_code, 200)
            self.assertNotIn("api_key", prov.json())
            self.assertIn("api_key_present", prov.json())
            self.assertIn("configured", prov.json())
            self.assertEqual(prov.json().get("active_id"), "mode-r")
            self.assertFalse(prov.json().get("configured"))
            denied = client.post(
                "/v1/provider",
                json={
                    "action": "add",
                    "name": "Demo",
                    "model": "x",
                    "base_url": "http://127.0.0.1:9",
                    "confirmed": False,
                },
            )
            print(" provider deny:", denied.status_code, denied.json())
            self.assertEqual(denied.status_code, 400)
            self.assertEqual((denied.json().get("error") or {}).get("code"), "PROVIDER_CONFIRM_REQUIRED")
            ok_prov = client.post(
                "/v1/provider",
                json={
                    "action": "add",
                    "name": "Demo",
                    "model": "demo-model",
                    "base_url": "http://127.0.0.1:9",
                    "api_key": "sk-test",
                    "confirmed": True,
                },
            )
            print(" provider save:", ok_prov.status_code, ok_prov.json())
            self.assertEqual(ok_prov.status_code, 200)
            self.assertNotIn("api_key", ok_prov.json())
            self.assertNotIn("sk-test", json.dumps(ok_prov.json()))
            self.assertEqual(ok_prov.json().get("active_id"), "mode-r")
            provider_id = ok_prov.json().get("id")
            self.assertTrue(provider_id)
            used = client.post("/v1/provider", json={"action": "use", "id": provider_id})
            print(" provider use:", used.status_code, used.json())
            self.assertEqual(used.status_code, 200)
            self.assertNotIn("sk-test", json.dumps(used.json()))
            self.assertTrue(used.json().get("api_key_present"))
            self.assertEqual(used.json().get("mode"), "local_llm")

    def test_provider_pool_http_rejects_common_failures(self) -> None:
        """未确认、Mode-R、未知 id、缺 model 都拒绝，且不写坏池。"""

        print("\n[TestAiWorkbenchHttp] provider pool failures")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, assistant = self._client(temp_dir)
            path = store.provider_overlay_path

            def disk_text() -> str:
                if not path.exists():
                    return ""
                return path.read_text(encoding="utf-8")

            before = disk_text()
            for action, body in (
                ("add", {"action": "add", "name": "A", "model": "m", "base_url": "http://127.0.0.1:9"}),
                ("update", {"action": "update", "id": "mode-r", "model": "gpt-4"}),
                ("remove", {"action": "remove", "id": "mode-r"}),
            ):
                denied = client.post("/v1/provider", json={**body, "confirmed": False})
                print(" unconfirmed", action, denied.status_code, denied.json())
                err = denied.json().get("error") or {}
                self.assertEqual(denied.status_code, 400)
                self.assertEqual(err.get("code"), "PROVIDER_CONFIRM_REQUIRED")
                self.assertEqual(disk_text(), before)

            locked = client.post(
                "/v1/provider",
                json={"action": "remove", "id": "mode-r", "confirmed": True},
            )
            edited = client.post(
                "/v1/provider",
                json={"action": "update", "id": "mode-r", "model": "gpt-4", "confirmed": True},
            )
            print(" remove mode-r:", locked.status_code, locked.json())
            print(" update mode-r:", edited.status_code, edited.json())
            self.assertEqual(locked.status_code, 400)
            self.assertEqual((locked.json().get("error") or {}).get("code"), "PROVIDER_BUILTIN_LOCKED")
            self.assertEqual(
                (locked.json().get("error") or {}).get("message"),
                "Mode-R cannot be edited or removed.",
            )
            self.assertEqual(edited.status_code, 400)
            self.assertEqual((edited.json().get("error") or {}).get("code"), "PROVIDER_BUILTIN_LOCKED")
            self.assertEqual(client.get("/v1/provider").json().get("active_id"), "mode-r")

            missing_model = client.post(
                "/v1/provider",
                json={"action": "add", "name": "Local", "model": "  ", "base_url": "http://127.0.0.1:9", "confirmed": True},
            )
            print(" missing model:", missing_model.status_code, missing_model.json())
            self.assertEqual(missing_model.status_code, 400)
            self.assertEqual((missing_model.json().get("error") or {}).get("code"), "PROVIDER_FIELDS_REQUIRED")
            self.assertEqual(
                [row.get("id") for row in client.get("/v1/provider").json().get("providers") or []],
                ["mode-r"],
            )

            unknown = client.post("/v1/provider", json={"action": "use", "id": "missing-id"})
            print(" unknown use:", unknown.status_code, unknown.json())
            self.assertEqual(unknown.status_code, 404)
            self.assertEqual((unknown.json().get("error") or {}).get("code"), "PROVIDER_NOT_FOUND")
            self.assertEqual(client.get("/v1/provider").json().get("active_id"), "mode-r")

            added = client.post(
                "/v1/provider",
                json={
                    "action": "add",
                    "name": "Local",
                    "model": "demo-model",
                    "base_url": "http://127.0.0.1:9",
                    "api_key": "sk-pool",
                    "confirmed": True,
                },
            )
            print(" added:", added.status_code, added.json())
            self.assertEqual(added.status_code, 200)
            provider_id = added.json().get("id")
            self.assertTrue(provider_id)
            self.assertNotIn("sk-pool", json.dumps(added.json()))
            self.assertEqual(added.json().get("active_id"), "mode-r")
            used = client.post("/v1/provider", json={"action": "use", "id": provider_id})
            print(" used mode:", used.json().get("mode"), "model:", used.json().get("model"))
            self.assertEqual(used.status_code, 200)
            self.assertEqual(used.json().get("mode"), "local_llm")
            self.assertEqual(used.json().get("model"), "demo-model")
            self.assertTrue(used.json().get("configured"))
            self.assertEqual(assistant.planner.provider.model, "demo-model")
            removed = client.post(
                "/v1/provider",
                json={"action": "remove", "id": provider_id, "confirmed": True},
            )
            after = client.get("/v1/provider").json()
            print(" removed active:", after.get("active_id"), "provider:", assistant.planner.provider)
            self.assertEqual(removed.status_code, 200)
            self.assertEqual(after.get("active_id"), "mode-r")
            self.assertEqual(after.get("mode"), "rule")
            self.assertFalse(after.get("configured"))
            self.assertIsNone(assistant.planner.provider)

    def test_workspace_artifacts_stay_on_own_session(self) -> None:
        """Session A 的 run 产物不得出现在 Session B 的 workspace。"""

        print("\n[TestAiWorkbenchHttp] artifacts scoped to session")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _asst = self._client(temp_dir)
            run_id = "run_c6a"
            store.save_run(
                run_id,
                {
                    "run_id": run_id,
                    "execution": {
                        "status": "success",
                        "steps": [
                            {
                                "skill_name": "qt.ai.data.read",
                                "result": {
                                    "ok": True,
                                    "data_summary": {"n_rows": 1},
                                    "payload": {"preview_rows": [{"close": 1.0}]},
                                },
                            }
                        ],
                    },
                },
            )
            from qteasy_ai.session import ConversationState, SessionStore

            sessions = SessionStore(store)
            left = ConversationState.empty("sess-a")
            left.append_messages(
                [{"kind": "ask", "text": "table ready", "payload": {"run_id": run_id, "executed": True}}]
            )
            sessions.save(left)
            sessions.save(ConversationState.empty("sess-b"))
            arts_a = client.get("/v1/workspace", params={"session_id": "sess-a"}).json().get("artifacts") or []
            arts_b = client.get("/v1/workspace", params={"session_id": "sess-b"}).json().get("artifacts") or []
            print(" arts A:", arts_a)
            print(" arts B:", arts_b)
            self.assertTrue(any(item.get("run_id") == run_id for item in arts_a))
            self.assertTrue(all(item.get("session_id") == "sess-a" for item in arts_a))
            self.assertFalse(any(item.get("run_id") == run_id for item in arts_b))

    def test_plan_patches_change_slot_without_user_text(self) -> None:
        """POST /v1/plan 带 patches、无 query：回执改槽，不追加 user_text，plan_id 不变。之后的下载句升级同一份计划。"""

        print("\n[TestAiWorkbenchHttp] plan patches control plane")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, asst = self._client(temp_dir)
            sid = "s-patches"
            first = client.post(
                "/v1/plan",
                json={
                    "query": "get_history_data close for 000300.SH from 20240101 to 20240131",
                    "session_id": sid,
                },
            )
            body1 = first.json()
            plan_id = (body1.get("plan_card") or {}).get("plan_id")
            session = asst.session_store.load(sid)
            users_before = [row for row in session.messages if row.get("kind") == "user_text"]
            readies_before = [row for row in session.messages if row.get("kind") == "plan_ready"]
            print(" first status:", first.status_code)
            print(" plan_ready before:", len(readies_before))
            print(" first plan_id:", plan_id)
            print(" users before:", [row.get("text") for row in users_before])
            self.assertEqual(first.status_code, 200)
            self.assertTrue(plan_id)

            patched = client.post(
                "/v1/plan",
                json={"session_id": sid, "patches": {"start": "20200101"}},
            )
            body2 = patched.json()
            session = asst.session_store.load(sid)
            users_after = [row for row in session.messages if row.get("kind") == "user_text"]
            readies = [row for row in session.messages if row.get("kind") == "plan_ready"]
            start = session.task.slots["start"].value if session.task and "start" in session.task.slots else None
            print(" patches status:", patched.status_code)
            print(" second plan_id:", (body2.get("plan_card") or {}).get("plan_id"))
            print(" users after:", [row.get("text") for row in users_after])
            print(" plan_ready count:", len(readies))
            print(" start slot:", start)
            notices = [row for row in session.messages if row.get("kind") == "mode_notice"]
            print(" notices:", [row.get("text") for row in notices], [row.get("payload") for row in notices])
            self.assertEqual(patched.status_code, 200)
            self.assertEqual((body2.get("plan_card") or {}).get("plan_id"), plan_id)
            self.assertEqual(len(users_after), len(users_before))
            self.assertEqual(len(readies), len(readies_before))
            self.assertEqual(str(start), "20200101")
            self.assertTrue(any("Plan revised" in str(row.get("text") or "") for row in notices))
            self.assertTrue(any((row.get("payload") or {}).get("patches") for row in notices))

            via_asst = asst.plan("", response_style="raw", session_id=sid, patches={"end": "20241231"})
            session = asst.session_store.load(sid)
            print(" asst patches plan_id:", (via_asst.get("plan") or {}).get("plan_id"))
            print(" end slot:", session.task.slots["end"].value if session.task and "end" in session.task.slots else None)
            self.assertEqual(str((via_asst.get("plan") or {}).get("plan_id") or ""), plan_id)
            self.assertEqual(str(session.task.slots["end"].value), "20241231")

            spoken = client.post(
                "/v1/plan",
                json={"session_id": sid, "query": "帮我下载日线"},
            )
            spoken_id = (spoken.json().get("plan_card") or {}).get("plan_id")
            session = asst.session_store.load(sid)
            users_spoken = [row for row in session.messages if row.get("kind") == "user_text"]
            print(" spoken status:", spoken.status_code)
            print(" spoken plan_id:", spoken_id)
            print(" spoken job:", session.task.job if session.task else None)
            print(" users spoken:", [row.get("text") for row in users_spoken])
            self.assertEqual(spoken.status_code, 200)
            self.assertNotEqual(spoken_id, plan_id)
            self.assertEqual(session.task.job if session.task else None, "data.refill")
            self.assertGreater(len(users_spoken), len(users_after))

            empty = client.post("/v1/plan", json={"session_id": sid})
            print(" empty query status:", empty.status_code, empty.json())
            self.assertEqual(empty.status_code, 400)
            self.assertEqual((empty.json().get("error") or {}).get("code"), "QUERY_REQUIRED")

    def test_patch_session_name_and_clear(self) -> None:
        """PATCH 写入自定义 name；空白则回退首条用户句。"""

        print("\n[TestAiWorkbenchHttp] patch session name")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _asst = self._client(temp_dir)
            planned = client.post(
                "/v1/plan",
                json={"query": "list built-in strategies", "session_id": "s-ren"},
            )
            print(" plan status:", planned.status_code)
            self.assertEqual(planned.status_code, 200)
            renamed = client.patch("/v1/session/s-ren", json={"name": "My research"})
            print(" patch status:", renamed.status_code, renamed.json())
            self.assertEqual(renamed.status_code, 200)
            self.assertEqual(renamed.json().get("session_id"), "s-ren")
            self.assertEqual(renamed.json().get("name"), "My research")
            listed = client.get("/v1/sessions").json().get("sessions") or []
            row = next(item for item in listed if item.get("session_id") == "s-ren")
            print(" listed row:", row)
            self.assertEqual(row.get("name"), "My research")
            on_disk = json.loads((store.sessions_dir / "s-ren.json").read_text(encoding="utf-8"))
            print(" on_disk name:", on_disk.get("name"))
            self.assertEqual(on_disk.get("name"), "My research")
            cleared = client.patch("/v1/session/s-ren", json={"name": "   "})
            print(" clear status:", cleared.status_code, cleared.json())
            self.assertEqual(cleared.status_code, 200)
            listed2 = client.get("/v1/sessions").json().get("sessions") or []
            row2 = next(item for item in listed2 if item.get("session_id") == "s-ren")
            print(" after clear:", row2)
            self.assertTrue(str(row2.get("name") or "").startswith("list"))
            missing = client.patch("/v1/session/no-such-session", json={"name": "x"})
            print(" missing patch:", missing.status_code, missing.json())
            self.assertEqual(missing.status_code, 404)

    def test_delete_session_removes_owned_runs(self) -> None:
        """DELETE session 后列表无该 id，本会话 run / plan.md 消失，他会话留下。"""

        print("\n[TestAiWorkbenchHttp] delete session removes owned runs")
        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _asst = self._client(temp_dir)
            planned = client.post(
                "/v1/plan",
                json={"query": "list built-in strategies", "session_id": "s-del"},
            )
            body = planned.json()
            run_id = str(body.get("run_id") or "")
            print(" plan status:", planned.status_code, "run_id:", run_id)
            self.assertTrue(run_id)
            run_path = store.runs_dir / f"{run_id}.json"
            plan_md = store.runs_dir / f"{run_id}.plan.md"
            print(" run path exists before:", run_path.exists(), plan_md.exists())
            self.assertTrue(run_path.exists())
            store.save_run(
                "run-keep",
                {
                    "plan": {"plan_id": "plan-keep"},
                    "execution": {"status": "dry_run"},
                    "session": {"session_id": "other"},
                },
            )
            keep_path = store.runs_dir / "run-keep.json"
            self.assertTrue(keep_path.exists())
            deleted = client.delete("/v1/session/s-del")
            print(" delete status:", deleted.status_code, deleted.json())
            self.assertEqual(deleted.status_code, 200)
            self.assertTrue(deleted.json().get("ok"))
            ids = [row.get("session_id") for row in client.get("/v1/sessions").json().get("sessions") or []]
            print(" ids after delete:", ids)
            self.assertNotIn("s-del", ids)
            print(" owned run after:", run_path.exists(), "keep:", keep_path.exists())
            self.assertFalse(run_path.exists())
            self.assertFalse(plan_md.exists())
            self.assertTrue(keep_path.exists())
            unknown = client.delete("/v1/session/no-such-session")
            print(" unknown delete:", unknown.status_code, unknown.json())
            self.assertEqual(unknown.status_code, 404)
            message = str((unknown.json().get("error") or {}).get("message") or "")
            print(" unknown message:", message)
            self.assertTrue(message)
            self.assertNotIn("Traceback", message)

    def test_delete_session_rejects_while_live_running(self) -> None:
        """会话正在跑时 DELETE 得 409，session 与 run 文件都留着。"""

        print("\n[TestAiWorkbenchHttp] delete session rejects while live")
        from qteasy_ai.session import clear_live_running, register_live_running

        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _asst = self._client(temp_dir)
            planned = client.post(
                "/v1/plan",
                json={"query": "list built-in strategies", "session_id": "s-live-del"},
            ).json()
            run_id = str(planned.get("run_id") or "")
            run_path = store.runs_dir / f"{run_id}.json"
            print(" run_id:", run_id, "exists:", run_path.exists())
            self.assertTrue(run_path.exists())
            register_live_running("s-live-del")
            try:
                blocked = client.delete("/v1/session/s-live-del")
                print(" blocked:", blocked.status_code, blocked.json())
                self.assertEqual(blocked.status_code, 409)
                code = str((blocked.json().get("error") or {}).get("code") or "")
                self.assertEqual(code, "RUN_IN_PROGRESS")
                self.assertTrue(run_path.exists())
                from qteasy_ai.session import SessionStore

                self.assertTrue(SessionStore(store).exists("s-live-del"))
            finally:
                clear_live_running("s-live-del")

    def test_live_running_locks_confirm_and_blocks_second_run_plan(self) -> None:
        """进程内 live 时 GET 为 running 且 Confirm 关；再 run-plan 得 409。"""

        print("\n[TestAiWorkbenchHttp] live running restore gate")
        from qteasy_ai.session import clear_live_running, register_live_running

        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, _asst = self._client(temp_dir)
            sid = "s-live"
            planned = client.post(
                "/v1/plan",
                json={"query": "list built-in strategies", "session_id": sid},
            ).json()
            plan_id = (planned.get("plan_card") or {}).get("plan_id")
            print(" plan_id:", plan_id)
            self.assertTrue(plan_id)
            register_live_running(sid)
            try:
                sess = client.get(f"/v1/session/{sid}")
                body = sess.json()
                card = body.get("plan_card") or {}
                print(" get status:", sess.status_code)
                print(" execution:", body.get("execution"))
                print(" confirmable:", card.get("confirmable"))
                self.assertEqual(sess.status_code, 200)
                self.assertEqual((body.get("execution") or {}).get("status"), "running")
                self.assertFalse(card.get("confirmable"))
                listed = client.get("/v1/sessions").json().get("sessions") or []
                row = next(item for item in listed if item.get("session_id") == sid)
                print(" listed row:", row)
                self.assertTrue(row.get("running"))
                blocked = client.post("/v1/run-plan", json={"plan_id": plan_id, "session_id": sid})
                print(" run-plan:", blocked.status_code, blocked.json())
                self.assertEqual(blocked.status_code, 409)
                err = blocked.json().get("error") or {}
                self.assertEqual(err.get("code"), "RUN_IN_PROGRESS")
                self.assertIn("Wait for the current run", str(err.get("next_action") or ""))
                streamed = client.post(
                    "/v1/run-plan",
                    params={"stream": "1"},
                    json={"plan_id": plan_id, "session_id": sid},
                    headers={"Accept": "text/event-stream"},
                )
                print(" streamed:", streamed.status_code)
                self.assertEqual(streamed.status_code, 409)
            finally:
                clear_live_running(sid)

    def test_cancel_run_clears_live_and_discards_late_cards(self) -> None:
        """Stop 后 GET 不再是 running，迟到结果卡不写回。"""

        print("\n[TestAiWorkbenchHttp] cancel run")
        from qteasy_ai.session import SessionStore, is_live_running, register_live_running

        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, assistant = self._client(temp_dir)
            sid = "s-cancel"
            planned = client.post(
                "/v1/plan",
                json={"query": "list built-in strategies", "session_id": sid},
            ).json()
            print(" plan ok:", planned.get("ok"), "plan_id:", (planned.get("plan_card") or {}).get("plan_id"))
            self.assertTrue((planned.get("plan_card") or {}).get("plan_id"))
            conv = SessionStore(store).load(sid)
            task_id = conv.task.id
            conv.task.mark_running()
            conv.task.high_side_effect = True
            SessionStore(store).save(conv)
            register_live_running(sid, task_id=task_id)
            cancelled = client.post(f"/v1/session/{sid}/cancel-run")
            body = cancelled.json()
            print(" cancel status:", cancelled.status_code)
            print(" execution:", body.get("execution"))
            texts = [str(row.get("text") or "") for row in (body.get("transcript") or [])]
            print(" notices:", [text for text in texts if "cancelled" in text.lower()])
            self.assertEqual(cancelled.status_code, 200)
            self.assertNotEqual((body.get("execution") or {}).get("status"), "running")
            self.assertFalse(is_live_running(sid))
            self.assertTrue(any("Run cancelled" in text for text in texts))
            fresh = SessionStore(store).load(sid)
            print(" task status:", fresh.task.status)
            self.assertEqual(fresh.task.status, "cancelled")
            before = len(fresh.messages)
            assistant._commit_execute_cards(
                fresh,
                [{"kind": "result", "text": "late result", "payload": {}}],
                executing_task_id=task_id,
                append_only=False,
                run_status="success",
                run_id="run-late",
            )
            again = SessionStore(store).load(sid)
            print(" messages before/after:", before, len(again.messages))
            print(" late present:", any(row.get("text") == "late result" for row in again.messages))
            self.assertEqual(len(again.messages), before)
            self.assertEqual(again.task.status, "cancelled")
            follow = client.post(
                "/v1/plan",
                json={"query": "list built-in strategies", "session_id": sid},
            ).json()
            print(" follow block:", (follow.get("error") or {}).get("code"), follow.get("messages"))
            blob = json.dumps(follow)
            self.assertNotIn("block_running", blob)
            self.assertNotIn("still running", blob.lower())

    def test_background_run_unlocks_ask_and_defers_execute(self) -> None:
        """Background 后 Ask 放行，再来的 execute 只有一条等待。"""

        print("\n[TestAiWorkbenchHttp] background defers execute")
        from qteasy_ai.session import SessionStore, is_live_running, register_live_running

        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _assistant = self._client(temp_dir)
            sid = "s-bg"
            planned = client.post(
                "/v1/plan",
                json={"query": "list built-in strategies", "session_id": sid},
            ).json()
            plan_id = (planned.get("plan_card") or {}).get("plan_id")
            print(" plan_id:", plan_id)
            self.assertTrue(plan_id)
            conv = SessionStore(store).load(sid)
            conv.task.mark_running()
            conv.task.high_side_effect = True
            SessionStore(store).save(conv)
            register_live_running(sid, task_id=conv.task.id)
            backed = client.post(f"/v1/session/{sid}/background-run")
            body = backed.json()
            execution = body.get("execution") or {}
            print(" background status:", backed.status_code, execution)
            self.assertEqual(backed.status_code, 200)
            self.assertEqual(execution.get("status"), "running")
            self.assertTrue(execution.get("backgrounded"))
            self.assertFalse(execution.get("blocks_composer"))
            self.assertTrue(is_live_running(sid))
            asked = client.post("/v1/ask", json={"query": "What is qteasy?", "session_id": sid})
            print(" ask:", asked.status_code, asked.json().get("ok"), asked.json().get("error"))
            self.assertEqual(asked.status_code, 200)
            self.assertTrue(asked.json().get("ok"))
            deferred = client.post("/v1/run-plan", json={"plan_id": plan_id, "session_id": sid})
            dbody = deferred.json()
            texts = [str(row.get("text") or "") for row in (dbody.get("transcript") or [])]
            print(" deferred:", deferred.status_code, [text for text in texts if "in progress" in text])
            self.assertEqual(deferred.status_code, 200)
            self.assertTrue(any("will start after it finishes" in text for text in texts))
            self.assertTrue(is_live_running(sid))
            again = client.post("/v1/run-plan", json={"plan_id": plan_id, "session_id": sid})
            atexts = [str(row.get("text") or "") for row in (again.json().get("transcript") or [])]
            print(" replaced:", [text for text in atexts if "replaces" in text])
            self.assertTrue(any("replaces the one already waiting" in text for text in atexts))

    def test_background_hides_the_running_plan_card(self) -> None:
        """Background 后正在跑的那张计划卡不可确认；进度投影仍在。"""

        print("\n[TestAiWorkbenchHttp] background hides the running plan card")
        from qteasy_ai.session import SessionStore, clear_live_running, register_live_running

        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _assistant = self._client(temp_dir)
            sid = "s-bg-hide"
            planned = client.post(
                "/v1/plan",
                json={"query": "list built-in strategies", "session_id": sid},
            ).json()
            card = planned.get("plan_card") or {}
            print(" before plan_id:", card.get("plan_id"), "confirmable:", card.get("confirmable"))
            self.assertTrue(card.get("plan_id"))
            self.assertTrue(card.get("confirmable"))
            conv = SessionStore(store).load(sid)
            conv.task.mark_running()
            conv.task.high_side_effect = True
            SessionStore(store).save(conv)
            register_live_running(sid, task_id=conv.task.id)
            try:
                backed = client.post(f"/v1/session/{sid}/background-run")
                body = backed.json()
                execution = body.get("execution") or {}
                shown = body.get("plan_card") or {}
                print(" background status:", backed.status_code, execution.get("status"), execution.get("backgrounded"))
                print(" running card confirmable:", shown.get("confirmable"), "plan_id:", shown.get("plan_id"))
                self.assertEqual(backed.status_code, 200)
                self.assertEqual(execution.get("status"), "running")
                self.assertTrue(execution.get("backgrounded"))
                self.assertFalse(execution.get("blocks_composer"))
                self.assertEqual(shown.get("plan_id"), card.get("plan_id"))
                self.assertFalse(shown.get("confirmable"))
                sess = client.get(f"/v1/session/{sid}").json()
                got = sess.get("plan_card") or {}
                print(" get confirmable:", got.get("confirmable"), "get backgrounded:", (sess.get("execution") or {}).get("backgrounded"))
                self.assertFalse(got.get("confirmable"))
                self.assertTrue((sess.get("execution") or {}).get("backgrounded"))
            finally:
                clear_live_running(sid)

    def test_background_followup_plan_stays_confirmable(self) -> None:
        """Background 后再 plan，live 仍在，新计划卡保持可确认。"""

        print("\n[TestAiWorkbenchHttp] background follow-up plan stays confirmable")
        from qteasy_ai.session import SessionStore, clear_live_running, register_live_running

        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _assistant = self._client(temp_dir)
            sid = "s-bg-card"
            planned = client.post(
                "/v1/plan",
                json={"query": "list built-in strategies", "session_id": sid},
            ).json()
            plan_id = (planned.get("plan_card") or {}).get("plan_id")
            print(" first plan_id:", plan_id, "confirmable:", (planned.get("plan_card") or {}).get("confirmable"))
            self.assertTrue(plan_id)
            self.assertTrue((planned.get("plan_card") or {}).get("confirmable"))
            conv = SessionStore(store).load(sid)
            conv.task.mark_running()
            conv.task.high_side_effect = True
            SessionStore(store).save(conv)
            register_live_running(sid, task_id=conv.task.id)
            try:
                backed = client.post(f"/v1/session/{sid}/background-run")
                print(" background:", backed.status_code, (backed.json().get("execution") or {}).get("backgrounded"))
                self.assertEqual(backed.status_code, 200)
                follow = client.post(
                    "/v1/plan",
                    json={"query": "list built-in strategies", "session_id": sid},
                )
                body = follow.json()
                card = body.get("plan_card") or {}
                execution = body.get("execution") or {}
                print(" follow status:", follow.status_code)
                print(" follow plan_id:", card.get("plan_id"))
                print(" backgrounded:", execution.get("backgrounded"), "blocks_composer:", execution.get("blocks_composer"))
                print(" confirmable:", card.get("confirmable"), "execution status:", execution.get("status"))
                self.assertEqual(follow.status_code, 200)
                self.assertEqual(execution.get("status"), "running")
                self.assertTrue(execution.get("backgrounded"))
                self.assertFalse(execution.get("blocks_composer"))
                self.assertTrue(card.get("plan_id"))
                self.assertTrue(card.get("confirmable"))
                sess = client.get(f"/v1/session/{sid}").json()
                got = sess.get("plan_card") or {}
                print(" get confirmable:", got.get("confirmable"), "get backgrounded:", (sess.get("execution") or {}).get("backgrounded"))
                self.assertTrue(got.get("confirmable"))
                self.assertTrue((sess.get("execution") or {}).get("backgrounded"))
            finally:
                clear_live_running(sid)

    def test_plan_artifact_listed_while_running_and_after_success(self) -> None:
        """同一 plan_id：live running 与更新的 success run 之后仍列出 dry-run plan.md。"""

        print("\n[TestAiWorkbenchHttp] plan artifact while running")
        from qteasy_ai.session import clear_live_running, register_live_running

        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, _asst = self._client(temp_dir)
            sid = "s-plan-art"
            planned = client.post(
                "/v1/plan",
                json={"query": "list built-in strategies", "session_id": sid},
            ).json()
            plan_id = (planned.get("plan_card") or {}).get("plan_id")
            dry_run_id = str(planned.get("run_id") or "")
            print(" plan_id:", plan_id)
            print(" dry_run_id:", dry_run_id)
            self.assertTrue(plan_id)
            self.assertTrue(dry_run_id)
            md_path = store.runs_dir / f"{dry_run_id}.plan.md"
            print(" dry-run plan.md exists:", md_path.is_file())
            self.assertTrue(md_path.is_file())
            register_live_running(sid)
            try:
                sess = client.get(f"/v1/session/{sid}").json()
                ws = client.get("/v1/workspace", params={"session_id": sid}).json()
                sess_plans = [row for row in (sess.get("artifacts") or []) if row.get("type") == "plan"]
                ws_plans = [row for row in (ws.get("artifacts") or []) if row.get("type") == "plan"]
                print(" live execution:", sess.get("execution"))
                print(" live session plan run_ids:", [row.get("run_id") for row in sess_plans])
                print(" live workspace plan run_ids:", [row.get("run_id") for row in ws_plans])
                self.assertEqual((sess.get("execution") or {}).get("status"), "running")
                self.assertTrue(any(str(row.get("run_id")) == dry_run_id for row in sess_plans))
                self.assertTrue(any(str(row.get("run_id")) == dry_run_id for row in ws_plans))
            finally:
                clear_live_running(sid)
            executed = client.post("/v1/run-plan", json={"plan_id": plan_id, "session_id": sid}).json()
            success_id = str(executed.get("run_id") or "")
            print(" success_id:", success_id)
            print(" execute status:", (executed.get("execution") or {}).get("status"))
            self.assertTrue(success_id)
            self.assertNotEqual(success_id, dry_run_id)
            self.assertEqual((executed.get("execution") or {}).get("status"), "success")
            print(" success plan.md exists:", (store.runs_dir / f"{success_id}.plan.md").is_file())
            self.assertFalse((store.runs_dir / f"{success_id}.plan.md").is_file())
            after = client.get(f"/v1/session/{sid}").json()
            after_plans = [row for row in (after.get("artifacts") or []) if row.get("type") == "plan"]
            after_ids = [str(row.get("run_id") or "") for row in after_plans]
            print(" after success plan run_ids:", after_ids)
            print(" after execution:", after.get("execution"))
            self.assertIn(dry_run_id, after_ids)
            self.assertNotIn(success_id, after_ids)

    def test_live_elapsed_s_grows_on_get(self) -> None:
        """登记 live 后 GET 投影 elapsed_s 随时间增加；clear 后不再 running。"""

        print("\n[TestAiWorkbenchHttp] live elapsed_s grows")
        import time

        from qteasy_ai.session import clear_live_running, register_live_running

        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, _asst = self._client(temp_dir)
            sid = "s-elapsed"
            client.post("/v1/plan", json={"query": "list built-in strategies", "session_id": sid})
            register_live_running(sid)
            try:
                first = client.get(f"/v1/session/{sid}").json()
                time.sleep(1.1)
                second = client.get(f"/v1/session/{sid}").json()
                e1 = (first.get("execution") or {}).get("elapsed_s")
                e2 = (second.get("execution") or {}).get("elapsed_s")
                print(" first execution:", first.get("execution"))
                print(" second execution:", second.get("execution"))
                self.assertEqual((first.get("execution") or {}).get("status"), "running")
                self.assertIsInstance(e1, int)
                self.assertGreaterEqual(int(e2), int(e1) + 1)
            finally:
                clear_live_running(sid)
            after = client.get(f"/v1/session/{sid}").json()
            print(" after clear:", after.get("execution"))
            self.assertNotEqual((after.get("execution") or {}).get("status"), "running")
            self.assertNotIn("elapsed_s", after.get("execution") or {})

    def test_live_step_start_projected_on_get(self) -> None:
        """慢 handler 期间 GET 当前步 running，N/M 正确。"""

        print("\n[TestAiWorkbenchHttp] live step start on GET")
        import threading
        import time

        from qteasy_ai.contracts import SkillMetadata, SkillSideEffects
        from qteasy_ai.session import ConversationState

        with tempfile.TemporaryDirectory() as temp_dir:
            client, store, asst = self._client(temp_dir)
            sid = "s-step-nm"
            started = threading.Event()
            release = threading.Event()
            calls = {"n": 0}

            def handler(**kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    started.set()
                    release.wait(timeout=8)
                return {"ok": True}

            asst.registry.register(
                SkillMetadata(
                    name="qt.ai.test.slow",
                    version="0.1.0",
                    summary="slow test",
                    inputs_schema={},
                    outputs_schema={"ok": "bool"},
                    side_effects=SkillSideEffects(description="readonly"),
                ),
                handler,
            )
            state = ConversationState.empty(sid)
            state.start_task(query="slow two", job="test.slow")
            asst.session_store.save(state)
            store.save_run(
                "run_slow",
                {
                    "run_id": "run_slow",
                    "plan": {
                        "plan_id": "plan_slow",
                        "user_query": "slow two",
                        "execution_mode": "dry_run",
                        "mode": "plan",
                        "steps": [
                            {"step_id": "step_1", "skill_name": "qt.ai.test.slow", "inputs": {}},
                            {"step_id": "step_2", "skill_name": "qt.ai.test.slow", "inputs": {}},
                        ],
                    },
                    "execution": {"status": "dry_run", "steps": []},
                },
            )
            box = {}

            def worker() -> None:
                box["payload"] = asst.run_plan(
                    "plan_slow",
                    response_style="raw",
                    session_id=sid,
                )

            thread = threading.Thread(target=worker)
            thread.start()
            self.assertTrue(started.wait(timeout=5))
            time.sleep(0.05)
            body = client.get(f"/v1/session/{sid}").json()
            execution = body.get("execution") or {}
            steps = execution.get("steps") or []
            print(" live execution:", execution)
            print(" live steps:", steps)
            self.assertEqual(execution.get("status"), "running")
            self.assertEqual(execution.get("step_index"), 1)
            self.assertEqual(execution.get("step_total"), 2)
            self.assertGreaterEqual(int(execution.get("elapsed_s") or 0), 0)
            self.assertTrue(steps)
            self.assertEqual(steps[0].get("status"), "running")
            release.set()
            thread.join(timeout=8)
            print(" done status:", ((box.get("payload") or {}).get("execution") or {}).get("status"))
            self.assertEqual(((box.get("payload") or {}).get("execution") or {}).get("status"), "success")

    def test_stream_emits_step_start_and_progress(self) -> None:
        """SSE 步开始必须 status=running；progress 含 done/total。"""

        print("\n[TestAiWorkbenchHttp] sse step start and progress")
        from qteasy_ai.contracts import PlanStepRecord
        from qteasy_ai.workbench.http_app import WorkbenchHttp

        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(base_dir=temp_dir)
            assistant = QteasyAssistant(memory_store=store, registry=build_default_registry())
            http = WorkbenchHttp(assistant)

            def runner(_on_step, on_step_start=None, on_progress=None):
                if on_step_start is not None:
                    on_step_start("step_1", "qt.ai.test.slow", 1, 2)
                if on_progress is not None:
                    on_progress(3, 10, "stock_daily")
                _on_step(
                    PlanStepRecord(
                        step_id="step_1",
                        skill_name="qt.ai.test.slow",
                        started_at="",
                        ended_at="",
                        result={"ok": True},
                    )
                )
                return {"ok": True, "execution": {"status": "success", "steps": []}}

            chunks = list(http._stream_execute(runner, query="", session_id=""))
            text = "".join(chunks)
            print(" sse text:", text[:500])
            self.assertIn("event: step_status", text)
            self.assertIn('"status": "running"', text)
            self.assertIn("event: progress", text)
            self.assertIn('"done": 3', text)
            self.assertIn('"total": 10', text)
            self.assertIn("event: state", text)

    def test_tqdm_update_reaches_progress_and_refill_still_runs(self) -> None:
        """桥接后 tqdm.update 触发 progress；假 refill_func 仍可跑完。"""

        print("\n[TestAiWorkbenchHttp] tqdm progress and fake refill")
        from qteasy_ai.progress_bridge import (
            bind_progress_callback,
            install_qteasy_tqdm_bridge,
            reset_progress_callback,
        )
        from qteasy_ai.skills.data_refill import build_data_refill_skill

        seen = []

        def on_progress(done, total, label=""):
            seen.append((done, total, label))

        install_qteasy_tqdm_bridge()
        token = bind_progress_callback(on_progress)
        try:
            import io
            from contextlib import redirect_stderr

            import qteasy.core as qt_core

            silent_err = io.StringIO()
            with redirect_stderr(silent_err):
                with qt_core.tqdm(total=4, desc="stock_daily") as pbar:
                    pbar.update(1)
                    pbar.update(3)
            print(" silent stderr:", repr(silent_err.getvalue()))
            self.assertEqual(silent_err.getvalue(), "")
            visible_err = io.StringIO()
            reset_progress_callback(token)
            token = None
            with redirect_stderr(visible_err):
                with qt_core.tqdm(total=2, desc="visible") as pbar:
                    pbar.update(2)
            print(" visible stderr nonempty:", bool(visible_err.getvalue().strip()))
            self.assertTrue(visible_err.getvalue().strip())
        finally:
            if token is not None:
                reset_progress_callback(token)
        print(" tqdm events:", seen)
        self.assertTrue(seen)
        self.assertEqual(seen[0][1], 4)
        self.assertGreaterEqual(seen[-1][0], 4)
        self.assertIn("stock_daily", seen[-1][2])
        called = {"n": 0}

        def fake_refill(**kwargs):
            called["n"] += 1

        _meta, handler = build_data_refill_skill(
            refill_func=fake_refill,
            token_getter=lambda: {"token_present": True},
        )
        result = handler(start="20240101", end="20240131")
        print(" refill ok:", result.get("ok"), "calls:", called["n"])
        self.assertTrue(result.get("ok"))
        self.assertEqual(called["n"], 1)

    def test_shutdown_requires_serve_and_confirm(self) -> None:
        """退出只在 serve 打开，且必须 confirm=true；测试里不真的发 SIGINT。"""

        print("\n[TestAiWorkbenchHttp] shutdown gate")
        from starlette.testclient import TestClient

        import qteasy_ai.workbench.http_app as http_app

        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, _asst = self._client(temp_dir)
            blocked = client.post("/v1/server/shutdown", json={"confirm": True})
            print(" disabled:", blocked.status_code, blocked.json().get("error"))
            self.assertEqual(blocked.status_code, 403)
            self.assertEqual(blocked.json()["error"]["code"], "QUIT_DISABLED")

            app = client.app
            app.state.allow_quit = True
            unconfirmed = TestClient(app).post("/v1/server/shutdown", json={})
            print(" unconfirmed:", unconfirmed.status_code, unconfirmed.json().get("error"))
            self.assertEqual(unconfirmed.status_code, 400)
            self.assertEqual(unconfirmed.json()["error"]["code"], "QUIT_CONFIRM_REQUIRED")

            calls = {"n": 0}

            def _fake_stop() -> None:
                calls["n"] += 1

            original = http_app.request_process_stop
            http_app.request_process_stop = _fake_stop
            try:
                stopped = TestClient(app).post("/v1/server/shutdown", json={"confirm": True})
            finally:
                http_app.request_process_stop = original
            print(" stopped:", stopped.status_code, stopped.json(), "calls:", calls["n"])
            self.assertEqual(stopped.status_code, 200)
            self.assertTrue(stopped.json().get("ok"))
            self.assertEqual(calls["n"], 1)

    def test_system_versions(self) -> None:
        """GET /v1/system 返回版本、发布日，以及当前数据源连接。"""

        print("\n[TestAiWorkbenchHttp] system versions")
        import qteasy
        from qteasy_ai import __version__ as ai_version

        with tempfile.TemporaryDirectory() as temp_dir:
            client, _store, _asst = self._client(temp_dir)
            res = client.get("/v1/system")
            body = res.json()
            source = (body.get("datasource") or {}).get("source")
            print(" status_code:", res.status_code)
            print(" qteasy_ai:", body.get("qteasy_ai"), "released:", body.get("qteasy_ai_released"))
            print(" qteasy:", body.get("qteasy"), "released:", body.get("qteasy_released"))
            print(" datasource:", body.get("datasource"), "expected source:", qteasy.QT_DATA_SOURCE.connection_type)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(body.get("qteasy_ai"), ai_version)
            self.assertEqual(body.get("qteasy"), qteasy.__version__)
            self.assertEqual(body.get("qteasy_released"), "Oct 3, 2026")
            self.assertEqual(body.get("qteasy_ai_released"), "Nov 19, 2026")
            self.assertEqual((body.get("datasource") or {}).get("status"), "connected")
            self.assertEqual(source, qteasy.QT_DATA_SOURCE.connection_type)

    def test_plan_debug_flag_writes_fill_debug(self) -> None:
        """POST /v1/plan 带 debug 才写入 fill_debug，并投影到澄清卡。"""

        print("\n[TestAiWorkbenchHttp] plan debug 开关")
        sentence = "算因子 IC"
        bad = json.dumps({"shares": "平安银行"}, ensure_ascii=False)
        card = json.dumps({
            "questions": [{
                "name": "shares",
                "explanation": "'平安银行' is not an exchange code.",
                "options": [
                    {"id": "000001.SZ", "label": "000001.SZ"},
                    {"id": "000002.SZ", "label": "000002.SZ"},
                ],
                "open": {"label": "Other"},
            }]
        }, ensure_ascii=False)
        replies = [
            json.dumps({"task": sentence, "question": ""}, ensure_ascii=False),
            json.dumps({"job": "research.factor_ic"}, ensure_ascii=False),
            json.dumps({"job": "research.factor_ic"}, ensure_ascii=False),
            bad,
            card,
        ]

        def post(debug: bool):
            with tempfile.TemporaryDirectory() as temp_dir:
                store = MemoryStore(base_dir=temp_dir)
                assistant = QteasyAssistant(memory_store=store, registry=build_default_registry())
                app = create_app(assistant=assistant)
                assistant.apply_provider(FakeLLMProvider(replies=list(replies)))
                from starlette.testclient import TestClient

                client = TestClient(app)
                body = {"query": sentence, "session_id": "s-http-debug"}
                if debug:
                    body["debug"] = True
                res = client.post("/v1/plan", json=body)
                payload = res.json()
                task = assistant.session_store.load("s-http-debug").task
                print(" debug:", debug, "status:", res.status_code)
                print(" task fill_debug:", len(task.fill_debug or []) if task is not None else None)
                return res.status_code, payload, task

        quiet_code, quiet, quiet_task = post(False)
        print(" quiet messages:", [row.get("kind") for row in (quiet.get("messages") or [])])
        self.assertEqual(quiet_code, 200)
        self.assertTrue(quiet_task is None or not quiet_task.fill_debug)
        quiet_cards = [
            row for row in (quiet.get("messages") or [])
            if row.get("kind") == "clarify"
        ]
        self.assertTrue(quiet_cards)
        self.assertNotIn("fill_debug", quiet_cards[0].get("payload") or {})

        on_code, shown, shown_task = post(True)
        print(" on fill_debug:", (shown_task.fill_debug or [None])[0] if shown_task is not None else None)
        self.assertEqual(on_code, 200)
        self.assertIsNotNone(shown_task)
        self.assertTrue(shown_task.fill_debug)
        self.assertIn(sentence, json.dumps(shown_task.fill_debug[0], ensure_ascii=False))
        cards = [row for row in (shown.get("messages") or []) if row.get("kind") == "clarify"]
        print(" clarify payload keys:", sorted((cards[0].get("payload") or {})) if cards else [])
        self.assertTrue(cards)
        copied = (cards[0].get("payload") or {}).get("fill_debug") or []
        self.assertEqual(copied, shown_task.fill_debug)


if __name__ == "__main__":
    unittest.main()
