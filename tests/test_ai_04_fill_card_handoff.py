# coding=utf-8
# ======================================
# File: test_ai_04_fill_card_handoff.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-12-20
# Desc:
# 澄清卡只交接问题和回答。出题读定稿报告，
# 下一圈填槽读当时原因，空选项进用户事实。
# ======================================

import inspect
import json
import tempfile
import unittest
from typing import Any, Dict, List

from tests.fill_protocol import fill_protocol
from qteasy_ai.app import QteasyAssistant, _normalize_patches, build_default_registry
from qteasy_ai.memory_store import MemoryStore
from qteasy_ai.planner import Planner
from qteasy_ai.provider import FakeLLMProvider
from qteasy_ai.slot_graph import (
    _assemble_clarify_input,
    _author_clarification,
    _card_prompt,
    _fill_cycle,
    _fill_prompt,
    _history_lines,
    _judge_slots,
    _project,
    _rule_mixed_asset,
    _rule_weight_count,
    _static_fill_candidates,
)

_KLINE_JOB = "data.summary"
_PAIR = "601398.SH,000651.SZ"
_MIXED = "000001.SZ,000300.SH"
_BAD_DAY = "20241340"
_GOOD_END = "20240331"
_MISSING = "缺值"
_MIXED_REASON = "A mixed stock and index list only allows an empty asset type."
_OLD_CARD = (
    "Write the questions the user will see. Do not fill slots and do not choose the answer.",
    "For every rejected slot and every pending slot, write one question in the user's language.",
    "reason: why this round was refused. Explain it. The card shows this text separately.",
    "contract, enum: legal ids you may offer.",
    "format, constraint: the rule to explain.",
    "example: an illustration to mention, not a preselected answer.",
    "default: the declared default. Offer it when the user has not given a value.",
    "Task sentence: the original request. It does not change.",
    "Clarification history: earlier questions and the user's answers.",
    "error is why that answer was refused.",
    "Accepted: values already kept. Do not ask about these.",
    "Rejected: slots that failed this round. Write one question for each.",
    "Pending: slots kept back. Write one question for each.",
    "Outline: earlier turns. Use it only to estimate. Do not copy it into a code.",
    "Reply with one question object per rejected slot and per pending slot:",
    "name may be a rejected slot or a pending slot.",
)
_QC_RULES = (
    "A mixed stock and index list allows only an empty asset_type.",
    "The number of weights matches the holdings after the benchmark is not counted as a holding.",
    "Two history columns do not share one name.",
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


class TestFillCardHandoff(unittest.TestCase):
    """澄清装配、五块出题、当时原因和空回答。"""

    def test_five_block_prompt_reads_the_final_report(self) -> None:
        """K 线：持有暂扣、开始日非法、结束日收下。出题只读这份报告。"""

        print("\n[TestFillCardHandoff] 五块提示读定稿报告")
        sentence = "看 601398.SH 和 000651.SZ 从 20241340 到 20240331 的K线"
        fill = fill_protocol(
            {
                "shares": _PAIR,
                "start": _BAD_DAY,
                "end": _GOOD_END,
                "confidence": {"shares": "pending", "end": "confirmed"},
            }
        )
        card = _card(
            [
                _question("start", "开始日不合法，请改成八位日期。"),
                _question("shares", "请确认这两只持有。", [{"id": "601398.SH", "label": "工商银行"}]),
            ]
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = _assistant(temp_dir, [_parse(sentence, _KLINE_JOB), fill, card])
            result = assistant.plan(sentence, response_style="raw", session_id="s-five", debug=True)
            plan = _plan(result)
            prompts = _card_prompts(assistant.planner.provider)
            prompt = prompts[0] if prompts else ""
            inspection = _slice_between(prompt, "Inspection.", "Slot contract.")
            accepted = _slice_between(prompt, "Accepted slots.", "Outline:")
            plan_id = str(plan.get("plan_id") or "")
            job = str((plan.get("planner_trace") or {}).get("intent_job") or plan.get("intent_job") or "")
            if not job:
                task = assistant.session_store.load("s-five").task
                job = str(getattr(task, "job", "") or "")
            print(" card prompts:", len(prompts))
            print(" plan_id:", plan_id, "job:", job)
            print(" inspection:\n", inspection)
            print(" accepted:\n", accepted)
            print(" start before shares:", inspection.find("name=start"), inspection.find("name=shares"))
            self.assertEqual(len(prompts), 1)
            self.assertTrue(prompt.startswith("Clarification protocol."))
            for title in ("Duty.", "Inspection.", "Slot contract.", "User context.", "Output."):
                self.assertIn(title, prompt)
            for sentence_lock in (
                "Ask only.",
                "withheld: the value is held back",
                "invalid: the value was refused",
                "missing: the slot has no value",
                "Do not re-check whether a value is legal.",
                "You may also offer a candidate the user already wrote",
                "Do not preselect an option",
                "Always keep the free-text open input",
            ):
                self.assertIn(sentence_lock, prompt)
            for old in _OLD_CARD:
                self.assertNotIn(old, prompt)
            for rule in _QC_RULES:
                self.assertNotIn(rule, prompt)
            self.assertTrue(plan_id)
            self.assertIn(plan_id, prompt)
            self.assertIn(job, prompt)
            start_block = inspection[inspection.find("name=start"):inspection.find("name=shares")]
            shares_block = inspection[inspection.find("name=shares"):]
            print(" start block:\n", start_block)
            print(" shares block:\n", shares_block)
            self.assertIn("conclusion=invalid", start_block)
            self.assertIn("conclusion=withheld", shares_block)
            self.assertLess(inspection.find("name=start"), inspection.find("name=shares"))
            self.assertIn("end=", accepted)
            self.assertIn(_GOOD_END, accepted)
            self.assertNotIn('"source"', accepted)
            self.assertNotIn("'source'", accepted)

    def test_answer_writes_reason_into_the_next_fill(self) -> None:
        """非空回答写入当时原因。下一圈填槽读题、选项、回答和 reason。"""

        print("\n[TestFillCardHandoff] 回答当时原因进入下一圈填槽")
        sentence = "看K线"
        first_fill = fill_protocol({"start": "20240101", "end": _GOOD_END})
        asked = "请给出要看的代码。"
        card = _card([_question("shares", asked, [{"id": "601398.SH", "label": "工商银行"}])])
        second_fill = fill_protocol({"shares": "601398.SH", "start": "20240101", "end": _GOOD_END})
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = _assistant(
                temp_dir,
                [_parse(sentence, _KLINE_JOB), first_fill, card, second_fill, card],
            )
            first = assistant.plan(sentence, response_style="raw", session_id="s-reason", debug=True)
            rows = _pending(_plan(first))
            lead = rows[0] if rows else {}
            shown_error = str(lead.get("error") or "")
            shown_prompt = str(lead.get("prompt") or "")
            assistant.plan("", response_style="raw", session_id="s-reason", answers=["601398.SH"], debug=True)
            task = assistant.session_store.load("s-reason").task
            history = list(getattr(task, "clarify_history", None) or [])
            last = history[-1] if history else {}
            slot_rows = [item for item in (last.get("slots") or []) if isinstance(item, dict)]
            stored = slot_rows[0] if slot_rows else {}
            fills = _fill_prompts(assistant.planner.provider)
            nxt = fills[-1] if fills else ""
            print(" first error:", shown_error, "prompt:", shown_prompt)
            print(" stored:", stored)
            print(" next fill has reason=:", "reason=" in nxt)
            print(" next fill has error=:", "error=" in nxt)
            self.assertTrue(shown_error)
            self.assertEqual(stored.get("reason"), shown_error)
            self.assertEqual(stored.get("answer"), "601398.SH")
            self.assertIn(shown_prompt, nxt)
            self.assertIn("601398.SH", nxt)
            self.assertIn("reason=", nxt)
            self.assertNotIn("error=", nxt)

    def test_empty_option_stays_a_user_fact(self) -> None:
        """单题缺值卡带留空。空串进填槽事实，不进候选，也不写成槽值。"""

        print("\n[TestFillCardHandoff] 空选项只进用户事实")
        sentence = "看K线"
        fill = fill_protocol({"start": "20240101", "end": _GOOD_END})
        card = _card(
            [
                _question(
                    "shares",
                    "持有还没有给出。",
                    [{"id": "", "label": "留空"}, {"id": "601398.SH", "label": "工商银行"}],
                )
            ]
        )
        again = fill_protocol({"start": "20240101", "end": _GOOD_END})
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = _assistant(
                temp_dir,
                [_parse(sentence, _KLINE_JOB), fill, card, again, card],
            )
            first = assistant.plan(sentence, response_style="raw", session_id="s-empty", debug=True)
            plan = _plan(first)
            rows = _pending(plan)
            prompt = (_card_prompts(assistant.planner.provider) or [""])[0]
            inspection = _slice_between(prompt, "Inspection.", "Slot contract.")
            print(" pending names:", [row.get("name") for row in rows])
            print(" inspection:\n", inspection)
            print(" options:", rows[0].get("options") if rows else None)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].get("name"), "shares")
            self.assertEqual(rows[0].get("error"), _MISSING)
            self.assertIn("conclusion=missing", inspection)
            self.assertTrue(any(str(item.get("id")) == "" and item.get("label") == "留空" for item in (rows[0].get("options") or [])))
            second = assistant.plan("", response_style="raw", session_id="s-empty", answers=[""], debug=True)
            fills = _fill_prompts(assistant.planner.provider)
            nxt = fills[-1] if fills else ""
            debug = ((_plan(second).get("planner_trace") or {}).get("fill_debug") or [])
            candidates = (debug[-1].get("candidates") or {}) if debug else {}
            steps = _plan(second).get("steps") or []
            written = json.dumps(steps, ensure_ascii=False)
            print(" next fill answer empty:", 'answer=""' in nxt or "answer=\"\"" in nxt)
            print(" candidates:", candidates)
            print(" steps:", written)
            self.assertIn("answer=", nxt)
            self.assertTrue('answer=""' in nxt or "answer: \"\"" in nxt or 'answer=""' in nxt.replace(" ", ""))
            self.assertNotIn("shares", candidates)
            self.assertNotIn("留空", written)

    def test_unreadable_reject_card_does_not_fill(self) -> None:
        """只有拒绝、没有暂扣。出卡不是 JSON。只叫一次，计划不可确认。"""

        print("\n[TestFillCardHandoff] 非法出卡且只有拒绝")
        sentence = "看K线从 20241340 开始"
        fill = fill_protocol({"shares": _PAIR, "start": _BAD_DAY, "end": _GOOD_END})
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = _assistant(temp_dir, [_parse(sentence, _KLINE_JOB), fill, "not-json"])
            result = assistant.plan(sentence, response_style="raw", session_id="s-bad", debug=True)
            plan = _plan(result)
            clar = (plan.get("assumptions") or {}).get("clarification") or {}
            prompts = _card_prompts(assistant.planner.provider)
            fills = _fill_prompts(assistant.planner.provider)
            record = (plan.get("assumptions") or {}).get("fill_record") or {}
            print(" card prompts:", len(prompts), "fill prompts:", len(fills))
            print(" pending:", clar.get("pending"))
            print(" withheld:", record.get("withheld"))
            print(" confirm:", clar.get("confirm_prompt"))
            self.assertEqual(len(prompts), 1)
            self.assertEqual(len(fills), 1)
            self.assertEqual(clar.get("pending"), [])
            self.assertFalse(clar.get("confirm_prompt"))
            self.assertFalse(record.get("withheld"))

    def test_static_empty_answer_is_not_a_candidate(self) -> None:
        """无模型：空回答不成候选。同一条历史里另一格的非空回答仍是候选。"""

        print("\n[TestFillCardHandoff] 无模型空回答不成候选")
        history = [
            {
                "slots": [
                    {"name": "shares", "answer": "", "error": "", "prompt": "持有", "options": []},
                    {"name": "start", "answer": "20240101", "error": "", "prompt": "开始日", "options": []},
                ]
            }
        ]
        found, source, protocol = _static_fill_candidates("看K线", history)
        print(" source:", source, "protocol:", protocol)
        print(" candidates:", found)
        self.assertNotIn("shares", found)
        self.assertEqual(found.get("start"), "20240101")
        planner = Planner(build_default_registry(), env_facts={})
        step = planner._make_step(step_id="step_1", skill_name="qt.ai.data.kline", inputs={})
        projected = _project(planner, [step])
        cycle = _fill_cycle(planner, [step], projected, "看K线", history)
        print(" cycle candidates:", cycle.get("candidates"))
        self.assertNotIn("shares", cycle.get("candidates") or {})
        self.assertEqual((cycle.get("candidates") or {}).get("start"), "20240101")

    def test_source_guards_keep_the_three_rings_apart(self) -> None:
        """装配和出题不质检。有模型不把回答抄进候选。规则不再看本轮是否接受。"""

        print("\n[TestFillCardHandoff] 源码守卫")
        assemble = inspect.getsource(_assemble_clarify_input)
        card = inspect.getsource(_card_prompt)
        author = inspect.getsource(_author_clarification)
        history = inspect.getsource(_history_lines)
        fill = inspect.getsource(_fill_prompt)
        cycle = inspect.getsource(_fill_cycle)
        mixed = inspect.getsource(_rule_mixed_asset)
        weights = inspect.getsource(_rule_weight_count)
        patches = inspect.getsource(_normalize_patches)
        judge = inspect.getsource(_judge_slots)
        print(" assemble has inspect:", "_inspect_fill" in assemble)
        print(" card has accept:", "accept_slot_value" in card)
        print(" history reason:", "reason=" in history)
        self.assertNotIn("_inspect_fill", assemble)
        self.assertNotIn("accept_slot_value", assemble)
        self.assertNotIn("_inspect_fill", card)
        self.assertNotIn("accept_slot_value", card)
        model_arm = cycle.split("if provider is not None", 1)[-1].split("else:", 1)[0]
        self.assertNotIn('candidates[name] = row.get("answer")', model_arm)
        self.assertIn("reason=", history)
        self.assertNotIn("error=", history)
        self.assertIn("reason is the text already shown", fill)
        self.assertNotIn("not in accepted", mixed)
        self.assertNotIn("not in accepted", weights)
        self.assertIn('value in (None, "")', patches)
        self.assertIn("_pending_estimate_rows", author)
        self.assertIn("quotes is not None", judge)
        self.assertIn("quotes[name]", judge)

    def test_mixed_asset_question_uses_report_reason(self) -> None:
        """混合持有加上非空资产类型。出题原因是现句，已接受持有出现在提示里。"""

        print("\n[TestFillCardHandoff] 混合资产出题读报告原因")
        sentence = "看 000001.SZ 和 000300.SH 的K线，资产类型股票"
        fill = fill_protocol({"shares": _MIXED, "asset_type": "E", "start": "20240101", "end": _GOOD_END})
        card = _card([_question("asset_type", "这组持有不能限定资产类型。")])
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = _assistant(temp_dir, [_parse(sentence, _KLINE_JOB), fill, card])
            assistant.plan(sentence, response_style="raw", session_id="s-mixed", debug=True)
            prompt = (_card_prompts(assistant.planner.provider) or [""])[0]
            inspection = _slice_between(prompt, "Inspection.", "Slot contract.")
            accepted = _slice_between(prompt, "Accepted slots.", "Outline:")
            contract = _slice_between(prompt, "Slot contract.", "User context.")
            print(" inspection:\n", inspection)
            print(" accepted:\n", accepted)
            print(" contract:\n", contract)
            self.assertIn(_MIXED_REASON, inspection)
            self.assertIn("000001.SZ", accepted)
            self.assertIn("000300.SH", accepted)
            self.assertIn("presence=optional, may stay empty", contract)
            self.assertIn(
                "When presence is optional, may stay empty, the legal choices include leaving the slot empty. "
                "Offer that choice with option id \"\".",
                prompt,
            )
            for rule in _QC_RULES:
                self.assertNotIn(rule, prompt)

    def test_unreadable_withheld_card_still_estimates(self) -> None:
        """还有暂扣。出卡不是 JSON。估算题补上暂扣，pending 不为空。"""

        print("\n[TestFillCardHandoff] 非法出卡仍补暂扣估算题")
        sentence = "看 601398.SH 和 000651.SZ 的K线"
        fill = fill_protocol(
            {
                "shares": _PAIR,
                "start": "20240101",
                "end": _GOOD_END,
                "confidence": {"shares": "pending", "start": "confirmed", "end": "confirmed"},
            }
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = _assistant(temp_dir, [_parse(sentence, _KLINE_JOB), fill, "not-json"])
            result = assistant.plan(sentence, response_style="raw", session_id="s-held", debug=True)
            plan = _plan(result)
            rows = _pending(plan)
            record = (plan.get("assumptions") or {}).get("fill_record") or {}
            prompts = _card_prompts(assistant.planner.provider)
            print(" card prompts:", len(prompts))
            print(" pending:", rows)
            print(" withheld:", record.get("withheld"))
            self.assertEqual(len(prompts), 1)
            self.assertTrue(rows)
            self.assertTrue(any(row.get("name") == "shares" for row in rows))
            self.assertIn("shares", record.get("withheld") or {})


if __name__ == "__main__":
    unittest.main()
