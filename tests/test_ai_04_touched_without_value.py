# coding=utf-8
# ======================================
# File: test_ai_04_touched_without_value.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-11-20
# Desc:
# 有模型的修改句只信协议：补出的日期不写入，null 出日期卡，
# 持有多一项且没有代码时计划不可确认，不为这项补固定题。
# ======================================

import inspect
import json
import tempfile
import unittest
from typing import Any, Dict, List

from tests.fill_protocol import fill_protocol
from qteasy_ai.app import QteasyAssistant, build_default_registry
from qteasy_ai.memory_store import MemoryStore
from qteasy_ai.provider import FakeLLMProvider
from qteasy_ai.slot_graph import _read_model_revision, accept_yyyymmdd, kernel_window

_READY = "600519 和 000858 做一条等权组合"
_PAST = "起止时间改为过去两年"
_BANK = "增加一只股票：000001"


def _assistant(temp_dir: str) -> QteasyAssistant:
    """无模型助手，计划落在临时目录。"""

    return QteasyAssistant(
        registry=build_default_registry(),
        memory_store=MemoryStore(base_dir=temp_dir),
    )


def _plan(result: Dict[str, Any]) -> Dict[str, Any]:
    """raw 结果里的计划。"""

    plan = result.get("plan") or {}
    return plan if isinstance(plan, dict) else {}


