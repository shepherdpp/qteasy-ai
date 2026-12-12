# coding=utf-8
# ======================================
# File: test_ai_04_outline_for_parse.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-12-10
# Desc:
# 计划轮提纲是四行。job 来自匹配说明，
# 状态来自结果和后卡跳过，解析提示按状态写关系。
# ======================================

import unittest

from qteasy_ai.ask_engine import build_ask_history_index, render_session_outline
from qteasy_ai.intent_engine import IntentEngine
from qteasy_ai.knowledge_base import KnowledgeBase
from qteasy_ai.parse_turn import decide, parse_utterance
from qteasy_ai.provider import FakeLLMProvider


def _outline(messages):
    """计划路径用的 context 提纲。"""

    cards = build_ask_history_index(messages, KnowledgeBase())
    return render_session_outline(cards, fidelity="context")


class TestAi04OutlineForParse(unittest.TestCase):
    """交给意图模型的提纲，以及它必须遵守的关系规则。"""

    def test_one_turn_keeps_every_question_and_the_match_job(self) -> None:
        """意图卡和槽卡各一行。job 取 match，不取后面的 Plan revised。跳过卡写未回答。"""

        print("\n[TestAi04OutlineForParse] 一轮同时留下意图卡、槽卡和 match 上的 job")
        messages = [
            {"kind": "user_text", "text": "做一条等权组合", "payload": {}},
            {
                "kind": "clarify",
                "text": "You asked: shell prefix SHOULD-NOT-APPEAR",
                "payload": {
                    "intent_authored": True,
                    "status": "answered",
                    "answer": "confirm_open_intent",
                    "answer_label": "用两只做等权组合的开放图",
                    "confirm_prompt": "其余部分像持有对比。请确认下面这句开放图。",
                    "pending": [
                        {
                            "name": "intent",
                            "prompt": "其余部分像持有对比。请确认下面这句开放图。",
                            "options": [
                                {"id": "research.hold_compare", "label": "持有对比-UNSELECTED"},
                                {"id": "confirm_open_intent", "label": "用两只做等权组合的开放图"},
                            ],
                        }
                    ],
                },
            },
            {
                "kind": "clarify",
                "text": "Symbols | contract SHOULD-NOT-APPEAR",
                "payload": {
                    "fill_authored": True,
                    "status": "answered",
                    "answers": [
                        {
                            "prompt": "请确认行情字段。",
                            "answer": "close",
                            "answer_label": "收盘价",
                        }
                    ],
                    "pending": [
                        {
                            "name": "htype",
                            "prompt": "请确认行情字段。",
                            "options": [{"id": "open", "label": "开盘价-UNSELECTED"}],
                        }
                    ],
                },
            },
            {
                "kind": "clarify",
                "text": "skipped card",
                "payload": {
                    "status": "skipped",
                    "answer": "LEFTOVER-ANSWER-SHOULD-NOT",
                    "answer_label": "LEFTOVER-LABEL-SHOULD-NOT",
                    "pending": [{"prompt": "这道题被跳过了。"}],
                },
            },
            {
                "kind": "mode_notice",
                "text": "任务 open。来源 llm。理由 open_intent。",
                "payload": {"stage_id": "match"},
            },
            {"kind": "mode_notice", "text": "Plan revised (revision 1).", "payload": {}},
            {
                "kind": "plan_ready",
                "text": "计划已就绪。要执行，请在 Plan 模式说明。已获取 SHARES。",
                "payload": {"plan_id": "plan_a6"},
            },
            {
                "kind": "result",
                "text": "运行成功。组合预览。",
                "payload": {"plan_id": "plan_a6", "status": "success", "executed": True},
            },
        ]
        outline = _outline(messages)
        print(" outline:\n", outline)
        for line in (
            "user: 做一条等权组合",
            "clarify: 其余部分像持有对比。请确认下面这句开放图。 / 用两只做等权组合的开放图",
            "clarify: 请确认行情字段。 / 收盘价",
            "clarify: 这道题被跳过了。 / 未回答",
            "plan: plan_a6 open executed",
            "result: 运行成功。组合预览。",
        ):
            print(" has:", line, line in outline)
            self.assertIn(line, outline)
        intent_at = outline.find("其余部分像持有对比")
        slot_at = outline.find("请确认行情字段")
        print(" intent before slot:", intent_at, slot_at)
        self.assertGreaterEqual(intent_at, 0)
        self.assertLess(intent_at, slot_at)
        for banned in (
            "You asked",
            "要执行，请在 Plan",
            "已获取",
            "持有对比-UNSELECTED",
            "开盘价-UNSELECTED",
            "LEFTOVER-ANSWER-SHOULD-NOT",
            "LEFTOVER-LABEL-SHOULD-NOT",
        ):
            print(" banned:", banned, banned in outline)
            self.assertNotIn(banned, outline)

    def test_later_skip_and_failed_result_close_the_plan(self) -> None:
        """后一张澄清卡被跳过，较早一轮也是 closed。失败结果不因 executed 标成已执行。"""

        print("\n[TestAi04OutlineForParse] 后卡跳过与失败结果都是 closed")
        messages = [
            {"kind": "user_text", "text": "先做组合", "payload": {}},
            {
                "kind": "clarify",
                "text": "You asked: 先做组合",
                "payload": {
                    "status": "answered",
                    "answers": [
                        {
                            "prompt": "基准是哪一个？",
                            "answer": "000300.SH",
                            "answer_label": "沪深300",
                        }
                    ],
                },
            },
            {
                "kind": "plan_ready",
                "text": "计划已就绪。要执行，请在 Plan 模式说明。",
                "payload": {"plan_id": "plan_prev"},
            },
            {"kind": "user_text", "text": "改成工商银行和格力", "payload": {}},
            {
                "kind": "clarify",
                "text": "You asked: 改产品",
                "payload": {
                    "status": "skipped",
                    "plan_id": "plan_prev",
                    "answer": "SHOULD-NOT-COUNT",
                    "answer_label": "SHOULD-NOT-COUNT-LABEL",
                    "pending": [{"prompt": "请确认股票代码。"}],
                },
            },
            {"kind": "user_text", "text": "跑一份会失败的", "payload": {}},
            {
                "kind": "mode_notice",
                "text": "任务 research.hold_compare。来源 llm。",
                "payload": {"stage_id": "match"},
            },
            {
                "kind": "plan_ready",
                "text": "计划已就绪。",
                "payload": {"plan_id": "plan_fail"},
            },
            {
                "kind": "result",
                "text": "运行没有完成。",
                "payload": {"plan_id": "plan_fail", "status": "failed", "executed": True},
            },
        ]
        outline = _outline(messages)
        print(" outline:\n", outline)
        print(" prev closed count:", outline.count("plan: plan_prev closed"))
        print(" fail line:", "plan: plan_fail research.hold_compare closed" in outline)
        print(" has executed word:", "executed" in outline)
        self.assertNotIn("把投资组合的周期改为过去三年", outline)
        self.assertIn("clarify: 基准是哪一个？ / 沪深300", outline)
        self.assertIn("clarify: 请确认股票代码。 / 未回答", outline)
        self.assertNotIn("SHOULD-NOT-COUNT", outline)
        self.assertEqual(outline.count("plan: plan_prev closed"), 2)
        self.assertIn("plan: plan_fail research.hold_compare closed", outline)
        self.assertNotIn("executed", outline)
        self.assertNotIn("要执行，请在 Plan", outline)

    def test_executed_plan_stays_out_of_run_and_the_prompt_says_so(self) -> None:
        """已成功的计划在提纲里是 executed。提示词禁止对它写 run，并要求 pending 要跑时带上 job。"""

        print("\n[TestAi04OutlineForParse] 已执行计划与提示词里的 run 规则")
        messages = [
            {"kind": "user_text", "text": "输入 600519 和 000858 做一条等权组合", "payload": {}},
            {
                "kind": "mode_notice",
                "text": "任务 open。来源 llm。理由 open_intent。",
                "payload": {"stage_id": "match"},
            },
            {
                "kind": "plan_ready",
                "text": "计划已就绪。",
                "payload": {"plan_id": "plan_a6bcdc0b5a00"},
            },
            {
                "kind": "result",
                "text": "RESULT-A6-BODY",
                "payload": {
                    "plan_id": "plan_a6bcdc0b5a00",
                    "status": "success",
                    "executed": True,
                },
            },
        ]
        outline = _outline(messages)
        fake = FakeLLMProvider(replies=["{}"])
        parse_utterance(IntentEngine(provider=fake), "请执行上面的计划：a6bcdc0b", outline=outline)
        system = fake.system_prompts[0]
        print(" outline:\n", outline)
        print(" prompt has executed rule:", "do not write run" in system)
        print(" prompt has pending run rule:", "plan_id and job" in system)
        self.assertIn("plan: plan_a6bcdc0b5a00 open executed", outline)
        self.assertNotIn("请执行上面的计划：a6bcdc0b", outline)
        self.assertIn("executed or closed, do not write run", system)
        self.assertIn("Write relation run together with that line's plan_id and job", system)

    def test_old_plan_line_stays_whole_when_the_result_is_clipped(self) -> None:
        """更早一轮的结果被截断。计划号和 executed 仍整段在。点名后结果全文回来。"""

        print("\n[TestAi04OutlineForParse] 远处截结果，不截计划行")
        messages = []
        plan_ids = []
        for number in range(1, 7):
            plan_id = f"plan_clip_{number}_" + ("P" * 70)
            plan_ids.append(plan_id)
            messages.append({"kind": "user_text", "text": f"用户句{number}", "payload": {}})
            messages.append({
                "kind": "mode_notice",
                "text": "任务 open。来源 llm。",
                "payload": {"stage_id": "match"},
            })
            messages.append({
                "kind": "result",
                "text": f"RESULT-{number}-HEAD" + ("乙" * 280) + f"RESULT-{number}-TAIL",
                "payload": {"plan_id": plan_id, "status": "success", "executed": True},
            })
        cards = build_ask_history_index(messages, KnowledgeBase())
        context = render_session_outline(cards, fidelity="context")
        print(" context has turn6 tail:", "RESULT-6-TAIL" in context)
        print(" context has turn1 tail:", "RESULT-1-TAIL" in context)
        print(" context has turn1 plan id:", plan_ids[0] in context)
        self.assertIn("RESULT-6-TAIL", context)
        self.assertNotIn("RESULT-1-TAIL", context)
        self.assertIn(f"plan: {plan_ids[0]} open executed", context)
        promoted = render_session_outline(cards, fidelity="context", promoted_turns=[1])
        print(" promoted has turn1 tail:", "RESULT-1-TAIL" in promoted)
        self.assertIn("RESULT-1-TAIL", promoted)
        self.assertIn(f"plan: {plan_ids[0]} open executed", promoted)

    def test_ask_turns_keep_the_answer_shown_line(self) -> None:
        """Ask 成功轮仍是 User 和 Answer shown，不出现计划行。"""

        print("\n[TestAi04OutlineForParse] Ask 成功轮不改成四行")
        messages = [
            {"kind": "user_text", "text": "停牌", "payload": {}},
            {
                "kind": "ask",
                "text": "NAN-ANSWER-MARKER",
                "payload": {"sources": ["common_errors_nan"]},
            },
        ]
        outline = _outline(messages)
        print(" outline:\n", outline)
        self.assertIn("User: 停牌", outline)
        self.assertIn("Answer shown: NAN-ANSWER-MARKER", outline)
        self.assertNotIn("plan:", outline)
        self.assertNotIn("clarify:", outline)

    def test_job_follows_the_plan_id_across_later_turns(self) -> None:
        """Job 按计划号沿用。后一次同现覆盖。没有卡片的用户句仍留在提纲里。"""

        print("\n[TestAi04OutlineForParse] 计划号把 Job 带到后面的轮次")
        messages = [
            {"kind": "user_text", "text": "做组合", "payload": {}},
            {
                "kind": "mode_notice",
                "text": "任务 research.hold_compare。来源 llm。",
                "payload": {"stage_id": "match"},
            },
            {"kind": "plan_ready", "text": "计划已就绪。", "payload": {"plan_id": "plan_5b017f63e773"}},
            {"kind": "user_text", "text": "只带计划号", "payload": {}},
            {
                "kind": "clarify",
                "text": "请再选。",
                "payload": {
                    "status": "answered",
                    "answer_label": "持有对比",
                    "plan_id": "plan_5b017f63e773",
                    "pending": [{"prompt": "请再选。"}],
                },
            },
            {"kind": "user_text", "text": "换成摘要", "payload": {}},
            {
                "kind": "mode_notice",
                "text": "任务 data.summary。来源 llm。",
                "payload": {"stage_id": "match"},
            },
            {"kind": "plan_ready", "text": "计划已更新。", "payload": {"plan_id": "plan_5b017f63e773"}},
            {"kind": "user_text", "text": "之后仍是摘要", "payload": {}},
            {
                "kind": "clarify",
                "text": "确认摘要。",
                "payload": {
                    "plan_id": "plan_5b017f63e773",
                    "pending": [{"prompt": "确认摘要。"}],
                },
            },
            {"kind": "user_text", "text": "另一份计划", "payload": {}},
            {"kind": "plan_ready", "text": "另一份。", "payload": {"plan_id": "plan_other"}},
            {"kind": "user_text", "text": "还没挂上卡片", "payload": {}},
            {
                "kind": "mode_notice",
                "text": "Plan plan_5b017f63e773 was updated.",
                "payload": {"plan_id": "plan_5b017f63e773"},
            },
        ]
        outline = _outline(messages)
        print(" outline:\n", outline)
        for line in (
            "plan: plan_5b017f63e773 research.hold_compare pending",
            "plan: plan_5b017f63e773 data.summary pending",
            "plan: plan_other pending",
            "user: 还没挂上卡片",
        ):
            print(" has:", line, line in outline)
            self.assertIn(line, outline)
        self.assertEqual(outline.count("plan: plan_5b017f63e773 research.hold_compare pending"), 2)
        self.assertEqual(outline.count("plan: plan_5b017f63e773 data.summary pending"), 2)
        self.assertNotIn("plan: plan_other research.hold_compare", outline)
        self.assertNotIn("plan: plan_other data.summary", outline)
        self.assertNotIn("Plan plan_5b017f63e773 was updated.", outline)
        self.assertNotIn("plan: plan_5b017f63e773 Plan", outline)

    def test_run_without_a_job_still_stops_on_the_intent_card(self) -> None:
        """relation 已是 run 但 job 仍空、主意图未确认时，关口仍停在意图卡。"""

        print("\n[TestAi04OutlineForParse] 空 job 的 run 仍返回 intent")
        package = {
            "relation": "run",
            "job": "",
            "candidates": [],
            "open_intent": "",
        }
        action = decide(package, None)
        print(" decide:", action, "relation:", package.get("relation"), "job:", package.get("job"))
        self.assertEqual(action, "intent")
