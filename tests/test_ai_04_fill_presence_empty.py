# coding=utf-8
# ======================================
# File: test_ai_04_fill_presence_empty.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-12-24
# Desc:
# 点到且交空按三态和打开条件判定。选填可留空接受空值。
# 项列表完成度、出卡三态和留空选项一并锁住。
# ======================================

import inspect
import json
import tempfile
import unittest
from typing import Any, Dict, List, Optional, Sequence

from qteasy_ai.app import QteasyAssistant, build_default_registry
from qteasy_ai.memory_store import MemoryStore
from qteasy_ai.planner import Planner
from qteasy_ai.provider import FakeLLMProvider
from qteasy_ai.session import ConversationState
from qteasy_ai.slot_decl import finalize_clarification_for_emit
from qteasy_ai.slot_graph import (
    _apply_judged,
    _card_prompt,
    _element_complete,
    _fill_cycle,
    _fill_graph,
    _fill_prompt,
    _is_fallback,
    _judge_slots,
    _must_ask,
    _presence_text,
    _project,
    apply_ordered_answers,
)
import qteasy_ai.slot_graph as slot_graph

_KLINE = "qt.ai.data.kline"
_PREDICATE = "qt.ai.research.price_predicate"
_REFILL = "qt.ai.data.refill_basic_equity_and_index"
_KLINE_JOB = "data.summary"
_MIXED = "000001.SZ,000300.SH"
_MISSING = "缺值"
_MIXED_REASON = "A mixed stock and index list only allows an empty asset type."
_QC_RULES = (
    "A mixed stock and index list allows only an empty asset_type.",
    "The number of weights matches the holdings after the benchmark is not counted as a holding.",
    "Two history columns do not share one name.",
)
_EMPTY_FILL = (
    "Empty values follow presence. They are not values to invent:",
    "- required: a mentioned empty value is missing.",
    "- optional, default declared: a mentioned empty value is missing. Do not write the default for that mention.",
    "- optional, may stay empty: a mentioned empty value is legal. Submit empty. Do not treat empty as missing.",
    "An accepted empty value does not wait for confirmation.",
    "When a fill-card answer is empty and the slot may stay empty, submit that slot as mentioned and empty.",
    "When metric is already opened by a threshold, including a threshold submitted in this same turn, a mentioned empty metric is still missing.",
)
_EMPTY_CARD = (
    "When presence is optional, may stay empty, the legal choices include leaving the slot empty. "
    "Offer that choice with option id \"\"."
)


def _parse(sentence: str, job: str) -> str:
    """一次合并协议。"""

    return json.dumps(
        {
            "job": job,
            "intent_text": sentence,
            "clarification_text": "",
            "open_intent": "",
            "task": sentence,
            "questions": [],
            "candidates": [],
            "relation": "new",
            "plan_id": "",
            "fetch": "",
        },
        ensure_ascii=False,
    )


def _card(questions: List[Dict[str, Any]]) -> str:
    """出卡协议。"""

    return json.dumps({"questions": questions}, ensure_ascii=False)


def _question(name: str, explanation: str, options: List[Dict[str, str]] = None) -> Dict[str, Any]:
    """一题。"""

    return {
        "name": name,
        "explanation": explanation,
        "options": list(options or []),
        "open": {"label": "其它"},
    }


def _protocol(rows: Sequence[Dict[str, Any]]) -> str:
    """一行协议。"""

    return json.dumps({"slots": list(rows)}, ensure_ascii=False)


def _row(
    name: str,
    value: Any = "",
    *,
    mentioned: bool = True,
    certainty: str = "confirmed",
    quote: str = "",
) -> Dict[str, Any]:
    """清单上的一格。"""

    return {
        "name": name,
        "value": value,
        "quote": quote if quote else ("" if value in (None, "", []) else str(value)),
        "mentioned": mentioned,
        "certainty": certainty,
        "basis": "",
    }


def _planner(reply: str) -> Planner:
    """有模型时带一条填槽回复。"""

    return Planner(
        build_default_registry(),
        provider=FakeLLMProvider(replies=[reply, reply]),
        env_facts={},
    )


