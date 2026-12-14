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
import unittest
from typing import Any, Dict, List

from qteasy_ai.app import build_default_registry
from qteasy_ai.human_card import project_human_cards
from qteasy_ai.planner import Planner
from qteasy_ai.provider import FakeLLMProvider
from qteasy_ai.session import ConversationState
from qteasy_ai.slot_graph import (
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


def _card_prompts(provider: FakeLLMProvider) -> List[str]:
    """只数以出卡协议开头的提示。填候选的那一次另算。"""

    return [text for text in provider.prompts if text.startswith("Clarification protocol.")]


def _fill_prompts(provider: FakeLLMProvider) -> List[str]:
    """填候选的协议。"""

    return [text for text in provider.prompts if text.startswith("Slot protocol.")]


def _shares_blob(value: Any) -> str:
    """把持仓值收成可打印的文本。"""

    return json.dumps(value, ensure_ascii=False, default=str)


class TestAi04FillCard(unittest.TestCase):
    """暂扣建议值出中文题干。回答重拆成槽值，整句不覆盖候选。"""

    def test_withheld_suggestion_becomes_a_chinese_question(self) -> None:
        """被拒为空、两只代码暂扣时，出卡一次，正文是中文题干。"""

        print("\n[TestAi04FillCard] 暂扣建议值出中文题干")
        sentence = "做一条等权组合"
        fill = json.dumps(
            {"shares": _PAIR, "confidence": {"shares": "pending"}},
            ensure_ascii=False,
        )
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
        string_card = _card_prompt(
            "看行情",
            [],
            {},
            {},
            [{"name": "shares", **code_spec(required=True)}],
            outline="",
            withheld={"shares": "601398.SH"},
        )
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
        fill = json.dumps(
            {
                "shares": [
                    {"mention": "格力电器", "code": "000651.SZ"},
                    {"mention": "光大银行", "code": "601818.SH"},
                ],
                "confidence": {"shares": "confirmed"},
            },
            ensure_ascii=False,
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
        fill = json.dumps(
            {
                "shares": [
                    {"mention": "贵州茅台", "code": "600519.SH"},
                    {"mention": "五粮液", "code": "000858.SZ"},
                ],
                "confidence": {"shares": "confirmed"},
            },
            ensure_ascii=False,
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
        bare = cycle.find("mentioned = set()")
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
