# coding=utf-8
# ======================================
# File: test_ai_04_commit_optional_defaults.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-11-12
# Desc:
# 选填缺省：没提到就留缺省、不出卡；提到了却没有合法值才出题，缺省是选项。
# ======================================

import datetime
import json

from tests.fill_protocol import fill_protocol
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple

from qteasy_ai.app import QteasyAssistant, build_default_registry
from qteasy_ai.memory_store import MemoryStore
from qteasy_ai.planner import Planner
from qteasy_ai.provider import FakeLLMProvider
from qteasy_ai import slot_graph
from qteasy_ai.slot_graph import _pending_after_fill, apply_ordered_answers

_GOLD = "600519 和 000858 做一条等权组合"
_WINDOW_DIGIT = "600519 和 000858 做一条等权组合，看过去3年的持仓收益率，并跟沪深300做一个对比"
_WINDOW_CN = "600519 和 000858 做一条等权组合，看过去三年的持仓收益率，并跟沪深300做一个对比"
_HISTORY = "get_history_data close for 000300.SH"
_HISTORY_WINDOW = "get_history_data close for 000300.SH，过去三年"
_SPAN = "600519 和 000858 做一条等权组合，看过去一段时间的持仓收益率，并跟沪深300做一个对比"
_SCREEN = "筛股 银行业 跌幅超过 10%"
_SCREEN_BAD = "筛股 回看 abc 跌 10% 银行业"
_DATE = re.compile(r"(?<!\d)20\d{6}(?!\d)")
_WINDOW_HINT = "Provide at least one of start or end. rows alone does not select a history window."


def _planner(replies: List[str] = None) -> Planner:
    """假模型或无模型的规划器。"""

    provider = FakeLLMProvider(replies=list(replies or [])) if replies is not None else None
    return Planner(build_default_registry(), provider=provider, env_facts={})


def _kernel_ends() -> Tuple[str, str]:
    """测试自己算的内核窗口：今天，以及今天减 365 天。不调用实现。"""

    today = datetime.date.today()
    end = today.strftime("%Y%m%d")
    start = (today - datetime.timedelta(days=365)).strftime("%Y%m%d")
    return start, end


def _three_year_ends() -> Tuple[str, str]:
    """今天减三年的两种写法，用来证明缺省标签不是这句话折出来的。"""

    today = datetime.date.today()
    try:
        calendar = today.replace(year=today.year - 3)
    except ValueError:
        calendar = today.replace(year=today.year - 3, day=28)
    by_days = today - datetime.timedelta(days=365 * 3)
    return calendar.strftime("%Y%m%d"), by_days.strftime("%Y%m%d")


def _confirmable(plan: Any) -> bool:
    """可见步骤里没有澄清回退。"""

    return "qt.ai.system.fallback" not in [step.skill_name for step in plan.steps]


def _pending(plan: Any) -> List[Dict[str, Any]]:
    """澄清卡上的题。"""

    blob = (plan.assumptions or {}).get("clarification") or {}
    return [item for item in (blob.get("pending") or []) if isinstance(item, dict)]


def _names(plan: Any) -> List[str]:
    """待答题名。"""

    return [str(item.get("name") or "") for item in _pending(plan)]


def _snap(plan: Any, skill: str) -> Dict[str, Any]:
    """快照或可见步骤上的 inputs。"""

    accepted = (plan.assumptions or {}).get("accepted_steps") or []
    for step in accepted:
        if str(step.get("skill_name") or "") == skill:
            return dict(step.get("inputs") or {})
    for step in plan.steps:
        if step.skill_name == skill:
            return dict(step.inputs or {})
    return {}


def _blob(plan: Any) -> str:
    """快照和可见步骤里的输入原文，用来找不该出现的日期。"""

    chunks = [json.dumps((plan.assumptions or {}).get("accepted_steps") or [], ensure_ascii=False)]
    chunks.append(
        json.dumps(
            [{"skill": step.skill_name, "inputs": dict(step.inputs or {})} for step in plan.steps],
            ensure_ascii=False,
        )
    )
    return "\n".join(chunks)


