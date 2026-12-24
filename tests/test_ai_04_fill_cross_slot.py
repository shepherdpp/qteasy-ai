# coding=utf-8
# ======================================
# File: test_ai_04_fill_cross_slot.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-12-18
# Desc:
# 两臂汇合后只做一次质检。跨槽结论在写入前进入同一份报告。
# ======================================

import inspect
import json
import unittest
from typing import Any, Dict, List, Optional, Sequence

from qteasy_ai.app import build_default_registry
from qteasy_ai.planner import Planner
from qteasy_ai.provider import FakeLLMProvider
from qteasy_ai.session import ConversationState
from qteasy_ai.slot_graph import (
    _PROSPECTIVE_UNAVAILABLE,
    _apply_judged,
    _assemble_qc_input,
    _fill_cycle,
    _fill_graph,
    _inspect_fill,
    _project,
    _rule_any_of,
    _rule_mixed_asset,
    _rule_same_history_column,
    _rule_weight_count,
    asset_type_spec,
    portfolio_fetch_codes,
)

_NOT_GIVEN = "用户未明确给出"
_COUNT = "Weight count does not match the holdings."
_MIXED = "A mixed stock and index list only allows an empty asset type."
_KLINE = "qt.ai.data.kline"
_PORTFOLIO = "qt.ai.hp.portfolio"
_HISTORY = "qt.ai.data.history"
_FACTOR = "qt.ai.research.factor_ic_summary"


def _planner(reply: str = "") -> Planner:
    """有模型时带一条填槽回复。空回复表示没有模型。"""

    if reply:
        return Planner(
            build_default_registry(),
            provider=FakeLLMProvider(replies=[reply, reply]),
            env_facts={},
        )
    return Planner(build_default_registry(), env_facts={})


def _protocol(rows: Sequence[Dict[str, Any]]) -> str:
    """一行协议。"""

    return json.dumps({"slots": list(rows)}, ensure_ascii=False)


def _row(
    name: str,
    value: Any,
    *,
    mentioned: bool = True,
    certainty: str = "confirmed",
    quote: str = "",
) -> Dict[str, Any]:
    """清单上的一格。"""

    return {
        "name": name,
        "value": value,
        "quote": quote if quote else str(value),
        "mentioned": mentioned,
        "certainty": certainty,
        "basis": "",
    }


def _codes(value: Any) -> List[str]:
    """持有值里的代码，保持原顺序。"""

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


def _holding(code: str, status: str = "confirmed") -> Dict[str, str]:
    """测试里预先放上步骤的一项持有。"""

    return {"code": code, "mention": code, "status": status}