def _pending(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    """澄清卡上的题。"""

    card = (plan.get("assumptions") or {}).get("clarification") or {}
    return [item for item in (card.get("pending") or []) if isinstance(item, dict)]


def _inputs(plan: Dict[str, Any], skill: str) -> Dict[str, Any]:
    """快照或可见步骤上的 inputs。"""

    accepted = (plan.get("assumptions") or {}).get("accepted_steps") or []
    for step in accepted:
        if str(step.get("skill_name") or "") == skill:
            return dict(step.get("inputs") or {})
    for step in plan.get("steps") or []:
        if str(step.get("skill_name") or "") == skill:
            return dict(step.get("inputs") or {})
    return {}


def _confirmable(plan: Dict[str, Any]) -> bool:
    """有真实步骤，且没有澄清回退、也没有待答题。"""

    skills = [str(step.get("skill_name") or "") for step in (plan.get("steps") or [])]
    if not skills:
        return False
    return "qt.ai.system.fallback" not in skills and not _pending(plan)


def _fill_prompt(provider: FakeLLMProvider) -> str:
    """这一轮里的填槽协议。润色卡不是它。"""

    for prompt in provider.prompts:
        if prompt.startswith("Slot fill."):
            return prompt
    return ""


def _replies(sentence: str, payload: Dict[str, Any]) -> List[str]:
    """拆句、分类、填槽三则固定协议。"""

    return [
        json.dumps({"task": sentence, "question": ""}, ensure_ascii=False),
        json.dumps({"job": "research.hold_compare"}),
        fill_protocol(payload),
    ]


class TestAi04TouchedWithoutValue(unittest.TestCase):
    """点到了却没有合法值。只走固定协议。"""

    def test_source_must_name_the_date(self) -> None:
        """日历合法的八位就通过合法性。原文里没有这八位不再拒成不是日期。"""

        print("\n[TestAi04TouchedWithoutValue] 日期质检")
        invented = accept_yyyymmdd("20240507", "20250101", _PAST)
        written = accept_yyyymmdd("20250405", "20250101", "2025年4月5日")
        dashed = accept_yyyymmdd("20261110", "20251231", "2026-11-10")
        example_day = accept_yyyymmdd("20250101", "20250101", "2025年1月1日")
        end_only = accept_yyyymmdd("20231231", "20251231", "到 2023 年")
        not_start = accept_yyyymmdd("20230101", "20250101", "到 2023 年")
        already = accept_yyyymmdd("20250101", "20250101", "20250101")
        illegal = accept_yyyymmdd("20240231", "20250101", "20240231")
        print(" invented:", invented, "written:", written, "dashed:", dashed)
        print(" example day:", example_day, "end only:", end_only, "not start:", not_start)
        print(" already written:", already, "illegal:", illegal)
        self.assertEqual(invented, "20240507")
        self.assertEqual(written, "20250405")
        self.assertEqual(dashed, "20261110")
        self.assertEqual(example_day, "20250101")
        self.assertEqual(end_only, "20231231")
        self.assertEqual(not_start, "20230101")
        self.assertEqual(already, "20250101")
        self.assertIsNone(illegal)

    def test_invented_dates_are_not_written(self) -> None:
        """协议没标确认度的八位是待确认：不写入，也不拒成非法日期。"""

        print("\n[TestAi04TouchedWithoutValue] 补出的日期")
        sentence = _PAST
        payload = {
            "start": "20240507",
            "end": "20260507",
            "confidence": {"start": "pending", "end": "pending"},
        }
        parsed = json.dumps(
            {
                "job": "research.hold_compare",
                "intent_text": sentence,
                "clarification_text": "",
                "open_intent": "",
                "task": sentence,
                "questions": [],
                "candidates": [],
                "relation": "revise",
                "plan_id": "",
                "fetch": "",
            },
            ensure_ascii=False,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = _assistant(temp_dir)
            first = assistant.plan(_READY, response_style="raw", session_id="s-invented")
            opened = _plan(first)
            kline = _inputs(opened, "qt.ai.data.kline")
            window = kernel_window()
            holdings = list(kline.get("shares") or [])
            print(" before shares:", holdings)
            print(" before dates:", kline.get("start"), kline.get("end"), "kernel:", window)
            print(" before confirmable:", _confirmable(opened), "pending:", _pending(opened))
            self.assertTrue(_confirmable(opened))
            self.assertEqual([item.get("code") for item in holdings], ["600519.SH", "000858.SZ"])
            self.assertEqual(kline.get("start"), window["start"])
            self.assertEqual(kline.get("end"), window["end"])
            provider = FakeLLMProvider(replies=[parsed, fill_protocol(payload)])
            assistant.apply_provider(provider)
            second = assistant.plan(sentence, response_style="raw", session_id="s-invented", debug=True)
            plan = _plan(second)
            record = (plan.get("assumptions") or {}).get("fill_record") or {}
            withheld = record.get("withheld") or {}
            accepted_names = [
                str(item.get("name") or "")
                for item in (record.get("slots") or [])
                if isinstance(item, dict)
            ]
            reasons = {}
            for row in (plan.get("planner_trace") or {}).get("fill_debug") or []:
                if isinstance(row, dict) and isinstance(row.get("reasons"), dict):
                    reasons.update(row["reasons"])
            skills = [str(step.get("skill_name") or "") for step in (plan.get("steps") or [])]
            print(" withheld:", withheld)
            print(" accepted:", accepted_names, "reasons:", reasons, "skills:", skills)
            self.assertIn("start", withheld)
            self.assertIn("end", withheld)
            self.assertNotIn("start", accepted_names)
            self.assertNotIn("end", accepted_names)
            self.assertNotIn("start", reasons)
            self.assertNotIn("end", reasons)
            self.assertEqual(skills, ["qt.ai.system.fallback"])
            blob = json.dumps(plan.get("steps") or [], ensure_ascii=False)
            self.assertNotIn("20240507", blob)
            self.assertNotIn("20260507", blob)

    def test_null_dates_ask_and_keep_kernel_off_the_steps(self) -> None:
        """协议对起止交回 null：没点到，质检写入内核窗口，不出日期卡。"""

        print("\n[TestAi04TouchedWithoutValue] 日期 null")
        sentence = _PAST
        payload = {
            "shares": "600519.SH,000858.SZ",
            "start": None,
            "end": None,
            "confidence": {"shares": "confirmed"},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = _assistant(temp_dir)
            assistant.plan(_READY, response_style="raw", session_id="s-null")
            parsed = json.dumps(
                {
                    "job": "research.hold_compare",
                    "intent_text": sentence,
                    "clarification_text": "",
                    "open_intent": "",
                    "task": sentence,
                    "questions": [],
                    "candidates": [],
                    "relation": "revise",
                    "plan_id": "",
                    "fetch": "",
                },
                ensure_ascii=False,
            )
            provider = FakeLLMProvider(replies=[parsed, fill_protocol(payload)])
            assistant.apply_provider(provider)
            second = assistant.plan(sentence, response_style="raw", session_id="s-null")
            plan = _plan(second)
            kline = _inputs(plan, "qt.ai.data.kline")
            pending = _pending(plan)
            window = kernel_window()
            fill = _fill_prompt(provider)
            print(" dates:", kline.get("start"), kline.get("end"), "kernel:", window)
            print(" fill:", fill)
            print(" confirmable:", _confirmable(plan))
            print(
                " pending:",
                [
                    (item.get("name"), item.get("prompt"), item.get("options"), item.get("default_value"))
                    for item in pending
                ],
            )
            self.assertIn(sentence, fill)
            self.assertIn("Task sentence:\n" + _READY, fill)
            self.assertIn("Revision:\n" + sentence, fill)
            self.assertEqual(kline.get("start"), window["start"])
            self.assertEqual(kline.get("end"), window["end"])
            self.assertEqual([item.get("name") for item in pending], [])

    def test_extra_holding_without_code_is_the_only_question(self) -> None:
        """原来两项仍已确认。多出来的裸 000001 保持未完成，计划不可确认。协议没写题就不补。"""

        print("\n[TestAi04TouchedWithoutValue] 持有多一项")
        sentence = _BANK
        payload = {
            "shares": [
                {"mention": "600519", "code": "600519.SH", "status": "confirmed"},
                {"mention": "000858", "code": "000858.SZ", "status": "confirmed"},
                {"mention": "000001"},
            ],
            "confidence": {"shares": "confirmed"},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = _assistant(temp_dir)
            assistant.plan(_READY, response_style="raw", session_id="s-bank")
            provider = FakeLLMProvider(replies=_replies(sentence, payload))
            assistant.apply_provider(provider)
            second = assistant.plan(sentence, response_style="raw", session_id="s-bank")
            plan = _plan(second)
            holdings = list(_inputs(plan, "qt.ai.data.kline").get("shares") or [])
            pending = _pending(plan)
            fill = _fill_prompt(provider)
            print(" shares items:", holdings)
            print(" fill:", fill)
            print(" confirmable:", _confirmable(plan))
            print(
                " pending:",
                [
                    (item.get("name"), item.get("index"), item.get("mention"), item.get("prompt"))
                    for item in pending
                ],
            )
            self.assertIn(sentence, fill)
            self.assertIn("Task sentence:\n" + _READY, fill)
            self.assertIn("Revision:\n" + sentence, fill)
            self.assertEqual([item.get("code") for item in holdings[:2]], ["600519.SH", "000858.SZ"])
            self.assertTrue(all(item.get("status") == "confirmed" for item in holdings[:2]))
            self.assertEqual(holdings[2].get("mention"), "000001")
            self.assertIn(holdings[2].get("code"), (None, ""))
            self.assertNotEqual(holdings[2].get("status"), "confirmed")
            self.assertFalse(_confirmable(plan))
            self.assertEqual(pending, [])
            self.assertEqual(
                [str(step.get("skill_name") or "") for step in (plan.get("steps") or [])],
                ["qt.ai.system.fallback"],
            )
            missing = str(((plan.get("steps") or [{}])[0].get("inputs") or {}).get("missing_info") or "")
            print(" missing:", missing)
            self.assertIn("shares", missing)

    def test_revision_entry_keeps_literals_in_the_checkers(self) -> None:
        """修改句入口不复制日期格式、后缀和公司名。"""

        print("\n[TestAi04TouchedWithoutValue] 源码守卫")
        body = inspect.getsource(_read_model_revision)
        banned = (
            "YYYYMMDD",
            "%Y%m%d",
            ".SH",
            "过去两年",
            "兴业银行",
            "贵州茅台",
            "_apply_sentence_values",
            "window_phrase",
            "_enumerate_pieces",
        )
        for token in banned:
            print(" guard:", token, token in body)
            self.assertNotIn(token, body)


if __name__ == "__main__":
    unittest.main()