def _option(row: Dict[str, Any], option_id: str) -> Dict[str, Any]:
    """按 id 取一个选项。没有则空 dict。"""

    for item in row.get("options") or []:
        if str(item.get("id") or "") == option_id:
            return item
    return {}


def _raw_plan(result: Dict[str, Any]) -> Dict[str, Any]:
    """助手 raw 结果里的计划。"""

    plan = result.get("plan") or {}
    return plan if isinstance(plan, dict) else {}


class TestAi04CommitOptionalDefaults(unittest.TestCase):
    """提到了的选填槽不能带着缺省跳过。"""

    def test_equal_weight_without_window_keeps_kernel_dates(self) -> None:
        """等权金句没提窗口：可确认，不出日期卡，两端写入内核窗口且来源是缺省。"""

        print("\n[TestAi04OptionalDefaults] 等权金句无窗口")
        plan = _planner().build_plan(_GOLD, mode="plan")
        kline = _snap(plan, "qt.ai.data.kline")
        window = slot_graph.kernel_window()
        defaults = (plan.assumptions or {}).get("slot_defaults") or {}
        print(" confirmable:", _confirmable(plan), "pending:", _names(plan))
        print(" kline start:", kline.get("start"), "end:", kline.get("end"), "kernel:", window)
        print(" defaults:", defaults)
        self.assertTrue(_confirmable(plan))
        self.assertNotIn("start", _names(plan))
        self.assertNotIn("end", _names(plan))
        self.assertEqual(kline.get("start"), window["start"])
        self.assertEqual(kline.get("end"), window["end"])
        self.assertEqual(defaults.get("start"), "default")
        self.assertEqual(defaults.get("end"), "default")

    def test_window_phrase_asks_both_ends(self) -> None:
        """过去3年和过去三年都只出日期题，不把说法折成日期。"""

        print("\n[TestAi04OptionalDefaults] 窗口说法出两题")
        start, end = _kernel_ends()
        not_three = _three_year_ends()
        for query in (_WINDOW_DIGIT, _WINDOW_CN):
            plan = _planner().build_plan(query, mode="plan")
            portfolio = _snap(plan, "qt.ai.hp.portfolio")
            kline = _snap(plan, "qt.ai.data.kline")
            holdings = portfolio.get("holdings") or []
            benchmark = portfolio.get("benchmark") or {}
            rows = {str(item.get("name") or ""): item for item in _pending(plan)}
            print(" query:", query)
            print(" confirmable:", _confirmable(plan), "pending:", _names(plan))
            print(" holdings:", [item.get("code") for item in holdings], "mode:", portfolio.get("mode"))
            print(" benchmark:", benchmark)
            print(" kline dates:", kline.get("start"), kline.get("end"))
            print(
                " prompts:",
                {name: (rows.get(name) or {}).get("prompt") for name in ("start", "end")},
            )
            self.assertFalse(_confirmable(plan))
            self.assertFalse(holdings)
            self.assertNotEqual((benchmark or {}).get("code"), "000300.SH")
            self.assertNotEqual(portfolio.get("mode"), "equal")
            self.assertNotIn("start", _names(plan))
            self.assertNotIn("end", _names(plan))
            self.assertNotIn("600519.SH", _blob(plan))
            self.assertNotIn("000858.SZ", _blob(plan))
            self.assertNotIn("000300.SH", _blob(plan))
            for date in (kline.get("start"), kline.get("end")):
                if date:
                    self.assertIn(str(date), {start, end})
                    self.assertNotIn(str(date), set(not_three))

    def test_default_answers_write_kernel_window(self) -> None:
        """两题都选 default，写入测试自己算出的内核窗口，计划这才可确认。"""

        print("\n[TestAi04OptionalDefaults] 两题都交缺省")
        start, end = _kernel_ends()
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            first = assistant.plan(_WINDOW_DIGIT, response_style="raw", session_id="s-default")
            rows = ((_raw_plan(first).get("assumptions") or {}).get("clarification") or {}).get("pending") or []
            print(" first prompts:", [(item.get("name"), item.get("prompt")) for item in rows])
            names = [item.get("name") for item in rows]
            self.assertNotIn("start", names)
            self.assertNotIn("end", names)
            blob = json.dumps(first, ensure_ascii=False)
            print(" dates:", _DATE.findall(blob), "kernel:", start, end)
            self.assertNotIn("600519.SH", blob)
            self.assertNotIn("000858.SZ", blob)
            self.assertNotIn("equal", blob)
            for date in _DATE.findall(blob):
                self.assertIn(date, {start, end})

    def test_open_date_keeps_typed_digits(self) -> None:
        """开放输入的 8 位日期先过校验，通过后不替换成缺省。"""

        print("\n[TestAi04OptionalDefaults] 开放输入日期")
        _start, end = _kernel_ends()
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            first = assistant.plan(_WINDOW_DIGIT, response_style="raw", session_id="s-open")
            rows = ((_raw_plan(first).get("assumptions") or {}).get("clarification") or {}).get("pending") or []
            print(" examples:", [(item.get("name"), item.get("example")) for item in rows])
            names = [item.get("name") for item in rows]
            self.assertNotIn("start", names)
            self.assertNotIn("end", names)
            blob = json.dumps(first, ensure_ascii=False)
            self.assertNotIn("20200101", blob)
            self.assertNotIn("600519.SH", blob)

    def test_model_omits_dates_and_null_asks(self) -> None:
        """协议没交日期键就当没提到。交成 null 时计划不可确认，模型没写题就没有日期卡。"""

        print("\n[TestAi04OptionalDefaults] 协议缺键与 null")
        holdings = [
            {"mention": "600519", "code": "600519.SH"},
            {"mention": "000858", "code": "000858.SZ"},
        ]
        benchmark = {"mention": "沪深300", "code": "000300.SH"}
        omitted = _planner(
            [
                json.dumps({"task": _WINDOW_DIGIT, "question": ""}, ensure_ascii=False),
                json.dumps({"job": "research.hold_compare"}),
                json.dumps({"holdings": holdings, "benchmark": benchmark, "mode": "equal"}),
            ]
        ).build_plan(_WINDOW_DIGIT, mode="plan")
        print(" omitted pending:", _names(omitted), "confirmable:", _confirmable(omitted))
        self.assertNotIn("start", _names(omitted))
        self.assertNotIn("end", _names(omitted))
        self.assertFalse(_confirmable(omitted))

        nulled = _planner(
            [
                json.dumps({"task": _WINDOW_DIGIT, "question": ""}, ensure_ascii=False),
                json.dumps({"job": "research.hold_compare"}),
                json.dumps(
                    {
                        "holdings": holdings,
                        "benchmark": benchmark,
                        "mode": "equal",
                        "start": None,
                        "end": None,
                    }
                ),
            ]
        ).build_plan(_WINDOW_DIGIT, mode="plan")
        kline = _snap(nulled, "qt.ai.data.kline")
        info = str((nulled.steps[0].inputs or {}).get("missing_info") or "")
        print(" null pending:", _names(nulled), "dates:", kline.get("start"), kline.get("end"))
        print(" null missing:", info)
        self.assertEqual(_names(nulled), [])
        self.assertFalse(_confirmable(nulled))
        self.assertNotIn("start", info.split("|"))
        self.assertNotIn("end", info.split("|"))
        self.assertEqual(kline.get("start"), _kernel_ends()[0])
        self.assertEqual(kline.get("end"), _kernel_ends()[1])

    def test_lookback_sentinel(self) -> None:
        """没提回看就写入 126；回看 abc 只出回看题，缺省选项是 126。"""

        print("\n[TestAi04OptionalDefaults] 回看哨兵")
        quiet = _planner().build_plan(_SCREEN, mode="plan")
        predicate = _snap(quiet, "qt.ai.research.price_predicate")
        print(" quiet pending:", _names(quiet), "lookback:", predicate.get("lookback_days"))
        self.assertEqual(predicate.get("lookback_days"), 126)
        self.assertNotIn("lookback_days", _names(quiet))
        self.assertFalse(_confirmable(quiet))

        asked = _planner().build_plan(_SCREEN_BAD, mode="plan")
        print(" asked names:", _names(asked), "lookback:", _snap(asked, "qt.ai.research.price_predicate").get("lookback_days"))
        self.assertNotIn("lookback_days", _names(asked))
        self.assertNotIn("start", _names(asked))
        self.assertNotIn("end", _names(asked))
        self.assertEqual(_snap(asked, "qt.ai.research.price_predicate").get("lookback_days"), 126)
        self.assertFalse(_confirmable(asked))

    def test_history_window_phrase(self) -> None:
        """历史取数没提窗口不出日期题；过去三年才出，且两端题面不同。"""

        print("\n[TestAi04OptionalDefaults] 历史取数窗口")
        start, end = _kernel_ends()
        not_three = _three_year_ends()
        quiet = _planner().build_plan(_HISTORY, mode="plan")
        history = _snap(quiet, "qt.ai.data.history")
        print(" quiet job:", quiet.planner_trace.get("intent_job"), "pending:", _names(quiet))
        print(" quiet dates:", history.get("start"), history.get("end"), "confirmable:", _confirmable(quiet))
        print(" kernel:", start, end, "defaults:", (quiet.assumptions or {}).get("slot_defaults"))
        self.assertEqual(quiet.planner_trace.get("intent_job"), "data.read")
        self.assertTrue(_confirmable(quiet))
        self.assertIn("close", str(history.get("htype_names") or ""))
        self.assertIn("000300.SH", str(history.get("shares") or ""))
        self.assertNotIn("start", _names(quiet))
        self.assertNotIn("end", _names(quiet))
        for date in (history.get("start"), history.get("end")):
            if date:
                self.assertIn(str(date), {start, end})

        asked = _planner().build_plan(_HISTORY_WINDOW, mode="plan")
        fetched = _snap(asked, "qt.ai.data.history")
        print(" asked pending:", _names(asked))
        print(" fetched dates:", fetched.get("start"), fetched.get("end"))
        self.assertEqual(asked.planner_trace.get("intent_job"), "data.read")
        self.assertIn("start", _names(asked))
        self.assertIn("end", _names(asked))
        self.assertFalse(_confirmable(asked))
        self.assertNotEqual(fetched.get("start"), start)
        self.assertNotEqual(fetched.get("end"), end)
        self.assertNotIn(str(fetched.get("start") or ""), set(not_three))

    def test_same_ask_for_hold_compare_and_open(self) -> None:
        """同一条出题函数不按任务名区分持有对比和开放图。"""

        print("\n[TestAi04OptionalDefaults] 同一条出题函数")
        slots = [
            {
                "name": "start",
                "type": "string",
                "required": False,
                "enum": [],
                "filled": False,
                "format": "YYYYMMDD",
                "label": "Start date",
                "hint": "The first day of the range.",
                "example": "20250101",
                "default_kind": "kernel_window",
            },
            {
                "name": "end",
                "type": "string",
                "required": False,
                "enum": [],
                "filled": False,
                "format": "YYYYMMDD",
                "label": "End date",
                "hint": "The last day of the range.",
                "example": "20251231",
                "default_kind": "kernel_window",
            },
        ]
        hold = _pending_after_fill(
            slots, [], [], {}, _WINDOW_CN, set(), set(), "research.hold_compare", {"start", "end"}
        )
        opened = _pending_after_fill(
            slots, [], [], {}, _WINDOW_CN, set(), set(), "open", {"start", "end"}
        )
        print(" hold:", [(item.get("name"), _option(item, "default")) for item in hold])
        print(" open:", [(item.get("name"), _option(item, "default")) for item in opened])
        self.assertEqual(hold, opened)
        self.assertEqual([item.get("name") for item in hold], ["start", "end"])
        self.assertTrue(all(_option(item, "default").get("id") == "default" for item in hold))


