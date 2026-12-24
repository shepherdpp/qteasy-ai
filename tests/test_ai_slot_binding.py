# coding=utf-8
# ======================================
# File: test_ai_slot_binding.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-11-28
# Desc:
# 用户槽只来自技能合同。因子 IC 的收法、取数 shares 的项列表，
# 以及稍后的提及、接线和混合资产类型，都在这里验收。
# ======================================

import inspect
import unittest

import json

from tests.fill_protocol import fill_protocol

from qteasy_ai.app import build_default_registry
from qteasy_ai.intents import IntentCatalog
from qteasy_ai.planner import Planner
from qteasy_ai.provider import FakeLLMProvider
from qteasy_ai.skills.data_history import build_data_history_skill
from qteasy_ai.skills.data_kline import build_data_kline_skill
from qteasy_ai.contracts import ToolPlan
from qteasy_ai.executor import PlanExecutor
from qteasy_ai.slot_graph import (
    _exact_sentence_candidates,
    _fill_graph,
    _project,
    asset_type_spec,
    fetch_call_shares,
    kernel_window,
    portfolio_fetch_codes,
)


class TestSkillSlotContracts(unittest.TestCase):
    """必填和形状写在技能上，不写在 Job 的 slots 或步骤声明上。"""

    def test_factor_ic_contract_lives_on_the_skill(self) -> None:
        """五格的必填和收法在技能 schema 上。shares 不是面板项列表。"""

        print("\n[TestSkillSlotContracts] 因子 IC 合同在技能上")
        registry = build_default_registry()
        schema = registry.get_metadata("qt.ai.research.factor_ic_summary").inputs_schema
        planner = Planner(registry, env_facts={})
        step = planner._factor_ic_steps("factor ic")[0]
        catalog = IntentCatalog()
        print(" shares:", schema["shares"])
        print(" slot_decls:", step.slot_decls)
        print(" job slots:", catalog.job_slots("research.factor_ic"))
        self.assertTrue(schema["shares"]["required"])
        self.assertEqual(schema["shares"].get("resolve"), "code")
        self.assertEqual(schema["shares"].get("min_count"), 2)
        self.assertNotIn("element", schema["shares"])
        self.assertTrue(schema["start"]["required"])
        self.assertEqual(schema["start"].get("format"), "YYYYMMDD")
        self.assertTrue(schema["end"]["required"])
        self.assertEqual(schema["factor_htype"].get("resolve"), "column")
        self.assertTrue(schema["factor_htype"]["required"])
        self.assertEqual(schema["return_htype"].get("resolve"), "column")
        self.assertTrue(schema["return_htype"]["required"])
        self.assertEqual(schema["factor_htype"].get("label"), "Factor column")
        self.assertFalse(schema["method"]["required"])
        self.assertNotIn("resolve", schema["method"])
        self.assertEqual(step.slot_decls, {})
        self.assertEqual(catalog.job_slots("research.factor_ic"), [])

    def test_fetch_shares_are_item_lists(self) -> None:
        """history 与 kline 的 shares 都是必填项列表。htype_names 没有 close 缺省。"""

        print("\n[TestSkillSlotContracts] 取数 shares 是项列表")
        registry = build_default_registry()
        history = registry.get_metadata("qt.ai.data.history").inputs_schema
        kline = registry.get_metadata("qt.ai.data.kline").inputs_schema
        print(" history shares:", history["shares"])
        print(" kline shares:", kline["shares"])
        print(" htype default:", history["htype_names"].get("default"))
        for spec in (history["shares"], kline["shares"]):
            self.assertTrue(spec["required"])
            self.assertEqual(spec.get("element"), "code")
            self.assertEqual(spec.get("min_count"), 1)
            self.assertEqual(spec.get("cardinality"), "many")
        self.assertTrue(history["htype_names"]["required"])
        self.assertNotIn("default", history["htype_names"])
        self.assertNotIn("default_kind", history["htype_names"])

    def test_history_handler_joins_item_codes(self) -> None:
        """项列表交给内核前拼成逗号串。"""

        print("\n[TestSkillSlotContracts] history 项列表拼成逗号串")
        seen = {}

        def _capture(**kwargs):
            seen.update(kwargs)
            return object()

        handler = build_data_history_skill(get_history_func=_capture)[1]
        items = [
            {"mention": "600519", "code": "600519.SH", "status": "confirmed"},
            {"mention": "000858", "code": "000858.SZ", "status": "confirmed"},
        ]
        result = handler(htype_names="close", shares=items, start="20240101")
        print(" called shares:", seen.get("shares"))
        print(" ok:", result.get("ok"), result.get("error"))
        self.assertEqual(seen.get("shares"), "600519.SH,000858.SZ")
        self.assertFalse(result.get("ok"))

    def test_kline_schema_matches_history_shares(self) -> None:
        """kline 的 shares 合同与 history 相同，handler 同样接受项列表。"""

        print("\n[TestSkillSlotContracts] kline 与 history 同一 shares 形状")
        registry = build_default_registry()
        history = registry.get_metadata("qt.ai.data.history").inputs_schema["shares"]
        kline = registry.get_metadata("qt.ai.data.kline").inputs_schema["shares"]
        print(" same keys:", sorted(history) == sorted(kline))
        self.assertEqual(history.get("element"), kline.get("element"))
        self.assertEqual(history.get("min_count"), kline.get("min_count"))
        seen = {}

        def _capture(**kwargs):
            seen.update(kwargs)
            return object()

        handler = build_data_kline_skill(get_kline_func=_capture)[1]
        result = handler(
            shares=[{"code": "600519.SH", "status": "confirmed"}],
            start="20240101",
            end="20240131",
        )
        print(" kline shares:", seen.get("shares"), "ok:", result.get("ok"))
        self.assertEqual(seen.get("shares"), "600519.SH")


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


