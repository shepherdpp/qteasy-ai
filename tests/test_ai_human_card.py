# coding=utf-8
# ======================================
# File: test_ai_human_card.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-09-11
# Desc:
# Unittest for G.8 human-card kernel / Plan Artifact
# ======================================

import json

from tests.fill_protocol import fill_protocol
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from qteasy_ai.app import QteasyAssistant, _mark_rejected_slot_changes, build_default_registry
from qteasy_ai.planner import Planner
from qteasy_ai.match_notice import render_match_notice
from qteasy_ai.human_card import (
    HUMAN_CARD_KINDS,
    choice_rows,
    clarify_receipt_line,
    format_human_cards,
    infer_effective_kind,
    polish_human_cards,
    project_human_cards,
    revision_notice_text,
    usage_notice_card,
)
from qteasy_ai.slot_graph import date_pending_rows
from qteasy_ai.provider import FakeLLMProvider
from tests.parse_protocol import open_parsed, protocol_reply
from qteasy_ai.memory_store import MemoryStore
from qteasy_ai.session import ConversationState, SessionStore
from qteasy_ai.workbench.human import format_human_from_payload
from qteasy_ai.workbench.mapper import classify_artifacts, map_assistant_payload


class TestAiHumanCardProjector(unittest.TestCase):
    """切片 A：投影器 schema / Mode-R 数字 / 空结果 / error。"""

    def test_plan_ready_projects_json_scalars_without_invented_pct(self) -> None:
        """合成 dry-run：kind=plan_ready 短通知，不含捏造百分比。"""

        print("\n[TestAiHumanCardProjector] plan_ready Mode-R")
        payload = {
            "run_id": "run_demo",
            "plan": {
                "plan_id": "plan_demo",
                "mode": "plan",
                "user_query": "list built-in strategies",
                "planner_trace": {"intent_job": "strategy.meta"},
                "steps": [
                    {
                        "step_id": "step_1",
                        "skill_name": "qt.ai.strategy_meta.list",
                        "inputs": {},
                        "side_effects": {"description": "readonly"},
                    }
                ],
            },
            "execution": {"status": "dry_run", "steps": []},
        }
        cards = project_human_cards(
            payload,
            requested_mode="plan",
            query="list built-in strategies",
            registry=build_default_registry(),
        )
        kinds = [item["kind"] for item in cards]
        ready = next(item for item in cards if item["kind"] == "plan_ready")
        print(" kinds:", kinds)
        print(" plan_ready text:", ready["text"])
        self.assertIn("user_text", kinds)
        self.assertIn("plan_ready", kinds)
        self.assertIn(ready["kind"], HUMAN_CARD_KINDS)
        self.assertIn("Plan ready.", ready["text"])
        self.assertIn("plan_id: plan_demo", ready["text"])
        print(" plan_ready payload:", ready.get("payload"))
        self.assertEqual((ready.get("payload") or {}).get("run_id"), "run_demo")
        self.assertEqual((ready.get("payload") or {}).get("plan_id"), "plan_demo")
        self.assertNotIn("data-open-plan", ready["text"])
        self.assertIn("just discuss", ready["text"])
        self.assertIn("run this plan", ready["text"])
        self.assertNotIn("Job: strategy.meta", ready["text"])
        self.assertNotIn("# ToolPlan", ready["text"])
        self.assertNotIn("+12.3%", ready["text"])
        self.assertNotIn("gold_lock", ready["text"])

    def test_empty_success_result_has_body(self) -> None:
        """ok=True 且空 payload → result 有 no rows 正文。"""

        print("\n[TestAiHumanCardProjector] empty result body")
        payload = {
            "run_id": "run_empty",
            "plan": {
                "plan_id": "plan_empty",
                "planner_trace": {"intent_job": "data.read"},
                "steps": [{"step_id": "s1", "skill_name": "qt.ai.data.read", "inputs": {}}],
            },
            "execution": {
                "status": "success",
                "steps": [
                    {
                        "step_id": "s1",
                        "skill_name": "qt.ai.data.read",
                        "result": {"ok": True, "payload": {}, "metrics": {}, "data_summary": {}},
                    }
                ],
            },
        }
        cards = project_human_cards(payload, requested_mode="run", query="read data")
        result = next(item for item in cards if item["kind"] == "result")
        print(" result text:", result["text"])
        print(" payload executed:", result["payload"].get("executed"))
        self.assertTrue(str(result["text"]).strip())
        self.assertIn("no rows or metrics", result["text"].lower())
        self.assertTrue(result["payload"].get("executed"))

    def test_error_card_has_next_action(self) -> None:
        """错误 → error 卡含 message 与 next_action。"""

        print("\n[TestAiHumanCardProjector] error next_action")
        payload = {
            "error": {
                "code": "PLAN_ID_NOT_FOUND",
                "message": "Reviewed plan not found in runs/: plan_id='plan_x'.",
            }
        }
        cards = project_human_cards(payload, requested_mode="run", query="", include_user_text=False)
        kinds = [item["kind"] for item in cards]
        err = next(item for item in cards if item["kind"] == "error")
        print(" kinds:", kinds)
        print(" error payload:", err["payload"])
        self.assertIn("error", kinds)
        self.assertIn("Reviewed plan not found", err["text"])
        self.assertTrue(str(err["payload"].get("next_action") or "").strip())

    def test_ask_not_found_projects_ask_only_without_error_card(self) -> None:
        """Ask 空库：只投影一条 ask，不追加 kind=error（机器可读 error 仍在 payload）。"""

        print("\n[TestAiHumanCardProjector] Ask NOT_FOUND 单气泡")
        answer = (
            "官方知识库中没有与这个问题匹配的条目。"
            "Ask 不会在空库上编造答案。"
            "若要列出策略、下载数据、回测或优化，请改用 Plan 或 preview。"
        )
        payload = {
            "mode": "ask",
            "ok": False,
            "answer": answer,
            "sources": [],
            "error": {
                "code": "NOT_FOUND",
                "message": "No matching knowledge snippet. Try Plan mode for executable requests.",
            },
        }
        cards = project_human_cards(
            payload,
            requested_mode="ask",
            query="量子泡沫的人生意义",
            include_user_text=False,
        )
        kinds = [item["kind"] for item in cards]
        print(" kinds:", kinds)
        print(" ask text:", next(item for item in cards if item["kind"] == "ask")["text"])
        self.assertEqual(kinds, ["ask"])
        self.assertEqual(cards[0]["text"], answer)
        self.assertEqual((cards[0].get("payload") or {}).get("sources"), [])

    def test_industry_clarify_samples_enter_error_card(self) -> None:
        """行业 0 精确命中：Tushare 说明与样例必须进人读 error 卡正文。"""

        print("\n[TestAiHumanCardProjector] industry clarify samples on error card")
        message = (
            "Industry '制造业' has 0 exact matches in stock_basic. "
            "stock_basic.industry uses Tushare short names, not national GB categories. "
            "Please pick one of the sample industry names."
        )
        samples = ["银行", "电气设备"]
        payload = {
            "run_id": "run_screen",
            "plan": {
                "plan_id": "plan_screen",
                "mode": "plan",
                "user_query": "请搜索过去半年内所有跌幅>20%，且行业属于制造业的股票。",
                "planner_trace": {"intent_job": "research.screen"},
                "steps": [
                    {
                        "step_id": "s1",
                        "skill_name": "qt.ai.research.universe_filter",
                        "inputs": {"industry": "制造业"},
                    }
                ],
            },
            "execution": {
                "status": "failed",
                "steps": [
                    {
                        "step_id": "s1",
                        "skill_name": "qt.ai.research.universe_filter",
                        "result": {
                            "ok": False,
                            "error": {
                                "code": "CLARIFY_REQUIRED",
                                "message": message,
                                "details": {
                                    "missing_info": "industry",
                                    "industry_samples": samples,
                                },
                            },
                        },
                    }
                ],
            },
        }
        cards = project_human_cards(payload, requested_mode="run", query="", include_user_text=False)
        err = next(item for item in cards if item["kind"] == "error")
        human = format_human_cards(cards, payload=payload)
        next_action = str(err["payload"].get("next_action") or "")
        print(" error text:", err["text"])
        print(" next_action:", next_action)
        print(" human:", human)
        self.assertIn("Tushare short names", err["text"])
        self.assertIn("national GB", err["text"])
        self.assertIn("Sample Tushare industry short names:", err["text"])
        self.assertIn("银行", err["text"])
        self.assertIn("电气设备", err["text"])
        self.assertIn("银行", human)
        self.assertIn("电气设备", human)
        self.assertIn("exact", next_action.lower())
        self.assertIn("short name", next_action.lower())
        self.assertNotIn("retry this step", next_action.lower())

    def test_industry_clarify_without_samples_keeps_message(self) -> None:
        """样例为空时不编造名单，保留技能原文。"""

        print("\n[TestAiHumanCardProjector] industry clarify empty samples")
        message = (
            "Industry '制造业' has 0 exact matches in stock_basic. "
            "stock_basic.industry uses Tushare short names, not national GB categories."
        )
        payload = {
            "error": {
                "code": "CLARIFY_REQUIRED",
                "message": message,
                "details": {"missing_info": "industry", "industry_samples": []},
            }
        }
        cards = project_human_cards(payload, requested_mode="run", query="", include_user_text=False)
        err = next(item for item in cards if item["kind"] == "error")
        print(" error text:", err["text"])
        print(" next_action:", err["payload"].get("next_action"))
        self.assertEqual(err["text"], message)
        self.assertNotIn("Sample Tushare industry short names:", err["text"])

    def test_result_uses_json_hit_count_not_invented(self) -> None:
        """metrics.hit_count=3 必须出现在 result 正文。"""

        print("\n[TestAiHumanCardProjector] hit_count from JSON")
        payload = {
            "plan": {
                "plan_id": "plan_ic",
                "planner_trace": {"intent_job": "research.factor_ic"},
                "steps": [{"step_id": "s1", "skill_name": "qt.ai.research.factor_ic_summary", "inputs": {}}],
            },
            "execution": {
                "status": "success",
                "steps": [
                    {
                        "step_id": "s1",
                        "skill_name": "qt.ai.research.factor_ic_summary",
                        "result": {
                            "ok": True,
                            "payload": {"note": "ic summary"},
                            "metrics": {"hit_count": 3, "ic_mean": 0.05},
                        },
                    }
                ],
            },
        }
        cards = project_human_cards(payload, requested_mode="run", query="factor ic")
        result = next(item for item in cards if item["kind"] == "result")
        print(" result:", result["text"])
        self.assertIn("hit_count = 3", result["text"])
        self.assertIn("ic_mean = 0.05", result["text"])
        self.assertNotIn("hit_count = 99", result["text"])


