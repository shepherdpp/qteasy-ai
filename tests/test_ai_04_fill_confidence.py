# coding=utf-8
# ======================================
# File: test_ai_04_fill_confidence.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-12-13
# Desc:
# 解释者填候选带上确认度。合法且待确认的值暂扣，
# 不写入步骤，也不放进拒绝，但计划不能就绪。
# ======================================

import inspect
import json
import tempfile
import unittest
from typing import Any, Dict, List

from qteasy_ai.app import QteasyAssistant, build_default_registry
from qteasy_ai.ask_engine import render_session_outline
from qteasy_ai.memory_store import MemoryStore
from qteasy_ai.planner import Planner
from qteasy_ai.provider import FakeLLMProvider
from qteasy_ai.session import ConversationState
from qteasy_ai.slot_graph import _fill_graph, _model_fill_candidates, _read_model_revision, _judge_slots

_YEARS = "将历史周期改为 3 年"
_PRIOR = "用工商银行和格力电器做一条等权组合"
_OLD_PLAN = "plan_old_executed"
_CODES = "600519.SH,000858.SZ"
_NOT_GIVEN = "用户未明确给出"
_FALLBACK = "qt.ai.system.fallback"


def _protocol(**overrides: Any) -> str:
    """一份合并解析协议。缺的键补成空。"""

    payload: Dict[str, Any] = {
        "job": "",
        "intent_text": "",
        "clarification_text": "",
        "open_intent": "",
        "task": "",
        "questions": [],
        "candidates": [],
        "relation": "",
        "plan_id": "",
        "fetch": "",
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


def _assistant(temp_dir: str, replies: List[str]) -> QteasyAssistant:
    """临时目录里的助手，按队列喂假模型。"""

    return QteasyAssistant(
        provider=FakeLLMProvider(replies=list(replies)),
        registry=build_default_registry(),
        memory_store=MemoryStore(base_dir=temp_dir),
    )


def _plan(result: Dict[str, Any]) -> Dict[str, Any]:
    """raw 结果里的计划。"""

    plan = result.get("plan") or {}
    return plan if isinstance(plan, dict) else {}


def _fill_prompt(provider: FakeLLMProvider) -> str:
    """这一轮里的填槽协议。"""

    for prompt in provider.prompts:
        if prompt.startswith("Slot protocol."):
            return prompt
    return ""


def _skills(plan: Dict[str, Any]) -> List[str]:
    """返回步骤的技能名。"""

    return [str(step.get("skill_name") or "") for step in (plan.get("steps") or []) if isinstance(step, dict)]


class TestAi04FillConfidence(unittest.TestCase):
    """确认度在进质检之前附上。质检不改写它。"""

    def test_outline_estimate_is_withheld_and_blocks_the_recipe(self) -> None:
        """已执行计划之后，提纲里的两只股票和估出的日期只暂扣。"""

        print("\n[TestAi04FillConfidence] 提纲估算暂扣")
        sentence = _YEARS
        replies = [
            _protocol(
                job="research.hold_compare",
                intent_text=sentence,
                task=sentence,
                relation="new",
            ),
            json.dumps(
                {
                    "shares": "601398.SH,000651.SZ",
                    "start": "20231213",
                    "confidence": {"shares": "pending", "start": "pending"},
                },
                ensure_ascii=False,
            ),
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = _assistant(temp_dir, replies)
            state = assistant.session_store.load("s-years")
            state.append_user_text(_PRIOR)
            state.append_messages(
                [
                    {
                        "kind": "mode_notice",
                        "text": "Task research.hold_compare",
                        "payload": {"plan_id": _OLD_PLAN, "stage_id": "match"},
                    },
                    {
                        "kind": "plan_ready",
                        "text": "旧计划就绪",
                        "payload": {"plan_id": _OLD_PLAN},
                    },
                    {
                        "kind": "result",
                        "text": "旧计划已跑完",
                        "payload": {"plan_id": _OLD_PLAN, "status": "success"},
                    },
                ]
            )
            state.start_task(query=_PRIOR, job="research.hold_compare")
            state.task.plan_id = _OLD_PLAN
            state.task.status = "done"
            assistant.session_store.save(state)
            prior = [dict(item) for item in state.messages if isinstance(item, dict)]
            outline = render_session_outline(
                assistant.planner.outline_from(prior)[1],
                fidelity="context",
            )
            print(" outline:", outline)
            plan_lines = [line for line in outline.splitlines() if line.startswith("plan:")]
            print(" plan lines:", plan_lines)
            self.assertIn("工商银行", outline)
            self.assertIn("格力电器", outline)
            self.assertTrue(plan_lines)
            self.assertNotIn("601398", "\n".join(plan_lines))
            self.assertNotIn("000651", "\n".join(plan_lines))
            before = [
                (item.get("kind"), item.get("text"))
                for item in state.messages
                if isinstance(item, dict)
            ]
            result = assistant.plan(sentence, response_style="raw", session_id="s-years", debug=True)
            plan = _plan(result)
            record = (plan.get("assumptions") or {}).get("fill_record") or {}
            withheld = record.get("withheld") or {}
            accepted_names = [
                str(item.get("name") or "")
                for item in (record.get("slots") or [])
                if isinstance(item, dict)
            ]
            debug_rows = (plan.get("planner_trace") or {}).get("fill_debug") or []
            reasons = {}
            for row in debug_rows:
                if isinstance(row, dict) and isinstance(row.get("reasons"), dict):
                    reasons.update(row["reasons"])
            fill = _fill_prompt(assistant.planner.provider)
            skills = _skills(plan)
            missing = ""
            for step in plan.get("steps") or []:
                if isinstance(step, dict) and step.get("skill_name") == _FALLBACK:
                    missing = str((step.get("inputs") or {}).get("missing_info") or "")
            after = assistant.session_store.load("s-years")
            kept = [
                (item.get("kind"), item.get("text"))
                for item in after.messages
                if isinstance(item, dict) and (item.get("kind"), item.get("text")) in before
            ]
            print(" withheld:", withheld)
            print(" accepted:", accepted_names, "reasons:", reasons)
            print(" skills:", skills, "missing:", missing)
            print(" plan id:", plan.get("plan_id"))
            print(" fill has names:", "工商银行" in fill, "格力电器" in fill)
            self.assertIn(sentence, fill)
            self.assertIn("工商银行", fill)
            self.assertIn("格力电器", fill)
            self.assertIn("shares", withheld)
            self.assertIn("start", withheld)
            self.assertNotIn("shares", accepted_names)
            self.assertNotIn("start", accepted_names)
            self.assertNotIn("shares", reasons)
            self.assertNotIn("start", reasons)
            self.assertNotIn("is not a YYYYMMDD", json.dumps(reasons, ensure_ascii=False))
            self.assertEqual(skills, [_FALLBACK])
            self.assertIn("shares", missing)
            self.assertIn("start", missing)
            self.assertNotEqual(plan.get("plan_id"), _OLD_PLAN)
            self.assertEqual(kept, before)
            blob = json.dumps(plan.get("steps") or [], ensure_ascii=False)
            self.assertNotIn("601398.SH", blob)
            self.assertNotIn("000651.SZ", blob)
            self.assertNotIn("20231213", blob)
            self.assertNotIn("600519", blob)
            self.assertNotIn("000858", blob)

    def test_confirmed_codes_are_accepted_without_a_suffix_scan(self) -> None:
        """原文里的完整代码标 confirmed，同一次质检收下，来源是用户。"""

        print("\n[TestAi04FillConfidence] 原文代码确认")
        sentence = f"输入 {_CODES} 做一条等权组合"
        replies = [
            _protocol(
                job="research.hold_compare",
                intent_text=sentence,
                task=sentence,
                relation="new",
            ),
            json.dumps(
                {
                    "shares": _CODES,
                    "confidence": {"shares": "confirmed"},
                },
                ensure_ascii=False,
            ),
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = _assistant(temp_dir, replies)
            result = assistant.plan(sentence, response_style="raw", session_id="s-confirm", debug=True)
            plan = _plan(result)
            record = (plan.get("assumptions") or {}).get("fill_record") or {}
            slots = [item for item in (record.get("slots") or []) if isinstance(item, dict)]
            shares = next((item for item in slots if item.get("name") == "shares"), {})
            print(" shares slot:", shares)
            print(" skills:", _skills(plan))
            self.assertEqual(shares.get("source"), "user")
            self.assertNotEqual(_skills(plan), [_FALLBACK])
            blob = json.dumps(shares.get("value"), ensure_ascii=False)
            self.assertIn("600519.SH", blob)
            self.assertIn("000858.SZ", blob)

    def test_null_required_shares_is_not_given(self) -> None:
        """空的必填代码是没给出。公司名仍然收不成代码。"""

        print("\n[TestAi04FillConfidence] 空代码与公司名")
        planner = Planner(build_default_registry(), provider=FakeLLMProvider(replies=['{"shares": null}']), env_facts={})
        step = planner._make_step(step_id="step_1", skill_name="qt.ai.data.kline", inputs={})
        _fill_graph(planner, [step], "看行情", None, "")
        reasons = dict((planner._fill_debug_entry or {}).get("reasons") or {})
        print(" null reasons:", reasons)
        self.assertEqual(reasons.get("shares"), _NOT_GIVEN)
        company = Planner(
            build_default_registry(),
            provider=FakeLLMProvider(replies=['{"shares": "平安银行"}']),
            env_facts={},
        )
        company_step = company._make_step(step_id="step_1", skill_name="qt.ai.data.kline", inputs={})
        _fill_graph(company, [company_step], "看平安银行", None, "")
        company_reasons = dict((company._fill_debug_entry or {}).get("reasons") or {})
        print(" company reasons:", company_reasons)
        self.assertNotEqual(company_reasons.get("shares"), _NOT_GIVEN)
        blob = json.dumps([dict(item.inputs or {}) for item in [company_step]], ensure_ascii=False)
        self.assertNotIn("601318", blob)

    def test_static_partial_code_withholds_every_item(self) -> None:
        """无模型同一槽里有一项没写出，整槽和各项都待确认，不写入。"""

        print("\n[TestAi04FillConfidence] 无模型部分代码")
        planner = Planner(build_default_registry(), provider=None, env_facts={})
        state = ConversationState.empty("s-partial")
        state.start_task(query="看 600519 的行情", job="research.hold_compare")
        state.task.clarify_history = [
            {
                "slots": [
                    {
                        "name": "shares",
                        "answer": "600519.SH,000001.SH",
                        "prompt": "哪几只",
                        "error": "",
                    }
                ]
            }
        ]
        step = planner._make_step(step_id="step_1", skill_name="qt.ai.data.kline", inputs={})
        steps, extras = _fill_graph(planner, [step], "看 600519 的行情", state, "")
        record = planner._fill_record or {}
        withheld = record.get("withheld") or {}
        shares = withheld.get("shares") or {}
        items = shares.get("value") if isinstance(shares.get("value"), list) else []
        skills = [item.skill_name for item in steps]
        accepted = extras.get("accepted_steps") or []
        kline_inputs = next(
            (
                dict(row.get("inputs") or {})
                for row in accepted
                if isinstance(row, dict) and row.get("skill_name") == "qt.ai.data.kline"
            ),
            {},
        )
        pending = (extras.get("clarification") or {}).get("pending") or []
        card = next((row for row in pending if isinstance(row, dict) and row.get("name") == "shares"), {})
        option_ids = [
            str(item.get("id") or "")
            for item in (card.get("options") or [])
            if isinstance(item, dict)
        ]
        print(" withheld shares:", shares)
        print(" skills:", skills)
        print(" kline inputs:", kline_inputs)
        print(" option ids:", option_ids)
        self.assertIn("shares", withheld)
        self.assertTrue(items)
        self.assertTrue(all(str(item.get("status") or "") == "pending" for item in items if isinstance(item, dict)))
        self.assertEqual(skills, [_FALLBACK])
        self.assertNotIn("600519.SH", json.dumps(kline_inputs, ensure_ascii=False))
        self.assertNotIn("000001.SH", json.dumps(kline_inputs, ensure_ascii=False))
        self.assertEqual(option_ids, ["600519.SH", "000001.SH"])

    def test_gold_sentence_still_keeps_codes(self) -> None:
        """无模型金句仍得到已经验收的两只代码。"""

        print("\n[TestAi04FillConfidence] 金句仍收下")
        sentence = "600519 和 000858 做一条等权组合"
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            result = assistant.plan(sentence, response_style="raw", session_id="s-gold")
            plan = _plan(result)
            blob = json.dumps(plan.get("steps") or [], ensure_ascii=False)
            print(" skills:", _skills(plan))
            print(" has codes:", "600519.SH" in blob, "000858.SZ" in blob)
            self.assertNotEqual(_skills(plan), [_FALLBACK])
            self.assertIn("600519.SH", blob)
            self.assertIn("000858.SZ", blob)

    def test_model_arm_does_not_scan_the_sentence(self) -> None:
        """有模型入口不抽槽、不看用户是否写过代码。质检不按模型分叉。"""

        print("\n[TestAi04FillConfidence] 源码分界")
        model = inspect.getsource(_model_fill_candidates)
        revision = inspect.getsource(_read_model_revision)
        judge = inspect.getsource(_judge_slots)
        print(" model calls hits:", "_sentence_slot_hits" in model, "_user_wrote_code" in model)
        print(" judge mentions provider:", "provider" in judge)
        self.assertNotIn("_sentence_slot_hits", model)
        self.assertNotIn("_user_wrote_code", model)
        self.assertNotIn("_sentence_slot_hits", revision)
        self.assertNotIn("_user_wrote_code", revision)
        self.assertNotIn("provider", judge)