def _pending_names(extras) -> list:
    """澄清卡上的槽名。"""

    pending = (extras.get("clarification") or {}).get("pending") or []
    names = []
    for item in pending:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if name and name not in names:
            names.append(name)
    return names


def _snapshot(extras, skill_name: str) -> dict:
    """澄清前某只技能的输入。"""

    for row in extras.get("accepted_steps") or []:
        if str(row.get("skill_name") or "") == skill_name:
            return dict(row.get("inputs") or {})
    return {}


class TestSlotMention(unittest.TestCase):
    """协议键不是提及。点到与否对照用户句和这一格已有的收值规则。"""

    def _fill(self, sentence: str, protocol: dict):
        planner = Planner(
            build_default_registry(),
            provider=FakeLLMProvider(replies=[fill_protocol(protocol), _card_reply()]),
            env_facts={},
        )
        history = planner._make_step(
            step_id="step_1",
            skill_name="qt.ai.data.history",
            inputs={},
        )
        portfolio = planner._make_step(
            step_id="step_2",
            skill_name="qt.ai.hp.portfolio",
            inputs={},
            depends_on=["step_1"],
        )
        _steps, extras = _fill_graph(planner, [history, portfolio], sentence, None, "")
        print(" pending:", _pending_names(extras))
        print(" record:", getattr(planner, "_fill_record", None))
        print(" history:", _snapshot(extras, "qt.ai.data.history"))
        print(" portfolio:", _snapshot(extras, "qt.ai.hp.portfolio"))
        return planner, extras

    def test_null_protocol_does_not_open_optional_cards(self) -> None:
        """等权两只股票。协议 null 不出基准、频率、资产类型。窗口走缺省。数据类型仍要问。"""

        print("\n[TestSlotMention] 协议 null 不是提及")
        sentence = "600519 和 000858 做一条等权组合"
        protocol = {
            "benchmark": None,
            "benchmark_output": None,
            "freq": None,
            "asset_type": None,
            "htype_names": None,
            "start": None,
            "end": None,
            "shares": None,
            "weights": None,
            "mode": None,
        }
        planner, extras = self._fill(sentence, protocol)
        names = _pending_names(extras)
        record = {
            str(item.get("name")): item
            for item in (getattr(planner, "_fill_record", {}) or {}).get("slots") or []
        }
        window = kernel_window()
        print(" names:", names)
        self.assertIn("htype_names", names)
        self.assertIn("shares", names)
        for absent in (
            "benchmark",
            "benchmark_output",
            "freq",
            "asset_type",
            "weights",
            "start",
            "end",
        ):
            self.assertNotIn(absent, names)
        self.assertEqual(record["start"]["source"], "default")
        self.assertEqual(record["start"]["value"], window["start"])
        self.assertEqual(record["end"]["source"], "default")
        self.assertEqual(record["end"]["value"], window["end"])
        self.assertNotEqual(_snapshot(extras, "qt.ai.hp.portfolio").get("mode"), "equal")
        self.assertNotIn("weights", _snapshot(extras, "qt.ai.hp.portfolio"))

    def test_equal_weight_is_written_from_the_sentence(self) -> None:
        """组图没有 mode。句中的等权仍写成 mode=equal。没说权重就不追问。"""

        print("\n[TestSlotMention] 等权来自原句，没说权重不追问")
        silent = "600519 和 000858 做一条组合"
        _planner, extras = self._fill(silent, {"weights": None, "mode": None})
        names = _pending_names(extras)
        portfolio = _snapshot(extras, "qt.ai.hp.portfolio")
        print(" silent mode:", portfolio.get("mode"), "pending:", names)
        self.assertNotIn("weights", names)
        self.assertNotIn("mode", portfolio)
        self.assertNotEqual(portfolio.get("mode"), "equal")

    def test_benchmark_without_a_code_clarifies_only_that_slot(self) -> None:
        """点到基准且交空。选填可留空接受空值，不走缺省，也不出这张缺值卡。"""

        print("\n[TestSlotMention] 基准点到且交空被接受")
        sentence = "600519 和 000858 做一条等权组合，基准"
        planner, extras = self._fill(
            sentence,
            {
                "slots": [
                    {
                        "name": "benchmark",
                        "value": "",
                        "quote": "基准",
                        "mentioned": True,
                        "certainty": "confirmed",
                        "basis": "sentence",
                    }
                ]
            },
        )
        names = _pending_names(extras)
        record = {
            str(item.get("name")): item
            for item in (getattr(planner, "_fill_record", {}) or {}).get("slots") or []
            if isinstance(item, dict)
        }
        print(" names:", names)
        print(" record benchmark:", record.get("benchmark"))
        self.assertNotIn("benchmark", names)
        self.assertNotIn("benchmark_output", names)
        self.assertEqual((record.get("benchmark") or {}).get("value"), "")
        self.assertEqual((record.get("benchmark") or {}).get("source"), "user")

    def test_written_dates_and_frequency_come_from_the_sentence(self) -> None:
        """句中已经写出的日期和频率由填槽写入，不退回内核窗口。"""

        print("\n[TestSlotMention] 句中日期和频率")
        sentence = "600519 和 000858 从 20240101 到 20240331 做一条等权组合，日线"
        planner, extras = self._fill(
            sentence,
            {
                "start": "20240101",
                "end": "20240331",
                "freq": "d",
                "mode": None,
                "confidence": {"start": "confirmed", "end": "confirmed", "freq": "confirmed"},
            },
        )
        record = {
            str(item.get("name")): item
            for item in (getattr(planner, "_fill_record", {}) or {}).get("slots") or []
        }
        history = _snapshot(extras, "qt.ai.data.history")
        print(" history window:", history.get("start"), history.get("end"), history.get("freq"))
        self.assertEqual(history.get("start"), "20240101")
        self.assertEqual(history.get("end"), "20240331")
        self.assertEqual(history.get("freq"), "d")
        self.assertEqual(record["start"]["source"], "user")
        self.assertNotIn("start", _pending_names(extras))
        self.assertNotIn("freq", _pending_names(extras))