class TestAiHumanCardSessionWrite(unittest.TestCase):
    """切片 B：装配层写入 messages[] / human_cards。"""

    def test_plan_session_writes_plan_ready(self) -> None:
        """plan(session_id) 落盘含 plan_ready，无 plan_card 消息。"""

        print("\n[TestAiHumanCardSessionWrite] plan writes plan_ready")
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            payload = asst.plan("list built-in strategies", response_style="raw", session_id="s-plan")
            cards = payload.get("human_cards") or []
            kinds = [item["kind"] for item in cards]
            session = asst.session_store.load("s-plan")
            saved_kinds = [item["kind"] for item in session.messages]
            print(" payload kinds:", kinds)
            print(" saved kinds:", saved_kinds)
            print(" human_cards count:", len(cards))
            self.assertIn("plan_ready", kinds)
            self.assertNotIn("plan_card", kinds)
            self.assertNotIn("step_status", saved_kinds)
            self.assertIn("plan_ready", saved_kinds)
            self.assertEqual(infer_effective_kind(payload), "plan")

    def test_ask_session_writes_ask_not_plan_ready(self) -> None:
        """ask(session_id) 写入 ask，无 plan_ready。"""

        print("\n[TestAiHumanCardSessionWrite] ask writes ask")
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            payload = asst.ask("什么是 qteasy", response_style="raw", session_id="s-ask")
            kinds = [item["kind"] for item in (payload.get("human_cards") or [])]
            session = asst.session_store.load("s-ask")
            saved = [item["kind"] for item in session.messages]
            print(" payload kinds:", kinds)
            print(" saved kinds:", saved)
            print(" answer head:", str(payload.get("answer") or "")[:80])
            self.assertIn("ask", kinds)
            self.assertNotIn("plan_ready", kinds)
            self.assertNotIn("plan_ready", saved)
            self.assertIn("ask", saved)

    def test_load_aliases_ask_text_and_drops_unknown(self) -> None:
        """旧 ask_text 加载为 ask；未知 kind 丢弃。"""

        print("\n[TestAiHumanCardSessionWrite] kind aliases")
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(base_dir=temp_dir)
            sessions = SessionStore(store)
            path = sessions.path_for("legacy")
            path.write_text(
                json.dumps(
                    {
                        "session_id": "legacy",
                        "messages": [
                            {"kind": "ask_text", "text": "hello qteasy", "payload": {}},
                            {"kind": "clarification", "text": "need dates", "payload": {}},
                            {"kind": "future_kind", "text": "ignore me", "payload": {}},
                            {"kind": "plan_card", "text": "skip", "payload": {}},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            loaded = sessions.load("legacy")
            kinds = [item["kind"] for item in loaded.messages]
            texts = [item["text"] for item in loaded.messages]
            print(" loaded kinds:", kinds)
            print(" loaded texts:", texts)
            self.assertIn("ask", kinds)
            self.assertIn("clarify", kinds)
            self.assertNotIn("ask_text", kinds)
            self.assertNotIn("future_kind", kinds)
            self.assertNotIn("plan_card", kinds)


class TestAiHumanCardDegrade(unittest.TestCase):
    """切片 C：run/plan 降级 Ask；CLI 无子命令。"""

    def test_plan_and_run_faq_degrade_to_ask(self) -> None:
        """概念题不是金句：plan/run 出意图澄清，不执行，也不进 Ask。"""

        print("\n[TestAiHumanCardDegrade] FAQ degrade")
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            planned = asst.plan("什么是 qteasy", response_style="raw")
            ran = asst.run("什么是 qteasy", response_style="raw")
            print(" plan mode:", (planned.get("plan") or {}).get("mode"), planned.get("requested_mode"), planned.get("effective_kind"))
            print(" run mode:", (ran.get("plan") or {}).get("mode"), ran.get("requested_mode"), ran.get("effective_kind"))
            print(" plan exec:", (planned.get("execution") or {}).get("status"))
            print(" run exec:", (ran.get("execution") or {}).get("status"))
            for payload, requested in ((planned, "plan"), (ran, "run")):
                kinds = [item["kind"] for item in (payload.get("human_cards") or [])]
                print(" kinds:", requested, kinds)
                self.assertEqual((payload.get("plan") or {}).get("mode"), "plan")
                self.assertEqual(payload.get("requested_mode"), requested)
                self.assertEqual(payload.get("effective_kind"), "clarify")
                self.assertIn("clarify", kinds)
                self.assertNotIn("ask", kinds)
                self.assertNotIn("plan_ready", kinds)
                self.assertEqual((payload.get("execution") or {}).get("status"), "dry_run")
                state = map_assistant_payload(payload, query="什么是 qteasy")
                self.assertTrue(state.plan_card is None or not state.plan_card.confirmable)

    def test_cli_no_subcommand_prints_usage_card(self) -> None:
        """无子命令打印用法卡，不自动 run。"""

        print("\n[TestAiHumanCardDegrade] CLI usage")
        card = usage_notice_card()
        text = format_human_cards([card], payload={"mode": "notice"})
        print(" usage card:", text)
        self.assertEqual(card["kind"], "mode_notice")
        self.assertIn("qteasy-ai ask", card["text"])
        self.assertIn("run --plan-id", card["text"])
        cmd = [sys.executable, "-m", "qteasy_ai.cli"]
        completed = subprocess.run(cmd, capture_output=True, text=True)
        print(" exit:", completed.returncode)
        print(" stdout:", completed.stdout[:400])
        print(" stderr:", completed.stderr[:200])
        self.assertEqual(completed.returncode, 0)
        self.assertIn("qteasy-ai ask", completed.stdout)
        self.assertIn("qteasy-ai plan", completed.stdout)
        self.assertIn("run --plan-id", completed.stdout)
        self.assertNotIn("execution", completed.stdout.lower().split("does not run")[0] if False else completed.stdout[:80])


class TestAiHumanCardPlanArtifact(unittest.TestCase):
    """切片 D：plan Artifact、json_wins、run 不写 plan.md。"""

    def test_plan_dry_run_writes_md_artifact_run_does_not(self) -> None:
        """plan 写 plan.md Artifact；同句 run 不创建 md。"""

        print("\n[TestAiHumanCardPlanArtifact] plan md vs run")
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(base_dir=temp_dir)
            asst = QteasyAssistant(registry=build_default_registry(), memory_store=store)
            planned = asst.plan("list built-in strategies", response_style="raw")
            plan_run_id = str(planned.get("run_id") or "")
            md_plan = store.runs_dir / f"{plan_run_id}.plan.md"
            json_plan = store.runs_dir / f"{plan_run_id}.json"
            state = map_assistant_payload(planned, query="list built-in strategies")
            art_types = [item.type for item in state.artifacts]
            ready = next(item for item in (planned.get("human_cards") or []) if item["kind"] == "plan_ready")
            print(" plan run_id:", plan_run_id)
            print(" md exists:", md_plan.is_file())
            print(" artifact types:", art_types)
            print(" plan_ready has ToolPlan?:", "# ToolPlan" in ready["text"])
            self.assertTrue(json_plan.is_file())
            self.assertTrue(md_plan.is_file())
            self.assertIn("plan", art_types)
            self.assertNotIn("# ToolPlan", ready["text"])

            before = {path.name for path in store.runs_dir.glob("*.plan.md")}
            ran = asst.run("list built-in strategies", response_style="raw")
            run_id = str(ran.get("run_id") or "")
            after = {path.name for path in store.runs_dir.glob("*.plan.md")}
            run_state = map_assistant_payload(ran, query="list built-in strategies")
            run_types = [item.type for item in run_state.artifacts]
            print(" run_id:", run_id)
            print(" md before/after:", before, after)
            print(" run artifacts:", run_types)
            print(" run json:", (store.runs_dir / f"{run_id}.json").is_file())
            self.assertTrue((store.runs_dir / f"{run_id}.json").is_file())
            self.assertFalse((store.runs_dir / f"{run_id}.plan.md").is_file())
            self.assertEqual(after, before)
            self.assertNotIn("plan", run_types)

    def test_json_wins_mutated_markdown_does_not_change_execute(self) -> None:
        """改磁盘 md 后 run_plan 仍执行 JSON skill。"""

        print("\n[TestAiHumanCardPlanArtifact] json_wins")
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(base_dir=temp_dir)
            asst = QteasyAssistant(registry=build_default_registry(), memory_store=store)
            planned = asst.plan("list built-in strategies", response_style="raw")
            plan_id = str((planned.get("plan") or {}).get("plan_id") or "")
            run_id = str(planned.get("run_id") or "")
            md_path = store.runs_dir / f"{run_id}.plan.md"
            original = md_path.read_text(encoding="utf-8")
            md_path.write_text(original + "\n\n# HACKED\nskill: qt.ai.backtest.run_builtin\n", encoding="utf-8")
            print(" plan_id:", plan_id)
            print(" mutated head:", md_path.read_text(encoding="utf-8")[-80:])
            executed = asst.run_plan(plan_id, response_style="raw")
            steps = (executed.get("execution") or {}).get("steps") or []
            skills = [item.get("skill_name") for item in steps]
            print(" exec status:", (executed.get("execution") or {}).get("status"))
            print(" skills:", skills)
            self.assertEqual((executed.get("execution") or {}).get("status"), "success")
            self.assertEqual(skills, ["qt.ai.strategy_meta.list"])
            self.assertNotIn("qt.ai.backtest.run_builtin", skills)

    def test_change_slot_keeps_plan_id_and_overwrites_md(self) -> None:
        """控件 patches 保留 plan_id 并追加修订 notice；Composer 跟进句升级同一份计划，并记下 user_text。"""

        print("\n[TestAiHumanCardPlanArtifact] change slot keeps plan_id")
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(base_dir=temp_dir)
            asst = QteasyAssistant(registry=build_default_registry(), memory_store=store)
            sid = "s-slot"
            first = asst.plan(
                "get_history_data close for 000300.SH from 20240101 to 20240131",
                response_style="raw",
                session_id=sid,
            )
            first_id = str((first.get("plan") or {}).get("plan_id") or "")
            first_run = str(first.get("run_id") or "")
            session = asst.session_store.load(sid)
            users_before = [row for row in session.messages if row.get("kind") == "user_text"]
            print(" first:", first_id, first_run, "users:", len(users_before))
            self.assertTrue(first_id)
            self.assertTrue(first_run)

            second = asst.plan("", response_style="raw", session_id=sid, patches={"start": "20200101"})
            second_id = str((second.get("plan") or {}).get("plan_id") or "")
            second_run = str(second.get("run_id") or "")
            session = asst.session_store.load(sid)
            notices = [row for row in session.messages if row.get("kind") == "mode_notice"]
            print(" second:", second_id, second_run, "start:", (session.task.slots.get("start").value if session.task and "start" in session.task.slots else None))
            print(" notices:", [row.get("text") for row in notices])
            self.assertEqual(second_id, first_id)
            self.assertEqual(second_run, first_run)
            self.assertEqual(str(session.task.slots["start"].value), "20200101")
            self.assertTrue(any("Plan revised" in str(row.get("text") or "") for row in notices))
            self.assertTrue(any("Accepted start = 20200101." in str(row.get("text") or "") for row in notices))
            self.assertTrue(any((row.get("payload") or {}).get("patches") for row in notices))

            spoken = asst.plan("把慢线改成 50", response_style="raw", session_id=sid)
            spoken_id = str((spoken.get("plan") or {}).get("plan_id") or "")
            session = asst.session_store.load(sid)
            users = [row for row in session.messages if row.get("kind") == "user_text"]
            print(" spoken:", spoken_id)
            print(" users:", [row.get("text") for row in users])
            self.assertEqual(spoken_id, first_id)
            self.assertIn("把慢线改成 50", [row.get("text") for row in users])
            self.assertGreater(len(users), len(users_before))

    def test_revision_notice_lists_accepted_and_filled_slots(self) -> None:
        """任意改槽都逐条写出接受值；系统填入的槽带来源 label。"""

        print("\n[TestAiHumanCardPlanArtifact] revision notice accepted and filled")
        shares = project_human_cards(
            {
                "requested_mode": "plan",
                "slot_revision": {"shares": "000001.SZ 000002.SZ"},
                "slot_changes": [
                    {
                        "name": "shares",
                        "label": "shares",
                        "value": "000001.SZ 000002.SZ",
                        "origin": "accepted",
                    }
                ],
                "revision": 3,
            },
            requested_mode="plan",
            include_user_text=False,
        )
        split = project_human_cards(
            {
                "requested_mode": "plan",
                "slot_revision": {"return_htype": "close", "factor_htype": "volume"},
                "slot_changes": [
                    {
                        "name": "return_htype",
                        "label": "Return column",
                        "value": "close",
                        "origin": "accepted",
                    },
                    {
                        "name": "factor_htype",
                        "label": "Factor column",
                        "value": "volume",
                        "origin": "filled",
                        "from": "return_htype",
                        "from_label": "Return column",
                    },
                ],
                "revision": 4,
            },
            requested_mode="plan",
            include_user_text=False,
        )
        shares_text = next(row["text"] for row in shares if row.get("kind") == "mode_notice")
        split_text = next(row["text"] for row in split if row.get("kind") == "mode_notice")
        print(" shares:", shares_text)
        print(" split:", split_text)
        self.assertIn("Plan revised (revision 3).", shares_text)
        self.assertIn("Accepted shares = 000001.SZ 000002.SZ.", shares_text)
        self.assertIn("Plan revised (revision 4).", split_text)
        self.assertIn("Accepted Return column = close.", split_text)
        self.assertIn("Filled Factor column = volume from Return column.", split_text)
        self.assertNotIn("from Factor", split_text)

    def test_revision_notice_lists_each_confirmed_holding(self) -> None:
        """已确认的持仓逐项列出，未确认的不写进修订说明。"""

        print("\n[TestAiHumanCardPlanArtifact] 持仓修订逐项")
        holdings = [
            {"mention": "贵州茅台", "code": "600519.SH", "status": "confirmed"},
            {"mention": "格力电器", "code": "000651.SZ", "status": "confirmed"},
            {"mention": "工商银行", "code": "601398.SH", "status": "confirmed"},
            {"mention": "招商银行", "code": "600036.SH", "status": "confirmed"},
        ]
        text = revision_notice_text(
            2,
            {},
            [{"name": "holdings", "label": "holdings", "value": holdings, "origin": "accepted"}],
        )
        print(" notice:", text)
        self.assertIn("Accepted 贵州茅台 = 600519.SH.", text)
        self.assertIn("Accepted 格力电器 = 000651.SZ.", text)
        self.assertIn("Accepted 工商银行 = 601398.SH.", text)
        self.assertIn("Accepted 招商银行 = 600036.SH.", text)
        self.assertNotIn("Accepted holdings", text)
        self.assertEqual(text.count("Accepted "), 4)

    def test_rejected_slot_is_not_called_accepted(self) -> None:
        """各类被拒输入不写成 Accepted；整笔拒绝不发 Notice，混合则分开写。"""

        print("\n[TestAiHumanCardPlanArtifact] rejected slots stay rejected")
        marked = _mark_rejected_slot_changes(
            [
                {"name": "x", "label": "X", "value": "close", "origin": "accepted"},
                {"name": "y", "label": "Y", "value": "ok", "origin": "accepted"},
            ],
            {
                "clarification": {
                    "pending": [
                        {
                            "name": "x",
                            "error": "'close' cannot be accepted for this field.",
                        }
                    ]
                }
            },
        )
        unknown_only = _mark_rejected_slot_changes(
            [{"name": "x", "label": "X", "value": "close", "origin": "accepted"}],
            {
                "clarification": {
                    "pending": [
                        {
                            "name": "x",
                            "error": "'close' cannot be accepted for this field.",
                        }
                    ]
                }
            },
        )
        mixed_unknown = revision_notice_text(2, {"x": "close", "y": "ok"}, marked)
        only_unknown = revision_notice_text(1, {"x": "close"}, unknown_only)
        print(" unknown mixed:", mixed_unknown)
        print(" unknown only:", repr(only_unknown))
        print(" origins:", [row.get("origin") for row in marked])
        self.assertEqual(marked[0]["origin"], "rejected")
        self.assertEqual(marked[1]["origin"], "accepted")
        self.assertIn("Rejected X = close.", mixed_unknown)
        self.assertIn("Accepted Y = ok.", mixed_unknown)
        self.assertNotIn("Accepted X", mixed_unknown)
        self.assertEqual(only_unknown, "")

        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )

            def submit(sid: str, patches: dict) -> tuple:
                asst.plan(
                    "factor IC summary for selection pool",
                    response_style="raw",
                    session_id=sid,
                )
                payload = asst.plan("", response_style="raw", session_id=sid, patches=patches)
                cards = payload.get("human_cards") or []
                notices = [
                    str(row.get("text") or "")
                    for row in cards
                    if row.get("kind") == "mode_notice"
                ]
                pending = []
                for row in cards:
                    if row.get("kind") == "clarify":
                        pending = (row.get("payload") or {}).get("pending") or []
                return "\n".join(notices), pending

            date_only, date_pending = submit("rej-date", {"start": "20241254"})
            print(" date only:", repr(date_only))
            print(" date pending:", date_pending)
            self.assertNotIn("Plan revised", date_only)
            self.assertNotIn("Accepted", date_only)
            self.assertIn("20241254", _pending_error(date_pending, "start"))

            symbols, symbol_pending = submit("rej-symbol", {"shares": "000001.SZ"})
            print(" symbol only:", repr(symbols))
            print(" symbol pending:", symbol_pending)
            self.assertNotIn("Plan revised", symbols)
            self.assertNotIn("Accepted", symbols)
            self.assertIn("at least 2", _pending_error(symbol_pending, "shares"))

            htype, htype_pending = submit("rej-htype", {"factor_htype": "not_a_htype"})
            print(" htype only:", repr(htype))
            print(" htype pending:", htype_pending)
            self.assertNotIn("Plan revised", htype)
            self.assertNotIn("Accepted", htype)
            self.assertIn("not_a_htype", _pending_error(htype_pending, "factor_htype"))

            mixed, mixed_pending = submit(
                "rej-mixed",
                {"start": "20241254", "end": "20241231", "factor_htype": "pct_chg"},
            )
            print(" mixed:", mixed)
            print(" mixed pending:", mixed_pending)
            self.assertIn("Plan revised", mixed)
            self.assertIn("Accepted End date = 20241231.", mixed)
            self.assertIn("Rejected Start date = 20241254.", mixed)
            self.assertIn("Rejected Factor column = pct_chg.", mixed)
            self.assertNotIn("Accepted Start date", mixed)
            self.assertNotIn("Accepted Factor column", mixed)

            same, same_pending = submit(
                "rej-same",
                {"factor_htype": "close", "return_htype": "close"},
            )
            print(" distinct:", same)
            print(" distinct pending:", same_pending)
            self.assertIn("Accepted Factor column = close.", same)
            self.assertIn("Rejected Return column = close.", same)
            self.assertNotIn("Accepted Return column", same)
            self.assertIn("must differ", _pending_error(same_pending, "return_htype"))

            crowded, crowded_pending = submit(
                "rej-multi",
                {"factor_htype": "volume", "return_htype": "close, volume"},
            )
            print(" multi:", crowded)
            print(" multi pending:", crowded_pending)
            self.assertIn("Accepted Factor column = volume.", crowded)
            self.assertIn("Rejected Return column = close, volume.", crowded)
            self.assertNotIn("Accepted Return column", crowded)
            self.assertIn("not one value", _pending_error(crowded_pending, "return_htype"))


def _pending_error(pending: list, name: str) -> str:
    """取出澄清卡上该槽的 error。"""

    for item in pending:
        if str(item.get("name") or "") == name:
            return str(item.get("error") or "")
    return ""


class TestAiHumanCardClarify(unittest.TestCase):
    """切片 E：clarify 选项卡中断。"""

    def test_refill_missing_writes_clarify_and_pending(self) -> None:
        """缺槽 refill：clarify + pending_clarification，本轮不 execute。"""

        print("\n[TestAiHumanCardClarify] refill clarify")
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            payload = asst.plan("帮我下载日线", response_style="raw", session_id="s-refill")
            session = asst.session_store.load("s-refill")
            kinds = [item["kind"] for item in (payload.get("human_cards") or [])]
            print(" kinds:", kinds)
            print(" pending:", session.task.pending_clarification if session.task else None)
            print(" missing:", session.task.missing if session.task else None)
            print(" exec:", (payload.get("execution") or {}).get("status"))
            self.assertIn("clarify", kinds)
            self.assertIsInstance(session.task.pending_clarification, dict)
            self.assertTrue(session.task.missing or session.task.pending_clarification.get("pending"))
            self.assertEqual((payload.get("execution") or {}).get("status"), "dry_run")
            follow = asst.plan("start 20240101 end 20241231", response_style="raw", session_id="s-refill")
            again = asst.session_store.load("s-refill")
            print(" follow job:", again.task.job if again.task else None)
            print(" follow missing:", again.task.missing if again.task else None)
            print(" follow kinds:", [item["kind"] for item in (follow.get("human_cards") or [])])
            self.assertEqual(again.task.job, "data.refill")
            users = [m for m in again.messages if m.get("kind") == "user_text"]
            clar = [m for m in again.messages if m.get("kind") == "clarify"]
            print(" user_text count:", len(users), [m.get("text") for m in users])
            print(" clarify payloads:", [m.get("payload") for m in clar])
            self.assertEqual(len(users), 2)
            self.assertEqual(users[0]["text"], "帮我下载日线")
            self.assertEqual(users[1]["text"], "start 20240101 end 20241231")
            self.assertTrue(clar)
            self.assertIsNone((clar[0].get("payload") or {}).get("answer"))
            steps = (follow.get("plan") or {}).get("steps") or []
            inputs = steps[0].get("inputs") if steps else {}
            print(" follow skill:", steps[0].get("skill_name") if steps else None, "inputs:", inputs)
            accepted = ((follow.get("plan") or {}).get("assumptions") or {}).get("accepted_steps") or []
            print(" follow accepted:", accepted)
            self.assertEqual(steps[0].get("skill_name"), "qt.ai.system.fallback")
            self.assertNotIn("20240101", json.dumps(accepted, ensure_ascii=False))
            self.assertNotIn("20241231", json.dumps(accepted, ensure_ascii=False))

    def test_run_plan_does_not_replay_user_query(self) -> None:
        """run_plan 不把 plan.user_query 再写成 user_text。"""

        print("\n[TestAiHumanCardClarify] run_plan no replay user_text")
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            sid = "s-run-receipt"
            planned = asst.plan("list built-in strategies", response_style="raw", session_id=sid)
            plan_id = str((planned.get("plan") or {}).get("plan_id") or "")
            before = asst.session_store.load(sid)
            users_before = [m for m in before.messages if m.get("kind") == "user_text"]
            print(" plan_id:", plan_id, "users before:", [m.get("text") for m in users_before])
            self.assertEqual(len(users_before), 1)
            asst.run_plan(plan_id, response_style="raw", session_id=sid)
            after = asst.session_store.load(sid)
            users_after = [m for m in after.messages if m.get("kind") == "user_text"]
            kinds = [m.get("kind") for m in after.messages]
            print(" users after:", [m.get("text") for m in users_after])
            print(" kinds:", kinds)
            self.assertEqual(len(users_after), 1)
            self.assertEqual(users_after[0]["text"], "list built-in strategies")
            self.assertIn("result", kinds)

    def test_topic_change_skips_without_abandon_options(self) -> None:
        """PlanReady 后的下载句升级同一份计划，不出现跳过提示，也没有 abandon 选项卡。"""

        print("\n[TestAiHumanCardClarify] topic upgrade no abandon")
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            sid = "s-abandon"
            first = asst.plan("list built-in strategies", response_style="raw", session_id=sid)
            first_id = str((first.get("plan") or {}).get("plan_id") or "")
            follow = "download daily bars from 20180101 to 20201231"
            asked = json.dumps(
                {
                    "questions": [
                        {
                            "name": name,
                            "explanation": "Please provide " + name + ".",
                            "open": {"label": "Type a value"},
                        }
                        for name in ("start", "end")
                    ]
                }
            )
            asst.planner.provider = FakeLLMProvider(
                replies=[
                    protocol_reply(follow, "data.refill", "revise"),
                    fill_protocol({
                            "start": "20180101",
                            "end": "20201231",
                            "confidence": {"start": "confirmed", "end": "confirmed"},
                        }),
                    asked,
                ]
            )
            payload = asst.plan(follow, response_style="raw", session_id=sid)
            session = asst.session_store.load(sid)
            cards = payload.get("human_cards") or []
            clarify = next((item for item in cards if item["kind"] == "clarify"), None)
            notices = [item for item in cards if item["kind"] == "mode_notice"]
            trace = (payload.get("plan") or {}).get("planner_trace") or {}
            print(" status:", session.task.status if session.task else None, "job:", session.task.job if session.task else None)
            print(" plan:", first_id, (payload.get("plan") or {}).get("plan_id"))
            print(" kinds:", [item["kind"] for item in cards])
            print(" notices:", [item.get("text") for item in notices])
            print(" clarify:", None if clarify is None else clarify.get("text"))
            self.assertFalse(hasattr(session, "awaiting_abandon"))
            self.assertEqual(str((payload.get("plan") or {}).get("plan_id") or ""), first_id)
            accepted = ((payload.get("plan") or {}).get("assumptions") or {}).get("accepted_steps") or []
            print(" accepted:", accepted)
            self.assertEqual(session.task.job, "data.refill")
            self.assertEqual(session.task.status, "ready")
            self.assertIsNone(clarify)
            self.assertIn(
                "20180101",
                json.dumps((payload.get("plan") or {}).get("steps") or [], ensure_ascii=False),
            )
            self.assertEqual(len(notices), 1)
            self.assertEqual((notices[0].get("payload") or {}).get("stage_id"), "match")
            self.assertEqual(notices[0].get("text"), render_match_notice(trace, chinese=False))
            self.assertNotIn("abandon", str(notices[0].get("text") or ""))
            self.assertNotIn("skipped", str(notices[0].get("text") or "").lower())

    def test_withheld_fill_stays_clarifying(self) -> None:
        """暂扣补一道估算题，任务留在 clarifying。依赖对不上的空说明仍结束。"""

        print("\n[TestAiHumanCardClarify] 暂扣留在 clarifying，空说明仍结束")
        query = "xyzzy unmatched formula 000300.SH"
        fake = FakeLLMProvider(
            replies=[
                protocol_reply(query, "data.summary"),
                fill_protocol(
                    {"shares": "000300.SH", "confidence": {"shares": "pending"}}
                ),
            ]
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                provider=fake,
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            payload = asst.plan(query, response_style="raw", session_id="s-withheld")
            session = asst.session_store.load("s-withheld")
            steps = (payload.get("plan") or {}).get("steps") or []
            pending = session.task.pending_clarification if session.task else None
            rows = []
            if isinstance(pending, dict):
                rows = [item for item in (pending.get("pending") or []) if isinstance(item, dict)]
            names = [item.get("name") for item in rows]
            shares_row = next((item for item in rows if item.get("name") == "shares"), {})
            record = ((payload.get("plan") or {}).get("assumptions") or {}).get("fill_record") or {}
            withheld = record.get("withheld") or {}
            print(" status:", session.task.status, "skills:", [step.get("skill_name") for step in steps])
            print(" pending:", names, "prompt:", shares_row.get("prompt"), "withheld:", list(withheld))
            self.assertEqual(steps[0].get("skill_name"), "qt.ai.system.fallback")
            self.assertEqual(names, ["shares"])
            self.assertEqual(shares_row.get("prompt"), "This is a pending estimate.")
            self.assertNotIn("label", shares_row)
            self.assertIn("shares", withheld)
            self.assertEqual(session.task.status, "clarifying")

            depend_query = "取 000300.SH 日线再算收益"
            opened = FakeLLMProvider(
                replies=[
                    json.dumps(
                        {
                            "steps": [
                                {"skill_name": "qt.ai.data.kline", "inputs": {"shares": "000300.SH"}},
                                {
                                    "skill_name": "qt.ai.hp.returns",
                                    "inputs": {},
                                    "depends_on": ["step_9"],
                                },
                            ]
                        }
                    )
                ]
            )
            rejected = Planner(build_default_registry(), provider=opened, env_facts={}).build_plan(
                depend_query,
                mode="plan",
                parsed=open_parsed(depend_query),
            )
            state = ConversationState(session_id="s-depend")
            state.start_task(query=depend_query)
            asst._sync_session_from_plan(state, rejected, query=depend_query, skip_classify=False)
            print(
                " depend status:",
                state.task.status,
                "reason:",
                rejected.steps[0].inputs.get("reason"),
                "closed:",
                QteasyAssistant._plan_is_closed_note(rejected),
            )
            self.assertEqual(rejected.steps[0].inputs.get("reason"), "unresolved_depends")
            self.assertTrue(QteasyAssistant._plan_is_closed_note(rejected))
            self.assertEqual(state.task.status, "done")

    def test_format_human_includes_clarify_answer(self) -> None:
        """clarify.payload.answer 出现在 --human 正文。"""

        print("\n[TestAiHumanCardClarify] human Answered line")
        from qteasy_ai.human_card import format_human_cards

        cards = [
            {"kind": "clarify", "text": "Need start.", "payload": {"answer": "start 20240101", "status": "answered"}},
        ]
        text = format_human_cards(cards, payload={"mode": "plan"})
        print(" human:", text)
        self.assertIn("Need start.", text)
        self.assertIn("Answered: start 20240101", text)
        labeled = [
            {
                "kind": "clarify",
                "text": "是否创建开放计划？",
                "payload": {"answer": "compose_open", "answer_label": "给出开放计划", "status": "answered"},
            }
        ]
        labeled_text = format_human_cards(labeled, payload={"mode": "plan"})
        print(" labeled human:", labeled_text)
        self.assertIn("用户已选 给出开放计划", labeled_text)
        self.assertNotIn("compose_open", labeled_text)
        english = clarify_receipt_line(
            "Create an open plan?",
            {"answer": "compose_open", "answer_label": "Create an open plan"},
        )
        print(" english receipt:", english)
        self.assertEqual(english, "Selected: Create an open plan")

    def test_multi_question_receipt_lists_each_answer(self) -> None:
        """多题回执逐行列出；一题仍是原来的一行。"""

        print("\n[TestAiHumanCardClarify] 多题回执")
        many = clarify_receipt_line(
            "Please provide holdings.",
            {
                "answers": [
                    {"prompt": "贵州茅台", "answer": "600519.SH", "answer_label": "600519.SH"},
                    {"prompt": "格力电器", "answer": "000651.SZ", "answer_label": "000651.SZ"},
                    {"prompt": "工商银行", "answer": "601398.SH", "answer_label": "601398.SH"},
                    {"prompt": "招商银行", "answer": "600036.SH", "answer_label": "600036.SH"},
                ]
            },
        )
        print(" many:", many)
        self.assertEqual(
            many,
            "贵州茅台: 600519.SH\n格力电器: 000651.SZ\n工商银行: 601398.SH\n招商银行: 600036.SH",
        )
        one = clarify_receipt_line(
            "Need start.",
            {"answers": [{"prompt": "Start", "answer": "20240101", "answer_label": ""}]},
        )
        print(" one:", one)
        self.assertEqual(one, "Answered: 20240101")
        labeled = clarify_receipt_line(
            "是否创建开放计划？",
            {"answers": [{"prompt": "开放计划", "answer": "compose_open", "answer_label": "给出开放计划"}]},
        )
        print(" labeled one:", labeled)
        self.assertEqual(labeled, "用户已选 给出开放计划")

    def test_choice_rows_split_presets_and_open(self) -> None:
        """恢复卡是两条预设加一条开放；日期格不是开放选项。"""

        print("\n[TestAiHumanCardClarify] choice_rows")
        recovery = {
            "name": "unresolved_intent",
            "options": [
                {"id": "compose_open", "label": "给出开放计划"},
                {"id": "abandon", "label": "放弃"},
            ],
            "open": {"label": "重写需求"},
        }
        rows = choice_rows(recovery)
        print(" recovery rows:", rows)
        self.assertEqual([item["kind"] for item in rows], ["option", "option", "open"])
        self.assertEqual(rows[0]["id"], "compose_open")
        self.assertEqual(rows[-1]["label"], "重写需求")
        date_rows = choice_rows(date_pending_rows()[0])
        print(" date rows:", date_rows, "slot:", date_pending_rows()[0].get("name"))
        self.assertEqual(date_rows, [])
        self.assertNotIn("open", date_pending_rows()[0])
        src = Path(__file__).resolve().parents[1].joinpath("qteasy_ai/workbench/static/app.js").read_text(encoding="utf-8")
        fn = src.split("function renderClarifyStepOptions")[1].split("function exampleFromRow")[0]
        print(" open row gated:", "row.open" in fn, "placeholder:", "escapeAttr(openLabel)" in fn)
        self.assertIn("row.open", fn)
        self.assertIn('placeholder="${escapeAttr(openLabel)}"', fn)
        self.assertNotIn("openCaption", fn)
        self.assertNotIn("open_label", src)


class TestAiHumanCardHumanCli(unittest.TestCase):
    """切片 F：--human 消费内核卡。"""

    def test_format_human_matches_kernel_cards(self) -> None:
        """有/无 session 时 stdout 与 human_cards 正文一致。"""

        print("\n[TestAiHumanCardHumanCli] human consumes cards")
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            payload = asst.plan("list built-in strategies", response_style="raw", session_id="s-h")
            text = format_human_from_payload(
                payload,
                query="list built-in strategies",
                session=asst.session_store.load("s-h"),
                registry=asst.registry,
            )
            kernel = format_human_cards(payload.get("human_cards") or [], payload=payload)
            print(" human:", text)
            print(" kernel:", kernel)
            self.assertEqual(text, kernel)
            self.assertIn("[MODE: PLAN]", text)
            self.assertIn("plan_id:", text)
            self.assertIn("just discuss", text)
            self.assertIn("run this plan", text)
            self.assertNotIn("Confirm: qteasy-ai run --plan-id", text)
            ready = next(item for item in (payload.get("human_cards") or []) if item.get("kind") == "plan_ready")
            match = next(
                item
                for item in (payload.get("human_cards") or [])
                if (item.get("payload") or {}).get("stage_id") == "match"
            )
            trace = (payload.get("plan") or {}).get("planner_trace") or {}
            print(" ready gold:", "gold_lock" in str(ready.get("text") or ""))
            print(" match:", match.get("text"))
            self.assertNotIn("gold_lock", str(ready.get("text") or ""))
            self.assertNotIn("Job:", str(ready.get("text") or ""))
            self.assertEqual(match.get("text"), render_match_notice(trace, chinese=False))
            lone = asst.plan("list built-in strategies", response_style="raw")
            lone_text = format_human_from_payload(lone, query="list built-in strategies", registry=asst.registry)
            print(" no-session human:", lone_text[:200])
            self.assertEqual(lone_text, format_human_cards(lone.get("human_cards") or [], payload=lone))


class TestAiHumanCardMapperNoDoubleWrite(unittest.TestCase):
    """切片 G：mapper 不发明第二套散文。"""

    def test_mapper_uses_human_cards_without_extra_assistant_prose(self) -> None:
        """已有 human_cards 时 mapper 不追加 plan_card 消息。"""

        print("\n[TestAiHumanCardMapperNoDoubleWrite] mapper consume")
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            payload = asst.plan("list built-in strategies", response_style="raw", session_id="s-map")
            state = map_assistant_payload(
                payload,
                session=asst.session_store.load("s-map"),
                query="list built-in strategies",
            )
            kinds = [item.kind for item in state.messages]
            print(" mapped kinds:", kinds)
            print(" plan_card confirmable:", None if state.plan_card is None else state.plan_card.confirmable)
            self.assertIn("plan_ready", kinds)
            self.assertNotIn("plan_card", kinds)
            self.assertNotIn("ask_text", kinds)
            self.assertEqual(kinds.count("plan_ready"), 1)
            self.assertIsNotNone(state.plan_card)
            self.assertTrue(state.plan_card.confirmable)
            arts = classify_artifacts(str(payload.get("run_id") or ""), [])
            print(" classify empty exec:", arts)
            self.assertEqual(arts, [])


class TestAiJobLifecycleG9(unittest.TestCase):
    """G.9：闭合完成态、两条缺口、clarify skip、瘦卡。"""

    def test_plan_list_completes_and_keeps_plan_id(self) -> None:
        """Plan list 成功：task_complete，current_plan_id 仍在，无 awaiting_abandon。"""

        print("\n[TestAiJobLifecycleG9] plan list complete")
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            payload = asst.plan("list built-in strategies", response_style="raw", session_id="test01")
            session = asst.session_store.load("test01")
            plan_id = str((payload.get("plan") or {}).get("plan_id") or "")
            print(" plan_id:", plan_id)
            print(" complete:", session.task.status if session.task else None, "incomplete:", session.task_incomplete(), "status:", session.task_status())
            print(" current:", session.task.plan_id if session.task else None)
            self.assertTrue(plan_id.startswith("plan_"))
            self.assertEqual(session.task_status(), "ready")
            self.assertNotEqual(session.task.status, "done")
            self.assertFalse(session.task_incomplete())
            self.assertEqual(session.task.plan_id, plan_id)

    def test_execute_phrase_is_not_a_gold_sentence(self) -> None:
        """「请执行上面的计划」不是金句：不执行原计划，出意图澄清。"""

        print("\n[TestAiJobLifecycleG9] execute phrase is not gold")
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            first = asst.plan("list built-in strategies", response_style="raw", session_id="test01")
            plan_id = str((first.get("plan") or {}).get("plan_id") or "")
            print(" first plan_id:", plan_id)
            print(" first skills:", [step.get("skill_name") for step in ((first.get("plan") or {}).get("steps") or [])])
            spoken = asst.plan("请执行上面的计划", response_style="raw", session_id="test01")
            spoken_plan = spoken.get("plan") if isinstance(spoken.get("plan"), dict) else {}
            spoken_steps = spoken_plan.get("steps") if isinstance(spoken_plan.get("steps"), list) else []
            names = [str(item.get("skill_name") or "") for item in spoken_steps if isinstance(item, dict)]
            kinds = [item["kind"] for item in (spoken.get("human_cards") or [])]
            status = str((spoken.get("execution") or {}).get("status") or "")
            print(" spoken plan_id:", spoken_plan.get("plan_id"))
            print(" spoken status:", status, "effective:", spoken.get("effective_kind"))
            print(" spoken skills:", names)
            print(" spoken kinds:", kinds)
            self.assertEqual(spoken_plan.get("plan_id"), plan_id)
            self.assertEqual(status, "dry_run")
            self.assertEqual(spoken.get("effective_kind"), "clarify")
            self.assertEqual(names, ["qt.ai.system.fallback"])
            self.assertIn("clarify", kinds)
            self.assertNotIn("qt.ai.strategy_meta.list", names)

    def test_run_named_plan_id_executes_json_skill(self) -> None:
        """run「请运行计划plan_xxx」执行 JSON skill，不是 llm_uncertain。"""

        print("\n[TestAiJobLifecycleG9] run named plan_id")
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            planned = asst.plan("list built-in strategies", response_style="raw")
            plan_id = str((planned.get("plan") or {}).get("plan_id") or "")
            print(" stored plan_id:", plan_id)
            payload = asst.run_plan(plan_id, response_style="raw")
            steps = (payload.get("execution") or {}).get("steps") or []
            names = [str(item.get("skill_name") or "") for item in steps]
            status = str((payload.get("execution") or {}).get("status") or "")
            print(" status:", status, "skills:", names)
            print(" hatch:", payload.get("hatch"))
            self.assertEqual(status, "success")
            self.assertIn("qt.ai.strategy_meta.list", names)
            self.assertNotIn("qt.ai.system.fallback", names)

    def test_discuss_only_goes_to_ask(self) -> None:
        """「本次只讨论」不是金句：出意图澄清，不进 Ask，也没有可执行计划。"""

        print("\n[TestAiJobLifecycleG9] discuss only")
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            payload = asst.plan("本次只讨论，什么是 qteasy", response_style="raw")
            kinds = [item["kind"] for item in (payload.get("human_cards") or [])]
            print(" kinds:", kinds)
            print(" plan mode:", (payload.get("plan") or {}).get("mode"), "effective:", payload.get("effective_kind"))
            print(" exec:", (payload.get("execution") or {}).get("status"))
            self.assertEqual((payload.get("plan") or {}).get("mode"), "plan")
            self.assertEqual(payload.get("effective_kind"), "clarify")
            self.assertEqual((payload.get("execution") or {}).get("status"), "dry_run")
            self.assertIn("clarify", kinds)
            self.assertNotIn("ask", kinds)
            self.assertNotIn("plan_ready", kinds)

    def test_strategy_params_clarify_then_fill_or_skip(self) -> None:
        """CLI：缺 strategy_id 出 clarify；卡片答案 macd 走 get；打字 skip 再出意图澄清。"""

        print("\n[TestAiJobLifecycleG9] clarify params")
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            first = asst.run("列出策略参数", response_style="raw", session_id="s-clar")
            session = asst.session_store.load("s-clar")
            kinds = [item["kind"] for item in (first.get("human_cards") or [])]
            status = str((first.get("execution") or {}).get("status") or "")
            print(" first status:", status, "kinds:", kinds)
            print(" pending:", session.task.pending_clarification if session.task else None)
            print(" complete:", session.task.status if session.task else None, "missing:", session.task.missing if session.task else None)
            self.assertIn("clarify", kinds)
            self.assertNotEqual(status, "partial_failed")
            self.assertIsInstance(session.task.pending_clarification, dict)
            self.assertNotEqual(session.task.status, "done")
            pending_blob = session.task.pending_clarification or {}
            prompt = str(pending_blob.get("confirm_prompt") or "")
            pending_rows = [item for item in (pending_blob.get("pending") or []) if isinstance(item, dict)]
            print(" prompt:", prompt)
            print(" step:", pending_blob.get("step_index"), pending_blob.get("step_total"))
            print(" pending options:", [(item.get("name"), [o.get("id") for o in (item.get("options") or [])]) for item in pending_rows])
            self.assertIn("strategy", prompt.lower())
            self.assertNotIn("type skip", prompt.lower())
            self.assertNotIn("options", pending_blob)
            self.assertEqual(int(pending_blob.get("step_index") or 0), 1)
            strategy = next((item for item in pending_rows if item.get("name") == "strategy_id"), None)
            self.assertIsNotNone(strategy)
            from qteasy_ai.slot_graph import strategy_id_options

            options = [str(item.get("id") or "") for item in ((strategy or {}).get("options") or [])]
            print(" strategy options:", options)
            self.assertEqual(options, strategy_id_options())
            answered = asst.plan("", response_style="raw", session_id="s-clar", answers=["macd"])
            plan_id = str((answered.get("plan") or {}).get("plan_id") or "")
            print(" answered plan:", plan_id, "skills:", [step.get("skill_name") for step in ((answered.get("plan") or {}).get("steps") or [])])
            filled = asst.run_plan(plan_id, response_style="raw", session_id="s-clar")
            filled_session = asst.session_store.load("s-clar")
            fill_steps = (filled.get("execution") or {}).get("steps") or []
            fill_names = [str(item.get("skill_name") or "") for item in fill_steps]
            fill_status = str((filled.get("execution") or {}).get("status") or "")
            get_step = next(
                item for item in fill_steps if str(item.get("skill_name") or "") == "qt.ai.strategy_meta.get"
            )
            result = get_step.get("result") if isinstance(get_step.get("result"), dict) else {}
            readback = str(((result.get("payload") or {}).get("strategy_id")) or "")
            print(" fill status:", fill_status, "skills:", fill_names)
            print(" macd readback:", readback)
            print(" fill complete:", filled_session.task.status if filled_session.task else None)
            self.assertIn("qt.ai.strategy_meta.get", fill_names)
            self.assertEqual(readback, "macd")
            self.assertEqual(fill_status, "success")

            asst2 = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            asst2.run("请帮我列出内置交易策略的参数", response_style="raw", session_id="s-skip")
            skipped = asst2.run("skip", response_style="raw", session_id="s-skip")
            skip_session = asst2.session_store.load("s-skip")
            skip_kinds = [item["kind"] for item in (skipped.get("human_cards") or [])]
            skip_status = str((skipped.get("execution") or {}).get("status") or "")
            print(" skip kinds:", skip_kinds)
            print(" skip error:", skipped.get("error"))
            print(" skip exec:", skip_status, "effective:", skipped.get("effective_kind"))
            print(" skip complete:", skip_session.task.status if skip_session.task else None, "incomplete:", skip_session.task_incomplete())
            self.assertIn("clarify", skip_kinds)
            self.assertNotIn("error", skip_kinds)
            self.assertNotIn("Clarification skipped", str((skipped.get("error") or {}).get("message") or ""))
            self.assertEqual(skip_status, "dry_run")
            self.assertEqual(skip_session.task.status, "clarifying")
            self.assertTrue(skip_session.task_incomplete())

    def test_slim_cards_omit_id_dump_and_toolplan(self) -> None:
        """plan_ready / list result 不含 73 个 id 全文、不含 # ToolPlan。"""

        print("\n[TestAiJobLifecycleG9] slim cards")
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            planned = asst.plan("list built-in strategies", response_style="raw", session_id="s-slim")
            ready = next(item for item in (planned.get("human_cards") or []) if item["kind"] == "plan_ready")
            print(" plan_ready:", ready["text"])
            self.assertNotIn("# ToolPlan", ready["text"])
            self.assertNotIn("Job: strategy.meta", ready["text"])
            ran = asst.run("list built-in strategies", response_style="raw")
            result = next(item for item in (ran.get("human_cards") or []) if item["kind"] == "result")
            print(" result:", result["text"])
            self.assertIn("**Run succeeded.**", result["text"])
            self.assertIn("data table", result["text"])
            self.assertNotIn("# ToolPlan", result["text"])
            names = (((ran.get("execution") or {}).get("steps") or [{}])[0].get("result") or {}).get("payload") or {}
            strategies = list(names.get("strategies") or [])
            print(" strategy count:", len(strategies))
            self.assertGreater(len(strategies), 10)
            dumped = sum(1 for sid in strategies if str(sid) in result["text"])
            print(" ids in result card:", dumped)
            self.assertLess(dumped, 5)

    def test_oneshot_run_list_has_no_plan_md(self) -> None:
        """一次性 run list 仍 success，无新 *.plan.md。"""

        print("\n[TestAiJobLifecycleG9] oneshot run no plan.md")
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(base_dir=temp_dir)
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=store,
            )
            before = list(store.runs_dir.glob("*.plan.md"))
            payload = asst.run("list built-in strategies", response_style="raw")
            after = list(store.runs_dir.glob("*.plan.md"))
            status = str((payload.get("execution") or {}).get("status") or "")
            print(" status:", status)
            print(" md before:", before, "after:", after)
            print(" plan_md_file:", payload.get("plan_md_file"))
            self.assertEqual(status, "success")
            self.assertEqual(before, after)
            self.assertFalse(str(payload.get("plan_md_file") or "").strip())


class TestAiHumanCardPolish(unittest.TestCase):
    """R5：确定性 Markdown 结果卡，以及中文问句下的可选润色。"""

    def _success_payload(self) -> dict:
        return {
            "run_id": "run_demo",
            "plan": {"plan_id": "plan_demo", "steps": []},
            "execution": {
                "status": "success",
                "steps": [
                    {
                        "result": {
                            "ok": True,
                            "metrics": {"count": 2},
                            "payload": {"strategies": ["macd", "dma"]},
                        }
                    }
                ],
            },
        }

    def test_result_card_is_markdown_without_new_metrics(self) -> None:
        """无 Provider 时 result 是 Markdown，数字与 status 保持原值。"""

        print("\n[TestAiHumanCardPolish] result markdown")
        cards = project_human_cards(
            self._success_payload(),
            requested_mode="run",
            query="list strategies",
            include_user_text=False,
        )
        result = next(item for item in cards if item["kind"] == "result")
        print(" result:\n", result["text"])
        self.assertIn("**Run succeeded.**", result["text"])
        self.assertIn("count = 2", result["text"])
        self.assertIn("2 items", result["text"])
        self.assertNotIn("rows", result["text"])
        self.assertIn("Next: say what you want to do with this result.", result["text"])
        self.assertEqual(result["payload"].get("next_mode"), "open")
        self.assertNotIn("run this plan", result["text"])
        self.assertNotIn("回撤", result["text"])
        self.assertNotIn("sharpe", result["text"].lower())
        empty = project_human_cards(
            {
                "run_id": "run_empty",
                "plan": {"plan_id": "plan_empty", "steps": []},
                "execution": {
                    "status": "success",
                    "steps": [{"result": {"ok": True, "metrics": {}, "payload": {}}}],
                },
            },
            requested_mode="run",
            query="list strategies",
            include_user_text=False,
        )
        blank = next(item for item in empty if item["kind"] == "result")
        print(" empty result:\n", blank["text"])
        self.assertIn("No rows or metrics in the result.", blank["text"])
        self.assertNotIn("rows", blank["text"].replace("No rows or metrics in the result.", ""))

    def test_table_says_rows_and_chart_does_not(self) -> None:
        """数据表用 expected_artifact 和行数；图表不说 rows，但留下已有标量。"""

        print("\n[TestAiHumanCardPolish] table vs chart sentence")
        registry = build_default_registry()
        table = project_human_cards(
            {
                "run_id": "run_table",
                "plan": {"plan_id": "plan_table", "steps": []},
                "execution": {
                    "status": "success",
                    "steps": [
                        {
                            "skill_name": "qt.ai.data.read",
                            "result": {
                                "ok": True,
                                "metrics": {"n_rows": 23, "close_min": 1.0},
                                "payload": {},
                            },
                        }
                    ],
                },
            },
            requested_mode="run",
            query="read history",
            registry=registry,
            include_user_text=False,
        )
        table_text = next(item for item in table if item["kind"] == "result")["text"]
        print(" table:\n", table_text)
        self.assertIn("data table", table_text)
        self.assertIn("with 23 rows", table_text)
        self.assertIn("close_min = 1", table_text)
        self.assertNotIn("n_rows = 23", table_text)
        chart = project_human_cards(
            {
                "run_id": "run_chart",
                "plan": {"plan_id": "plan_chart", "steps": []},
                "execution": {
                    "status": "success",
                    "steps": [
                        {
                            "skill_name": "qt.ai.hp.plot",
                            "result": {
                                "ok": True,
                                "metrics": {"close_min": 1.0},
                                "payload": {},
                            },
                        }
                    ],
                },
            },
            requested_mode="run",
            query="export chart",
            registry=registry,
            include_user_text=False,
        )
        chart_text = next(item for item in chart if item["kind"] == "result")["text"]
        print(" chart:\n", chart_text)
        self.assertIn("chart image", chart_text)
        self.assertIn("close_min = 1", chart_text)
        self.assertNotIn("rows", chart_text)

    def test_failed_result_quotes_error_message(self) -> None:
        """失败 result 打印错误原文，不编换代码的建议。"""

        print("\n[TestAiHumanCardPolish] failed result quote")
        message = "Failed to get strategy details: unknown id."
        cards = project_human_cards(
            {
                "run_id": "run_bad",
                "plan": {"plan_id": "plan_bad", "steps": []},
                "execution": {
                    "status": "partial_failed",
                    "steps": [
                        {
                            "skill_name": "qt.ai.strategy_meta.get",
                            "result": {
                                "ok": False,
                                "error": {"code": "STRATEGY_GET_FAILED", "message": message},
                            },
                        }
                    ],
                },
            },
            requested_mode="run",
            query="get unknown",
            include_user_text=False,
        )
        result = next(item for item in cards if item["kind"] == "result")
        print(" result:\n", result["text"])
        self.assertIn("**Run did not finish.**", result["text"])
        self.assertIn(f"Error: {message}", result["text"])
        self.assertNotIn("Check the name, then edit the blue message and send it again.", result["text"])
        self.assertNotIn("run this plan", result["text"])
        self.assertNotIn("Next:", result["text"])
        self.assertNotIn("next_mode", result["payload"])
        self.assertNotIn("99", result["text"])
        self.assertNotIn("rows", result["text"])

    def test_backtest_builtin_next_names_insight_or_optimize(self) -> None:
        """官方 Job backtest.builtin 的末句是解读或优化，不是重跑当前 plan。"""

        print("\n[TestAiHumanCardPolish] backtest.builtin next")
        cards = project_human_cards(
            {
                "run_id": "run_bt",
                "plan": {
                    "plan_id": "plan_bt",
                    "planner_trace": {"intent_job": "backtest.builtin"},
                    "steps": [],
                },
                "execution": {
                    "status": "success",
                    "steps": [
                        {
                            "skill_name": "qt.ai.backtest.run_builtin",
                            "result": {"ok": True, "metrics": {}, "payload": {}},
                        }
                    ],
                },
            },
            requested_mode="run",
            query="run a backtest",
            include_user_text=False,
        )
        result = next(item for item in cards if item["kind"] == "result")
        print(" result:\n", result["text"])
        print(" next_mode:", result["payload"].get("next_mode"))
        expected = "Next: read the insight for this backtest, or optimize parameters of the same strategy."
        self.assertTrue(result["text"].rstrip().endswith(expected))
        self.assertIn("insight", result["text"])
        self.assertIn("optimize", result["text"])
        self.assertEqual(result["payload"].get("next_mode"), "job")
        self.assertNotIn("run this plan", result["text"])

    def test_open_polish_rewrites_only_last_line_and_rejects_new_number(self) -> None:
        """非官方 Job：假 Provider 可改最后一句；新数字整卡回到英文。"""

        print("\n[TestAiHumanCardPolish] open next polish")
        cards = project_human_cards(
            {
                "run_id": "run_open",
                "plan": {
                    "plan_id": "plan_open",
                    "planner_trace": {"intent_job": "open"},
                    "steps": [],
                },
                "execution": {
                    "status": "success",
                    "steps": [
                        {
                            "result": {
                                "ok": True,
                                "metrics": {"count": 2},
                                "payload": {"strategies": ["macd", "dma"]},
                            }
                        }
                    ],
                },
            },
            requested_mode="run",
            query="看看这个结果",
            include_user_text=False,
        )
        result = next(item for item in cards if item["kind"] == "result")
        print(" english:\n", result["text"])
        print(" next_mode:", result["payload"].get("next_mode"))
        self.assertEqual(result["payload"].get("next_mode"), "open")
        self.assertTrue(result["text"].rstrip().endswith("Next: say what you want to do with this result."))
        prefix, _, _ = result["text"].rpartition("\n")
        accepted = prefix + "\n下一步：把这份结果导出成图。"
        rejected = prefix + "\n下一步：预期收益 99%。"
        provider = FakeLLMProvider(replies=[accepted, rejected])
        polished = polish_human_cards(cards, provider=provider, query="看看这个结果")
        out = next(item for item in polished if item["kind"] == "result")
        print(" accepted:\n", out["text"])
        print(" system prompt:", provider.system_prompts[0])
        print(" payload:", out["payload"])
        self.assertEqual(out["text"], accepted)
        self.assertIn("count = 2", out["text"])
        self.assertIn("2 items", out["text"])
        self.assertNotIn("99", out["text"])
        self.assertIn("only the last sentence", provider.system_prompts[0])
        self.assertNotIn("Keep the sentences.", provider.system_prompts[0])
        self.assertEqual(out["payload"], result["payload"])
        fallen = polish_human_cards(cards, provider=provider, query="看看这个结果")
        fallen_text = next(item for item in fallen if item["kind"] == "result")["text"]
        print(" rejected fallback:\n", fallen_text)
        print(" second prompt:", provider.system_prompts[1])
        self.assertEqual(fallen_text, result["text"])
        self.assertNotIn("99", fallen_text)
        self.assertIn("only the last sentence", provider.system_prompts[1])

    def test_english_query_does_not_call_provider(self) -> None:
        """英文问句即使有 Provider 也不润色。"""

        print("\n[TestAiHumanCardPolish] english query skips chat")
        cards = project_human_cards(
            self._success_payload(),
            requested_mode="run",
            query="list strategies",
            include_user_text=False,
        )
        provider = FakeLLMProvider(replies=["不应被调用"])
        polished = polish_human_cards(cards, provider=provider, query="list strategies")
        result = next(item for item in polished if item["kind"] == "result")
        print(" prompts:", provider.prompts)
        print(" text:", result["text"])
        self.assertEqual(provider.prompts, [])
        self.assertIn("**Run succeeded.**", result["text"])

    def test_chinese_rewrite_keeps_payload_and_skips_ask(self) -> None:
        """中文问句只改 result 正文，不把 ask / executing 送进模型。"""

        print("\n[TestAiHumanCardPolish] chinese rewrite")
        cards = project_human_cards(
            self._success_payload(),
            requested_mode="run",
            query="列出策略",
            include_user_text=False,
        )
        result = next(item for item in cards if item["kind"] == "result")
        executing = next(item for item in cards if item["kind"] == "executing")
        zh = result["text"].replace("**Run succeeded.**", "**执行成功。**").replace("Next:", "下一步：")
        provider = FakeLLMProvider(replies=[zh])
        mixed = [
            {"kind": "ask", "text": "qteasy is a library.", "payload": {"sources": ["kb"]}},
            executing,
            result,
        ]
        polished = polish_human_cards(mixed, provider=provider, query="列出策略")
        out = next(item for item in polished if item["kind"] == "result")
        ask = next(item for item in polished if item["kind"] == "ask")
        print(" prompts:", provider.prompts)
        print(" result:\n", out["text"])
        print(" payload:", out["payload"])
        self.assertEqual(len(provider.prompts), 1)
        self.assertNotIn("Running steps.", provider.prompts[0])
        self.assertNotIn("qteasy is a library.", provider.prompts[0])
        self.assertIn("**执行成功。**", out["text"])
        self.assertIn("count = 2", out["text"])
        self.assertIn("2 items", out["text"])
        self.assertEqual(ask["text"], "qteasy is a library.")
        self.assertEqual(out["payload"], result["payload"])
        self.assertEqual(out["kind"], "result")

    def test_bad_rewrite_falls_back_to_english(self) -> None:
        """新数字、丢掉 plan_id、拆掉列表或模型报错时回到英文。"""

        print("\n[TestAiHumanCardPolish] fallback")
        cards = project_human_cards(
            self._success_payload(),
            requested_mode="run",
            query="列出策略",
            include_user_text=False,
        )
        result = next(item for item in cards if item["kind"] == "result")
        prose = FakeLLMProvider(replies=["执行成功，夏普为 1.5。"])
        kept = polish_human_cards(cards, provider=prose, query="列出策略")
        kept_text = next(item for item in kept if item["kind"] == "result")["text"]
        print(" prose fallback:\n", kept_text)
        self.assertEqual(kept_text, result["text"])
        self.assertNotIn("1.5", kept_text)

        ready_payload = {
            "run_id": "run_demo",
            "plan": {
                "plan_id": "plan_demo",
                "steps": [
                    {
                        "step_id": "s1",
                        "skill_name": "qt.ai.strategy_meta.list",
                        "side_effects": {"description": "readonly"},
                    }
                ],
            },
            "execution": {"status": "dry_run", "steps": []},
        }
        ready_cards = project_human_cards(
            ready_payload,
            requested_mode="plan",
            query="列出策略",
            include_user_text=False,
        )
        ready = next(item for item in ready_cards if item["kind"] == "plan_ready")
        dropped = ready["text"].replace("plan_demo", "plan_other")
        provider = FakeLLMProvider(replies=[dropped])
        polished = polish_human_cards(ready_cards, provider=provider, query="列出策略")
        out = next(item for item in polished if item["kind"] == "plan_ready")
        print(" dropped plan_id fallback:", "plan_demo" in out["text"], "plan_other" in out["text"])
        self.assertIn("plan_demo", out["text"])
        self.assertNotIn("plan_other", out["text"])

        class BoomProvider:
            def chat(self, prompt: str, system_prompt: str = "") -> str:
                raise RuntimeError("provider down")

        blown = polish_human_cards(cards, provider=BoomProvider(), query="列出策略")
        blown_text = next(item for item in blown if item["kind"] == "result")["text"]
        print(" exception fallback matches:", blown_text == result["text"])
        self.assertEqual(blown_text, result["text"])

    def test_clarify_polish_rewrites_option_labels_and_keeps_ids(self) -> None:
        """中文问句：clarify 改 text 与 options[].label，id / name 不变。"""

        print("\n[TestAiHumanCardPolish] clarify option labels")
        cards = [
            {
                "kind": "clarify",
                "text": "Which strategy_id should we use?",
                "payload": {
                    "pending": [
                        {
                            "name": "strategy_id",
                            "label": "Strategy",
                            "hint": "Pick one",
                            "options": [
                                {"id": "macd", "label": "MACD crossover"},
                                {"id": "dma", "label": "DMA dual"},
                            ],
                        }
                    ],
                    "step_index": 1,
                    "step_total": 1,
                },
            }
        ]
        reply = (
            "TEXT:\n"
            "请选择要用的 strategy_id？\n"
            "LABELS:\n"
            "macd|MACD 交叉\n"
            "dma|DMA 双均线\n"
        )
        provider = FakeLLMProvider(replies=[reply])
        polished = polish_human_cards(cards, provider=provider, query="列出策略参数")
        out = next(item for item in polished if item["kind"] == "clarify")
        opts = (out["payload"]["pending"][0].get("options") or [])
        print(" text:", out["text"])
        print(" ids:", [o.get("id") for o in opts])
        print(" labels:", [o.get("label") for o in opts])
        print(" prompt head:", (provider.prompts[0] or "")[:120])
        self.assertEqual(out["text"], "请选择要用的 strategy_id？")
        self.assertEqual(out["payload"]["pending"][0]["name"], "strategy_id")
        self.assertEqual([o.get("id") for o in opts], ["macd", "dma"])
        self.assertEqual([o.get("label") for o in opts], ["MACD 交叉", "DMA 双均线"])
        self.assertIn("TEXT:", provider.prompts[0])
        self.assertIn("macd|MACD crossover", provider.prompts[0])

    def test_clarify_polish_rejects_id_or_number_change(self) -> None:
        """改 option id 或 label 内数字 → 整卡英文原件。"""

        print("\n[TestAiHumanCardPolish] clarify label rollback")
        cards = [
            {
                "kind": "clarify",
                "text": "Pick a lookback of 20 bars.",
                "payload": {
                    "pending": [
                        {
                            "name": "window",
                            "options": [
                                {"id": "w20", "label": "20 bars"},
                                {"id": "w60", "label": "60 bars"},
                            ],
                        }
                    ],
                    "step_index": 1,
                    "step_total": 1,
                },
            }
        ]
        bad_id = (
            "TEXT:\n"
            "请选择回看窗口。\n"
            "LABELS:\n"
            "w20x|20 根K线\n"
            "w60|60 根K线\n"
        )
        bad_num = (
            "TEXT:\n"
            "请选择回看窗口。\n"
            "LABELS:\n"
            "w20|30 根K线\n"
            "w60|60 根K线\n"
        )
        provider = FakeLLMProvider(replies=[bad_id, bad_num])
        first = polish_human_cards(cards, provider=provider, query="帮我选窗口")
        first_out = next(item for item in first if item["kind"] == "clarify")
        print(" bad id text:", first_out["text"])
        print(" bad id labels:", [o.get("label") for o in first_out["payload"]["pending"][0]["options"]])
        self.assertEqual(first_out["text"], cards[0]["text"])
        self.assertEqual(
            [o.get("id") for o in first_out["payload"]["pending"][0]["options"]],
            ["w20", "w60"],
        )
        self.assertEqual(
            [o.get("label") for o in first_out["payload"]["pending"][0]["options"]],
            ["20 bars", "60 bars"],
        )
        second = polish_human_cards(cards, provider=provider, query="帮我选窗口")
        second_out = next(item for item in second if item["kind"] == "clarify")
        print(" bad num text:", second_out["text"])
        print(" bad num labels:", [o.get("label") for o in second_out["payload"]["pending"][0]["options"]])
        self.assertEqual(second_out["text"], cards[0]["text"])
        self.assertEqual(
            [o.get("label") for o in second_out["payload"]["pending"][0]["options"]],
            ["20 bars", "60 bars"],
        )

    def test_clarify_polish_rewrites_last_chance_without_options(self) -> None:
        """无 options 时 last chance 随 text 润色，数字保留。"""

        print("\n[TestAiHumanCardPolish] clarify last chance text")
        cards = [
            {
                "kind": "clarify",
                "text": (
                    "Still missing start_date.\n"
                    "Last chance: please provide valid values for the remaining fields."
                ),
                "payload": {
                    "pending": [{"name": "start_date", "label": "Start", "hint": "YYYYMMDD"}],
                    "step_index": 1,
                    "step_total": 1,
                },
            }
        ]
        zh = (
            "仍缺少 start_date。\n"
            "最后一次机会：请为剩余字段提供有效值。"
        )
        provider = FakeLLMProvider(replies=[zh])
        polished = polish_human_cards(cards, provider=provider, query="帮我下载日线")
        out = next(item for item in polished if item["kind"] == "clarify")
        print(" text:", out["text"])
        print(" pending name:", out["payload"]["pending"][0]["name"])
        self.assertEqual(out["text"], zh)
        self.assertIn("start_date", out["text"])
        self.assertEqual(out["payload"]["pending"][0]["name"], "start_date")
        self.assertNotIn("TEXT:", provider.prompts[0])

    def test_clarify_polish_rewrites_date_labels_and_keeps_format(self) -> None:
        """自由输入的日期格可改 label 与 hint，format 和 example 不动。"""

        print("\n[TestAiHumanCardPolish] 日期格润色保留格式")
        cards = [
            {
                "kind": "clarify",
                "text": "Provide at least one of start or end.",
                "payload": {
                    "pending": [
                        {
                            "name": "start",
                            "label": "Start date",
                            "hint": "The first day of the range.",
                            "format": "YYYYMMDD",
                            "example": "20250101",
                        },
                        {
                            "name": "end",
                            "label": "End date",
                            "hint": "The last day of the range.",
                            "format": "YYYYMMDD",
                            "example": "20251231",
                        },
                    ],
                    "step_index": 1,
                    "step_total": 2,
                },
            }
        ]
        reply = (
            "TEXT:\n"
            "请至少给出 start 或 end。\n"
            "FIELDS:\n"
            "start|起始日期|区间的第一天\n"
            "end|结束日期|区间的最后一天\n"
        )
        provider = FakeLLMProvider(replies=[reply, reply.replace("start|", "begin|", 1)])
        polished = polish_human_cards(cards, provider=provider, query="取 000300.SH 的 close")
        out = next(item for item in polished if item["kind"] == "clarify")
        pending = out["payload"]["pending"]
        print(" text:", out["text"])
        print(" rows:", [(item.get("name"), item.get("label"), item.get("hint"), item.get("format"), item.get("example")) for item in pending])
        self.assertEqual(out["text"], "请至少给出 start 或 end。")
        self.assertEqual([item.get("name") for item in pending], ["start", "end"])
        self.assertEqual([item.get("label") for item in pending], ["起始日期", "结束日期"])
        self.assertEqual([item.get("hint") for item in pending], ["区间的第一天", "区间的最后一天"])
        self.assertEqual([item.get("format") for item in pending], ["YYYYMMDD", "YYYYMMDD"])
        self.assertEqual([item.get("example") for item in pending], ["20250101", "20251231"])
        rolled = polish_human_cards(cards, provider=provider, query="取 000300.SH 的 close")
        rolled_out = next(item for item in rolled if item["kind"] == "clarify")
        print(" rolled text:", rolled_out["text"])
        self.assertEqual(rolled_out["text"], cards[0]["text"])
        self.assertEqual(rolled_out["payload"]["pending"][0]["label"], "Start date")
        self.assertEqual(rolled_out["payload"]["pending"][0]["example"], "20250101")

    def test_attach_human_cards_stores_chinese_plan_ready(self) -> None:
        """装配层把通过校验的中文 plan_ready 写入 session。"""

        print("\n[TestAiHumanCardPolish] attach wiring")
        with tempfile.TemporaryDirectory() as temp_dir:
            provider = FakeLLMProvider(replies=["placeholder"])
            asst = QteasyAssistant(
                provider=provider,
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            payload = {
                "run_id": "run_demo",
                "plan": {
                    "plan_id": "plan_demo",
                    "user_query": "列出内置策略",
                    "steps": [
                        {
                            "step_id": "s1",
                            "skill_name": "qt.ai.strategy_meta.list",
                            "inputs": {},
                            "side_effects": {"description": "readonly"},
                        }
                    ],
                },
                "execution": {"status": "dry_run", "steps": []},
            }
            preview = project_human_cards(
                payload,
                requested_mode="plan",
                query="列出内置策略",
                registry=asst.registry,
            )
            ready = next(item for item in preview if item["kind"] == "plan_ready")
            provider.replies = [ready["text"].replace("Plan ready.", "计划已就绪。")]
            session = ConversationState.empty("s-polish")
            asst._attach_human_cards(
                payload,
                query="列出内置策略",
                requested_mode="plan",
                session=session,
            )
            stored = asst.session_store.load("s-polish")
            text = next(item["text"] for item in stored.messages if item["kind"] == "plan_ready")
            print(" stored plan_ready:\n", text)
            self.assertIn("计划已就绪。", text)
            self.assertIn("plan_demo", text)


if __name__ == "__main__":
    unittest.main()