class TestFillCrossSlot(unittest.TestCase):
    """同一质检入口上的跨槽结论，以及写入之后不再改判定。"""

    def _steps(self, planner: Planner, skills: Sequence[str], inputs: Optional[Dict[str, Any]] = None) -> List[Any]:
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
        return {"report": cycle["report"], "steps": steps, "projected": projected, "planner": planner}

    def test_model_keeps_benchmark_inside_holdings(self) -> None:
        """两只权重对上拿掉基准后的只数。接受后持有仍含基准。"""

        print("\n[TestFillCrossSlot] 接受后持有仍含基准")
        holdings = "000001.SZ,000002.SZ,000300.SH"
        rows = [
            _row("shares", holdings),
            _row("benchmark", "000300.SH"),
            _row("weights", [0.5, 0.5]),
        ]
        found = self._cycle([_KLINE, _PORTFOLIO], rows, "两只股票加沪深300")
        report = found["report"]
        accepted = report["accepted"]
        print(" accepted shares:", _codes(accepted["shares"]["value"]))
        print(" accepted weights:", accepted["weights"]["value"])
        self.assertIn("000300.SH", _codes(accepted["shares"]["value"]))
        self.assertIn("weights", accepted)
        self.assertNotIn("weights", report["rejected"])
        planner = found["planner"]
        _fill_graph(planner, found["steps"], "两只股票加沪深300", None, job="open")
        kline = found["steps"][0]
        written = _codes((kline.inputs or {}).get("shares"))
        fetched = portfolio_fetch_codes(found["steps"])
        print(" written shares:", written)
        print(" fetch codes:", fetched)
        self.assertEqual(written, _codes(accepted["shares"]["value"]))
        self.assertIn("000300.SH", written)
        self.assertIn("000300.SH", fetched)

    def test_weight_count_rejects_without_stripping_holdings(self) -> None:
        """三只权重对不上。持有仍含基准，组合步没有加权模式。"""

        print("\n[TestFillCrossSlot] 只数不符且不剥持有")
        holdings = "000001.SZ,000002.SZ,000300.SH"
        rows = [
            _row("shares", holdings),
            _row("benchmark", "000300.SH"),
            _row("weights", [0.2, 0.3, 0.5]),
        ]
        found = self._cycle([_KLINE, _PORTFOLIO], rows, "权重三只")
        report = found["report"]
        print(" rejected:", report["rejected"].get("weights"))
        print(" weights accepted:", "weights" in report["accepted"])
        self.assertEqual(report["rejected"].get("weights"), _COUNT)
        self.assertNotIn("weights", report["accepted"])
        self.assertIn("000300.SH", _codes(report["accepted"]["shares"]["value"]))
        _fill_graph(found["planner"], found["steps"], "权重三只", None, job="open")
        kline = found["steps"][0]
        portfolio = found["steps"][1]
        written = _codes((kline.inputs or {}).get("shares"))
        print(" written shares:", written)
        print(" portfolio:", dict(portfolio.inputs or {}))
        self.assertIn("000300.SH", written)
        self.assertNotEqual((portfolio.inputs or {}).get("mode"), "weighted")

    def test_withheld_holdings_move_weights_to_pending(self) -> None:
        """持有暂扣时，已确认的权重改暂扣，不按旧持有判只数。"""

        print("\n[TestFillCrossSlot] 持有暂扣则权重暂扣")
        seeded = {
            "shares": [_holding("000001.SZ"), _holding("000002.SZ")],
            "weights": [0.5, 0.5],
        }
        rows = [
            _row("shares", "000001.SZ,000002.SZ", certainty="pending"),
            _row("weights", [0.4, 0.6]),
        ]
        found = self._cycle([_KLINE, _PORTFOLIO], rows, "持有还没确认", seeded)
        report = found["report"]
        print(" withheld:", report["withheld"].get("weights"))
        print(" rejected weights:", report["rejected"].get("weights"))
        self.assertIn("weights", report["withheld"])
        self.assertEqual(report["withheld"]["weights"].get("confidence"), "pending")
        self.assertNotIn("weights", report["accepted"])
        self.assertNotIn("weights", report["rejected"])
        self.assertIn("shares", report["withheld"])

    def test_unmentioned_holdings_use_step_snapshot(self) -> None:
        """本轮不交持有。只数用步骤上留下的两只。三只权重才拒绝。"""

        print("\n[TestFillCrossSlot] 未再交持有时用步骤上的只数")
        planner = _planner()
        steps = self._steps(
            planner,
            [_KLINE, _PORTFOLIO],
            {"shares": [_holding("000001.SZ"), _holding("000002.SZ")]},
        )
        projected = _project(planner, steps)

        def _report(weights: List[float]) -> Dict[str, Any]:
            cells = {}
            for slot in projected:
                name = str(slot.get("name") or "")
                if name == "weights":
                    cells[name] = {
                        "value": list(weights),
                        "mentioned": True,
                        "certainty": "confirmed",
                        "quote": "",
                    }
                else:
                    cells[name] = {
                        "value": None,
                        "mentioned": False,
                        "certainty": "",
                        "quote": "",
                    }
            packet = _assemble_qc_input(
                projected,
                steps,
                cells,
                None,
                True,
                "只改权重",
                [],
                None,
            )
            packet["planner"] = planner
            return _inspect_fill(packet)

        matched = _report([0.5, 0.5])
        print(" matched accepted:", matched["accepted"].get("weights"))
        print(" matched rejected:", matched["rejected"].get("weights"))
        self.assertIn("weights", matched["accepted"])
        self.assertNotIn("weights", matched["rejected"])
        self.assertNotIn("shares", matched["rejected"])
        mismatched = _report([0.2, 0.3, 0.5])
        print(" mismatched:", mismatched["rejected"].get("weights"))
        self.assertEqual(mismatched["rejected"].get("weights"), _COUNT)
        self.assertNotIn("weights", mismatched["accepted"])

    def test_history_window_defaults_skip_any_of(self) -> None:
        """起止有内核缺省时不入拒绝。拿掉缺省且拟定值为空时两格都拒绝。"""

        print("\n[TestFillCrossSlot] 历史窗口 any_of")
        found = self._cycle([_HISTORY], [], "看历史")
        report = found["report"]
        print(" start:", report["accepted"].get("start"))
        print(" end:", report["accepted"].get("end"))
        print(" rejected:", sorted(report["rejected"]))
        self.assertEqual(report["accepted"]["start"]["source"], "default")
        self.assertEqual(report["accepted"]["end"]["source"], "default")
        self.assertNotIn("start", report["rejected"])
        self.assertNotIn("end", report["rejected"])
        bare = []
        for slot in found["projected"]:
            if str(slot.get("name") or "") not in {"start", "end"}:
                continue
            copy = dict(slot)
            copy.pop("default_kind", None)
            copy.pop("default", None)
            bare.append(copy)
        direct: Dict[str, Any] = {"accepted": {}, "rejected": {}, "withheld": {}}
        _rule_any_of(direct, {}, bare, set(), found["planner"], found["steps"])
        print(" direct rejected:", direct["rejected"])
        self.assertIn("start", direct["rejected"])
        self.assertIn("end", direct["rejected"])
        self.assertNotIn("start", direct["accepted"])
        self.assertNotIn("end", direct["accepted"])

    def test_same_history_column_rejects_later_field(self) -> None:
        """两格都交 close。拒后面那一格，步骤上没有先写下再删掉。"""

        print("\n[TestFillCrossSlot] 同名历史列")
        rows = [
            _row("factor_htype", "close", quote="close"),
            _row("return_htype", "close", quote="close"),
            _row("shares", "000001.SZ,000002.SZ"),
        ]
        found = self._cycle([_FACTOR], rows, "因子和收益都用收盘价")
        report = found["report"]
        reason = str(report["rejected"].get("return_htype") or "")
        print(" factor:", report["accepted"].get("factor_htype"))
        print(" return reason:", reason)
        self.assertIn("must differ", reason)
        self.assertEqual(report["accepted"]["factor_htype"]["value"], "close")
        self.assertNotIn("return_htype", report["accepted"])
        _fill_graph(found["planner"], found["steps"], "因子和收益都用收盘价", None, job="open")
        written = dict(found["steps"][0].inputs or {})
        print(" written:", written)
        self.assertEqual(written.get("factor_htype"), "close")
        self.assertNotIn("return_htype", written)

    def test_mixed_asset_rejects_any_non_empty_type(self) -> None:
        """股票和指数混在一起时，E 和 FD 都拒绝。持有暂扣时资产类型仍可接受。"""

        print("\n[TestFillCrossSlot] 混合列表上的非空资产类型")
        holdings = "000001.SZ,000300.SH"
        for asset in ("E", "FD"):
            rows = [
                _row("shares", holdings),
                _row("asset_type", asset, quote=asset),
            ]
            found = self._cycle([_KLINE], rows, "股票和指数")
            report = found["report"]
            slot = next(item for item in found["projected"] if item.get("name") == "asset_type")
            print(" asset:", asset, "reason:", report["rejected"].get("asset_type"))
            print(" enum:", slot.get("enum"), "aliases:", slot.get("aliases"))
            self.assertEqual(report["rejected"].get("asset_type"), _MIXED)
            self.assertNotIn("asset_type", report["accepted"])
            self.assertEqual(_codes(report["accepted"]["shares"]["value"]), ["000001.SZ", "000300.SH"])
            contract = asset_type_spec()
            self.assertEqual(slot.get("enum"), contract["enum"])
            self.assertEqual(slot.get("aliases"), contract["aliases"])
        pending = self._cycle(
            [_KLINE],
            [
                _row("shares", holdings, certainty="pending"),
                _row("asset_type", "E", quote="E"),
            ],
            "持有还没确认",
        )
        pending_report = pending["report"]
        print(" pending asset:", pending_report["accepted"].get("asset_type"))
        self.assertIn("asset_type", pending_report["accepted"])
        self.assertNotIn("asset_type", pending_report["rejected"])
        self.assertEqual(pending_report["accepted"]["asset_type"]["value"], "E")

    def test_mentioned_empty_asset_type_is_accepted_on_mixed_list(self) -> None:
        """混合持有上点到且交空的资产类型。空是合法值，混合规则放过。"""

        print("\n[TestFillCrossSlot] 点到且交空的资产类型被接受")
        holdings = "000001.SZ,000300.SH"
        found = self._cycle(
            [_KLINE],
            [
                _row("shares", holdings),
                _row("asset_type", "", quote=""),
            ],
            "股票和指数，资产类型留空",
        )
        report = found["report"]
        print(" accepted asset:", report["accepted"].get("asset_type"))
        print(" rejected asset:", report["rejected"].get("asset_type"))
        print(" accepted shares:", _codes((report["accepted"].get("shares") or {}).get("value")))
        self.assertIn("asset_type", report["accepted"])
        self.assertEqual((report["accepted"].get("asset_type") or {}).get("value"), "")
        self.assertEqual((report["accepted"].get("asset_type") or {}).get("source"), "user")
        self.assertNotIn("asset_type", report["rejected"])
        self.assertEqual(_codes(report["accepted"]["shares"]["value"]), ["000001.SZ", "000300.SH"])

    def test_leftover_asset_type_is_rejected_when_unmentioned(self) -> None:
        """步骤上已有 E。本轮只交混合持有。报告拒绝资产类型，写入后不再留着 E。"""

        print("\n[TestFillCrossSlot] 遗留资产类型未提及仍拒绝")
        holdings = "000001.SZ,000300.SH"
        found = self._cycle(
            [_KLINE],
            [_row("shares", holdings)],
            "股票和指数",
            {"asset_type": "E"},
        )
        report = found["report"]
        print(" rejected asset:", report["rejected"].get("asset_type"))
        print(" accepted asset:", report["accepted"].get("asset_type"))
        print(" accepted shares:", _codes((report["accepted"].get("shares") or {}).get("value")))
        self.assertEqual(report["rejected"].get("asset_type"), _MIXED)
        self.assertNotIn("asset_type", report["accepted"])
        _apply_judged(found["planner"], found["steps"], found["projected"], report, {})
        written = (found["steps"][0].inputs or {}).get("asset_type")
        print(" written asset:", written)
        self.assertNotEqual(written, "E")
        self.assertIn(written, (None, "", []))

    def test_leftover_weights_are_rejected_when_unmentioned(self) -> None:
        """步骤上两只持有和两只权重。本轮只交三只持有。报告拒绝权重。"""

        print("\n[TestFillCrossSlot] 遗留权重未提及仍拒绝")
        seeded = {
            "shares": [_holding("000001.SZ"), _holding("000002.SZ")],
            "weights": [0.5, 0.5],
        }
        found = self._cycle(
            [_KLINE, _PORTFOLIO],
            [_row("shares", "000001.SZ,000002.SZ,000063.SZ")],
            "改成三只",
            seeded,
        )
        report = found["report"]
        print(" rejected weights:", report["rejected"].get("weights"))
        print(" accepted weights:", report["accepted"].get("weights"))
        print(" accepted shares:", _codes((report["accepted"].get("shares") or {}).get("value")))
        self.assertEqual(report["rejected"].get("weights"), _COUNT)
        self.assertNotIn("weights", report["accepted"])
        _apply_judged(found["planner"], found["steps"], found["projected"], report, {})
        written = (found["steps"][1].inputs or {}).get("weights")
        print(" written weights:", written)
        self.assertIn(written, (None, "", []))

    def test_static_path_uses_the_same_report(self) -> None:
        """无模型走同一入口。未提及仍是原原因。接受后的基准留在持有里。"""

        print("\n[TestFillCrossSlot] 无模型同一份报告")
        planner = _planner()
        steps = self._steps(planner, [_KLINE])
        projected = _project(planner, steps)
        cycle = _fill_cycle(planner, steps, projected, "hello there", [])
        report = cycle["report"]
        print(" static rejected shares:", report["rejected"].get("shares"))
        print(" keys:", sorted(report))
        self.assertEqual(set(report), {"accepted", "rejected", "withheld"})
        self.assertEqual(report["rejected"].get("shares"), _NOT_GIVEN)
        cells = {}
        for slot in projected:
            name = str(slot.get("name") or "")
            if name == "shares":
                cells[name] = {
                    "value": "000001.SZ,000300.SH",
                    "mentioned": True,
                    "certainty": "confirmed",
                    "quote": "",
                }
            elif name == "asset_type":
                cells[name] = {
                    "value": "FD",
                    "mentioned": True,
                    "certainty": "confirmed",
                    "quote": "FD",
                }
            else:
                cells[name] = {"value": None, "mentioned": False, "certainty": "", "quote": ""}
        packet = _assemble_qc_input(
            projected,
            steps,
            cells,
            None,
            True,
            "股票和指数",
            [],
            None,
        )
        packet["planner"] = planner
        inspected = _inspect_fill(packet)
        print(" inspected asset:", inspected["rejected"].get("asset_type"))
        print(" inspected shares:", _codes(inspected["accepted"]["shares"]["value"]))
        self.assertEqual(set(inspected), {"accepted", "rejected", "withheld"})
        self.assertEqual(inspected["rejected"].get("asset_type"), _MIXED)
        self.assertIn("000300.SH", _codes(inspected["accepted"]["shares"]["value"]))
        session = ConversationState.empty("cross-keep")
        session.start_task(query="keep holdings", job="open")
        session.set_slot(
            "shares",
            [_holding("000001.SZ"), _holding("000300.SH")],
            source="user",
            confirmed=True,
        )
        session.set_slot("benchmark", "000300.SH", source="user", confirmed=True)
        graph_planner = _planner()
        graph_steps = self._steps(graph_planner, [_KLINE, _PORTFOLIO])
        _fill_graph(graph_planner, graph_steps, "keep holdings", session, job="open")
        written = _codes((graph_steps[0].inputs or {}).get("shares"))
        fetched = portfolio_fetch_codes(graph_steps)
        print(" kept shares:", written)
        print(" fetch:", fetched)
        self.assertIn("000300.SH", written)
        self.assertIn("000001.SZ", written)
        self.assertIn("000300.SH", fetched)

    def test_source_guards(self) -> None:
        """装配不分支，质检不写步骤，图上不再改报告。"""

        print("\n[TestFillCrossSlot] 源码守卫")
        assemble = inspect.getsource(_assemble_qc_input)
        for token in ("provider", "candidate_source", "_mentioned_rows", "_static_confidence"):
            self.assertNotIn(token, assemble)
        inspect_src = inspect.getsource(_inspect_fill)
        for token in (
            "provider",
            "candidate_source",
            "_apply_judged",
            "_author_clarification",
            "_drop_accepted_benchmark",
        ):
            self.assertNotIn(token, inspect_src)
        cycle = inspect.getsource(_fill_cycle)
        self.assertEqual(cycle.count("_assemble_qc_input"), 1)
        self.assertEqual(cycle.count("_inspect_fill"), 1)
        self.assertNotIn("_judge_slots", cycle)
        provider_if = cycle.find("if provider is not None")
        static_else = cycle.find("else:", provider_if)
        self.assertGreater(cycle.find("_assemble_qc_input"), static_else)
        self.assertGreater(cycle.find("_inspect_fill"), static_else)
        graph = inspect.getsource(_fill_graph)
        for token in (
            "_drop_accepted_benchmark",
            "_reject_weight_count",
            "_mixed_asset_value",
            "reject_same_history_column",
        ):
            self.assertNotIn(token, graph)
        tail = graph[graph.find("_apply_judged"):]
        self.assertNotIn('report["rejected"]', tail)
        self.assertNotIn("accepted.pop", tail)
        self.assertNotIn("accepted_now.pop", tail)
        for rule in (
            _rule_any_of,
            _rule_weight_count,
            _rule_mixed_asset,
            _rule_same_history_column,
        ):
            body = inspect.getsource(rule)
            self.assertNotIn("_clear_slot", body)
            self.assertNotIn("_write_element", body)
        for rule in (_rule_weight_count, _rule_mixed_asset):
            body = inspect.getsource(rule)
            self.assertIn("is _PROSPECTIVE_UNAVAILABLE", body)
            self.assertNotIn("if not holding", body)
            self.assertNotIn("holding is None", body)
            self.assertNotIn('holding == ""', body)
            self.assertNotIn("holding == []", body)
        self.assertTrue(_PROSPECTIVE_UNAVAILABLE)


if __name__ == "__main__":
    unittest.main()