def _codes(value) -> list:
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


class TestFetchWiring(unittest.TestCase):
    """用户槽 shares 只留持有项。基准只进纯函数和 merged_inputs。"""

    def test_open_graph_drops_user_slots_and_skips_benchmark(self) -> None:
        """未提基准的等权开放图不预写用户槽，填完也不出基准卡。"""

        print("\n[TestFetchWiring] 开放图不预写，未提基准不出卡")
        sentence = "600519 和 000858 做一条等权组合"
        payload = {
            "steps": [
                {
                    "skill_name": "qt.ai.data.history",
                    "inputs": {
                        "shares": "600519.SH,000858.SZ",
                        "htype_names": "close",
                        "mode": "equal",
                    },
                    "depends_on": [],
                },
                {
                    "skill_name": "qt.ai.hp.portfolio",
                    "inputs": {"mode": "equal", "method": "simple"},
                    "depends_on": ["step_1"],
                },
            ]
        }
        planner = Planner(
            build_default_registry(),
            provider=FakeLLMProvider(
                replies=[
                    json.dumps(payload),
                    fill_protocol({
                            "shares": "600519.SH,000858.SZ",
                            "htype_names": "close",
                            "confidence": {"shares": "confirmed", "htype_names": "confirmed"},
                        }),
                    _card_reply(),
                ]
            ),
            env_facts={},
        )
        steps, reason = planner._compose_open_dag(sentence)
        print(" reason:", reason)
        print(" composed:", [(step.skill_name, dict(step.inputs)) for step in steps])
        self.assertEqual(reason, "")
        self.assertEqual(steps[0].inputs, {})
        self.assertNotIn("mode", steps[1].inputs)
        _filled, extras = _fill_graph(planner, steps, sentence, None, "")
        names = _pending_names(extras)
        print(" pending:", names)
        history = dict(steps[0].inputs)
        print(" shares:", _codes(history.get("shares")))
        print(" call:", portfolio_fetch_codes(steps))
        self.assertNotIn("benchmark", names)
        self.assertEqual(_codes(history.get("shares")), ["600519.SH", "000858.SZ"])
        self.assertEqual(portfolio_fetch_codes(steps), ["600519.SH", "000858.SZ"])
        self.assertNotIn("tag_along", json.dumps(_snapshot(extras, "qt.ai.hp.portfolio")))

    def test_benchmark_stays_out_of_the_user_slot(self) -> None:
        """提到沪深300 时，纯函数和调用参数含基准，用户槽仍然只有两只股票。"""

        print("\n[TestFetchWiring] 基准只进调用参数")
        sentence = "600519 和 000858 做一条等权组合，相对沪深300"
        held = [
            {"mention": "600519", "code": "600519.SH", "status": "confirmed"},
            {"mention": "000858", "code": "000858.SZ", "status": "confirmed"},
        ]
        registry = build_default_registry()
        seen = {}

        def _capture(**kwargs):
            seen["shares"] = kwargs.get("shares")
            return {"ok": True, "payload": {"rows": 1}}

        def _portfolio(**kwargs):
            seen["benchmark_output"] = kwargs.get("benchmark_output")
            return {"ok": True, "payload": {}}

        for skill_name in ("qt.ai.data.history", "qt.ai.data.kline"):
            seen.clear()
            planner = Planner(registry, env_facts={})
            fetch = planner._make_step(
                step_id="step_1",
                skill_name=skill_name,
                inputs={"shares": list(held), "htype_names": "close", "start": "20240101", "end": "20240331"},
            )
            portfolio = planner._make_step(
                step_id="step_2",
                skill_name="qt.ai.hp.portfolio",
                inputs={"mode": "equal", "benchmark": "000300.SH", "weights": [0.6, 0.4]},
                depends_on=["step_1"],
            )
            codes = portfolio_fetch_codes([fetch, portfolio])
            print(" skill:", skill_name, "codes:", codes, "slot:", _codes(fetch.inputs.get("shares")))
            self.assertEqual(codes, ["600519.SH", "000858.SZ", "000300.SH"])
            self.assertEqual(_codes(fetch.inputs.get("shares")), ["600519.SH", "000858.SZ"])
            self.assertEqual(len(portfolio.inputs.get("weights")), 2)
            registry._impl[skill_name] = _capture
            registry._impl["qt.ai.hp.portfolio"] = _portfolio
            plan = ToolPlan(
                plan_id="plan-wire",
                user_query=sentence,
                steps=[fetch, portfolio],
                execution_mode="execute",
            )
            PlanExecutor(registry).execute(plan, confirm=True, persist_run=False)
            print(" merged:", seen.get("shares"), "output:", seen.get("benchmark_output"))
            print(" slot output:", portfolio.inputs.get("benchmark_output"))
            self.assertIn("000300.SH", str(seen.get("shares")))
            self.assertEqual(seen.get("benchmark_output"), "tag_along")
            self.assertNotIn("benchmark_output", portfolio.inputs)
            self.assertEqual(_codes(fetch.inputs.get("shares")), ["600519.SH", "000858.SZ"])
            self.assertEqual(
                fetch_call_shares(fetch, [fetch, portfolio], registry.get_metadata),
                "600519.SH,000858.SZ,000300.SH",
            )

    def test_hold_compare_asks_shares_once(self) -> None:
        """官方持有对比只问一次持有代码，名字是 shares。"""

        print("\n[TestFetchWiring] 持有对比只问 shares")
        from qteasy_ai.intents.recipes import _hold_compare_steps

        planner = Planner(build_default_registry(), env_facts={})
        steps = _hold_compare_steps(planner, "做一条等权组合")
        _filled, extras = _fill_graph(planner, steps, "做一条等权组合", None, "")
        names = _pending_names(extras)
        schema = planner.registry.get_metadata("qt.ai.hp.portfolio").inputs_schema
        print(" pending:", names)
        print(" decls:", [dict(step.slot_decls) for step in steps])
        self.assertEqual(names.count("shares"), 1)
        self.assertNotIn("holdings", names)
        self.assertNotIn("holdings", schema)
        for step in steps:
            self.assertEqual(step.slot_decls, {})

    def test_diagnosis_shares_match_the_fetch_contract(self) -> None:
        """体检投影出的 shares 与取数技能是同一种项列表，菜谱不预写窗口。"""

        print("\n[TestFetchWiring] 体检 shares 同一形状")
        from qteasy_ai.intents.recipes import _diagnosis_steps

        planner = Planner(build_default_registry(), env_facts={})
        steps = _diagnosis_steps(planner, "看 600519 从 20240101 到 20240331 的摘要", "data.summary")
        projected = _project(planner, steps, set(), "data.summary")
        shares = next(slot for slot in projected if slot.get("name") == "shares")
        print(" shares:", shares.get("element"), shares.get("min_count"))
        print(" inputs:", dict(steps[0].inputs))
        self.assertEqual(shares.get("element"), "code")
        self.assertEqual(shares.get("min_count"), 1)
        self.assertEqual(steps[0].inputs, {})
        self.assertEqual(steps[0].slot_decls, {})

    def test_gold_table_still_returns_the_sentence(self) -> None:
        """整句金句表还在，原来的候选还交得出来。"""

        print("\n[TestFetchWiring] 金句表仍在")
        sentence = "000001.SZ 和 000002.SZ 做一条等权组合，相对沪深300"
        found = _exact_sentence_candidates(sentence)
        print(" found:", found)
        self.assertEqual(found.get("shares"), "000001.SZ,000002.SZ")
        self.assertNotIn("holdings", found)
        self.assertNotIn("benchmark_output", found)
        self.assertEqual(found.get("benchmark"), "沪深300")
        self.assertEqual(found.get("mode"), "equal")


