# coding=utf-8
# ======================================
# File: test_ai_04_a6_slots_from_graph.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-11-03
# Desc:
# 0.4 A6：槽从步骤图投影。意图与填槽分开，
# 澄清由系统出题，模型只润色卡片文字。
# ======================================

import json
import tempfile
import unittest

from qteasy_ai.app import QteasyAssistant, build_default_registry
from qteasy_ai.human_card import clarification_needs_answer, project_human_cards
from qteasy_ai.memory_store import MemoryStore
from qteasy_ai.plan_markdown import tool_plan_to_markdown
from qteasy_ai.planner import Planner
from qteasy_ai.provider import FakeLLMProvider
from qteasy_ai.session import ConversationState
from tests.parse_protocol import open_parsed, protocol_reply
from qteasy_ai.slot_graph import (
    accept_slot_value,
    apply_polish_text,
    dtype_tokens,
    strategy_id_options,
    table_option_ids,
)


def _pending(plan):
    """澄清卡上的 pending。"""

    blob = (plan.assumptions or {}).get("clarification") or {}
    return [item for item in (blob.get("pending") or []) if isinstance(item, dict)]


def _pending_names(plan):
    """pending 槽名。"""

    return [str(item.get("name") or "") for item in _pending(plan)]


class TestAi04A6SlotsFromGraph(unittest.TestCase):
    """槽从步骤图来：投影、填槽、澄清与未解。"""

    def setUp(self) -> None:
        self.registry = build_default_registry()

    def test_intent_and_fill_are_separate_calls(self) -> None:
        """有模型时意图与填槽分两次；润色不能改槽名或选项。"""

        print("\n[TestAi04A6] 意图与填槽分开，润色失败则保留英文")
        screen = "筛股 20d 跌 10% 银行业"
        polish = {
            "confirm_prompt": "请确认这些字段。",
            "pending": [
                {
                    "name": "extra_slot",
                    "hint": "不该出现",
                    "options": [{"id": "drawdown", "label": "回撤"}, {"id": "flat", "label": "持平"}],
                }
            ],
        }
        fake = FakeLLMProvider(
            replies=[
                protocol_reply(screen, "research.screen"),
                json.dumps(
                    {
                        "industry": "银行业",
                        "lookback_days": 20,
                        "threshold": 0.1,
                        "metric": "drawdown",
                        "confidence": {
                            "industry": "confirmed",
                            "lookback_days": "confirmed",
                            "threshold": "confirmed",
                            "metric": "confirmed",
                        },
                    },
                    ensure_ascii=False,
                ),
                json.dumps(polish, ensure_ascii=False),
            ]
        )
        plan = Planner(self.registry, provider=fake, env_facts={}).build_plan(screen, mode="plan")
        fill_prompts = [text for text in fake.prompts if text.startswith("Slot protocol.")]
        slot_lines = [
            line.split(":", 1)[1].strip().split()[0]
            for text in fill_prompts
            for line in text.splitlines()
            if line.startswith("slot:")
        ]
        print(" jobs:", plan.planner_trace.get("intent_job"))
        print(" fill prompts:", len(fill_prompts))
        print(" slot lines:", slot_lines)
        print(" skills:", [step.skill_name for step in plan.steps])
        catalogs = [text for text in fake.prompts if text.startswith("Official and system Job ids:")]
        self.assertIn("User sentence:", fake.prompts[0])
        self.assertIn(screen, fake.prompts[0])
        self.assertEqual(len(catalogs), 0)
        self.assertEqual(len(fill_prompts), 1)
        self.assertIn("industry", slot_lines)
        self.assertIn("threshold", slot_lines)
        self.assertIn("metric", slot_lines)
        self.assertIn("lookback_days", slot_lines)
        self.assertNotIn("supported_skill", slot_lines)
        self.assertNotIn("fast", slot_lines)
        self.assertNotIn("slow", slot_lines)
        print(" screen inputs:", plan.steps[0].inputs)
        self.assertEqual(plan.steps[0].skill_name, "qt.ai.research.universe_filter")
        filled = json.dumps(
            [step.inputs for step in plan.steps],
            ensure_ascii=False,
            default=str,
        )
        self.assertIn("银行业", filled)
        self.assertIn("0.1", filled)
        self.assertIn("drawdown", filled)

        bare = "筛股 20d 10% 银行业"
        bad_polish = {
            "confirm_prompt": "请选择涨跌方向。",
            "pending": [
                {
                    "name": "metric",
                    "hint": "选择回撤或上涨。",
                    "options": [
                        {"id": "drawdown", "label": "回撤"},
                        {"id": "gain", "label": "上涨"},
                        {"id": "flat", "label": "持平"},
                    ],
                }
            ],
        }
        chinese = FakeLLMProvider(
            replies=[
                protocol_reply(bare, "research.screen"),
                json.dumps({
                    "industry": "银行业",
                    "lookback_days": 20,
                    "threshold": 0.1,
                    "confidence": {
                        "industry": "confirmed",
                        "lookback_days": "confirmed",
                        "threshold": "confirmed",
                    },
                }, ensure_ascii=False),
                json.dumps({
                    "questions": [{
                        "name": "metric",
                        "explanation": "Choose a direction.",
                        "options": [
                            {"id": "drawdown", "label": "drawdown"},
                            {"id": "gain", "label": "gain"},
                        ],
                        "open": {"label": "Other"},
                    }]
                }, ensure_ascii=False),
            ]
        )
        chinese_plan = Planner(self.registry, provider=chinese, env_facts={}).build_plan(bare, mode="plan")
        metric = _pending(chinese_plan)[0]
        labels = [str(item.get("label") or "") for item in metric.get("options") or []]
        print(" card hint:", metric.get("hint"), "labels:", labels)
        self.assertEqual(metric.get("name"), "metric")
        self.assertEqual([str(item.get("id")) for item in metric.get("options") or []], ["drawdown", "gain"])
        self.assertNotIn("flat", labels)
        self.assertNotIn("回撤", labels)

        english_blob = {
            "confirm_prompt": "Choose drawdown or gain.",
            "pending": [
                {
                    "name": "metric",
                    "label": "Metric",
                    "hint": "Choose drawdown or gain.",
                    "error": "",
                    "options": [
                        {"id": "drawdown", "label": "drawdown"},
                        {"id": "gain", "label": "gain"},
                    ],
                }
            ],
        }
        kept = apply_polish_text(english_blob, json.dumps(bad_polish, ensure_ascii=False), bare)
        print(" rejected polish prompt:", kept.get("confirm_prompt"))
        self.assertEqual(kept.get("confirm_prompt"), "Choose drawdown or gain.")
        self.assertEqual(len(kept["pending"][0]["options"]), 2)

        none_plan = Planner(self.registry, env_facts={}).build_plan(screen, mode="plan")
        print(" no provider skills:", [step.skill_name for step in none_plan.steps])
        none_blob = json.dumps(
            [step.inputs for step in none_plan.steps],
            ensure_ascii=False,
            default=str,
        )
        print(" no provider inputs:", none_blob)
        self.assertEqual(none_plan.steps[0].skill_name, "qt.ai.system.fallback")
        self.assertNotEqual(none_plan.steps[0].inputs.get("metric"), "drawdown")
        self.assertNotIn("industry", none_plan.steps[0].inputs)

    def test_clicked_option_conflict_keeps_other_slots(self) -> None:
        """点选留在填槽提示里。有模型时候选跟协议，原句不补未交的槽。"""

        print("\n[TestAi04A6] 点选留在提示，候选跟协议")
        session = ConversationState.empty("a6-option")
        session.start_task(query="筛股 20d 10% 银行业", job="research.screen")
        fake = FakeLLMProvider(replies=[json.dumps(
            {"metric": "gain", "confidence": {"metric": "confirmed"}},
            ensure_ascii=False,
        )])
        plan = Planner(self.registry, provider=fake, env_facts={}).build_plan(
            "筛股 20d 10% 银行业",
            mode="plan",
            session=session,
            skip_classify=True,
            card_text={"metric": "drawdown"},
        )
        pending = _pending(plan)
        accepted = (plan.assumptions or {}).get("accepted_steps") or []
        industries = [
            (row.get("inputs") or {}).get("industry")
            for row in accepted
            if isinstance(row, dict)
        ]
        metrics = [
            (row.get("inputs") or {}).get("metric")
            for row in accepted
            if isinstance(row, dict)
        ]
        prompt = next((text for text in fake.prompts if text.startswith("Slot protocol.")), "")
        print(" pending:", [item.get("name") for item in pending])
        print(" metrics:", metrics)
        print(" prompt has drawdown:", "drawdown" in prompt)
        print(" accepted industries:", industries)
        self.assertIn("drawdown", prompt)
        self.assertNotIn("metric", [item.get("name") for item in pending])
        self.assertIn("gain", metrics)
        self.assertNotIn("drawdown", metrics)
        self.assertNotIn("银行业", industries)

    def test_screen_heuristic_and_followup(self) -> None:
        """无模型筛股：20 日、0.1、银行业、方向；裸百分数只问 metric。"""

        print("\n[TestAi04A6] 无模型筛股与行业补答")
        planner = Planner(self.registry, env_facts={})
        for phrase in (
            "筛股 20 days 跌 10% 银行业",
            "筛股 20日 涨 10% 银行业",
            "筛股 20d 10% 银行业",
            "筛股 20d 跌 10%",
        ):
            plan = planner.build_plan(phrase, mode="plan")
            blob = json.dumps(
                (plan.assumptions or {}).get("accepted_steps") or [],
                ensure_ascii=False,
                default=str,
            )
            print(" phrase:", phrase)
            print(" skills:", [step.skill_name for step in plan.steps], "pending:", _pending_names(plan))
            print(" accepted:", blob)
            self.assertEqual(plan.steps[0].skill_name, "qt.ai.system.fallback")
            self.assertNotIn("银行业", blob)
            self.assertNotIn("drawdown", blob)
            self.assertNotIn("gain", blob)

        state = ConversationState.empty("a6-screen")
        state.start_task(query="筛股 20d 跌 10%", job="research.screen")
        state.set_slot("industry", "银行业", source="user", confirmed=True)
        followed = planner.build_plan("银行业", session=state, skip_classify=True)
        accepted_follow = (followed.assumptions or {}).get("accepted_steps") or []
        universe = next(
            (row for row in accepted_follow if row.get("skill_name") == "qt.ai.research.universe_filter"),
            {},
        )
        print(" followed skills:", [row.get("skill_name") for row in accepted_follow])
        print(" followed industry:", (universe.get("inputs") or {}).get("industry"))
        print(" followed pending:", _pending_names(followed))
        self.assertEqual((universe.get("inputs") or {}).get("industry"), "银行业")
        self.assertNotIn("industry", _pending_names(followed))
        self.assertIn(
            "qt.ai.research.price_predicate",
            [row.get("skill_name") for row in accepted_follow],
        )

        bad = planner.build_plan("筛股 回看 abc 跌 10% 银行业", mode="plan")
        print(" bad lookback pending:", _pending_names(bad))
        self.assertNotIn("lookback_days", _pending_names(bad))
        self.assertNotIn("abc", [step.inputs.get("lookback_days") for step in bad.steps])
        rejected = accept_slot_value(
            {"name": "lookback_days", "type": "integer"},
            "abc",
            "abc",
        )
        print(" card reject:", rejected)
        self.assertIsNone(rejected)

    def test_dtype_tokens_do_not_split_industry(self) -> None:
        """industry 里的 name 子串不是第二个词；对不上的 name 要被点名。"""

        print("\n[TestAi04A6] 数据类型整词")
        tokens = dtype_tokens("get_static_data industry for 000001.SZ")
        both = dtype_tokens("get_static_data industry and name for 000001.SZ")
        print(" industry tokens:", tokens)
        print(" both tokens:", both)
        self.assertEqual(tokens, ["industry"])
        self.assertEqual(both, ["industry", "name"])

        planner = Planner(self.registry, env_facts={})
        plan = planner.build_plan("get_static_data industry and name for 000001.SZ", mode="plan")
        print(" skill:", plan.steps[0].skill_name)
        print(" pending:", _pending(plan))
        self.assertNotEqual(plan.steps[0].skill_name, "qt.ai.data.static")
        blob = json.dumps(plan.assumptions.get("clarification") or {}, ensure_ascii=False)
        print(" clarification:", blob)
        self.assertNotEqual(plan.steps[0].inputs.get("names"), "industry")

        fetch = "please fetch industry and name for 000001.SZ"
        fake = FakeLLMProvider(
            replies=[
                protocol_reply(fetch, "data.read"),
                json.dumps(
                    {
                        "names": "industry,stock_name",
                        "shares": "000001.SZ",
                        "confidence": {"names": "confirmed", "shares": "confirmed"},
                    },
                    ensure_ascii=False,
                ),
            ]
        )
        canned = Planner(self.registry, provider=fake, env_facts={}).build_plan(
            "please fetch industry and name for 000001.SZ",
            mode="plan",
        )
        print(" canned skill:", canned.steps[0].skill_name, canned.steps[0].inputs)
        self.assertEqual(canned.steps[0].skill_name, "qt.ai.data.static")
        self.assertEqual(canned.steps[0].inputs.get("names"), "industry,stock_name")

    def test_unresolved_cards_have_no_supported_skill(self) -> None:
        """对不上的话给出恢复卡；非法 open 仍没有待填槽，也没有 supported_skill。"""

        print("\n[TestAi04A6] 意图未解恢复卡与非法 open")
        planner = Planner(self.registry, env_facts={})
        zh = "取日线、出一页图"
        for query in ("please fetch …", "xyzzy unmatched formula 12345", zh):
            plan = planner.build_plan(query, mode="plan")
            row = _pending(plan)[0]
            option_ids = [str(item.get("id") or "") for item in (row.get("options") or [])]
            prompt = str((plan.assumptions.get("clarification") or {}).get("confirm_prompt") or "")
            print(" query:", query)
            print(" missing:", plan.steps[0].inputs.get("missing_info"))
            print(" pending:", _pending_names(plan), option_ids)
            print(" prompt:", prompt)
            self.assertEqual(plan.steps[0].skill_name, "qt.ai.system.fallback")
            self.assertNotEqual(plan.steps[0].inputs.get("missing_info"), "supported_skill")
            self.assertNotIn("supported_skill", _pending_names(plan))
            self.assertEqual(_pending_names(plan), ["intent"])
            self.assertEqual(plan.steps[0].inputs.get("missing_info"), "intent")
            self.assertIn("confirm_open_intent", option_ids)
            self.assertEqual((row.get("open") or {}).get("label"), "Your own open intent")
            self.assertNotIn("supported_skill", prompt)
            self.assertNotIn("compose_open", option_ids)

        too_many = [
            {"skill_name": "qt.ai.data.kline", "inputs": {"shares": "000300.SH"}},
            {"skill_name": "qt.ai.hp.returns", "inputs": {}},
            {"skill_name": "qt.ai.hp.volatility", "inputs": {}},
            {"skill_name": "qt.ai.hp.plot", "inputs": {"page": 1}},
        ]
        rejected_query = "取日线、算收益、出一页图"
        fake = FakeLLMProvider(replies=[json.dumps({"steps": too_many})])
        rejected = Planner(self.registry, provider=fake, env_facts={}).build_plan(
            rejected_query,
            mode="plan",
            parsed=open_parsed(rejected_query),
        )
        print(" open reason:", rejected.steps[0].inputs.get("reason"))
        print(" open pending:", _pending_names(rejected))
        self.assertEqual(rejected.steps[0].inputs.get("reason"), "open_too_many_steps")
        self.assertEqual(_pending_names(rejected), ["recover"])
        self.assertTrue(clarification_needs_answer(rejected.assumptions.get("clarification")))
        self.assertNotEqual(rejected.steps[0].inputs.get("missing_info"), "supported_skill")
        self.assertIn("open_too_many_steps", str((rejected.assumptions.get("clarification") or {}).get("confirm_prompt")))
        rejected_cards = project_human_cards(
            {
                "plan": {
                    "user_query": "取日线、算收益、出一页图",
                    "assumptions": {"clarification": rejected.assumptions.get("clarification")},
                    "steps": [],
                },
                "execution": {"status": "dry_run", "steps": []},
            },
            requested_mode="plan",
            query="取日线、算收益、出一页图",
            include_user_text=False,
        )
        rejected_kinds = [item.get("kind") for item in rejected_cards]
        print(" open cards:", rejected_kinds)
        self.assertIn("clarify", rejected_kinds)
        self.assertNotIn("error", rejected_kinds)

        steps = [
            {"skill_name": "qt.ai.data.kline", "inputs": {"shares": "000300.SH"}},
            {"skill_name": "qt.ai.hp.returns", "inputs": {}, "depends_on": ["step_1"]},
            {"skill_name": "qt.ai.hp.plot", "inputs": {"page": 1}, "depends_on": ["step_2"]},
        ]
        opened_query = "取 000300.SH 日线、算收益、出一页图"
        opened = FakeLLMProvider(
            replies=[
                json.dumps({"steps": steps}),
                json.dumps({"shares": "000300.SH", "confidence": {"shares": "confirmed"}}),
            ]
        )
        dry = Planner(self.registry, provider=opened, env_facts={}).build_plan(
            opened_query,
            mode="plan",
            parsed=open_parsed(opened_query),
        )
        print(" open skills:", [step.skill_name for step in dry.steps], dry.execution_mode)
        print(" kline pending:", _pending_names(dry))
        self.assertEqual(dry.execution_mode, "dry_run")
        self.assertLessEqual(len(dry.steps), 3)
        self.assertEqual(
            [step.skill_name for step in dry.steps],
            ["qt.ai.data.kline", "qt.ai.hp.returns", "qt.ai.hp.plot"],
        )
        self.assertNotIn("start", _pending_names(dry))
        self.assertNotIn("end", _pending_names(dry))

    def test_open_history_contract_normalizes_and_asks(self) -> None:
        """历史图上的非法取值要收成契约值；缺列名时追问，空窗口不再追问日期。"""

        print("\n[TestAi04A6] 开放历史图按契约验收")
        rough = [
            {
                "skill_name": "qt.ai.data.history",
                "inputs": {
                    "freq": "D",
                    "shares": "000300.SH",
                    "htype_names": "['日线']",
                    "asset_type": "指数",
                },
            },
            {"skill_name": "qt.ai.hp.returns", "inputs": {"method": "pct_change"}},
            {"skill_name": "qt.ai.hp.plot", "inputs": {"shares": "000300.SH"}},
        ]
        asked = "取 000300.SH 日线，算收益，再出一页图"
        fake = FakeLLMProvider(
            replies=[
                json.dumps({"steps": rough}, ensure_ascii=False),
                json.dumps({
                    "shares": "000300.SH",
                    "freq": "d",
                    "confidence": {"shares": "confirmed", "freq": "confirmed"},
                }),
                json.dumps({
                    "questions": [{
                        "name": "htype_names",
                        "explanation": "Which column?",
                        "options": [{"id": "close", "label": "close"}],
                        "open": {"label": "Other"},
                    }]
                }, ensure_ascii=False),
            ]
        )
        plan = Planner(self.registry, provider=fake, env_facts={}).build_plan(
            asked,
            mode="plan",
            parsed=open_parsed(asked),
        )
        protocol = next(text for text in fake.prompts if str(text).startswith("Slot protocol"))
        protocol_slots = [
            line.split()[1] for line in protocol.splitlines() if line.startswith("slot:")
        ]
        print(" protocol slots:", protocol_slots)
        self.assertIn("shares", protocol_slots)
        self.assertIn("freq", protocol_slots)
        self.assertIn("htype_names", protocol_slots)
        print(" pending:", _pending_names(plan))
        print(" skill:", plan.steps[0].skill_name)
        self.assertEqual(plan.steps[0].skill_name, "qt.ai.system.fallback")
        self.assertIn("htype_names", _pending_names(plan))
        accepted = {
            row["step_id"]: row
            for row in ((plan.assumptions or {}).get("accepted_steps") or [])
        }
        history = (accepted.get("step_1") or {}).get("inputs") or {}
        print(" history:", history)
        print(" depends:", accepted.get("step_2", {}).get("depends_on"), accepted.get("step_3", {}).get("depends_on"))
        self.assertEqual(history.get("freq"), "d")
        self.assertNotIn("asset_type", history)
        self.assertNotIn("htype_names", history)
        self.assertNotIn("日线", json.dumps(history, ensure_ascii=False))
        self.assertNotIn("指数", json.dumps(history, ensure_ascii=False))
        self.assertEqual((accepted.get("step_2") or {}).get("depends_on"), ["step_1"])
        self.assertEqual((accepted.get("step_3") or {}).get("depends_on"), ["step_2"])
        digest = [text for text in fake.prompts if text.startswith("Allowed skills:")]
        print(" digest lines:", len(digest))
        self.assertTrue(digest)
        self.assertIn("Skill contracts:", digest[0])
        self.assertIn("any_of=start|end", digest[0])
        self.assertIn("needs_upstream", digest[0])

        ready = [
            {
                "skill_name": "qt.ai.data.history",
                "inputs": {
                    "freq": "D",
                    "shares": "000300.SH",
                    "htype_names": "close",
                    "asset_type": "指数",
                    "start": "20240101",
                },
            },
            {"skill_name": "qt.ai.hp.returns", "inputs": {"method": "pct_change"}},
            {"skill_name": "qt.ai.hp.plot", "inputs": {"shares": "000300.SH"}},
        ]
        ready_query = "取 000300.SH 从 20240101 起的日线，算收益，再出一页图"
        opened = FakeLLMProvider(
            replies=[
                json.dumps({"steps": ready}, ensure_ascii=False),
                json.dumps(
                    {
                        "shares": "000300.SH",
                        "freq": "d",
                        "htype_names": "close",
                        "start": "20240101",
                        "confidence": {
                            "shares": "confirmed",
                            "freq": "confirmed",
                            "htype_names": "confirmed",
                            "start": "confirmed",
                        },
                    }
                ),
            ]
        )
        dry = Planner(self.registry, provider=opened, env_facts={}).build_plan(
            ready_query,
            mode="plan",
            parsed=open_parsed(ready_query),
        )
        print(" dry skills:", [step.skill_name for step in dry.steps], dry.execution_mode)
        print(" dry inputs:", dry.steps[0].inputs)
        print(" dry depends:", [list(step.depends_on) for step in dry.steps])
        self.assertEqual(dry.execution_mode, "dry_run")
        self.assertEqual(dry.steps[0].skill_name, "qt.ai.data.history")
        self.assertEqual(dry.steps[0].inputs.get("htype_names"), "close")
        self.assertEqual(dry.steps[0].inputs.get("freq"), "d")
        self.assertNotIn("asset_type", dry.steps[0].inputs)
        self.assertEqual(dry.steps[0].inputs.get("start"), "20240101")
        self.assertNotIn("htype_names", _pending_names(dry))
        self.assertNotIn("start", _pending_names(dry))
        self.assertNotIn("end", _pending_names(dry))

    def test_refill_strategy_options_factor_ic_and_fast_slow(self) -> None:
        """下载问 start/end；策略选项按字母序；因子 IC 与 fast/slow 不动。"""

        print("\n[TestAi04A6] 日期槽、策略选项、因子 IC、fast/slow")
        refill = Planner(self.registry, env_facts={}).build_plan(
            "download A-share daily data to local datasource",
            mode="plan",
        )
        print(" refill pending:", _pending(refill))
        print(" refill missing:", refill.steps[0].inputs.get("missing_info"))
        self.assertEqual(_pending_names(refill), ["start", "end"])
        self.assertNotEqual(refill.steps[0].inputs.get("missing_info"), "date_range")
        constraint = str(_pending(refill)[0].get("constraint") or "")
        self.assertIn("Unbounded full-history download is not allowed", constraint)

        meta = Planner(self.registry, env_facts={}).build_plan("列出策略参数", mode="plan")
        options = [str(item.get("id") or "") for item in (_pending(meta)[0].get("options") or [])]
        print(" strategy options:", options)
        self.assertEqual(_pending_names(meta), ["strategy_id"])
        self.assertEqual(_pending(meta)[0].get("prompt"), "Strategy")
        self.assertEqual(options, strategy_id_options())
        self.assertEqual(options, sorted(options))
        self.assertNotEqual(options, ["macd", "dma", "bband", "rsi", "kdj"])

        tables = table_option_ids()
        print(" table options:", tables)
        self.assertLessEqual(len(tables), 5)
        from qteasy.datatables import TABLE_MASTERS

        self.assertEqual(tables, [str(key) for key in list(TABLE_MASTERS)[:5]])

        factor = Planner(self.registry, env_facts={}).build_plan("factor ic", mode="plan")
        print(" factor pending:", _pending_names(factor))
        self.assertEqual(
            _pending_names(factor),
            ["factor_htype", "return_htype", "shares", "start", "end"],
        )
        factor_rows = _pending(factor)
        print(" factor prompts:", [(row.get("name"), row.get("prompt")) for row in factor_rows])
        self.assertTrue(all(row.get("prompt") and row.get("prompt") == row.get("error") for row in factor_rows))

        builder = Planner(self.registry, env_facts={}).build_plan("写一个双均线金叉策略", mode="plan")
        print(" builder pending:", _pending_names(builder), builder.steps[0].inputs.get("reason"))
        self.assertEqual(builder.steps[0].inputs.get("reason"), "ma_periods_missing")
        self.assertEqual(_pending_names(builder), ["fast", "slow"])
        self.assertIn("fast", str(builder.steps[0].inputs.get("missing_info") or ""))

        integer_bad = accept_slot_value(
            {"name": "lookback_days", "type": "integer"},
            "abc",
            "abc",
        )
        integer_ok = accept_slot_value(
            {"name": "lookback_days", "type": "integer"},
            "20",
            "20",
        )
        unknown = accept_slot_value(
            {"name": "mystery", "type": "string"},
            "abc",
            "abc",
        )
        print(" integer bad:", integer_bad)
        print(" integer ok:", integer_ok)
        print(" unknown:", unknown)
        self.assertIsNone(integer_bad)
        self.assertEqual(integer_ok, 20)
        self.assertEqual(unknown, "abc")

        freq = self.registry.get_metadata("qt.ai.data.kline").inputs_schema["freq"]
        metric = self.registry.get_metadata("qt.ai.research.price_predicate").inputs_schema["metric"]
        print(" freq enum:", freq.get("enum"), freq.get("enum_strict"))
        print(" metric enum:", metric.get("enum"), metric.get("enum_strict"))
        self.assertEqual(freq.get("enum"), ["d", "w", "m"])
        self.assertFalse(freq.get("enum_strict"))
        self.assertEqual(metric.get("enum"), ["drawdown", "gain"])
        self.assertTrue(metric.get("enum_strict"))

    def test_depends_resolve_to_earlier_step_id(self) -> None:
        """依赖写成唯一的上游技能名时收成步骤号；对不上则整单拒绝。"""

        print("\n[TestAi04A6] 依赖收成更早的步骤号")
        linked = [
            {"skill_name": "qt.ai.data.kline", "inputs": {"shares": "000300.SH"}},
            {"skill_name": "qt.ai.hp.returns", "inputs": {}, "depends_on": ["qt.ai.data.kline"]},
        ]
        linked_query = "取 000300.SH 日线再算收益"
        fake = FakeLLMProvider(
            replies=[
                json.dumps({"steps": linked}),
                json.dumps({"shares": "000300.SH", "confidence": {"shares": "confirmed"}}),
            ]
        )
        plan = Planner(self.registry, provider=fake, env_facts={}).build_plan(
            linked_query,
            mode="plan",
            parsed=open_parsed(linked_query),
        )
        print(" skills:", [step.skill_name for step in plan.steps])
        print(" depends:", [list(step.depends_on) for step in plan.steps])
        print(" mode:", plan.execution_mode)
        self.assertEqual(plan.execution_mode, "dry_run")
        self.assertEqual(
            [step.skill_name for step in plan.steps],
            ["qt.ai.data.kline", "qt.ai.hp.returns"],
        )
        self.assertEqual(list(plan.steps[0].depends_on), [])
        self.assertEqual(list(plan.steps[1].depends_on), ["step_1"])
        md = tool_plan_to_markdown(plan)
        print(" edge:", "step_1 --> step_2" in md)
        self.assertIn("step_1 --> step_2", md)
        open_systems = [text for text in fake.system_prompts if "depends_on" in text]
        print(" open system mentions step_1:", any("step_1" in text for text in open_systems))
        self.assertTrue(open_systems)
        self.assertIn("step_1", open_systems[0])
        self.assertIn("step_id", open_systems[0])

        ambiguous = [
            {"skill_name": "qt.ai.data.kline", "inputs": {"shares": "000300.SH"}},
            {"skill_name": "qt.ai.data.kline", "inputs": {"shares": "000001.SZ"}},
            {"skill_name": "qt.ai.hp.returns", "inputs": {}, "depends_on": ["qt.ai.data.kline"]},
        ]
        unknown = [
            {"skill_name": "qt.ai.data.kline", "inputs": {"shares": "000300.SH"}},
            {"skill_name": "qt.ai.hp.returns", "inputs": {}, "depends_on": ["step_9"]},
        ]
        forward = [
            {
                "skill_name": "qt.ai.data.kline",
                "inputs": {"shares": "000300.SH"},
                "depends_on": ["step_2"],
            },
            {"skill_name": "qt.ai.hp.returns", "inputs": {}},
        ]
        for label, steps in (("ambiguous", ambiguous), ("unknown", unknown), ("forward", forward)):
            depend_query = "取 000300.SH 日线再算收益"
            opened = FakeLLMProvider(replies=[json.dumps({"steps": steps})])
            rejected = Planner(self.registry, provider=opened, env_facts={}).build_plan(
                depend_query,
                mode="plan",
                parsed=open_parsed(depend_query),
            )
            reason = rejected.steps[0].inputs.get("reason")
            print(" ", label, rejected.steps[0].skill_name, reason, _pending_names(rejected))
            self.assertEqual(rejected.steps[0].skill_name, "qt.ai.system.fallback")
            self.assertEqual(reason, "unresolved_depends")
            self.assertEqual(_pending_names(rejected), [])
            self.assertFalse(clarification_needs_answer((rejected.assumptions or {}).get("clarification")))
            depend_cards = project_human_cards(
                {
                    "plan": {
                        "user_query": "取 000300.SH 日线再算收益",
                        "assumptions": {"clarification": (rejected.assumptions or {}).get("clarification")},
                        "steps": [],
                    },
                    "execution": {"status": "dry_run", "steps": []},
                },
                requested_mode="plan",
                query="取 000300.SH 日线再算收益",
                include_user_text=False,
            )
            depend_kinds = [item.get("kind") for item in depend_cards]
            print(" ", label, "cards:", depend_kinds)
            self.assertIn("error", depend_kinds)
            self.assertNotIn("clarify", depend_kinds)

        empty = [
            {"skill_name": "qt.ai.data.kline", "inputs": {"shares": "000300.SH"}},
            {"skill_name": "qt.ai.hp.returns", "inputs": {}},
        ]
        bound_query = "取 000300.SH 日线再算收益"
        bound = FakeLLMProvider(
            replies=[
                json.dumps({"steps": empty}),
                json.dumps({"shares": "000300.SH", "confidence": {"shares": "confirmed"}}),
            ]
        )
        dry = Planner(self.registry, provider=bound, env_facts={}).build_plan(
            bound_query,
            mode="plan",
            parsed=open_parsed(bound_query),
        )
        print(" empty depends:", [list(step.depends_on) for step in dry.steps], _pending_names(dry))
        self.assertEqual(dry.execution_mode, "dry_run")
        self.assertEqual(list(dry.steps[1].depends_on), ["step_1"])
        self.assertNotIn("start", _pending_names(dry))
        self.assertNotIn("end", _pending_names(dry))

    def test_date_rows_ask_one_field_with_format(self) -> None:
        """空历史窗口不再出日期题。下载起止仍各一题，且没有缺省选项。"""

        print("\n[TestAi04A6] 日期格各自发问")
        rough = [
            {
                "skill_name": "qt.ai.data.history",
                "inputs": {
                    "freq": "d",
                    "shares": "000300.SH",
                    "htype_names": "close",
                    "asset_type": "IDX",
                },
            },
            {"skill_name": "qt.ai.hp.returns", "inputs": {}},
        ]
        history_query = "取 000300.SH 的 close，算收益"
        fake = FakeLLMProvider(replies=[json.dumps({"steps": rough})])
        asked = Planner(self.registry, provider=fake, env_facts={}).build_plan(
            history_query,
            mode="plan",
            parsed=open_parsed(history_query),
        )
        rows = {str(item.get("name") or ""): item for item in _pending(asked)}
        print(" history pending:", list(rows))
        self.assertNotIn("start", rows)
        self.assertNotIn("end", rows)

        refill = Planner(self.registry, env_facts={}).build_plan(
            "download A-share daily data to local datasource",
            mode="plan",
        )
        refill_rows = {str(item.get("name") or ""): item for item in _pending(refill)}
        print(
            " refill rows:",
            {name: {key: refill_rows[name].get(key) for key in ("label", "hint", "format", "example", "constraint")} for name in ("start", "end")},
        )
        self.assertEqual([str(item.get("name") or "") for item in _pending(refill)], ["start", "end"])
        self._assert_distinct_date_rows(refill_rows, "Unbounded full-history download is not allowed.")
        for name in ("start", "end"):
            ids = [str(item.get("id") or "") for item in (refill_rows[name].get("options") or [])]
            print(" refill option ids:", name, ids)
            self.assertNotIn("default", ids)

    def test_strategy_id_answer_stays_a_slot_value(self) -> None:
        """点选的策略 id 写入该槽，不折成持仓项列表。"""

        print("\n[TestAi04A6] 策略 id 按题序写入")
        with tempfile.TemporaryDirectory() as temp_dir:
            asst = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            sid = "s-strategy-answer"
            first = asst.plan("列出策略参数", response_style="raw", session_id=sid)
            pending = ((first.get("plan") or {}).get("assumptions") or {}).get("clarification") or {}
            row = (pending.get("pending") or [{}])[0]
            print(" prompt:", row.get("prompt"), "name:", row.get("name"))
            self.assertEqual(row.get("name"), "strategy_id")
            self.assertEqual(row.get("prompt"), "Strategy")
            second = asst.plan("", response_style="raw", session_id=sid, answers=["macd"])
            after = asst.session_store.load(sid)
            slot = (after.task.slots or {}).get("strategy_id") if after.task else None
            value = None if slot is None else slot.value
            print(" strategy value:", value)
            print(" second job:", ((second.get("plan") or {}).get("planner_trace") or {}).get("intent_job"))
            self.assertEqual(value, "macd")
            self.assertNotIsInstance(value, list)

    def _assert_distinct_date_rows(self, rows, constraint_text: str) -> None:
        """两格题干、hint、例子不同，格式相同，组约束只在 constraint。"""

        start = rows["start"]
        end = rows["end"]
        print(" start:", start.get("label"), start.get("hint"), start.get("example"))
        print(" end:", end.get("label"), end.get("hint"), end.get("example"))
        self.assertNotEqual(start.get("label"), end.get("label"))
        self.assertNotEqual(start.get("hint"), end.get("hint"))
        self.assertNotEqual(start.get("example"), end.get("example"))
        self.assertEqual(start.get("format"), "YYYYMMDD")
        self.assertEqual(end.get("format"), "YYYYMMDD")
        self.assertTrue(str(start.get("example") or ""))
        self.assertTrue(str(end.get("example") or ""))
        self.assertIn(constraint_text, str(start.get("constraint") or ""))
        self.assertIn(constraint_text, str(end.get("constraint") or ""))
        self.assertNotIn(constraint_text, str(start.get("hint") or ""))
        self.assertNotIn(constraint_text, str(end.get("hint") or ""))


if __name__ == "__main__":
    unittest.main()
