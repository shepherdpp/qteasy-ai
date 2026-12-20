# coding=utf-8
# ======================================
# File: test_ai_04_fill_card.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-12-13
# Desc:
# 有模型的填槽澄清卡说明为什么问，并带上暂扣的建议值。
# 用户的回答回到解释者重拆，不再在质检前被整句原文盖掉。
# ======================================

import inspect
import json
import tempfile
import unittest
from typing import Any, Dict, List

from tests.fill_protocol import fill_protocol
from qteasy_ai.app import QteasyAssistant, build_default_registry
from qteasy_ai.memory_store import MemoryStore
from qteasy_ai.human_card import project_human_cards
from qteasy_ai.planner import Planner
from qteasy_ai.provider import FakeLLMProvider
from qteasy_ai.session import ConversationState
from qteasy_ai.slot_graph import (
    _assemble_clarify_input,
    _card_prompt,
    _fill_cycle,
    _fill_graph,
    _judge_slots,
    _model_fill_candidates,
    _read_model_revision,
    code_spec,
)

_QUESTION = "这两只是从上一轮估出来的，请确认工商银行和格力电器。"
_OUTLINE = "用工商银行和格力电器做一条等权组合"
_PAIR = "601398.SH,000651.SZ"
_ANSWER = "格力电器和光大银行"
_CODES = "600519.SH,000858.SZ"
_GOLD = "600519 和 000858 做一条等权组合"
_FALLBACK = "qt.ai.system.fallback"
_CONTRACT = "Do not write the name in the code field."
_OLD_SUBMIT = "Submit the answer as given."
_OLD_KEEP = "Do not replace it with a legal value."
_ESTIMATE_ZH = "这是待确认的估算。"
_ESTIMATE_EN = "This is a pending estimate."
_MARKER = "OUTLINE-MARKER"
_HELD_CODE = "601398.SH"
_BAD_DAY = "20241340"


def _card_prompts(provider: FakeLLMProvider) -> List[str]:
    """只数以出卡协议开头的提示。填候选的那一次另算。"""

    return [text for text in provider.prompts if text.startswith("Clarification protocol.")]


def _fill_prompts(provider: FakeLLMProvider) -> List[str]:
    """填候选的协议。"""

    return [text for text in provider.prompts if text.startswith("Slot fill.")]


def _shares_blob(value: Any) -> str:
    """把持仓值收成可打印的文本。"""

    return json.dumps(value, ensure_ascii=False, default=str)