class TestMixedAssetType(unittest.TestCase):
    """股票和指数在同一份取数代码里时，asset_type 只能空。"""

    def test_unmentioned_asset_type_stays_empty(self) -> None:
        """提到沪深300 后取数列表含指数，资产类型不出卡，也不写 tag_along。"""

        print("\n[TestMixedAssetType] 混合代码不写资产类型")
        from qteasy_ai.intents.recipes import _hold_compare_steps

        sentence = "000001.SZ 和 000002.SZ 的 close 做一条等权组合，相对沪深300"
        planner = Planner(build_default_registry(), env_facts={})
        steps = _hold_compare_steps(planner, sentence)
        _filled, extras = _fill_graph(planner, steps, sentence, None, "")
        codes = portfolio_fetch_codes(steps)
        kline = next(step for step in steps if step.skill_name == "qt.ai.data.kline")
        portfolio = next(step for step in steps if step.skill_name == "qt.ai.hp.portfolio")
        pending = _pending_names(extras)
        print(" fetch:", codes, "asset:", kline.inputs.get("asset_type"), "pending:", pending)
        self.assertIn("000300.SH", codes)
        self.assertEqual(
            [item.get("code") for item in kline.inputs.get("shares") or []],
            ["000001.SZ", "000002.SZ"],
        )
        self.assertNotIn("asset_type", kline.inputs)
        self.assertNotIn("asset_type", pending)
        self.assertNotEqual(portfolio.inputs.get("benchmark_output"), "tag_along")

    def test_written_e_on_mixed_codes_is_clarified(self) -> None:
        """混合代码上写出 E 时只澄清这一格。拒因是混合列表，枚举仍是合同原样。"""

        print("\n[TestMixedAssetType] 混合代码拒绝 E")
        from qteasy_ai.intents.recipes import _hold_compare_steps

        sentence = "000001.SZ 和 000002.SZ 的 close 做一条等权组合，跟沪深300做一个对比 E"
        planner = Planner(build_default_registry(), env_facts={})
        steps = _hold_compare_steps(planner, sentence)
        filled, extras = _fill_graph(planner, steps, sentence, None, "")
        pending = (extras.get("clarification") or {}).get("pending") or []
        row = next(item for item in pending if isinstance(item, dict) and item.get("name") == "asset_type")
        print(" pending:", _pending_names(extras), "enum:", row.get("enum"), "error:", row.get("error"))
        print(" visible:", [step.skill_name for step in filled])
        self.assertEqual(filled[0].skill_name, "qt.ai.system.fallback")
        self.assertEqual(
            row.get("error"),
            "A mixed stock and index list only allows an empty asset type.",
        )
        self.assertEqual(row.get("enum"), asset_type_spec()["enum"])
        self.assertNotIn("asset_type", filled[0].inputs)