def _assistant(temp_dir: str, replies: List[str]) -> QteasyAssistant:
    """临时目录里的有模型助手。"""

    return QteasyAssistant(
        provider=FakeLLMProvider(replies=list(replies)),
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


def _card_prompts(provider: FakeLLMProvider) -> List[str]:
    """出卡提示。"""

    return [text for text in provider.prompts if text.startswith("Clarification protocol.")]


def _fill_prompts(provider: FakeLLMProvider) -> List[str]:
    """填槽提示。"""

    return [text for text in provider.prompts if text.startswith("Slot fill.")]


def _slice_between(text: str, start: str, end: str) -> str:
    """取出两个标记之间的提示段。"""

    left = text.find(start)
    right = text.find(end, left + len(start) if left >= 0 else 0)
    if left < 0:
        return ""
    if right < 0:
        return text[left:]
    return text[left:right]


def _codes(value: Any) -> List[str]:
    """持有或项列表里的代码。"""

    found: List[str] = []
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                code = str(item.get("code") or "").strip()
            else:
                code = str(item or "").strip()
            if code:
                found.append(code)
        return found
    text = str(value or "").replace("，", ",")
    return [part.strip() for part in text.split(",") if part.strip()]


def _open_source() -> str:
    """质检打开判断的源码。抽出后读同一处，未抽出则读未提及路径。"""

    helper = getattr(slot_graph, "_metric_opened", None)
    if callable(helper):
        return inspect.getsource(helper)
    return inspect.getsource(_judge_slots)


class TestFillPresenceEmpty(unittest.TestCase):
    """点到且交空、打开条件、项列表完成度和留空呈现。"""

    def _steps(
        self,
        planner: Planner,
        skills: Sequence[str],
        inputs: Optional[Dict[str, Any]] = None,
    ) -> List[Any]:
        """按技能名做步骤。输入只放在第一份声明了该槽的步骤上。"""

        steps = []
        for index, skill in enumerate(skills, start=1):
            steps.append(
                planner._make_step(
                    step_id=f"step_{index}",
                    skill_name=skill,
                    inputs={},
                )
            )
        for key, value in (inputs or {}).items():
            for step in steps:
                schema = planner.registry.get_metadata(step.skill_name).inputs_schema
                if key in schema:
                    step.inputs[key] = value
                    break
        return steps

    def _cycle(
        self,
        skill_names: Sequence[str],
        rows: Sequence[Dict[str, Any]],
        sentence: str,
        inputs: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """有模型跑一圈，返回报告和原来的步骤。"""

        reply = _protocol(rows)
        planner = _planner(reply)
        steps = self._steps(planner, skill_names, inputs)
        projected = _project(planner, steps)
        cycle = _fill_cycle(planner, steps, projected, sentence, [])
        print(" report:", cycle["report"])
        print(" steps:", [(step.skill_name, dict(step.inputs or {})) for step in steps])
        return {
            "report": cycle["report"],
            "steps": steps,
            "projected": projected,
            "planner": planner,
            "cycle": cycle,
        }

    def _graph(
        self,
        skill_names: Sequence[str],
        rows: Sequence[Dict[str, Any]],
        sentence: str,
        inputs: Optional[Dict[str, Any]] = None,
        session: Any = None,
        job: str = "",
    ) -> Dict[str, Any]:
        """完整填槽循环。不够出卡回复时补一张空卡。"""

        reply = _protocol(rows)
        planner = Planner(
            build_default_registry(),
            provider=FakeLLMProvider(replies=[reply, _card([])]),
            env_facts={},
        )
        steps = self._steps(planner, skill_names, inputs)
        filled, extras = _fill_graph(planner, steps, sentence, session, job=job)
        print(" fallback:", _is_fallback(filled))
        print(" extras keys:", sorted(extras))
        print(" steps:", [(step.skill_name, dict(step.inputs or {})) for step in filled])
        return {"steps": filled, "extras": extras, "planner": planner, "original": steps}

    def test_unmentioned_empty_mixed_asset_type_still_passes(self) -> None:
        """混合持有且资产类型未提及。单格不拒绝，混合规则不拒绝，计划可继续。"""

        print("\n[TestFillPresenceEmpty] 未提及空资产类型仍通过")
        rows = [_row("shares", _MIXED)]
        found = self._cycle([_KLINE], rows, "看股票和指数的K线")
        report = found["report"]
        print(" job:", _KLINE_JOB)
        print(" rejected asset:", report["rejected"].get("asset_type"))
        print(" accepted asset:", report["accepted"].get("asset_type"))
        print(" accepted shares:", _codes((report["accepted"].get("shares") or {}).get("value")))
        self.assertNotIn("asset_type", report["rejected"])
        self.assertNotEqual(report["rejected"].get("asset_type"), _MIXED_REASON)
        self.assertEqual(_codes((report["accepted"].get("shares") or {}).get("value")), ["000001.SZ", "000300.SH"])
        graphed = self._graph([_KLINE], rows, "看股票和指数的K线", job=_KLINE_JOB)
        print(" graph fallback:", _is_fallback(graphed["steps"]))
        print(" graph asset:", (graphed["original"][0].inputs or {}).get("asset_type"))
        self.assertFalse(_is_fallback(graphed["steps"]))

    def test_mixed_holdings_still_reject_written_e(self) -> None:
        """混合持有写出 E。仍拒绝，原因是现句混合拒因。"""

        print("\n[TestFillPresenceEmpty] 混合列表写出 E 仍拒绝")
        found = self._cycle(
            [_KLINE],
            [_row("shares", _MIXED), _row("asset_type", "E", quote="E")],
            "看股票和指数的K线，资产类型股票",
        )
        report = found["report"]
        print(" job:", _KLINE_JOB)
        print(" rejected asset:", report["rejected"].get("asset_type"))
        print(" accepted asset:", report["accepted"].get("asset_type"))
        self.assertEqual(report["rejected"].get("asset_type"), _MIXED_REASON)
        self.assertNotIn("asset_type", report["accepted"])

    def test_mentioned_empty_asset_type_is_accepted(self) -> None:
        """资产类型点到且交空。接受空值，不进暂扣；遗留 E 被清掉；未确认也接受。"""

        print("\n[TestFillPresenceEmpty] 点到且交空的资产类型被接受")
        found = self._cycle(
            [_KLINE],
            [_row("shares", _MIXED), _row("asset_type", "", certainty="pending")],
            "看股票和指数的K线，资产类型留空",
            {"asset_type": "E"},
        )
        report = found["report"]
        print(" job:", _KLINE_JOB)
        print(" accepted asset:", report["accepted"].get("asset_type"))
        print(" rejected asset:", report["rejected"].get("asset_type"))
        print(" withheld asset:", report["withheld"].get("asset_type"))
        self.assertIn("asset_type", report["accepted"])
        self.assertEqual((report["accepted"].get("asset_type") or {}).get("value"), "")
        self.assertEqual((report["accepted"].get("asset_type") or {}).get("source"), "user")
        self.assertNotIn("asset_type", report["rejected"])
        self.assertNotEqual(report["rejected"].get("asset_type"), _MISSING)
        self.assertNotIn("asset_type", report["withheld"])
        _apply_judged(found["planner"], found["steps"], found["projected"], report, {})
        written = (found["steps"][0].inputs or {}).get("asset_type")
        print(" written asset:", written)
        self.assertNotEqual(written, "E")
        self.assertIn(written, (None, ""))
        graphed = self._graph(
            [_KLINE],
            [_row("shares", _MIXED), _row("asset_type", "")],
            "看股票和指数的K线，资产类型留空",
            job=_KLINE_JOB,
        )
        print(" graph fallback:", _is_fallback(graphed["steps"]))
        self.assertFalse(_is_fallback(graphed["steps"]))

    def test_required_mentioned_empty_is_still_missing(self) -> None:
        """必填槽点到且交空。仍是缺值。"""

        print("\n[TestFillPresenceEmpty] 必填点到且交空仍缺值")
        found = self._cycle(
            [_KLINE],
            [_row("shares", ""), _row("start", "20240101"), _row("end", "20240331")],
            "看K线",
        )
        report = found["report"]
        print(" job:", _KLINE_JOB)
        print(" rejected shares:", report["rejected"].get("shares"))
        print(" accepted shares:", report["accepted"].get("shares"))
        self.assertEqual(report["rejected"].get("shares"), _MISSING)
        self.assertNotIn("shares", report["accepted"])

    def test_default_declared_mentioned_empty_is_still_rejected(self) -> None:
        """选填有缺省的开始日点到且交空。仍拒绝，这一圈不写入缺省。"""

        print("\n[TestFillPresenceEmpty] 有缺省的选填点到且交空仍拒绝")
        found = self._cycle(
            [_KLINE],
            [_row("shares", "000001.SZ"), _row("start", ""), _row("end", "20240331")],
            "看 000001.SZ 的K线",
        )
        report = found["report"]
        print(" job:", _KLINE_JOB)
        print(" rejected start:", report["rejected"].get("start"))
        print(" accepted start:", report["accepted"].get("start"))
        self.assertEqual(report["rejected"].get("start"), _MISSING)
        self.assertNotIn("start", report["accepted"])
        _apply_judged(found["planner"], found["steps"], found["projected"], report, {})
        written = (found["steps"][0].inputs or {}).get("start")
        print(" written start:", written)
        self.assertIn(written, (None, "", []))

    def test_mentioned_empty_optional_element_list_is_complete(self) -> None:
        """选填可留空的项列表点到且交空。接受空列表，写入后算完成，计划可确认。"""

        print("\n[TestFillPresenceEmpty] 点到且交空的选填项列表算完成")
        rows = [
            _row("start", "20240101"),
            _row("end", "20240331"),
            _row("symbols", []),
        ]
        found = self._cycle([_REFILL], rows, "补 20240101 到 20240331 的数据，代码留空")
        report = found["report"]
        slot = next(item for item in found["projected"] if item.get("name") == "symbols")
        print(" job: data.refill")
        print(" presence:", _presence_text(slot))
        print(" accepted symbols:", report["accepted"].get("symbols"))
        print(" rejected symbols:", report["rejected"].get("symbols"))
        self.assertEqual(_presence_text(slot), "optional, may stay empty")
        self.assertIn("symbols", report["accepted"])
        self.assertEqual((report["accepted"].get("symbols") or {}).get("value"), [])
        self.assertNotIn("symbols", report["rejected"])
        _apply_judged(found["planner"], found["steps"], found["projected"], report, {})
        written = (found["steps"][0].inputs or {}).get("symbols")
        slot["value"] = written
        complete = _element_complete(slot, written)
        print(" written symbols:", written)
        print(" complete:", complete)
        print(" slot filled:", next(item for item in found["projected"] if item.get("name") == "symbols").get("filled"))
        self.assertEqual(written, [])
        self.assertTrue(complete)
        graphed = self._graph([_REFILL], rows, "补 20240101 到 20240331 的数据，代码留空", job="data.refill")
        print(" graph fallback:", _is_fallback(graphed["steps"]))
        print(" graph symbols:", (graphed["original"][0].inputs or {}).get("symbols"))
        self.assertFalse(_is_fallback(graphed["steps"]))
        self.assertEqual((graphed["original"][0].inputs or {}).get("symbols"), [])

    def test_unmentioned_empty_optional_element_list_stays_confirmable(self) -> None:
        """未提及、一直空着的选填项列表。计划仍可确认。"""

        print("\n[TestFillPresenceEmpty] 未提及空项列表仍可确认")
        rows = [_row("start", "20240101"), _row("end", "20240331")]
        found = self._cycle([_REFILL], rows, "补 20240101 到 20240331 的数据")
        report = found["report"]
        print(" job: data.refill")
        print(" rejected symbols:", report["rejected"].get("symbols"))
        print(" accepted symbols:", report["accepted"].get("symbols"))
        self.assertNotIn("symbols", report["rejected"])
        graphed = self._graph([_REFILL], rows, "补 20240101 到 20240331 的数据", job="data.refill")
        print(" graph fallback:", _is_fallback(graphed["steps"]))
        print(" graph symbols:", (graphed["original"][0].inputs or {}).get("symbols"))
        self.assertFalse(_is_fallback(graphed["steps"]))

    def test_later_confirmed_codes_write_through_the_full_fill_cycle(self) -> None:
        """选填项列表先空着，后来确认代码。走完整填槽循环，确认值仍能写入。"""

        print("\n[TestFillPresenceEmpty] 后来确认的代码仍写入")
        first_rows = [_row("start", "20240101"), _row("end", "20240331")]
        first = self._graph([_REFILL], first_rows, "补 20240101 到 20240331 的数据", job="data.refill")
        print(" job: data.refill")
        print(" first fallback:", _is_fallback(first["steps"]))
        print(" first symbols:", (first["original"][0].inputs or {}).get("symbols"))
        self.assertFalse(_is_fallback(first["steps"]))
        session = ConversationState.empty("later-codes")
        session.start_task(query="补数据", job="data.refill")
        confirmed = [{"code": "000001.SZ", "mention": "000001.SZ", "status": "confirmed"}]
        session.set_slot("symbols", confirmed, source="user", confirmed=True)
        planner = Planner(
            build_default_registry(),
            provider=FakeLLMProvider(
                replies=[
                    _protocol([_row("start", "20240101"), _row("end", "20240331")]),
                    _card([]),
                ]
            ),
            env_facts={},
        )
        steps = self._steps(planner, [_REFILL])
        filled, extras = _fill_graph(
            planner,
            steps,
            "补 20240101 到 20240331 的数据",
            session,
            job="data.refill",
        )
        written = (steps[0].inputs or {}).get("symbols")
        projected = _project(planner, steps)
        slot = next((item for item in projected if item.get("name") == "symbols"), {})
        print(" second fallback:", _is_fallback(filled))
        print(" written symbols:", written)
        print(" projected filled:", slot.get("filled"))
        print(" extras keys:", sorted(extras))
        self.assertFalse(_is_fallback(filled))
        self.assertEqual(_codes(written), ["000001.SZ"])

    def test_step_threshold_keeps_mentioned_empty_metric_missing(self) -> None:
        """步骤上已有阈值时，metric 点到且交空。仍缺值。"""

        print("\n[TestFillPresenceEmpty] 步骤阈值打开后空 metric 仍缺值")
        found = self._cycle(
            [_PREDICATE],
            [_row("threshold", 0.2), _row("metric", "")],
            "跌超过 0.2",
            {"threshold": 0.2},
        )
        report = found["report"]
        slot = next(item for item in found["projected"] if item.get("name") == "metric")
        print(" job: research.screen")
        print(" must_ask:", _must_ask(slot, found["steps"]))
        print(" rejected metric:", report["rejected"].get("metric"))
        print(" accepted metric:", report["accepted"].get("metric"))
        self.assertEqual(report["rejected"].get("metric"), _MISSING)
        self.assertNotIn("metric", report["accepted"])

    def test_same_cycle_threshold_keeps_empty_metric_missing(self) -> None:
        """同一圈交出非空阈值和空 metric。步骤上可以还没有阈值，metric 仍缺值。"""

        print("\n[TestFillPresenceEmpty] 同圈阈值加空 metric 仍缺值")
        found = self._cycle(
            [_PREDICATE],
            [_row("threshold", 0.2), _row("metric", "")],
            "跌超过 0.2，方向留空",
        )
        report = found["report"]
        print(" job: research.screen")
        print(" step threshold:", (found["steps"][0].inputs or {}).get("threshold"))
        print(" candidate threshold:", found["cycle"]["candidates"].get("threshold"))
        print(" rejected metric:", report["rejected"].get("metric"))
        print(" accepted metric:", report["accepted"].get("metric"))
        print(" accepted threshold:", report["accepted"].get("threshold"))
        self.assertIn(found["cycle"]["candidates"].get("threshold"), (0.2, "0.2"))
        self.assertEqual(report["rejected"].get("metric"), _MISSING)
        self.assertNotIn("metric", report["accepted"])

    def test_same_cycle_threshold_does_not_open_empty_asset_type(self) -> None:
        """同一圈交出非空阈值，同时资产类型点到且交空。空值仍接受。"""

        print("\n[TestFillPresenceEmpty] 同圈阈值不打开空资产类型")
        found = self._cycle(
            [_KLINE, _PREDICATE],
            [
                _row("shares", "000001.SZ"),
                _row("asset_type", ""),
                _row("threshold", 0.2),
                _row("metric", "drawdown"),
            ],
            "看 000001.SZ，跌超过 0.2，资产类型留空",
        )
        report = found["report"]
        names = [str(item.get("name") or "") for item in found["projected"]]
        print(" projected:", names)
        print(" candidate threshold:", found["cycle"]["candidates"].get("threshold"))
        print(" accepted asset:", report["accepted"].get("asset_type"))
        print(" rejected asset:", report["rejected"].get("asset_type"))
        print(" accepted metric:", report["accepted"].get("metric"))
        self.assertIn("asset_type", names)
        self.assertIn("threshold", names)
        self.assertIn("asset_type", report["accepted"])
        self.assertEqual((report["accepted"].get("asset_type") or {}).get("value"), "")
        self.assertNotIn("asset_type", report["rejected"])
        self.assertNotEqual(report["rejected"].get("asset_type"), _MISSING)

    def test_unopened_mentioned_empty_metric_is_accepted(self) -> None:
        """阈值未打开时，metric 点到且交空。接受空值。"""

        print("\n[TestFillPresenceEmpty] 未打开的空 metric 被接受")
        found = self._cycle(
            [_PREDICATE],
            [_row("threshold", 0.2), _row("metric", "")],
            "跌超过 0.2，方向留空",
            {"threshold": None},
        )
        # 同圈交了阈值，上面这条会打开。另跑一圈：阈值已在步骤外不出现，且本轮不交阈值。
        quiet = self._cycle(
            [_PREDICATE],
            [_row("metric", "")],
            "看方向，方向留空",
        )
        report = quiet["report"]
        slot = next(item for item in quiet["projected"] if item.get("name") == "metric")
        print(" job: research.screen")
        print(" presence:", _presence_text(slot))
        print(" step threshold:", (quiet["steps"][0].inputs or {}).get("threshold"))
        print(" candidate threshold:", quiet["cycle"]["candidates"].get("threshold"))
        print(" accepted metric:", report["accepted"].get("metric"))
        print(" rejected metric:", report["rejected"].get("metric"))
        print(" opened-cycle rejected metric:", found["report"]["rejected"].get("metric"))
        self.assertEqual(_presence_text(slot), "optional, may stay empty")
        self.assertIn("metric", report["accepted"])
        self.assertEqual((report["accepted"].get("metric") or {}).get("value"), "")
        self.assertNotIn("metric", report["rejected"])

    def test_mixed_card_prompt_shows_presence_and_empty_option(self) -> None:
        """混合拒因出卡。合同含三态和空串留空句，不含跨槽禁句。选项含空串留空。"""

        print("\n[TestFillPresenceEmpty] 混合卡可见三态和留空")
        sentence = "看 000001.SZ 和 000300.SH 的K线，资产类型股票"
        fill = _protocol(
            [
                _row("shares", _MIXED),
                _row("asset_type", "E", quote="E"),
                _row("start", "20240101"),
                _row("end", "20240331"),
            ]
        )
        card = _card(
            [
                _question(
                    "asset_type",
                    "这组持有不能限定资产类型。",
                    [
                        {"id": "", "label": "留空"},
                        {"id": "E", "label": "股票"},
                        {"id": "IDX", "label": "指数"},
                        {"id": "FT", "label": "期货"},
                        {"id": "FD", "label": "基金"},
                    ],
                )
            ]
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = _assistant(temp_dir, [_parse(sentence, _KLINE_JOB), fill, card])
            result = assistant.plan(sentence, response_style="raw", session_id="s-mixed-empty", debug=True)
            prompt = (_card_prompts(assistant.planner.provider) or [""])[0]
            contract = _slice_between(prompt, "Slot contract.", "User context.")
            rows = _pending(_plan(result))
            options = rows[0].get("options") if rows else []
            print(" job:", _KLINE_JOB)
            print(" contract:\n", contract)
            print(" options:", options)
            print(" pending names:", [row.get("name") for row in rows])
            self.assertIn("presence=optional, may stay empty", contract)
            self.assertIn(_EMPTY_CARD, prompt)
            for rule in _QC_RULES:
                print(" forbidden present:", rule, rule in prompt)
                self.assertNotIn(rule, prompt)
            self.assertTrue(any(str(item.get("id")) == "" for item in options))

    def test_empty_answer_returns_to_fill_and_is_accepted(self) -> None:
        """用户提交空串留空。空回答只进填槽事实。下一圈交出空资产类型并接受。"""

        print("\n[TestFillPresenceEmpty] 留空回答下一圈接受空值")
        sentence = "看 000001.SZ 和 000300.SH 的K线，资产类型股票"
        first_fill = _protocol(
            [
                _row("shares", _MIXED),
                _row("asset_type", "E", quote="E"),
                _row("start", "20240101"),
                _row("end", "20240331"),
            ]
        )
        card = _card(
            [
                _question(
                    "asset_type",
                    "这组持有只能留空。",
                    [{"id": "", "label": "留空"}, {"id": "E", "label": "股票"}],
                )
            ]
        )
        second_fill = _protocol(
            [
                _row("shares", _MIXED),
                _row("asset_type", ""),
                _row("start", "20240101"),
                _row("end", "20240331"),
            ]
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = _assistant(
                temp_dir,
                [_parse(sentence, _KLINE_JOB), first_fill, card, second_fill],
            )
            first = assistant.plan(sentence, response_style="raw", session_id="s-leave", debug=True)
            rows = _pending(_plan(first))
            patches = apply_ordered_answers(rows, [""])
            print(" job:", _KLINE_JOB)
            print(" first pending:", [row.get("name") for row in rows])
            print(" patches:", patches)
            self.assertEqual(patches, {})
            second = assistant.plan("", response_style="raw", session_id="s-leave", answers=[""], debug=True)
            fills = _fill_prompts(assistant.planner.provider)
            nxt = fills[-1] if fills else ""
            debug = ((_plan(second).get("planner_trace") or {}).get("fill_debug") or [])
            last = debug[-1] if debug else {}
            candidates = last.get("candidates") or {}
            mentioned = last.get("mentioned") or []
            reasons = last.get("reasons") or {}
            plan = _plan(second)
            clar = (plan.get("assumptions") or {}).get("clarification") or {}
            print(" next fill has empty answer:", 'answer=""' in nxt or 'answer=""' in nxt.replace(" ", ""))
            print(" candidates:", candidates)
            print(" mentioned:", mentioned)
            print(" reasons:", reasons)
            skills = [str(step.get("skill_name") or "") for step in (plan.get("steps") or [])]
            print(" pending:", clar.get("pending"))
            print(" skills:", skills)
            print(" asset written:", [
                (step.get("inputs") or {}).get("asset_type")
                for step in (plan.get("steps") or [])
                if (step.get("inputs") or {}).get("asset_type") not in (None,)
            ])
            self.assertIn("answer=", nxt)
            self.assertTrue('answer=""' in nxt or "answer: \"\"" in nxt or 'answer=""' in nxt.replace(" ", ""))
            self.assertNotIn("asset_type", patches or {})
            self.assertIn("asset_type", mentioned)
            self.assertEqual(candidates.get("asset_type"), "")
            self.assertNotIn("asset_type", reasons)
            self.assertNotIn("qt.ai.system.fallback", skills)
            self.assertIn("qt.ai.data.kline", skills)
            self.assertFalse(clar.get("pending"))

    def test_finalize_keeps_empty_id_and_drops_empty_word(self) -> None:
        """五个枚举加空串留空时留下空串和前四个枚举。EMPTY 不当成空串。"""

        print("\n[TestFillPresenceEmpty] 截断保住空串留空")
        enums = [
            {"id": "E", "label": "股票"},
            {"id": "IDX", "label": "指数"},
            {"id": "FT", "label": "期货"},
            {"id": "FD", "label": "基金"},
            {"id": "OPT", "label": "期权"},
            {"id": "", "label": "留空"},
        ]
        kept = finalize_clarification_for_emit(
            {"pending": [{"name": "asset_type", "hint": "类型。", "options": enums}]}
        )
        kept_ids = [item.get("id") for item in kept["pending"][0].get("options") or []]
        print(" job:", _KLINE_JOB)
        print(" kept ids:", kept_ids)
        self.assertEqual(len(kept_ids), 5)
        self.assertIn("", kept_ids)
        self.assertEqual([item for item in kept_ids if item != ""], ["E", "IDX", "FT", "FD"])
        word = [
            {"id": "E", "label": "股票"},
            {"id": "IDX", "label": "指数"},
            {"id": "FT", "label": "期货"},
            {"id": "FD", "label": "基金"},
            {"id": "OPT", "label": "期权"},
            {"id": "EMPTY", "label": "留空"},
        ]
        dropped = finalize_clarification_for_emit(
            {"pending": [{"name": "asset_type", "hint": "类型。", "options": word}]}
        )
        dropped_ids = [item.get("id") for item in dropped["pending"][0].get("options") or []]
        print(" EMPTY ids:", dropped_ids)
        self.assertEqual(dropped_ids, ["E", "IDX", "FT", "FD", "OPT"])
        self.assertNotIn("EMPTY", dropped_ids)
        self.assertNotIn("", dropped_ids)

    def test_fill_prompt_appends_empty_value_rules(self) -> None:
        """填槽提示保留六条摘录，并追加三态空值条文。"""

        print("\n[TestFillPresenceEmpty] 填槽提示追加空值条文")
        found = self._cycle(
            [_KLINE],
            [_row("shares", "000001.SZ")],
            "看 000001.SZ 的K线",
        )
        prompt = ""
        for text in found["planner"].provider.prompts:
            if text.startswith("Slot fill."):
                prompt = text
                break
        print(" job:", _KLINE_JOB)
        print(" has excerpt:", "A list that mixes stocks and indexes allows only an empty asset_type." in prompt)
        for sentence in _EMPTY_FILL:
            print(" empty sentence:", sentence, sentence in prompt)
            self.assertIn(sentence, prompt)
        self.assertIn("A list that mixes stocks and indexes allows only an empty asset_type.", prompt)

    def test_source_guards_read_presence_and_one_open_check(self) -> None:
        """空值读三态。打开判断同一处。无旁路。投影空项仍未填。"""

        print("\n[TestFillPresenceEmpty] 源码守卫")
        judge = inspect.getsource(_judge_slots)
        opened = _open_source()
        must = inspect.getsource(_must_ask)
        card = inspect.getsource(_card_prompt)
        fill = inspect.getsource(_fill_prompt)
        cycle = inspect.getsource(_fill_cycle)
        project = inspect.getsource(_project)
        complete = inspect.getsource(_element_complete)
        print(" judge reads presence:", "_presence_text" in judge)
        print(" open source:\n", opened)
        print(" must_ask candidates:", "candidates" in must)
        print(" project empty element filled false:", 'filled = False' in project)
        self.assertTrue("_presence_text" in judge or "optional, may stay empty" in judge)
        self.assertIn("metric", opened)
        self.assertTrue("filled" in opened)
        self.assertIn("threshold", opened)
        self.assertNotEqual(opened.strip(), "threshold")
        self.assertFalse(
            "threshold" in opened
            and "metric" not in opened
        )
        self.assertNotIn('name == "asset_type"', judge)
        self.assertNotIn("name == 'asset_type'", judge)
        mentioned_empty = judge.split("if name in mentioned:", 1)[-1].split("if keep_unmentioned:", 1)[0]
        print(" mentioned empty keep_unmentioned:", "keep_unmentioned" in mentioned_empty)
        self.assertNotIn("keep_unmentioned", mentioned_empty)
        self.assertNotIn("candidates", must)
        for rule in _QC_RULES:
            self.assertNotIn(rule, card)
        self.assertIn("Empty values follow presence", fill)
        model_arm = cycle.split("if provider is not None", 1)[-1].split("else:", 1)[0]
        static_arm = cycle.split("else:", 1)[-1]
        self.assertNotIn("_sentence_slot_hits", model_arm)
        self.assertNotIn("_template", model_arm)
        self.assertNotIn("provider.chat", static_arm)
        self.assertIn('if spec.get("element") and current in (None, "", []):', project)
        self.assertIn("filled = False", project)
        self.assertIn('slot.get("required")', complete)


if __name__ == "__main__":
    unittest.main()
