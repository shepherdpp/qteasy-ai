# coding=utf-8
# ======================================
# File: test_ai_slot_intersection.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-12-08
# Desc:
# 求交：有模型时点到只看填槽行。没有角色词不再决定收不收基准。
# 无模型仍走现有短语。
# ======================================

import inspect
import json
import unittest
from typing import Any, Dict, List, Optional

from tests.fill_protocol import fill_protocol
from qteasy_ai.app import build_default_registry
from qteasy_ai.planner import Planner
from qteasy_ai.provider import FakeLLMProvider
from qteasy_ai.slot_graph import _fill_graph, _fill_prompt, kernel_window


_CARD_NAMES = (
    "htype_names",
    "shares",
    "start",
    "end",
    "freq",
    "asset_type",
    "weights",
    "benchmark",
    "benchmark_output",
    "mode",
)


def _card_reply() -> str:
    """出卡协议把每个槽都写上一题。留下的只该是被拒的那些。"""

    questions = [
        {
            "name": name,
            "explanation": f"Need {name}.",
            "options": [{"id": "a", "label": "a"}],
            "open": {"label": "Other"},
        }
        for name in _CARD_NAMES
    ]
    return json.dumps({"questions": questions})


def _pending_names(extras: Dict[str, Any]) -> List[str]:
    """澄清卡上的槽名。"""

    pending = (extras.get("clarification") or {}).get("pending") or []
    names: List[str] = []
    for item in pending:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if name and name not in names:
            names.append(name)
    return names


def _codes(value: Any) -> List[str]:
    """项列表或逗号串里的代码。"""

    if isinstance(value, str):
        return [part for part in value.split(",") if part]
    if isinstance(value, list):
        found = []
        for item in value:
            if isinstance(item, dict):
                code = str(item.get("code") or "")
            else:
                code = str(item or "")
            if code:
                found.append(code)
        return found
    return []


def _inputs(steps: List[Any], extras: Dict[str, Any], skill_name: str) -> Dict[str, Any]:
    """澄清前的步骤输入。出卡时读快照，否则读步骤本身。"""

    for row in extras.get("accepted_steps") or []:
        if str(row.get("skill_name") or "") == skill_name:
            return dict(row.get("inputs") or {})
    for step in steps:
        if getattr(step, "skill_name", "") == skill_name:
            return dict(getattr(step, "inputs", None) or {})
    return {}


def _row(name: str, value: Any = "", *, mentioned: bool = True, certainty: str = "confirmed") -> Dict[str, Any]:
    """一行填槽。未提及时确认程度为空。"""

    return {
        "name": name,
        "value": "" if value is None else value,
        "quote": value if isinstance(value, str) else "",
        "mentioned": mentioned,
        "certainty": certainty if mentioned else "",
        "basis": "sentence" if mentioned else "",
    }


