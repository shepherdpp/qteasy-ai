# coding=utf-8
# ======================================
# File: test_ai_04_fill_rows.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-12-17
# Desc:
# 有模型填槽交出每一格一行，质检只读这一行。
# ======================================

import inspect
import json
import unittest
from typing import Any, Dict, List, Optional, Sequence

from qteasy_ai.planner import Planner
from qteasy_ai.provider import FakeLLMProvider
from qteasy_ai.slot_graph import (
    _fill_cycle,
    _judge_slots,
    _model_fill_candidates,
    _project,
    _read_model_revision,
    kernel_window,
)
from qteasy_ai.app import build_default_registry

_OLD_LIMITS = (
    "Submit null when the value is in none of the task sentence, the intent-card reply, and the outline.",
    "Mark a value pending when it is estimated from the outline.",
    "Leave out a slot that is already under Accepted unless the user changed it.",
    "Outline: earlier turns. Use it only to estimate a value, and mark that estimate pending.",
)
_RULES = (
    "A code keeps the exchange suffix required by its contract.",
    "A date is YYYYMMDD.",
    "An alias or enum word maps only when the quote shows that the user used it.",
    "The number of weights matches the number of holdings after the benchmark code is not counted as a holding.",
    "Two history columns do not share one name.",
    "A list that mixes stocks and indexes allows only an empty asset_type.",
)
_OUTLINE = (
    "Session outline:\n"
    "turn 1\n"
    "user: earlier request\n"
    "plan: plan-1 research.hold_compare pending\n"
)
_NOT_GIVEN = "用户未明确给出"
_MISSING = "缺值"


class _OutlineTask:
    """只承接 fill_outline 的任务替身。"""

    def __init__(self) -> None:
        self.fill_outline = ""


def _planner(reply: str) -> Planner:
    """带一条填槽回复的规划器。"""

    return Planner(
        build_default_registry(),
        provider=FakeLLMProvider(replies=[reply]),
        env_facts={},
    )


def _protocol(rows: Sequence[Dict[str, Any]]) -> str:
    """一行协议。"""

    return json.dumps({"slots": list(rows)}, ensure_ascii=False)


def _row(
    name: str,
    value: Any = "",
    quote: str = "",
    mentioned: bool = False,
    certainty: str = "",
    basis: str = "",
) -> Dict[str, Any]:
    """清单上的一格。"""

    return {
        "name": name,
        "value": value,
        "quote": quote,
        "mentioned": mentioned,
        "certainty": certainty,
        "basis": basis,
    }


def _run(
    planner: Planner,
    skill_name: str,
    sentence: str,
    reply: str,
    inputs: Optional[Dict[str, Any]] = None,
    history: Optional[List[Dict[str, Any]]] = None,
    outline: str = "",
    task: Any = None,
) -> Dict[str, Any]:
    """投影后只跑一圈填槽。"""

    step = planner._make_step(step_id="step_1", skill_name=skill_name, inputs=dict(inputs or {}))
    projected = _project(planner, [step])
    if task is not None:
        planner._fill_task = task
    planner._fill_outline = outline
    planner.provider.replies[:] = [reply]
    return _fill_cycle(
        planner,
        [step],
        projected,
        sentence,
        list(history or []),
        outline=outline,
    )


def _prompt(planner: Planner) -> str:
    """这一圈填槽实际送给模型的提示词。"""

    prompts = getattr(planner.provider, "prompts", None) or []
    return str(prompts[-1] if prompts else "")