class TestAi04FillCard(unittest.TestCase):
    """暂扣建议值出中文题干。回答重拆成槽值，整句不覆盖候选。"""

    def test_withheld_suggestion_becomes_a_chinese_question(self) -> None:
        """被拒为空、两只代码暂扣时，出卡一次，正文是中文题干。"""

        print("\n[TestAi04FillCard] 暂扣建议值出中文题干")
        sentence = "做一条等权组合"
        fill = fill_protocol({"shares": _PAIR, "confidence": {"shares": "pending"}})
        card = json.dumps(
            {
                "questions": [
                    {
                        "name": "shares",
                        "explanation": _QUESTION,
                        "options": [
                            {"id": "601398.SH", "label": "工商银行"},
                            {"id": "000651.SZ", "label": "格力电器"},
                        ],
                        "open": {"label": "其它"},
                    }
                ]
            },
            ensure_ascii=False,
        )
        provider = FakeLLMProvider(replies=[fill, card])
        planner = Planner(build_default_registry(), provider=provider, env_facts={})
        planner._fill_outline = _OUTLINE
        step = planner._make_step(step_id="step_1", skill_name="qt.ai.data.kline", inputs={})
        steps, extras = _fill_graph(planner, [step], sentence, None, "")
        clar = extras.get("clarification") or {}
        pending = clar.get("pending") or []
        lead = pending[0] if pending else {}
        record = planner._fill_record or {}
        withheld = record.get("withheld") or {}
        shares = withheld.get("shares") or {}
        reasons = dict((planner._fill_debug_entry or {}).get("reasons") or {})
        prompts = _card_prompts(provider)
        plan = {
            "user_query": sentence,
            "assumptions": {"clarification": clar},
            "steps": [
                {"skill_name": item.skill_name, "inputs": dict(item.inputs or {})}
                for item in steps
            ],
        }
        cards = project_human_cards(
            {"plan": plan, "execution": {"status": "dry_run", "steps": []}},
            requested_mode="plan",
            query=sentence,
            include_user_text=False,
        )
        kinds = [str(item.get("kind") or "") for item in cards]
        body = str(clar.get("confirm_prompt") or "")
        option_ids = [str(item.get("id") or "") for item in (lead.get("options") or [])]
        print(" card prompts:", len(prompts), "fill prompts:", len(_fill_prompts(provider)))
        print(" protocol value: shares pending", _PAIR)
        print(" withheld:", _shares_blob(shares))
        print(" reasons:", reasons)
        print(" confirm:", body)
        print(" pending error:", lead.get("error"), "options:", option_ids)
        print(" kinds:", kinds)
        self.assertEqual(len(prompts), 1)
        self.assertTrue(_fill_prompts(provider))
        self.assertEqual(reasons, {})
        self.assertIn("shares", withheld)
        held_value = shares.get("value")
        self.assertIsInstance(held_value, list)
        for item in held_value:
            self.assertIn(f"mention={item.get('mention') or ''}", prompts[0])
            self.assertIn(f"code={item.get('code') or ''}", prompts[0])
        self.assertIn("601398.SH", prompts[0])
        self.assertIn("000651.SZ", prompts[0])
        self.assertIn("工商银行", prompts[0])
        self.assertIn("格力电器", prompts[0])
        string_packet = _assemble_clarify_input(
            {"accepted": {}, "withheld": {"shares": "601398.SH"}, "rejected": {}},
            [{"name": "shares", **code_spec(required=True)}],
            "看行情",
            [],
            "",
            "",
            "",
        )
        string_card = _card_prompt(string_packet)
        print(" string suggestion:", [line for line in string_card.splitlines() if "601398" in line])
        self.assertIn("601398.SH", string_card)
        self.assertNotIn("mention=", string_card)
        self.assertEqual(body, _QUESTION)
        self.assertEqual(lead.get("prompt"), _QUESTION)
        self.assertEqual(lead.get("error"), "")
        self.assertEqual(option_ids, ["601398.SH", "000651.SZ"])
        self.assertNotIn("请确认工商银行（601398.SH）。", body)
        self.assertTrue(all("请确认工商银行（601398.SH）。" not in str(row.get("prompt") or "") for row in pending))
        self.assertNotIn("Symbols", body)
        self.assertNotIn(_CONTRACT, body)
        self.assertIn("clarify", kinds)
        clarify = next(item for item in cards if item.get("kind") == "clarify")
        self.assertEqual(clarify.get("text"), _QUESTION)
        self.assertNotIn("Symbols", str(clarify.get("text") or ""))
        self.assertEqual([item.skill_name for item in steps], [_FALLBACK])
        self.assertNotIn("shares", steps[0].inputs)

    def test_answer_is_split_into_two_confirmed_items(self) -> None:
        """澄清回答留在下一次填槽提示里，重拆成两项，不整句覆盖。"""

        print("\n[TestAi04FillCard] 回答重拆成两项")
        sentence = "做一条等权组合"
        fill = fill_protocol(
            {
                "shares": [
                    {"mention": "格力电器", "code": "000651.SZ"},
                    {"mention": "光大银行", "code": "601818.SH"},
                ],
                "confidence": {"shares": "confirmed"},
            }
        )
        provider = FakeLLMProvider(replies=[fill])
        planner = Planner(build_default_registry(), provider=provider, env_facts={})
        state = ConversationState.empty("s-reparse")
        state.start_task(query=sentence)
        state.task.clarify_history = [
            {
                "slots": [
                    {
                        "name": "shares",
                        "prompt": "请给出持仓。",
                        "answer": _ANSWER,
                        "error": "",
                        "options": [],
                    }
                ]
            }
        ]
        step = planner._make_step(step_id="step_1", skill_name="qt.ai.data.kline", inputs={})
        steps, _extras = _fill_graph(planner, [step], sentence, state, "")
        prompt = _fill_prompts(provider)[0] if _fill_prompts(provider) else ""
        blob = _shares_blob([dict(item.inputs or {}) for item in steps])
        print(" prompt has answer:", _ANSWER in prompt)
        print(" skills:", [item.skill_name for item in steps])
        print(" shares blob:", blob)
        self.assertIn(_ANSWER, prompt)
        self.assertIn("answer=", prompt)
        self.assertNotIn(_OLD_SUBMIT, prompt)
        self.assertNotIn(_OLD_KEEP, prompt)
        self.assertIn("000651.SZ", blob)
        self.assertIn("601818.SH", blob)
        self.assertIn("格力电器", blob)
        self.assertNotIn(_ANSWER, blob)
        self.assertNotEqual([item.skill_name for item in steps], [_FALLBACK])

    def test_comma_answer_stays_two_protocol_items(self) -> None:
        """确认题之后的两只代码按协议两项留下，不收成一个代码。"""

        print("\n[TestAi04FillCard] 逗号回答仍是两项")
        sentence = "做一条等权组合"
        fill = fill_protocol(
            {
                "shares": [
                    {"mention": "贵州茅台", "code": "600519.SH"},
                    {"mention": "五粮液", "code": "000858.SZ"},
                ],
                "confidence": {"shares": "confirmed"},
            }
        )
        provider = FakeLLMProvider(replies=[fill])
        planner = Planner(build_default_registry(), provider=provider, env_facts={})
        state = ConversationState.empty("s-pair")
        state.start_task(query=sentence)
        state.task.clarify_history = [
            {
                "slots": [
                    {
                        "name": "shares",
                        "prompt": "请确认这两只。",
                        "answer": _CODES,
                        "error": "",
                        "options": [],
                    }
                ]
            }
        ]
        step = planner._make_step(step_id="step_1", skill_name="qt.ai.data.kline", inputs={})
        steps, _extras = _fill_graph(planner, [step], sentence, state, "")
        shares = (steps[0].inputs or {}).get("shares")
        print(" confidence: confirmed")
        print(" shares:", _shares_blob(shares))
        self.assertIsInstance(shares, list)
        self.assertEqual(len(shares), 2)
        mentions = [str(item.get("mention") or "") for item in shares]
        codes = [str(item.get("code") or "") for item in shares]
        print(" mentions:", mentions, "codes:", codes)
        self.assertEqual(mentions, ["贵州茅台", "五粮液"])
        self.assertEqual(codes, ["600519.SH", "000858.SZ"])
        self.assertNotEqual(shares, _CODES)

    def test_no_model_keeps_the_raw_answer_and_the_gold_sentence(self) -> None:
        """无模型已有澄清时候选仍是回答原文。金句仍得到已验收的代码。"""

        print("\n[TestAi04FillCard] 无模型原文与金句")
        planner = Planner(build_default_registry(), provider=None, env_facts={})
        state = ConversationState.empty("s-raw")
        state.start_task(query=_GOLD)
        state.task.clarify_history = [
            {
                "slots": [
                    {
                        "name": "shares",
                        "prompt": "请给出持仓。",
                        "answer": _ANSWER,
                        "error": "",
                        "options": [],
                    }
                ]
            }
        ]
        step = planner._make_step(step_id="step_1", skill_name="qt.ai.data.kline", inputs={})
        steps, extras = _fill_graph(planner, [step], _GOLD, state, "")
        pending = (extras.get("clarification") or {}).get("pending") or []
        lead = pending[0] if pending else {}
        items = lead.get("items") if isinstance(lead.get("items"), list) else []
        print(" raw mention:", lead.get("mention"), "items:", items)
        print(" raw skills:", [item.skill_name for item in steps])
        self.assertEqual(lead.get("mention"), _ANSWER)
        self.assertEqual([str(item.get("mention") or "") for item in items], [_ANSWER])
        self.assertTrue(all(not str(item.get("code") or "") for item in items))
        self.assertEqual([item.skill_name for item in steps], [_FALLBACK])
        gold = Planner(build_default_registry(), provider=None, env_facts={})
        gold_step = gold._make_step(step_id="step_1", skill_name="qt.ai.data.kline", inputs={})
        gold_steps, _gold_extras = _fill_graph(gold, [gold_step], _GOLD, None, "")
        blob = _shares_blob([dict(item.inputs or {}) for item in gold_steps])
        print(" gold skills:", [item.skill_name for item in gold_steps])
        print(" gold blob:", blob)
        self.assertNotEqual([item.skill_name for item in gold_steps], [_FALLBACK])
        self.assertIn("600519.SH", blob)
        self.assertIn("000858.SZ", blob)

    def test_source_keeps_the_model_arm_away_from_the_answer_overwrite(self) -> None:
        """整句盖写只在无模型臂。有模型填槽不抽句，质检不看有没有模型。"""

        print("\n[TestAi04FillCard] 源码分界")
        cycle = inspect.getsource(_fill_cycle)
        model = inspect.getsource(_model_fill_candidates)
        revision = inspect.getsource(_read_model_revision)
        judge = inspect.getsource(_judge_slots)
        marker = 'candidates[name] = row.get("answer")'
        bare = cycle.find("mentioned = set(touched)")
        pos = cycle.find(marker)
        print(" model hits:", "_sentence_slot_hits" in model, "_user_wrote_code" in model)
        print(" judge provider:", "provider" in judge)
        print(" overwrite before bare else:", pos < bare, "count:", cycle.count(marker))
        self.assertNotIn("_sentence_slot_hits", model)
        self.assertNotIn("_user_wrote_code", model)
        self.assertNotIn("_sentence_slot_hits", revision)
        self.assertNotIn("_user_wrote_code", revision)
        self.assertNotIn("provider", judge)
        self.assertEqual(cycle.count(marker), 1)
        self.assertGreater(pos, -1)
        self.assertLess(pos, bare)

    def test_outline_stays_on_the_task_that_is_kept(self) -> None:
        """换任务之后提纲在新任务上。补槽仍读到它。新一句换掉陈旧提纲。"""

        print("\n[TestAi04FillCard] 提纲留在就位后的任务上")
        work = "做一条等权组合"
        fresh = "再看一行摘要"
        parse = json.dumps(
            {
                "job": "research.hold_compare",
                "intent_text": "equal weight",
                "clarification_text": "",
                "open_intent": "",
                "task": work,
                "questions": [],
                "candidates": [],
                "relation": "new",
                "plan_id": "",
                "fetch": "",
            },
            ensure_ascii=False,
        )
        pending_fill = fill_protocol({"shares": _PAIR, "confidence": {"shares": "pending"}})
        asked = json.dumps(
            {
                "questions": [
                    {
                        "name": "shares",
                        "explanation": "请确认持仓。",
                        "options": [{"id": _HELD_CODE, "label": _HELD_CODE}],
                        "open": {"label": "其它"},
                    }
                ]
            },
            ensure_ascii=False,
        )
        null_fill = json.dumps({"shares": None}, ensure_ascii=False)
        again = json.dumps(
            {
                "job": "data.summary",
                "intent_text": "summary",
                "clarification_text": "",
                "open_intent": "",
                "task": fresh,
                "questions": [],
                "candidates": [],
                "relation": "new",
                "plan_id": "",
                "fetch": "",
            },
            ensure_ascii=False,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                provider=FakeLLMProvider(replies=[parse, pending_fill, asked, null_fill, "{}", again, "{}"]),
                registry=build_default_registry(),
                memory_store=MemoryStore(base_dir=temp_dir),
            )
            state = assistant.session_store.load("s-outline")
            state.start_task(query="已有计划", job="research.hold_compare")
            state.task.status = "ready"
            state.task.plan_id = "plan_old"
            old_id = state.task.id
            state.append_user_text(_MARKER + " " + _HELD_CODE)
            assistant.session_store.save(state)
            shown = assistant.plan(work, response_style="raw", session_id="s-outline")
            task = assistant.session_store.load("s-outline").task
            record = (shown.get("plan") or {}).get("assumptions", {}).get("parse_record") or {}
            outline = str(getattr(task, "fill_outline", "") or "")
            print(" task id:", task.id, "old:", old_id)
            print(" fill_outline has marker:", _MARKER in outline)
            print(" parse_record has marker:", _MARKER in json.dumps(record, ensure_ascii=False))
            self.assertNotEqual(task.id, old_id)
            self.assertIn(_MARKER, outline)
            self.assertNotIn(_MARKER, json.dumps(record, ensure_ascii=False))

            before = len(_fill_prompts(assistant.planner.provider))
            before_cards = len(_card_prompts(assistant.planner.provider))
            followed = assistant.plan(
                "",
                response_style="raw",
                session_id="s-outline",
                patches={"shares": "就用上面那两只"},
            )
            fill_now = _fill_prompts(assistant.planner.provider)[before:]
            card_now = _card_prompts(assistant.planner.provider)[before_cards:]
            blob = json.dumps(
                [
                    (step.get("inputs") or {})
                    for step in ((followed.get("plan") or {}).get("steps") or [])
                    if isinstance(step, dict)
                ],
                ensure_ascii=False,
            )
            print(" later fill has marker:", any(_MARKER in text for text in fill_now))
            print(" later card has marker:", any(_MARKER in text for text in card_now))
            print(" inputs have held code:", _HELD_CODE in blob)
            self.assertTrue(fill_now)
            self.assertTrue(all(_MARKER in text for text in fill_now))
            self.assertTrue(card_now)
            self.assertTrue(all(_MARKER in text for text in card_now))
            self.assertNotIn(_HELD_CODE, blob)
            self.assertNotIn(_MARKER, blob)

            held = assistant.session_store.load("s-outline")
            held.task.fill_outline = "STALE-OUTLINE"
            prior = [dict(item) for item in (held.messages or []) if isinstance(item, dict)]
            expected, _cards = assistant.planner.outline_from(prior)
            assistant.session_store.save(held)
            prompts_before = len(assistant.planner.provider.prompts)
            assistant.plan(fresh, response_style="raw", session_id="s-outline")
            renewed = assistant.session_store.load("s-outline").task
            parse_prompt = ""
            for text in assistant.planner.provider.prompts[prompts_before:]:
                if "User sentence:" in text and fresh in text:
                    parse_prompt = text
            print(" stale in task:", "STALE-OUTLINE" in str(renewed.fill_outline))
            print(" stale in parse:", "STALE-OUTLINE" in parse_prompt)
            print(" outline equals prior render:", str(renewed.fill_outline).startswith(expected.rstrip()))
            print(" accepted section:", "Accepted slots:" in str(renewed.fill_outline))
            self.assertNotIn("STALE-OUTLINE", str(renewed.fill_outline))
            self.assertNotIn("STALE-OUTLINE", parse_prompt)
            self.assertTrue(str(renewed.fill_outline).startswith(expected.rstrip()))
            self.assertIn("Accepted slots:", str(renewed.fill_outline))
            self.assertEqual(str(renewed.fill_outline).count("Accepted slots:"), 1)
            self.assertIn(_MARKER, expected)

    def test_omitted_withheld_slot_gets_an_estimate_question(self) -> None:
        """模型没写到的暂扣槽补一条估算题。已经写好的拒绝题保持原文。"""

        print("\n[TestAi04FillCard] 漏写的暂扣补估算题")
        sentence = "做一条等权组合"
        fill = fill_protocol(
            {
                "shares": _PAIR,
                "start": _BAD_DAY,
                "confidence": {"shares": "pending", "start": "confirmed"},
            }
        )
        kept = "请给出开始日"
        card = json.dumps(
            {
                "questions": [
                    {
                        "name": "start",
                        "explanation": kept,
                        "options": [{"id": "20240101", "label": "20240101"}],
                        "open": {"label": "其它"},
                    }
                ]
            },
            ensure_ascii=False,
        )
        provider = FakeLLMProvider(replies=[fill, card])
        planner = Planner(build_default_registry(), provider=provider, env_facts={})
        step = planner._make_step(step_id="step_1", skill_name="qt.ai.data.kline", inputs={})
        _steps, extras = _fill_graph(planner, [step], sentence, None, "")
        pending = (extras.get("clarification") or {}).get("pending") or []
        by_name = {str(row.get("name") or ""): row for row in pending if isinstance(row, dict)}
        start = by_name.get("start") or {}
        shares = by_name.get("shares") or {}
        reasons = dict((planner._fill_debug_entry or {}).get("reasons") or {})
        option_ids = [str(item.get("id") or "") for item in (shares.get("options") or [])]
        body = str((extras.get("clarification") or {}).get("confirm_prompt") or "")
        print(" card prompts:", len(_card_prompts(provider)))
        print(" start prompt:", start.get("prompt"), "shares prompt:", shares.get("prompt"))
        print(" shares options:", option_ids, "label:", shares.get("label"))
        print(" reasons:", reasons)
        print(" confirm:", body)
        self.assertEqual(len(_card_prompts(provider)), 1)
        self.assertEqual(start.get("prompt"), kept)
        self.assertEqual(
            [str(item.get("id") or "") for item in (start.get("options") or [])],
            ["20240101"],
        )
        self.assertEqual(shares.get("prompt"), _ESTIMATE_ZH)
        self.assertEqual(shares.get("error"), "")
        self.assertNotIn("label", shares)
        self.assertNotIn("constraint", shares)
        self.assertEqual(option_ids, ["601398.SH", "000651.SZ"])
        self.assertEqual((shares.get("open") or {}).get("label"), "其它")
        self.assertNotIn("shares", reasons)
        self.assertNotIn("Symbols", body)
        self.assertNotIn(_CONTRACT, body)
        self.assertNotIn("Symbols", str(shares.get("prompt") or ""))

    def test_heuristic_withheld_answer_gets_the_same_estimate_question(self) -> None:
        """无模型的暂扣来自澄清回答里的代码。拒绝题仍是拒因。"""

        print("\n[TestAi04FillCard] 无模型暂扣补估算题")
        sentence = "做一条等权组合"
        planner = Planner(build_default_registry(), provider=None, env_facts={})
        state = ConversationState.empty("s-held")
        state.start_task(query=sentence)
        state.task.clarify_history = [
            {
                "slots": [
                    {
                        "name": "shares",
                        "prompt": "请给出持仓。",
                        "answer": _HELD_CODE,
                        "error": "",
                        "options": [],
                    },
                    {
                        "name": "start",
                        "prompt": "开始日",
                        "answer": _BAD_DAY,
                        "error": "",
                        "options": [],
                    },
                ]
            }
        ]
        step = planner._make_step(step_id="step_1", skill_name="qt.ai.data.kline", inputs={})
        _steps, extras = _fill_graph(planner, [step], sentence, state, "")
        pending = (extras.get("clarification") or {}).get("pending") or []
        by_name = {str(row.get("name") or ""): row for row in pending if isinstance(row, dict)}
        shares = by_name.get("shares") or {}
        start = by_name.get("start") or {}
        reasons = dict((planner._fill_debug_entry or {}).get("reasons") or {})
        print(" provider:", planner.provider)
        print(" shares prompt:", shares.get("prompt"), "options:", shares.get("options"))
        print(" start prompt:", start.get("prompt"), "start reason:", reasons.get("start"))
        self.assertIsNone(planner.provider)
        self.assertEqual(shares.get("prompt"), _ESTIMATE_ZH)
        self.assertEqual(shares.get("error"), "")
        self.assertNotIn("label", shares)
        self.assertEqual(
            [str(item.get("id") or "") for item in (shares.get("options") or [])],
            [_HELD_CODE],
        )
        self.assertEqual(start.get("prompt"), reasons.get("start"))
        self.assertNotEqual(start.get("prompt"), _ESTIMATE_ZH)
        self.assertTrue(str(start.get("prompt") or ""))

        english = "build an equal weight book"
        quiet = Planner(build_default_registry(), provider=None, env_facts={})
        other = ConversationState.empty("s-en")
        other.start_task(query=english)
        other.task.clarify_history = [
            {
                "slots": [
                    {
                        "name": "shares",
                        "prompt": "Holdings",
                        "answer": _HELD_CODE,
                        "error": "",
                        "options": [],
                    }
                ]
            }
        ]
        quiet_step = quiet._make_step(step_id="step_1", skill_name="qt.ai.data.kline", inputs={})
        _quiet_steps, quiet_extras = _fill_graph(quiet, [quiet_step], english, other, "")
        quiet_pending = (quiet_extras.get("clarification") or {}).get("pending") or []
        quiet_shares = next(
            (row for row in quiet_pending if str(row.get("name") or "") == "shares"),
            {},
        )
        print(" english prompt:", quiet_shares.get("prompt"), "open:", quiet_shares.get("open"))
        self.assertEqual(quiet_shares.get("prompt"), _ESTIMATE_EN)
        self.assertEqual((quiet_shares.get("open") or {}).get("label"), "Other")