class TestSlotIntersection(unittest.TestCase):
    """有模型时基准跟填槽行。无模型不扩大短语。"""

    def _fill(
        self,
        sentence: str,
        protocol: Optional[Dict[str, Any]],
        *,
        model: bool = True,
    ):
        replies = []
        if model:
            replies = [fill_protocol(protocol or {}), _card_reply()]
        planner = Planner(
            build_default_registry(),
            provider=FakeLLMProvider(replies=replies) if model else None,
            env_facts={},
        )
        kline = planner._make_step(
            step_id="step_1",
            skill_name="qt.ai.data.kline",
            inputs={},
        )
        portfolio = planner._make_step(
            step_id="step_2",
            skill_name="qt.ai.hp.portfolio",
            inputs={},
            depends_on=["step_1"],
        )
        steps, extras = _fill_graph(planner, [kline, portfolio], sentence, None, "")
        kline_inputs = _inputs(steps, extras, "qt.ai.data.kline")
        portfolio_inputs = _inputs(steps, extras, "qt.ai.hp.portfolio")
        names = _pending_names(extras)
        reasons = {}
        debug = getattr(planner, "_fill_debug_entry", None) or {}
        if isinstance(debug, dict):
            reasons = dict(debug.get("reasons") or {})
        print(" sentence:", sentence)
        print(" protocol benchmark:", None if protocol is None else protocol.get("benchmark"))
        print(" pending:", names)
        print(" reasons:", reasons)
        print(" kline shares:", _codes(kline_inputs.get("shares")))
        print(" portfolio benchmark:", portfolio_inputs.get("benchmark"))
        print(" portfolio benchmark_output:", portfolio_inputs.get("benchmark_output"))
        return planner, steps, extras, kline_inputs, portfolio_inputs, names, reasons

    def test_protocol_benchmark_without_a_role_is_not_kept(self) -> None:
        """没有角色词时，未提及的基准不写下。点到并确认的基准仍写下。"""

        print("\n[TestSlotIntersection] 没有角色词，未提及的基准不收下")
        sentence = "600519 和 000858 做一条等权组合"
        shares = _row("shares", "600519.SH,000858.SZ")
        for raw in ("000300.SH", ""):
            _planner, _steps, _extras, kline, portfolio, names, _reasons = self._fill(
                sentence,
                {"slots": [shares, _row("benchmark", raw, mentioned=False)]},
            )
            print(" raw:", raw, "shares:", _codes(kline.get("shares")), "benchmark:", portfolio.get("benchmark"))
            self.assertNotIn("benchmark", names)
            self.assertNotIn("benchmark", portfolio)
            self.assertEqual(_codes(kline.get("shares")), ["600519.SH", "000858.SZ"])
        _planner, _steps, _extras, kline, portfolio, names, _reasons = self._fill(
            sentence,
            {"slots": [shares, _row("benchmark", "000300.SH")]},
        )
        print(" mentioned benchmark:", portfolio.get("benchmark"), "shares:", _codes(kline.get("shares")))
        self.assertNotIn("benchmark", names)
        self.assertEqual(portfolio.get("benchmark"), "000300.SH")
        self.assertEqual(_codes(kline.get("shares")), ["600519.SH", "000858.SZ"])

    def test_role_without_a_code_clarifies_only_benchmark(self) -> None:
        """点到基准且交空。空是合法值，不出缺值卡。句中的角色词本身不再点到。"""

        print("\n[TestSlotIntersection] 点到基准但值为空")
        _planner, _steps, _extras, _kline, portfolio, names, reasons = self._fill(
            "600519 和 000858 做一条等权组合，基准",
            {
                "slots": [
                    _row("shares", "600519.SH,000858.SZ"),
                    _row("benchmark", ""),
                ]
            },
        )
        print(" reason:", reasons.get("benchmark"), "pending:", names)
        print(" portfolio benchmark:", portfolio.get("benchmark"))
        self.assertNotIn("benchmark", names)
        self.assertNotIn("benchmark", reasons)
        self.assertIn(portfolio.get("benchmark"), (None, "", []))
        self.assertNotIn("benchmark_output", names)

    def test_protocol_frequency_is_not_a_mention(self) -> None:
        """协议交出的 d 写入。null 不是点到，不写成日线，也不出卡。"""

        print("\n[TestSlotIntersection] 协议频率")
        sentence = "600519 和 000858 做一条等权组合"
        _planner, _steps, _extras, written, _portfolio, names, _reasons = self._fill(
            sentence,
            {"freq": "d", "confidence": {"freq": "confirmed"}},
        )
        print(" freq stored:", written.get("freq"))
        self.assertEqual(written.get("freq"), "d")
        self.assertNotIn("freq", names)
        _planner, _steps, _extras, empty, _portfolio, names, _reasons = self._fill(
            sentence,
            {"freq": None},
        )
        print(" null freq:", empty.get("freq"))
        self.assertNotEqual(empty.get("freq"), "d")
        self.assertNotIn("freq", names)

    def test_protocol_dates_keep_the_kernel_window(self) -> None:
        """null 不点到，两端走内核窗口。原文对不上的八位暂扣且不写入。出卡协议写到的日期题留下。"""

        print("\n[TestSlotIntersection] 未提日期")
        sentence = "600519 和 000858 做一条等权组合"
        window = kernel_window()
        planner, _steps, _extras, kline, _portfolio, names, _reasons = self._fill(
            sentence,
            {"start": None, "end": None},
        )
        record = {
            str(item.get("name")): item
            for item in (getattr(planner, "_fill_record", {}) or {}).get("slots") or []
        }
        print(" null window:", kline.get("start"), kline.get("end"), record.get("start"))
        self.assertEqual(kline.get("start"), window["start"])
        self.assertEqual(kline.get("end"), window["end"])
        self.assertEqual(record["start"]["source"], "default")
        self.assertEqual(record["end"]["source"], "default")
        self.assertNotIn("start", names)
        self.assertNotIn("end", names)
        held, _steps, _extras, rejected, _portfolio, names, reasons = self._fill(
            sentence,
            {
                "start": "20200101",
                "end": "20201231",
                "confidence": {"start": "pending", "end": "pending"},
            },
        )
        withheld = (getattr(held, "_fill_record", {}) or {}).get("withheld") or {}
        print(" withheld:", rejected.get("start"), rejected.get("end"), "pending:", names, "record:", withheld)
        self.assertNotEqual(rejected.get("start"), "20200101")
        self.assertNotEqual(rejected.get("end"), "20201231")
        self.assertIn("start", names)
        self.assertIn("end", names)
        self.assertIn("start", withheld)
        self.assertIn("end", withheld)
        self.assertNotIn("start", reasons)
        self.assertNotIn("end", reasons)
        self.assertIn("shares", names)

    def test_protocol_shares_are_not_accepted_when_unnamed(self) -> None:
        """句中没有这两只代码。整槽暂扣且不写入。出卡协议写到的持有题留下。"""

        print("\n[TestSlotIntersection] 用户没写的协议代码整槽暂扣")
        planner, steps, _extras, kline, _portfolio, names, _reasons = self._fill(
            "做一条等权组合",
            {"shares": "600519.SH,000858.SZ", "confidence": {"shares": "pending"}},
        )
        items = kline.get("shares") or []
        withheld = (getattr(planner, "_fill_record", {}) or {}).get("withheld") or {}
        live = json.dumps(
            [dict(getattr(step, "inputs", None) or {}) for step in steps],
            ensure_ascii=False,
            default=str,
        )
        print(" shares:", items, "pending:", names, "withheld:", withheld)
        print(" live:", live)
        self.assertIn("shares", withheld)
        self.assertEqual(withheld["shares"].get("confidence"), "pending")
        self.assertIn("shares", names)
        self.assertEqual(_codes(items), [])
        self.assertNotIn("600519.SH", live)
        self.assertNotIn("000858.SZ", live)

    def test_hs300_beside_holdings_is_not_the_benchmark(self) -> None:
        """未提及的沪深300 留在持有里。点到并确认时写下基准，这只仍留在持有里。"""

        print("\n[TestSlotIntersection] 并列的沪深300")
        sentence = "600519 和 沪深300 做一条等权组合"
        shares = _row("shares", "600519.SH,000300.SH")
        _planner, _steps, _extras, kline, portfolio, names, _reasons = self._fill(
            sentence,
            {"slots": [shares, _row("benchmark", "000300.SH", mentioned=False)]},
        )
        print(" silent shares:", _codes(kline.get("shares")), "benchmark:", portfolio.get("benchmark"))
        self.assertNotIn("benchmark", names)
        self.assertNotIn("benchmark", portfolio)
        self.assertIn("000300.SH", _codes(kline.get("shares")))
        self.assertIn("600519.SH", _codes(kline.get("shares")))
        _planner, _steps, _extras, kline, portfolio, names, _reasons = self._fill(
            sentence,
            {"slots": [shares, _row("benchmark", "000300.SH")]},
        )
        print(" mentioned shares:", _codes(kline.get("shares")), "benchmark:", portfolio.get("benchmark"))
        self.assertNotIn("benchmark", names)
        self.assertEqual(portfolio.get("benchmark"), "000300.SH")
        self.assertEqual(_codes(kline.get("shares")), ["600519.SH", "000300.SH"])

    def test_protocol_accepts_the_alias_in_the_benchmark_role(self) -> None:
        """行上点到并确认的基准写下，后检再从持有列表拿走。"""

        print("\n[TestSlotIntersection] 以沪深300指数作为基准")
        sentence = "600519 和 000858 做一条等权组合，以沪深300指数作为基准"
        _planner, _steps, _extras, kline, portfolio, names, _reasons = self._fill(
            sentence,
            {
                "benchmark": "000300.SH",
                "shares": "600519.SH,000858.SZ",
                "confidence": {"benchmark": "confirmed", "shares": "confirmed"},
            },
        )
        print(" shares:", _codes(kline.get("shares")), "benchmark:", portfolio.get("benchmark"))
        self.assertNotIn("benchmark", names)
        self.assertEqual(portfolio.get("benchmark"), "000300.SH")
        self.assertNotIn("000300.SH", _codes(kline.get("shares")))
        self.assertEqual(_codes(kline.get("shares")), ["600519.SH", "000858.SZ"])

    def test_protocol_keeps_the_code_inside_the_role_phrase(self) -> None:
        """行上的基准是 000905.SH。句末的沪深300 留在持有项里。"""

        print("\n[TestSlotIntersection] 短语里的代码不被句末别名换掉")
        sentence = "以 000905.SH 指数作为基准，顺便看沪深300"
        _planner, _steps, _extras, kline, portfolio, names, _reasons = self._fill(
            sentence,
            {
                "benchmark": "000905.SH",
                "shares": "000300.SH",
                "confidence": {"benchmark": "confirmed", "shares": "confirmed"},
            },
        )
        print(" shares:", _codes(kline.get("shares")), "benchmark:", portfolio.get("benchmark"))
        self.assertNotIn("benchmark", names)
        self.assertEqual(portfolio.get("benchmark"), "000905.SH")
        self.assertNotIn("000905.SH", _codes(kline.get("shares")))
        self.assertIn("000300.SH", _codes(kline.get("shares")))

    def test_undecided_benchmark_clarifies_and_keeps_the_holding(self) -> None:
        """基准行点到但值为空。空是合法值，沪深300 仍是持有。"""

        print("\n[TestSlotIntersection] 基准还没定")
        sentence = "基准还没定，先看 600519 和 沪深300"
        _planner, _steps, _extras, kline, portfolio, names, reasons = self._fill(
            sentence,
            {
                "slots": [
                    _row("shares", "600519.SH,000300.SH"),
                    _row("benchmark", ""),
                ]
            },
        )
        print(" reason:", reasons.get("benchmark"), "pending:", names, "shares:", _codes(kline.get("shares")))
        print(" portfolio benchmark:", portfolio.get("benchmark"))
        self.assertNotIn("benchmark", names)
        self.assertNotIn("benchmark", reasons)
        self.assertIn(portfolio.get("benchmark"), (None, "", []))
        self.assertIn("000300.SH", _codes(kline.get("shares")))
        self.assertIn("600519.SH", _codes(kline.get("shares")))

    def test_relative_hs300_without_a_model_uses_the_existing_phrase(self) -> None:
        """无模型的「相对沪深300」仍走现有短语，不靠新句子。"""

        print("\n[TestSlotIntersection] 无模型相对沪深300")
        sentence = "600519 和 000858 做一条等权组合，相对沪深300"
        _planner, _steps, _extras, kline, portfolio, names, _reasons = self._fill(
            sentence,
            None,
            model=False,
        )
        print(" shares:", _codes(kline.get("shares")), "benchmark:", portfolio.get("benchmark"))
        self.assertNotIn("benchmark", names)
        self.assertEqual(portfolio.get("benchmark"), "000300.SH")
        self.assertNotIn("000300.SH", _codes(kline.get("shares")))
        self.assertEqual(_codes(kline.get("shares")), ["600519.SH", "000858.SZ"])

    def test_new_sentences_are_not_parsed_without_a_model(self) -> None:
        """「以……指数作为基准」不进启发式。无模型不把沪深300 收成基准。"""

        print("\n[TestSlotIntersection] 无模型不理解新句子")
        sentence = "600519 和 000858 做一条等权组合，以沪深300指数作为基准"
        _planner, _steps, _extras, kline, portfolio, names, _reasons = self._fill(
            sentence,
            None,
            model=False,
        )
        print(" shares:", _codes(kline.get("shares")), "benchmark:", portfolio.get("benchmark"))
        self.assertNotEqual(portfolio.get("benchmark"), "000300.SH")
        self.assertIn("000300.SH", _codes(kline.get("shares")))

    def test_fill_prompt_carries_the_benchmark_contract(self) -> None:
        """角色规则和别名在组合技能的合同上，填槽提示词只是把它带出来。"""

        print("\n[TestSlotIntersection] 提示词来自基准合同")
        planner, _steps, _extras, _kline, _portfolio, _names, _reasons = self._fill(
            "600519 和 000858 做一条等权组合",
            {"benchmark": None},
        )
        schema = planner.registry.get_metadata("qt.ai.hp.portfolio").inputs_schema["benchmark"]
        prompt = planner.provider.prompts[0]
        print(" aliases:", schema.get("aliases"))
        print(" constraint:", schema.get("constraint"))
        print(" prompt has alias:", "沪深300" in prompt and "000300.SH" in prompt)
        self.assertEqual(schema.get("aliases", {}).get("沪深300"), "000300.SH")
        self.assertEqual(schema.get("aliases", {}).get("csi300"), "000300.SH")
        self.assertEqual(schema.get("aliases", {}).get("hs300"), "000300.SH")
        constraint = str(schema.get("constraint") or "")
        self.assertIn("基准", constraint)
        self.assertIn("相对", constraint)
        self.assertIn("指数", constraint)
        self.assertNotIn("Do not invent or repair", constraint)
        self.assertIn("沪深300", prompt)
        self.assertIn("000300.SH", prompt)
        self.assertIn("基准", prompt)
        self.assertNotIn("沪深300", inspect.getsource(_fill_prompt))


if __name__ == "__main__":
    unittest.main()