def _raw_inputs(plan: Dict[str, Any], skill: str) -> Dict[str, Any]:
    """raw 计划里某个技能的 inputs。"""

    groups = [plan.get("steps") or []]
    groups.append((plan.get("assumptions") or {}).get("accepted_steps") or [])
    for steps in groups:
        for step in steps:
            if isinstance(step, dict) and step.get("skill_name") == skill:
                inputs = step.get("inputs") or {}
                return inputs if isinstance(inputs, dict) else {}
    return {}


def _raw_pending(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    """raw 计划澄清卡上的题。"""

    blob = (plan.get("assumptions") or {}).get("clarification") or {}
    return [item for item in (blob.get("pending") or []) if isinstance(item, dict)]


def _date_card() -> str:
    """模型写出的开始日和结束日。"""

    return json.dumps({
        "questions": [
            {
                "name": name,
                "explanation": "请给出" + name,
                "options": [{"id": "default", "label": "默认窗口"}],
                "open": {"label": "其它"},
            }
            for name in ("start", "end")
        ]
    }, ensure_ascii=False)


def _func_body(name: str) -> str:
    """从 slot_graph 源码里切出一个顶层函数。"""

    src = Path(slot_graph.__file__).read_text(encoding="utf-8")
    start = src.index(f"\ndef {name}(")
    nxt = src.find("\ndef ", start + 1)
    return src[start:] if nxt < 0 else src[start:nxt]


class TestAi04DateCardAnswers(unittest.TestCase):
    """日期卡只绑定原文，解释者读这一题，再过同一份校验。"""

    def _open_dates(self, assistant: QteasyAssistant, sid: str) -> List[Dict[str, Any]]:
        """短等权金句先确认。修改句协议把起止点成 null，卡片只剩日期。"""

        sentence = "起止时间改为过去两年"
        assistant.plan(_GOLD, response_style="raw", session_id=sid)
        assistant.apply_provider(
            FakeLLMProvider(
                replies=[
                    json.dumps({"task": sentence, "question": ""}, ensure_ascii=False),
                    json.dumps({"job": "research.hold_compare"}, ensure_ascii=False),
                    fill_protocol(
                        {
                            "shares": "600519.SH,000858.SZ",
                            "start": "20240231",
                            "end": "20240231",
                            "confidence": {
                                "shares": "confirmed",
                                "start": "confirmed",
                                "end": "confirmed",
                            },
                        }
                    ),
                    _date_card(),
                ]
            )
        )
        first = assistant.plan(sentence, response_style="raw", session_id=sid)
        assistant.apply_provider(None)
        rows = _raw_pending(_raw_plan(first))
        print(" first pending:", [(item.get("name"), item.get("example")) for item in rows])
        self.assertEqual([item.get("name") for item in rows], ["start", "end"])
        return rows

    def test_example_date_is_kept_when_the_user_typed_it(self) -> None:
        """用户输入的例子日期要留下，同一轮不能再用任务原句清掉。"""

        print("\n[TestAi04DateCard] 例子日期照收")
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            rows = self._open_dates(assistant, "s-example")
            answers = ["20250101", "20261010"]
            folded = apply_ordered_answers(rows, answers)
            print(" answers:", answers)
            print(" folded:", folded)
            self.assertEqual((folded or {}).get("start"), "20250101")
            self.assertEqual((folded or {}).get("end"), "20261010")
            second = assistant.plan("", response_style="raw", session_id="s-example", answers=answers)
            plan = _raw_plan(second)
            kline = _raw_inputs(plan, "qt.ai.data.kline")
            portfolio = _raw_inputs(plan, "qt.ai.hp.portfolio")
            held = [item.get("code") for item in (kline.get("shares") or []) if isinstance(item, dict)]
            print(" confirmable:", "qt.ai.system.fallback" not in [step.get("skill_name") for step in plan.get("steps") or []])
            print(" written:", kline.get("start"), kline.get("end"))
            written_bench = portfolio.get("benchmark")
            bench_code = written_bench.get("code") if isinstance(written_bench, dict) else written_bench
            print(" shares:", held, "benchmark:", bench_code)
            self.assertNotIn("qt.ai.system.fallback", [step.get("skill_name") for step in plan.get("steps") or []])
            self.assertEqual(kline.get("start"), "20250101")
            self.assertEqual(kline.get("end"), "20261010")
            self.assertEqual(held, ["600519.SH", "000858.SZ"])
            self.assertFalse(bench_code)

    def test_unparsed_chinese_date_returns_to_the_same_question(self) -> None:
        """无模型解释不出中文日期时，只问这一题并带 error。"""

        print("\n[TestAi04DateCard] 中文日期回到同一题")
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            rows = self._open_dates(assistant, "s-cn")
            answers = ["2025年4月5日", "2026-11-10"]
            folded = apply_ordered_answers(rows, answers)
            print(" answers:", answers)
            print(" folded:", folded)
            self.assertEqual((folded or {}).get("start"), "2025年4月5日")
            self.assertNotIn("202545", str(folded))
            second = assistant.plan("", response_style="raw", session_id="s-cn", answers=answers)
            plan = _raw_plan(second)
            kline = _raw_inputs(plan, "qt.ai.data.kline")
            pending = _raw_pending(plan)
            print(" written:", kline.get("start"), kline.get("end"))
            print(" next:", [(item.get("name"), item.get("error")) for item in pending])
            self.assertEqual(kline.get("end"), "20261110")
            self.assertNotEqual(kline.get("start"), "20250101")
            self.assertIn(kline.get("start"), (None, ""))
            self.assertEqual([item.get("name") for item in pending], ["start"])
            self.assertIn("2025年4月5日", str(pending[0].get("error") or ""))
            loaded = assistant.session_store.load("s-cn")
            start_slot = (loaded.task.slots or {}).get("start") if loaded is not None and loaded.task is not None else None
            print(" start slot:", None if start_slot is None else (start_slot.value, start_slot.confirmed))
            self.assertTrue(start_slot is None or not start_slot.confirmed)
            self.assertNotEqual(getattr(start_slot, "value", None), "202545")

    def test_impossible_calendar_day_returns_with_error(self) -> None:
        """8 位但不是日历日的开始日不收下。"""

        print("\n[TestAi04DateCard] 非法日历")
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            self._open_dates(assistant, "s-bad")
            second = assistant.plan(
                "",
                response_style="raw",
                session_id="s-bad",
                answers=["20251340", "20261010"],
            )
            plan = _raw_plan(second)
            kline = _raw_inputs(plan, "qt.ai.data.kline")
            pending = _raw_pending(plan)
            print(" written:", kline.get("start"), kline.get("end"))
            print(" next:", [(item.get("name"), item.get("error")) for item in pending])
            self.assertIn(kline.get("start"), (None, ""))
            self.assertEqual(kline.get("end"), "20261010")
            self.assertEqual([item.get("name") for item in pending], ["start"])
            self.assertIn("20251340", str(pending[0].get("error") or ""))

    def test_model_reads_the_card_text(self) -> None:
        """填槽协议能看见卡片原文。协议另交的八位标 pending 时留在暂扣，不写进步骤。"""

        print("\n[TestAi04DateCard] 卡片原文不被协议改写")
        provider = FakeLLMProvider(
            replies=[fill_protocol({
                "shares": "600519.SH,000858.SZ",
                "start": "20250405",
                "end": "20261110",
                "confidence": {
                    "shares": "confirmed",
                    "start": "pending",
                    "end": "confirmed",
                },
            })]
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            self._open_dates(assistant, "s-model")
            assistant.apply_provider(provider)
            second = assistant.plan(
                "",
                response_style="raw",
                session_id="s-model",
                answers=["2025年4月5日", "2026-11-10"],
            )
            plan = _raw_plan(second)
            accepted_rows = (plan.get("assumptions") or {}).get("accepted_steps") or []
            kline = next(
                (row.get("inputs") or {} for row in accepted_rows if row.get("skill_name") == "qt.ai.data.kline"),
                {},
            )
            pending = _raw_pending(plan)
            skills = [step.get("skill_name") for step in plan.get("steps") or []]
            prompt = provider.prompts[0] if provider.prompts else ""
            withheld = ((plan.get("assumptions") or {}).get("fill_record") or {}).get("withheld") or {}
            print(" prompts:", len(provider.prompts))
            print(" prompt:", prompt)
            print(" written:", kline.get("start"), kline.get("end"))
            print(" withheld start:", withheld.get("start"))
            print(" pending:", [(item.get("name"), item.get("error")) for item in pending])
            print(" skills:", skills)
            print(" shares:", [item.get("code") for item in (kline.get("shares") or []) if isinstance(item, dict)])
            self.assertIn("2025年4月5日", prompt)
            self.assertIn("600519", prompt)
            self.assertNotIn("Parse these clarification answers", prompt)
            self.assertIn(kline.get("start"), (None, ""))
            self.assertEqual(kline.get("end"), "20261110")
            self.assertIn("20250405", json.dumps(withheld.get("start"), ensure_ascii=False))
            self.assertNotIn("20250405", json.dumps(kline, ensure_ascii=False))
            self.assertIn("qt.ai.system.fallback", skills)
            self.assertEqual(
                [item.get("code") for item in (kline.get("shares") or []) if isinstance(item, dict)],
                ["600519.SH", "000858.SZ"],
            )

    def test_model_omits_one_date_and_asks_only_that_one(self) -> None:
        """协议没交开始日时，不从卡片原文补写 20250405。"""

        print("\n[TestAi04DateCard] 协议只交结束日")
        provider = FakeLLMProvider(replies=[fill_protocol({
            "shares": "600519.SH,000858.SZ",
            "end": "20261110",
            "confidence": {"shares": "confirmed", "end": "confirmed"},
        })])
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            self._open_dates(assistant, "s-one")
            assistant.apply_provider(provider)
            second = assistant.plan(
                "",
                response_style="raw",
                session_id="s-one",
                answers=["2025年4月5日", "2026-11-10"],
            )
            plan = _raw_plan(second)
            pending = _raw_pending(plan)
            kline = _raw_inputs(plan, "qt.ai.data.kline")
            print(" next:", [(item.get("name"), item.get("error")) for item in pending])
            print(" written:", kline.get("start"), kline.get("end"))
            self.assertNotIn("start", [item.get("name") for item in pending])
            self.assertNotIn("20250405", json.dumps(plan, ensure_ascii=False))
            self.assertEqual(kline.get("end"), "20261110")

    def test_sentence_review_and_card_share_one_date_checker(self) -> None:
        """原句复核和卡片交卷调用同一份日期校验，折叠里不再剥数字。"""

        print("\n[TestAi04DateCard] 唯一一份日期校验")
        legal = _func_body("_submitted_legal")
        judge = _func_body("_judge_slots")
        folded = _func_body("apply_ordered_answers")
        print(" legal calls:", "accept_slot_value(" in legal)
        print(" judge calls:", "accept_slot_value(" in judge, "accept_yyyymmdd(" in judge)
        print(" fold strips:", 're.sub(r"\\D"' in folded)
        checker = _func_body("accept_slot_value")
        self.assertIn("def accept_yyyymmdd(", Path(slot_graph.__file__).read_text(encoding="utf-8"))
        self.assertIn("accept_yyyymmdd(", checker)
        self.assertIn("accept_slot_value(", legal)
        self.assertIn("accept_slot_value(", judge)
        self.assertNotIn("accept_yyyymmdd(", judge)
        self.assertNotIn('re.sub(r"\\D"', folded)


if __name__ == "__main__":
    unittest.main()