class TestAi04FillRows(unittest.TestCase):
    """有模型每一格一行，质检不另读整句。"""

    def test_prompt_has_four_blocks_without_the_old_limits(self) -> None:
        """提示词是四块，旧的三处来源限制已经不在。"""

        print("\n[TestAi04FillRows] 四块提示词")
        task = _OutlineTask()
        planner = _planner("{}")
        _run(
            planner,
            "qt.ai.data.history",
            "看这段历史",
            "{}",
            inputs={"start": "20240101"},
            outline=_OUTLINE,
            task=task,
        )
        prompt = _prompt(planner)
        print(" prompt has duty:", "still submit one row" in prompt)
        print(" prompt has presence:", "presence=" in prompt)
        print(" prompt has any_of:", "any_of=" in prompt)
        print(" outline accepted:", "Accepted slots:" in prompt, "plan:" in prompt)
        print(" task outline:", task.fill_outline)
        self.assertIn("Fill every slot on the list", prompt)
        self.assertIn("Do not ask the user", prompt)
        self.assertIn("Do not declare the fill passed", prompt)
        self.assertIn("still submit one row", prompt)
        self.assertIn("label=", prompt)
        self.assertIn("hint=", prompt)
        self.assertIn("presence=", prompt)
        self.assertIn("any_of=start|end", prompt)
        for rule in _RULES:
            print(" rule:", rule, rule in prompt)
            self.assertIn(rule, prompt)
        self.assertIn("看这段历史", prompt)
        self.assertIn("plan: plan-1 research.hold_compare pending", prompt)
        self.assertIn("Accepted slots:", prompt)
        self.assertIn("20240101", prompt)
        self.assertEqual(task.fill_outline.count("Accepted slots:"), 1)
        self.assertIn("plan: plan-1 research.hold_compare pending", task.fill_outline)
        for old in _OLD_LIMITS:
            print(" old limit present:", old in prompt)
            self.assertNotIn(old, prompt)

    def test_false_mention_drops_a_filled_benchmark(self) -> None:
        """mentioned 为假时，非空基准不进入提及，也不进入候选。"""

        print("\n[TestAi04FillRows] 假提及丢掉非空基准")
        sentence = "相对 000300.SH 做基准"
        reply = _protocol([
            _row("benchmark", "000300.SH", "000300.SH", mentioned=False),
        ])
        planner = _planner(reply)
        cycle = _run(
            planner,
            "qt.ai.hp.portfolio",
            sentence,
            reply,
            inputs={"benchmark": "000300.SH"},
        )
        report = cycle["report"]
        accepted = report.get("accepted") or {}
        mentioned = cycle["debug"]["mentioned"]
        candidates = cycle["candidates"]
        print(" mentioned:", mentioned)
        print(" candidates:", candidates)
        print(" accepted:", accepted)
        self.assertNotIn("benchmark", mentioned)
        self.assertNotIn("benchmark", candidates)
        self.assertNotIn("benchmark", accepted)

    def test_both_fill_card_rounds_stay_in_the_prompt(self) -> None:
        """第二次回答之后，第一次填槽卡全文仍在提示词里，且不算提及。"""

        print("\n[TestAi04FillRows] 两轮填槽卡全文")
        first_prompt = "Which benchmark should stay beside the holdings?"
        first_options = [{"id": "000300.SH", "label": "沪深300"}]
        second_answer = "leave the benchmark empty"
        history = [
            {
                "slots": [
                    {
                        "name": "benchmark",
                        "prompt": first_prompt,
                        "options": first_options,
                        "answer": "000300.SH",
                        "error": "",
                    }
                ]
            },
            {
                "slots": [
                    {
                        "name": "benchmark",
                        "prompt": "Confirm the benchmark again.",
                        "options": [{"id": "", "label": "留空"}],
                        "answer": second_answer,
                        "error": "",
                    }
                ]
            },
        ]
        reply = _protocol([_row("benchmark", mentioned=False)])
        planner = _planner(reply)
        cycle = _run(
            planner,
            "qt.ai.hp.portfolio",
            "两只一起看",
            reply,
            history=history,
        )
        prompt = _prompt(planner)
        print(" fill card header:", "Fill card:" in prompt)
        print(" first prompt:", first_prompt in prompt)
        print(" first answer:", "000300.SH" in prompt)
        print(" second answer:", second_answer in prompt)
        print(" mentioned:", cycle["debug"]["mentioned"])
        print(" candidates:", cycle["candidates"])
        self.assertIn("Fill card:", prompt)
        self.assertIn(first_prompt, prompt)
        self.assertIn("000300.SH", prompt)
        self.assertIn("沪深300", prompt)
        self.assertIn(second_answer, prompt)
        self.assertLess(prompt.find(first_prompt), prompt.find(second_answer))
        self.assertNotIn("benchmark", cycle["debug"]["mentioned"])
        self.assertNotIn("benchmark", cycle["candidates"])

    def test_required_and_open_metric_say_missing(self) -> None:
        """必填未提及，以及已经打开的 metric 未提及，原因都是缺值。"""

        print("\n[TestAi04FillRows] 必填和 metric 写缺值")
        planner = _planner("{}")
        cycle = _run(
            planner,
            "qt.ai.research.price_predicate",
            "筛一下",
            "{}",
            inputs={"threshold": 0.2},
        )
        rejected = cycle["report"]["rejected"]
        print(" rejected:", rejected)
        self.assertEqual(rejected.get("threshold"), _MISSING)
        self.assertEqual(rejected.get("metric"), _MISSING)
        self.assertNotEqual(rejected.get("threshold"), _NOT_GIVEN)
        self.assertNotEqual(rejected.get("metric"), _NOT_GIVEN)

    def test_unmentioned_value_on_the_step_is_not_accepted(self) -> None:
        """没有缺省的格子未提及时，步骤上的旧值不进入 accepted。"""

        print("\n[TestAi04FillRows] 未提及不捞步骤旧值")
        reply = _protocol([_row("benchmark", mentioned=False)])
        planner = _planner(reply)
        cycle = _run(
            planner,
            "qt.ai.hp.portfolio",
            "只看两只",
            reply,
            inputs={"benchmark": "000300.SH"},
        )
        accepted = cycle["report"]["accepted"]
        print(" accepted:", accepted)
        self.assertNotIn("benchmark", accepted)

    def test_missing_optional_default_replaces_the_step_value(self) -> None:
        """选填缺省格漏行时写入缺省，盖掉步骤上的用户值。"""

        print("\n[TestAi04FillRows] 漏行缺省盖掉旧值")
        window = kernel_window()
        planner = _planner("{}")
        cycle = _run(
            planner,
            "qt.ai.data.history",
            "看历史",
            "{}",
            inputs={"start": "20200101"},
        )
        accepted = (cycle["report"].get("accepted") or {}).get("start") or {}
        print(" start accepted:", accepted, "kernel:", window["start"])
        self.assertEqual(accepted.get("source"), "default")
        self.assertEqual(accepted.get("value"), window["start"])
        self.assertNotEqual(accepted.get("value"), "20200101")

    def test_legal_value_without_confirmed_is_withheld(self) -> None:
        """提到了且值合法，确认程度不是 confirmed 时进 withheld。"""

        print("\n[TestAi04FillRows] 缺确认进 withheld")
        for certainty in ("", "pending"):
            reply = _protocol([
                _row("freq", "d", "日线", mentioned=True, certainty=certainty, basis="sentence"),
            ])
            planner = _planner(reply)
            cycle = _run(planner, "qt.ai.data.kline", "看日线", reply)
            report = cycle["report"]
            print(" certainty:", repr(certainty))
            print(" withheld:", report.get("withheld"))
            print(" accepted:", report.get("accepted"))
            self.assertIn("freq", report.get("withheld") or {})
            self.assertNotIn("freq", report.get("accepted") or {})
            self.assertEqual((report.get("withheld") or {})["freq"]["value"], "d")

    def test_empty_quote_does_not_read_the_sentence(self) -> None:
        """quote 为空时不把办事原文里的代码收成这一格。"""

        print("\n[TestAi04FillRows] 空原文不回退整句")
        sentence = "相对 000300.SH 做基准"
        reply = _protocol([
            _row("benchmark", "待定", "", mentioned=True, certainty="confirmed", basis="sentence"),
        ])
        planner = _planner(reply)
        cycle = _run(planner, "qt.ai.hp.portfolio", sentence, reply)
        report = cycle["report"]
        accepted = report.get("accepted") or {}
        reason = (report.get("rejected") or {}).get("benchmark")
        print(" accepted:", accepted)
        print(" reason:", reason)
        self.assertNotIn("benchmark", accepted)
        self.assertNotEqual(reason, _NOT_GIVEN)
        self.assertNotIn("000300.SH", json.dumps(accepted, ensure_ascii=False))

    def test_source_keeps_model_rows_apart_from_the_sentence(self) -> None:
        """有模型臂不抽句、不查金句、不走旧解析。无模型臂仍抽句。"""

        print("\n[TestAi04FillRows] 源码守卫")
        cycle = inspect.getsource(_fill_cycle)
        model = inspect.getsource(_model_fill_candidates)
        revision = inspect.getsource(_read_model_revision)
        judge = inspect.getsource(_judge_slots)
        provider_if = cycle.find("if provider is not None")
        static_else = cycle.find("else:", provider_if)
        hit = cycle.find("_sentence_slot_hits")
        print(" hit after static else:", hit, static_else)
        print(" benchmark role in cycle:", "_benchmark_role" in cycle)
        print(" old parser in model:", "_parse_model_slots" in model)
        self.assertNotIn("_benchmark_role", cycle)
        self.assertNotIn("_benchmark_role", judge)
        self.assertNotIn("_parse_model_slots", model)
        self.assertNotIn("_parse_model_slots", revision)
        self.assertNotIn("_sentence_slot_hits", model)
        self.assertNotIn("_static_fill_candidates", model)
        self.assertNotIn("_sentence_slot_hits", revision)
        self.assertNotIn("_static_fill_candidates", revision)
        self.assertNotIn("_sentence_slot_hits", cycle[:static_else])
        self.assertNotIn("_static_fill_candidates", cycle[:static_else])
        self.assertIn("_sentence_slot_hits", cycle[static_else:])
        self.assertGreater(hit, static_else)
        self.assertGreater(static_else, -1)


if __name__ == "__main__":
    unittest.main()