class _Sidebar:
    """记下 set_slot 写过的名字。"""

    def __init__(self) -> None:
        self.task = type("Task", (), {"slots": {}})()
        self.names: list = []

    def set_slot(self, name, value, source="", confirmed=False) -> None:
        self.names.append(str(name))
        self.task.slots[str(name)] = value


class TestOneProjection(unittest.TestCase):
    """投影不再按 Job 改必填、形状或图。"""

    def test_projection_source_has_no_job_rewrite(self) -> None:
        """投影和填槽源码不再按 Job 跳过或改图。"""

        print("\n[TestOneProjection] 源码不再改写槽")
        banned = (
            "assemble_only",
            "user_slot",
            "_DIAGNOSIS_KEYS",
            "_finish_portfolio_graph",
            "_bake_describe_view",
        )
        for func in (_project, _fill_graph):
            source = inspect.getsource(func)
            hits = [name for name in banned if name in source]
            print(" ", func.__name__, hits)
            self.assertEqual(hits, [])
        signature = inspect.signature(Planner._make_step)
        print(" make_step:", list(signature.parameters))
        self.assertNotIn("slot_decls", signature.parameters)

    def test_old_slot_decls_are_dropped(self) -> None:
        """旧计划里的 slot_decls 能读进来，内容丢掉。"""

        print("\n[TestOneProjection] 旧 slot_decls 丢掉")
        plan = ToolPlan.from_dict({
            "plan_id": "old",
            "user_query": "q",
            "steps": [{
                "step_id": "step_1",
                "skill_name": "qt.ai.data.kline",
                "slot_decls": {"shares": {"required": False}},
            }],
        })
        print(" slot_decls:", plan.steps[0].slot_decls)
        self.assertEqual(plan.steps[0].slot_decls, {})

    def test_official_and_open_share_one_projection(self) -> None:
        """同一对技能，官方 Job 和开放图的用户槽与调用副本相同。"""

        print("\n[TestOneProjection] 官方图与开放图同一投影")
        sentence = "600519 和 000858 做一条等权组合，相对沪深300"
        planner = Planner(build_default_registry(), env_facts={})
        for job in ("", "research.hold_compare"):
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
            steps, extras = _fill_graph(planner, [kline, portfolio], sentence, None, job)
            names = [str(slot.get("name")) for slot in _project(planner, steps, job=job)]
            codes = [item.get("code") for item in (kline.inputs.get("shares") or [])]
            called = fetch_call_shares(kline, steps, planner.registry.get_metadata)
            print(" job:", repr(job), "names:", names)
            print(" shares:", codes, "call:", called, "pending:", extras.get("clarification"))
            self.assertIn("shares", names)
            self.assertIn("benchmark", names)
            self.assertEqual(codes, ["600519.SH", "000858.SZ"])
            self.assertEqual(called, "600519.SH,000858.SZ,000300.SH")

    def test_describe_view_defaults_without_the_job(self) -> None:
        """没说视图时写成 shape，来源是合同缺省，不看 Job 名。"""

        print("\n[TestOneProjection] describe.view 合同缺省")
        sentence = "看一下 600519"
        planner = Planner(build_default_registry(), env_facts={})
        for job in ("", "data.summary"):
            kline = planner._make_step(
                step_id="step_1",
                skill_name="qt.ai.data.kline",
                inputs={},
            )
            describe = planner._make_step(
                step_id="step_2",
                skill_name="qt.ai.hp.describe",
                inputs={},
                depends_on=["step_1"],
            )
            _steps, extras = _fill_graph(planner, [kline, describe], sentence, None, job)
            print(" job:", repr(job), "view:", describe.inputs.get("view"), "defaults:", extras.get("slot_defaults"))
            self.assertEqual(describe.inputs.get("view"), "shape")
            self.assertEqual((extras.get("slot_defaults") or {}).get("view"), "default")

    def test_diagnosis_handler_defaults_are_not_slots(self) -> None:
        """波动率窗口和其余体检缺省不再出槽，也不进侧栏。"""

        print("\n[TestOneProjection] 体检缺省不再出槽")
        sentence = "600519 和 000858 的波动率"
        planner = Planner(build_default_registry(), env_facts={})
        kline = planner._make_step(
            step_id="step_1",
            skill_name="qt.ai.data.kline",
            inputs={},
        )
        volatility = planner._make_step(
            step_id="step_2",
            skill_name="qt.ai.hp.volatility",
            inputs={},
            depends_on=["step_1"],
        )
        describe = planner._make_step(
            step_id="step_3",
            skill_name="qt.ai.hp.describe",
            inputs={},
            depends_on=["step_1"],
        )
        session = _Sidebar()
        steps = [kline, volatility, describe]
        _steps, extras = _fill_graph(planner, steps, sentence, session, "data.summary")
        names = [str(slot.get("name")) for slot in _project(planner, steps, job="data.summary")]
        pending = [
            str(item.get("name"))
            for item in ((extras.get("clarification") or {}).get("pending") or [])
            if isinstance(item, dict)
        ]
        print(" names:", names)
        print(" pending:", pending, "window:", volatility.inputs.get("window"), "sidebar:", session.names)
        for name in ("window", "n", "annualize"):
            self.assertNotIn(name, names)
            self.assertNotIn(name, pending)
            self.assertNotIn(name, session.names)
        self.assertNotEqual(volatility.inputs.get("window"), 20)


if __name__ == "__main__":
    unittest.main()
