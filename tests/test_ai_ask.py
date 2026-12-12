# coding=utf-8
# ======================================
# File: test_ai_ask.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-08-28
# Desc:
# Unittest for qteasy-ai AskEngine target state
# ======================================

import json
import tempfile
import unittest
from pathlib import Path

from qteasy_ai.ask_engine import AskEngine
from qteasy_ai.knowledge_base import KnowledgeBase
from qteasy_ai.provider import FakeLLMProvider

_NEEDS_PROVIDER_MESSAGE = (
    "Follow-up questions, references to earlier turns, and relations need a configured language model. "
    "Without a provider, Ask only answers a self-contained question."
)
_NEEDS_PROVIDER_ANSWER_ZH = (
    "追问、指代前文以及关联需要配置大模型。"
    "未配置 Provider 时，Ask 只回答本句就能命中的自足问题。"
)
_OFFLINE_NOT_FOUND_MESSAGE = "No matching knowledge snippet. Try Plan mode for executable requests."
_OFFLINE_NOT_FOUND_ANSWER = (
    "No matching qteasy knowledge snippet was found for this question. "
    "Ask will not invent an answer from an empty knowledge base. "
    "If you want to list strategies, download data, backtest, or optimize, "
    "use Plan or preview instead of Ask."
)
_OFFLINE_NOT_FOUND_ANSWER_ZH = (
    "官方知识库中没有与这个问题匹配的条目。"
    "Ask 不会在空库上编造答案。"
    "若要列出策略、下载数据、回测或优化，请改用 Plan 或 preview。"
)
_NAN_TITLE = "NaN trade prices must not be filled"
_NAN_SUMMARY = (
    "NaN trade prices (halt / missing bar) must not be filled with 1; "
    "skip that symbol on that bar."
)
_DATA_TITLE = "Three data entry points"
_DATA_SUMMARY = (
    "Prices and bars use get_history_data; macro and benchmarks use "
    "get_reference_data; attributes use get_static_data. get_kline is "
    "OHLCV sugar, not a fourth door."
)
_BACKTEST_TITLE = "Built-in strategy backtest"
_BACKTEST_SUMMARY = (
    "A backtest rehearses rules on a historical window; it is not a promise "
    "about the future. Plan a built-in run with strategy_id and an explicit "
    "date window; confirm before run."
)
_NAN_ANSWER = "NAN-ANSWER-MARKER"
_DATA_ANSWER = "DATA-ANSWER-MARKER"
_PLAN_READY_BODY = "PLAN-READY-BODY-MARKER"
_CLARIFY_BODY = "CLARIFY-BODY-MARKER"
_RESULT_BODY = "RESULT-BODY-MARKER"


class CountingExecutor:
    """计数包装：Ask 路径若误调 PlanExecutor 会失败。"""

    def __init__(self) -> None:
        self.execute_calls = 0

    def execute(self, *args, **kwargs):
        self.execute_calls += 1
        raise AssertionError("PlanExecutor must not be called in Ask target state.")


class CountingRegistry:
    """计数包装：Ask 路径若误调 skill handler 会失败。"""

    def __init__(self) -> None:
        self.call_count = 0

    def call(self, *args, **kwargs):
        self.call_count += 1
        raise AssertionError("Skill handler must not be called in Ask target state.")


class TestAiAskEngine(unittest.TestCase):
    """测试 Ask 目标态：LLMClient + KnowledgeBase，零 skill / 零 Executor。"""

    def setUp(self) -> None:
        self.kb = KnowledgeBase(
            list_func=lambda: ["macd", "dma"],
            doc_func=lambda sid: f"{sid} tunable parameters: fast, slow, signal.",
        )
        self.executor = CountingExecutor()
        self.registry = CountingRegistry()

    def _assert_no_plan_execution(self, payload: dict) -> None:
        """断言 Ask 载荷不含可执行 plan steps / execution。"""

        print(" payload keys:", sorted(payload.keys()))
        print(" mode:", payload.get("mode"))
        print(" sources:", payload.get("sources"))
        self.assertEqual(payload.get("mode"), "ask")
        self.assertNotIn("execution", payload)
        plan = payload.get("plan")
        if plan is not None:
            self.assertEqual(plan.get("steps") or [], [])

    def test_offline_explain_pt_ps(self) -> None:
        """无 Provider 时 Offline 路径仍给出 PT/PS 英文答案与 sources。"""

        print("\n[TestAiAskEngine] offline PT vs PS")
        engine = AskEngine(knowledge_base=self.kb)
        result = engine.ask("explain PT vs PS")
        payload = result.to_dict()
        print(" answer:", payload.get("answer", "")[:400])
        print(" sources:", payload.get("sources"))
        print(" ok:", payload.get("ok"))
        self._assert_no_plan_execution(payload)
        self.assertTrue(payload["ok"])
        self.assertIn("pt_ps_vs", payload["sources"])
        self.assertIn("PT", payload["answer"])
        self.assertIn("PS", payload["answer"])
        self.assertIn("Position Target", payload["answer"])
        self.assertEqual(self.executor.execute_calls, 0)
        self.assertEqual(self.registry.call_count, 0)
        self.assertIsNone(getattr(engine, "executor", None))
        self.assertIsNone(getattr(engine, "registry", None))

    def test_ask_does_not_call_executor_or_skill(self) -> None:
        """AskEngine 不持有、不调用 Executor / Registry。"""

        print("\n[TestAiAskEngine] zero skill / zero executor")
        engine = AskEngine(knowledge_base=self.kb)
        result = engine.ask("explain PT vs PS")
        print(" execute_calls:", self.executor.execute_calls)
        print(" registry_calls:", self.registry.call_count)
        print(" engine attrs executor/registry:", hasattr(engine, "executor"), hasattr(engine, "registry"))
        self.assertEqual(self.executor.execute_calls, 0)
        self.assertEqual(self.registry.call_count, 0)
        self.assertFalse(hasattr(engine, "executor") and engine.executor is not None)
        self.assertNotIn("steps", result.to_dict().get("plan") or {})

    def test_fake_llm_prompt_includes_retrieved_docs(self) -> None:
        """FakeLLM 的 prompt 必须包含检索到的 KB 片段。"""

        print("\n[TestAiAskEngine] FakeLLM grounds on KB")
        fake = FakeLLMProvider(
            replies=[
                '{"topics":["strategy"]}',
                '{"ids":["pt_ps_vs"]}',
                "PT is Position Target. PS is a proportional order signal. Grounded on KB.",
            ]
        )
        engine = AskEngine(knowledge_base=self.kb, provider=fake)
        result = engine.ask("explain PT vs PS")
        payload = result.to_dict()
        print(" prompts:", [len(item) for item in fake.prompts])
        print(" system:", fake.system_prompts)
        print(" answer:", payload["answer"])
        print(" sources:", payload["sources"])
        self.assertEqual(len(fake.prompts), 3)
        self.assertNotIn("Position Target", fake.prompts[0])
        self.assertIn("Position Target", fake.prompts[2])
        self.assertIn("pt_ps_vs", fake.prompts[2])
        self.assertIn("same language", fake.system_prompts[2].lower())
        self.assertIn("same language as the Question", fake.prompts[2])
        self.assertIn("PT", payload["answer"])
        self.assertIn("pt_ps_vs", payload["sources"])
        self.assertEqual(self.executor.execute_calls, 0)

    def test_kb_miss_returns_not_found_and_suggests_plan(self) -> None:
        """KB 未命中 → 英文 not_found，建议改用 Plan，禁止空库瞎编。"""

        print("\n[TestAiAskEngine] KB miss")
        from qteasy_ai.app import QteasyAssistant
        from qteasy_ai.human_card import project_human_cards
        from qteasy_ai.memory_store import MemoryStore

        fake = FakeLLMProvider(replies=["I made this up without sources."])
        engine = AskEngine(knowledge_base=self.kb, provider=fake)
        result = engine.ask("quantum foam meaning of life xyzzy-no-match")
        payload = result.to_dict()
        print(" ok:", payload.get("ok"))
        print(" error:", payload.get("error"))
        print(" answer:", payload.get("answer"))
        print(" fake prompts:", fake.prompts)
        self.assertFalse(payload["ok"])
        error = payload.get("error") or {}
        self.assertEqual(error.get("code"), "NOT_FOUND")
        self.assertEqual(payload["answer"], _OFFLINE_NOT_FOUND_ANSWER)
        self.assertEqual(error.get("message"), _OFFLINE_NOT_FOUND_MESSAGE)
        self.assertIn("plan", payload["answer"].lower())
        self.assertEqual(len(fake.prompts), 1)
        self.assertNotIn("Knowledge snippets", fake.prompts[0])
        self.assertNotIn("I made this up", payload["answer"])
        self._assert_no_plan_execution(payload)
        cards = project_human_cards(payload, requested_mode="ask", query="quantum foam meaning of life xyzzy-no-match")
        kinds = [item.get("kind") for item in cards]
        print(" projected kinds:", kinds)
        self.assertIn("ask", kinds)
        self.assertNotIn("error", kinds)

        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(memory_store=MemoryStore(base_dir=temp_dir))
            assistant.ask_engine = AskEngine(knowledge_base=self.kb, provider=None)
            dumped = assistant.ask(
                "quantum foam meaning of life xyzzy-no-match",
                response_style="raw",
                session_id="r1-en-miss",
            )
            session = assistant.session_store.load("r1-en-miss")
            msg_kinds = [str(item.get("kind") or "") for item in session.messages]
            print(" session kinds:", msg_kinds)
            self.assertFalse(dumped.get("ok"))
            self.assertEqual(dumped.get("answer"), _OFFLINE_NOT_FOUND_ANSWER)
            self.assertNotIn("error", msg_kinds)
            self.assertEqual(msg_kinds.count("ask"), 1)

    def test_executable_phrasing_still_zero_skill(self) -> None:
        """办事句进 Ask 仍零 skill；sources 来自 KB，不短路劝退。"""

        print("\n[TestAiAskEngine] executable phrasing stays in Ask")
        engine = AskEngine(knowledge_base=self.kb)
        result = engine.ask("list built-in strategies")
        payload = result.to_dict()
        print(" answer:", str(payload.get("answer", ""))[:300])
        print(" ok:", payload.get("ok"))
        print(" sources:", payload.get("sources"))
        self._assert_no_plan_execution(payload)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload.get("sources"))
        self.assertEqual(self.executor.execute_calls, 0)
        self.assertEqual(self.registry.call_count, 0)

    def test_codegen_query_hits_strategy_builder_intro(self) -> None:
        """写策略问法进 KB，命中 strategy_builder_intro，不写盘、不调 skill。"""

        print("\n[TestAiAskEngine] codegen ask hits intro")
        engine = AskEngine(knowledge_base=self.kb)
        result = engine.ask("帮我写一个双均线策略")
        payload = result.to_dict()
        print(" sources:", payload.get("sources"))
        print(" answer:", str(payload.get("answer", ""))[:300])
        self._assert_no_plan_execution(payload)
        self.assertTrue(payload["ok"])
        self.assertIn("strategy_builder_intro", payload["sources"])
        self.assertEqual(self.executor.execute_calls, 0)
        self.assertEqual(self.registry.call_count, 0)

    def test_a3_intro_queries_hit_curated_pages(self) -> None:
        """A3 概念语料命中 intro 页，不被 plan-like 短路。"""

        print("\n[TestAiAskEngine] A3 intro queries")
        engine = AskEngine(knowledge_base=self.kb)
        cases = (
            ("回测入门", "backtest_intro"),
            ("优化入门", "optimize_intro"),
            ("strategybuilder", "strategy_builder_intro"),
        )
        for query, kb_id in cases:
            payload = engine.ask(query).to_dict()
            print(" query:", query, "sources:", payload.get("sources"))
            self._assert_no_plan_execution(payload)
            self.assertTrue(payload["ok"])
            self.assertIn(kb_id, payload["sources"])

    def test_offline_run_freq_sources_only_operator(self) -> None:
        """Offline run_freq 问句 sources 仅为 operator_run_freq。"""

        print("\n[TestAiAskEngine] offline run_freq sources")
        engine = AskEngine(knowledge_base=self.kb)
        result = engine.ask("where does run_freq belong")
        payload = result.to_dict()
        print(" sources:", payload.get("sources"))
        print(" answer:", payload.get("answer", "")[:300])
        self._assert_no_plan_execution(payload)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["sources"], ["operator_run_freq"])
        self.assertIn("Operator", payload["answer"])

    def test_offline_nan_python_code_matches_topic(self) -> None:
        """Offline NaN 问句 python_code 不得是日期窗 get_history_data 示例。"""

        print("\n[TestAiAskEngine] offline NaN python_code")
        engine = AskEngine(knowledge_base=self.kb)
        result = engine.ask("what happens when trade price is NaN")
        payload = result.to_dict()
        print(" sources:", payload.get("sources"))
        print(" python_code:", payload.get("python_code"))
        print(" answer:", payload.get("answer", "")[:300])
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["sources"], ["common_errors_nan"])
        self.assertIn("NaN", payload["answer"])
        self.assertNotIn("get_history_data", payload.get("python_code") or "")

    def test_offline_macd_narrative_is_english(self) -> None:
        """Offline macd 顶层 narrative 为英文；中文 kernel 不进 answer。"""

        print("\n[TestAiAskEngine] offline macd English wrap")
        macd_zh = (
            "MACD择时策略类，运用MACD均线策略，生成目标仓位百分比\n"
            "    信号类型:\n"
            "        PT型: 目标仓位百分比\n"
            "        默认参数: (12, 26, 9)\n"
        )
        kb = KnowledgeBase(
            list_func=lambda: ["macd"],
            doc_func=lambda sid: macd_zh,
        )
        engine = AskEngine(knowledge_base=kb)
        result = engine.ask("what is macd strategy")
        payload = result.to_dict()
        print(" sources:", payload.get("sources"))
        print(" answer:", payload.get("answer", "")[:400])
        hits = (payload.get("raw") or {}).get("hits") or []
        meta = next(item for item in hits if item.get("id") == "strategy_meta")
        print(" kernel prefix:", (meta.get("kernel_doc_zh") or "")[:80])
        self.assertIn("strategy_meta", payload["sources"])
        self.assertIn("PT", payload["answer"])
        self.assertIn("(12, 26, 9)", payload["answer"])
        self.assertNotIn("择时策略类", payload["answer"])
        self.assertIn("择时策略类", meta.get("kernel_doc_zh") or "")

    def test_assistant_ask_and_preview_wiring(self) -> None:
        """QteasyAssistant.ask 走 AskEngine；preview 等于 plan dry_run。"""

        print("\n[TestAiAskEngine] assistant wiring")
        import tempfile

        from qteasy_ai.app import QteasyAssistant
        from qteasy_ai.memory_store import MemoryStore

        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(memory_store=MemoryStore(base_dir=temp_dir))
            ask_payload = assistant.ask("explain PT vs PS", response_style="raw")
            print(" ask mode:", ask_payload.get("mode"), "sources:", ask_payload.get("sources"))
            print(" ask runs after ask:", assistant.memory_store.list_runs())
            self.assertEqual(ask_payload["mode"], "ask")
            self.assertNotIn("execution", ask_payload)
            self.assertIn("PT", ask_payload["answer"])
            self.assertEqual(assistant.memory_store.list_runs(), [])
            preview_payload = assistant.preview(
                "list built-in strategies",
                response_style="raw",
                persist="none",
            )
            print(" preview skills:", [s["skill_name"] for s in preview_payload["plan"]["steps"]])
            self.assertEqual(preview_payload["execution"]["status"], "dry_run")
            self.assertEqual(
                preview_payload["plan"]["steps"][0]["skill_name"],
                "qt.ai.strategy_meta.list",
            )

    def _protocol(
            self,
            topics: list,
            ids: list,
            answer: str = "回测需要明确的 strategy_id 和日期窗口。",
    ) -> FakeLLMProvider:
        """替身按定主题、点卡、作家的顺序返回协议 JSON。"""

        replies = [json.dumps({"topics": topics}, ensure_ascii=False)]
        if ids is not None:
            replies.append(json.dumps({"ids": ids}, ensure_ascii=False))
            replies.append(answer)
        return FakeLLMProvider(replies=replies)

    def test_provider_backtest_paraphrases_start_with_backtest_intro(self) -> None:
        """不带空格的回测问法走主题点卡，sources 以 backtest_intro 开头。"""

        print("\n[TestAiAskEngine] 有模型回测同义句")
        narrative = "A built-in backtest Job needs"
        for query in ("如何用qteasy回测", "如何用qteasy进行回测"):
            fake = self._protocol(["backtest"], ["backtest_intro"])
            engine = AskEngine(knowledge_base=self.kb, provider=fake)
            payload = engine.ask(query).to_dict()
            print(" query:", query)
            print(" sources:", payload.get("sources"))
            print(" topic prompt has narrative:", narrative in fake.prompts[0])
            print(" card prompt has narrative:", narrative in fake.prompts[1])
            print(" writer prompt has narrative:", narrative in fake.prompts[2])
            self._assert_no_plan_execution(payload)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["sources"][0], "backtest_intro")
            self.assertNotIn("what_is_qteasy", payload["sources"])
            self.assertIn("回测解释", fake.prompts[0])
            self.assertNotIn("backtest_intro", fake.prompts[0])
            self.assertNotIn(narrative, fake.prompts[0])
            self.assertNotIn("如何用 qteasy 回测", fake.prompts[0])
            self.assertNotIn("run backtest", fake.prompts[0])
            self.assertNotIn(narrative, fake.prompts[1])
            self.assertIn("backtest_intro", fake.prompts[1])
            self.assertIn(narrative, fake.prompts[2])
            self.assertNotIn("plan_id", payload["answer"])

    def test_provider_drops_unknown_topic_and_keeps_backtest(self) -> None:
        """未知主题被丢掉，剩下的 backtest 仍点卡。"""

        print("\n[TestAiAskEngine] 丢掉未知主题")
        fake = self._protocol(["backtest", "no-such"], ["backtest_intro"])
        engine = AskEngine(knowledge_base=self.kb, provider=fake)
        payload = engine.ask("如何用qteasy进行回测").to_dict()
        print(" sources:", payload.get("sources"))
        print(" card prompt:", fake.prompts[1][:240])
        self.assertEqual(payload["sources"], ["backtest_intro"])
        self.assertIn("backtest_intro", fake.prompts[1])
        self.assertNotIn("what_is_qteasy", fake.prompts[1])
        self.assertEqual(len(fake.prompts), 3)

    def test_provider_unknown_uncertain_and_illegal_json_skip_writer(self) -> None:
        """只剩未知主题、uncertain、非法 JSON 都不调作家。"""

        print("\n[TestAiAskEngine] 定主题失败不作文")
        cases = (
            ['{"topics":["no-such"]}'],
            ['{"uncertain": true}'],
            ["not json"],
            ['{"topics":["backtest","optimize","strategy"]}'],
        )
        for replies in cases:
            fake = FakeLLMProvider(replies=list(replies))
            engine = AskEngine(knowledge_base=self.kb, provider=fake)
            payload = engine.ask("如何用qteasy回测").to_dict()
            print(" replies:", replies, "prompts:", len(fake.prompts), "code:", (payload.get("error") or {}).get("code"))
            self.assertFalse(payload["ok"])
            self.assertEqual((payload.get("error") or {}).get("code"), "NOT_FOUND")
            self.assertEqual(payload["sources"], [])
            self.assertEqual(len(fake.prompts), 1)
            self.assertNotIn("Knowledge snippets", fake.prompts[0])

    def test_provider_card_miss_and_uncertain_skip_writer(self) -> None:
        """点卡 id 不在菜单、uncertain 或空校验都不调作家。"""

        print("\n[TestAiAskEngine] 点卡失败不作文")
        card_replies = (
            '{"ids":["what_is_qteasy"]}',
            '{"uncertain": true}',
            "still not json",
        )
        for card_reply in card_replies:
            fake = FakeLLMProvider(replies=['{"topics":["backtest"]}', card_reply, "should not be the answer"])
            engine = AskEngine(knowledge_base=self.kb, provider=fake)
            payload = engine.ask("如何用qteasy回测").to_dict()
            print(" card reply:", card_reply, "prompts:", len(fake.prompts), "sources:", payload.get("sources"))
            self.assertFalse(payload["ok"])
            self.assertEqual((payload.get("error") or {}).get("code"), "NOT_FOUND")
            self.assertEqual(len(fake.prompts), 2)
            self.assertNotIn("should not be the answer", payload["answer"])
            self.assertNotIn("A built-in backtest Job needs", "".join(fake.prompts))

    def test_provider_trap_is_answered_alone(self) -> None:
        """同一菜单里点中 trap 时，作家只读 trap，不拌 concept。"""

        print("\n[TestAiAskEngine] trap 单独作答")
        fake = self._protocol(
            ["backtest"],
            ["backtest_intro", "common_errors_nan"],
            answer="NaN prices are skipped.",
        )
        engine = AskEngine(knowledge_base=self.kb, provider=fake)
        payload = engine.ask("trade price is NaN during backtest").to_dict()
        print(" sources:", payload.get("sources"))
        print(" writer has concept:", "A built-in backtest Job needs" in fake.prompts[2])
        print(" writer has trap:", "must not be filled" in fake.prompts[2])
        self.assertEqual(payload["sources"], ["common_errors_nan"])
        self.assertIn("must not be filled", fake.prompts[2])
        self.assertNotIn("A built-in backtest Job needs", fake.prompts[2])

    def test_provider_appends_strategy_meta_only_for_concrete_id(self) -> None:
        """点卡成功后，具体策略 id 才追加 strategy_meta；泛词不追加。"""

        print("\n[TestAiAskEngine] strategy_meta 只跟具体 id")
        concrete = self._protocol(["strategy"], ["pt_ps_vs"], answer="MACD is a built-in strategy.")
        engine = AskEngine(knowledge_base=self.kb, provider=concrete)
        concrete_payload = engine.ask("what is macd strategy").to_dict()
        print(" concrete sources:", concrete_payload.get("sources"))
        self.assertEqual(concrete_payload["sources"][0], "pt_ps_vs")
        self.assertIn("strategy_meta", concrete_payload["sources"])
        self.assertIn("Matched strategy_id=macd", concrete.prompts[2])

        generic = self._protocol(["strategy"], ["strategy_builder_intro"], answer="策略是 Operator 上的信号。")
        generic_engine = AskEngine(knowledge_base=self.kb, provider=generic)
        generic_payload = generic_engine.ask("策略是什么").to_dict()
        print(" generic sources:", generic_payload.get("sources"))
        self.assertEqual(generic_payload["sources"], ["strategy_builder_intro"])
        self.assertNotIn("strategy_meta", generic_payload["sources"])

    def test_history_index_lists_successful_ask_cards_only(self) -> None:
        """成功 Ask 仍是原来的轮次。失败 Ask 单独占一轮，只有用户原句。"""

        print("\n[TestAiAskEngine] 成功 Ask 与未写完的计划轮次")
        from qteasy_ai.ask_engine import build_ask_history_index, render_session_outline

        ask_only = [
            {"kind": "user_text", "text": "停牌", "payload": {}},
            {
                "kind": "ask",
                "text": _NAN_ANSWER,
                "payload": {"sources": ["common_errors_nan", "backtest_intro"]},
            },
            {"kind": "user_text", "text": "这句失败了", "payload": {}},
            {"kind": "ask", "text": _OFFLINE_NOT_FOUND_ANSWER, "payload": {"sources": []}},
            {
                "kind": "error",
                "text": _OFFLINE_NOT_FOUND_MESSAGE,
                "payload": {"code": "NOT_FOUND"},
            },
            {"kind": "user_text", "text": "三入口", "payload": {}},
            {
                "kind": "ask",
                "text": _DATA_ANSWER,
                "payload": {
                    "sources": ["data_three_entries", "missing_card"],
                    "ask_focus": {
                        "topic": "data-analysis",
                        "sources": ["data_three_entries", "missing_card"],
                    },
                },
            },
        ]
        index = build_ask_history_index(ask_only, self.kb)
        print(" ask-only turns:", [(card.turn, card.card_id, card.user_text) for card in index])
        self.assertEqual(
            [(card.turn, card.kind, card.card_id, card.title, card.summary) for card in index],
            [
                (1, "ask", "common_errors_nan", _NAN_TITLE, _NAN_SUMMARY),
                (1, "ask", "backtest_intro", _BACKTEST_TITLE, _BACKTEST_SUMMARY),
                (2, "plan", "", "", ""),
                (3, "ask", "data_three_entries", _DATA_TITLE, _DATA_SUMMARY),
            ],
        )
        self.assertEqual(index[0].user_text, "停牌")
        self.assertEqual(index[0].answer_text, _NAN_ANSWER)
        self.assertEqual(index[1].user_text, "停牌")
        self.assertEqual(index[1].answer_text, _NAN_ANSWER)
        self.assertEqual(index[2].user_text, "这句失败了")
        self.assertEqual(index[2].answer_text, "")
        self.assertEqual(index[3].user_text, "三入口")
        self.assertEqual(index[3].answer_text, _DATA_ANSWER)
        blob = " ".join(card.user_text + card.answer_text + card.card_id for card in index)
        print(" withheld from ask-only rows:", blob)
        self.assertIn("这句失败了", blob)
        self.assertNotIn("missing_card", blob)
        self.assertNotIn(_OFFLINE_NOT_FOUND_ANSWER, blob)
        self.assertNotIn(_OFFLINE_NOT_FOUND_MESSAGE, blob)
        topic_outline = render_session_outline(index, fidelity="topic")
        context_outline = render_session_outline(index, fidelity="context")
        print(" topic outline:\n", topic_outline)
        print(" context outline:\n", context_outline)
        self.assertEqual(
            topic_outline,
            "Session outline:\nturn 1\nUser: 停牌\nturn 2\nUser: 这句失败了\nturn 3\nUser: 三入口\n\n",
        )
        self.assertEqual(
            context_outline,
            (
                "Session outline:\n"
                "turn 1\n"
                "User: 停牌\n"
                "Lead: NAN-ANSWER-MARKER\n"
                "turn 2\n"
                "user: 这句失败了\n"
                "turn 3\n"
                "User: 三入口\n"
                "Answer shown: DATA-ANSWER-MARKER\n\n"
            ),
        )

        with_clarify = ask_only[:5] + [
            {"kind": "user_text", "text": "回测茅台但日期还没说", "payload": {}},
            {"kind": "clarify", "text": _CLARIFY_BODY, "payload": {}},
            {"kind": "result", "text": _RESULT_BODY, "payload": {}},
        ] + ask_only[5:]
        mixed = build_ask_history_index(with_clarify, self.kb)
        mixed_outline = render_session_outline(mixed, fidelity="context")
        print(
            " mixed turns:",
            [(card.turn, card.kind, card.user_text, card.result_text, card.plan_line) for card in mixed],
        )
        print(" mixed outline:\n", mixed_outline)
        self.assertEqual(
            [(card.turn, card.kind, card.card_id, card.user_text, card.answer_text) for card in mixed],
            [
                (1, "ask", "common_errors_nan", "停牌", _NAN_ANSWER),
                (1, "ask", "backtest_intro", "停牌", _NAN_ANSWER),
                (2, "plan", "", "这句失败了", ""),
                (3, "plan", "", "回测茅台但日期还没说", ""),
                (4, "ask", "data_three_entries", "三入口", _DATA_ANSWER),
            ],
        )
        mixed_topic = render_session_outline(mixed, fidelity="topic")
        print(" mixed topic:\n", mixed_topic)
        self.assertEqual(mixed[2].answer_text, "")
        self.assertEqual(mixed[2].plan_line, "")
        self.assertEqual(mixed[3].title, "")
        self.assertEqual(mixed[3].summary, "")
        self.assertEqual(mixed[3].result_text, _RESULT_BODY)
        self.assertIn("user: 这句失败了", mixed_outline)
        self.assertIn("User: 这句失败了", mixed_topic)
        self.assertIn(f"result: {_RESULT_BODY}", mixed_outline)
        self.assertNotIn(_CLARIFY_BODY, mixed_outline)
        self.assertNotIn(_OFFLINE_NOT_FOUND_ANSWER, mixed_outline)
        mixed_blob = " ".join(card.user_text + card.answer_text + card.card_id for card in mixed)
        print(" withheld from mixed rows:", mixed_blob)
        self.assertIn("这句失败了", mixed_blob)
        self.assertNotIn("missing_card", mixed_blob)

    def test_one_user_span_keeps_one_plan_turn(self) -> None:
        """同一条用户句后面的连续澄清和计划卡折成一张计划卡。"""

        print("\n[TestAiAskEngine] 控件交卷同一用户句只占一轮")
        from qteasy_ai.ask_engine import build_ask_history_index, render_session_outline

        ready = [
            {"kind": "user_text", "text": "回测茅台但日期还没说", "payload": {}},
            {"kind": "clarify", "text": _CLARIFY_BODY, "payload": {}},
            {"kind": "plan_ready", "text": _PLAN_READY_BODY, "payload": {"plan_id": "p1"}},
        ]
        ready_index = build_ask_history_index(ready, self.kb)
        ready_outline = render_session_outline(ready_index, fidelity="context")
        print(" ready index:", [(card.turn, card.kind, card.plan_line) for card in ready_index])
        print(" ready outline:\n", ready_outline)
        self.assertEqual(len(ready_index), 1)
        self.assertEqual(ready_index[0].kind, "plan")
        self.assertEqual(ready_index[0].card_id, "")
        self.assertEqual(ready_index[0].user_text, "回测茅台但日期还没说")
        self.assertEqual(ready_index[0].plan_line, "plan: p1 pending")
        self.assertEqual(ready_index[0].answer_text, "")
        self.assertNotIn(_PLAN_READY_BODY, ready_outline)
        self.assertNotIn(_CLARIFY_BODY, ready_outline)

        clarified = [
            {"kind": "user_text", "text": "回测茅台但日期还没说", "payload": {}},
            {"kind": "clarify", "text": "CLARIFY-FIRST", "payload": {}},
            {"kind": "clarify", "text": "CLARIFY-SECOND", "payload": {}},
        ]
        clarify_index = build_ask_history_index(clarified, self.kb)
        clarify_outline = render_session_outline(clarify_index, fidelity="context")
        print(
            " clarify index:",
            [(card.turn, card.kind, card.clarify_lines) for card in clarify_index],
        )
        print(" clarify outline:\n", clarify_outline)
        self.assertEqual(len(clarify_index), 1)
        self.assertEqual(clarify_index[0].kind, "plan")
        self.assertEqual(clarify_index[0].card_id, "")
        self.assertEqual(clarify_index[0].clarify_lines, ())
        self.assertNotIn("CLARIFY-FIRST", clarify_outline)
        self.assertNotIn("CLARIFY-SECOND", clarify_outline)

    def test_same_plan_id_stays_one_turn_after_replace(self) -> None:
        """同一 plan_id 就地写回第一句。修订句单独成一轮，更新说明只留在消息里。"""

        print("\n[TestAiAskEngine] 同一 plan_id 替换后修订句仍占一轮")
        from qteasy_ai.ask_engine import build_ask_history_index, render_session_outline
        from qteasy_ai.session import ConversationState

        replaced = ConversationState.empty("plan-replace")
        replaced.append_messages([
            {"kind": "user_text", "text": "回测茅台", "payload": {}},
            {"kind": "plan_ready", "text": "PLAN-FIRST", "payload": {"plan_id": "p1"}},
        ])
        replaced.append_messages([
            {"kind": "user_text", "text": "把窗口改成三年", "payload": {}},
            {"kind": "plan_ready", "text": "PLAN-SECOND", "payload": {"plan_id": "p1"}},
        ])
        replaced_index = build_ask_history_index(replaced.messages, self.kb)
        replaced_outline = render_session_outline(replaced_index, fidelity="context")
        notices = [row.get("text") for row in replaced.messages if row.get("kind") == "mode_notice"]
        ready_count = len([row for row in replaced.messages if row.get("kind") == "plan_ready"])
        print(
            " replaced messages:",
            [(row.get("kind"), row.get("text")) for row in replaced.messages],
        )
        print(
            " replaced index:",
            [(card.user_text, card.plan_line) for card in replaced_index],
        )
        print(" replaced outline:\n", replaced_outline)
        print(" notices:", notices, "ready:", ready_count)
        self.assertEqual(ready_count, 1)
        self.assertEqual(notices, ["Plan p1 was updated."])
        same_fact = "Fetched 600519.SH,000858.SZ at freq=d."
        quiet = ConversationState.empty("plan-same-fact")
        quiet.append_messages([
            {"kind": "user_text", "text": "回测茅台", "payload": {}},
            {
                "kind": "plan_ready",
                "text": "\n".join([
                    "Plan ready.",
                    "plan_id: p1",
                    "Risk: read-only.",
                    "Artifact: /runs/run_a.plan.md",
                    "To execute, say so in Plan mode.",
                    "To discuss only, say just discuss.",
                    same_fact,
                ]),
                "payload": {"plan_id": "p1"},
            },
        ])
        quiet.append_messages([
            {"kind": "user_text", "text": "再看一次", "payload": {}},
            {
                "kind": "plan_ready",
                "text": "\n".join([
                    "Plan ready.",
                    "plan_id: p1",
                    "Risk: read-only.",
                    "Artifact: /runs/run_b.plan.md",
                    "To execute, say so in Plan mode.",
                    "To discuss only, say just discuss.",
                    same_fact,
                ]),
                "payload": {"plan_id": "p1"},
            },
        ])
        quiet_notices = [row.get("text") for row in quiet.messages if row.get("kind") == "mode_notice"]
        print(" same fact notices:", quiet_notices)
        self.assertEqual(quiet_notices, [])
        self.assertEqual(
            [(card.user_text, card.plan_line) for card in replaced_index],
            [
                ("回测茅台", "plan: p1 pending"),
                ("把窗口改成三年", ""),
            ],
        )
        self.assertIn("user: 把窗口改成三年", replaced_outline)
        self.assertNotIn("Plan p1 was updated.", replaced_outline)
        replaced.append_messages([
            {"kind": "plan_ready", "text": "PLAN-THIRD", "payload": {"plan_id": "p1"}},
        ])
        notices_again = [row.get("text") for row in replaced.messages if row.get("kind") == "mode_notice"]
        print(" notices twice:", notices_again)
        self.assertEqual(notices_again, ["Plan p1 was updated.", "Plan p1 was updated."])

        distinct = ConversationState.empty("plan-two")
        distinct.append_messages([
            {"kind": "user_text", "text": "回测茅台", "payload": {}},
            {"kind": "plan_ready", "text": "PLAN-P1", "payload": {"plan_id": "p1"}},
            {"kind": "user_text", "text": "对比两只", "payload": {}},
            {"kind": "plan_ready", "text": "PLAN-P2", "payload": {"plan_id": "p2"}},
        ])
        distinct_index = build_ask_history_index(distinct.messages, self.kb)
        print(
            " distinct index:",
            [(card.turn, card.user_text, card.answer_text) for card in distinct_index],
        )
        self.assertEqual(
            [(card.turn, card.user_text, card.plan_line) for card in distinct_index],
            [
                (1, "回测茅台", "plan: p1 pending"),
                (2, "对比两只", "plan: p2 pending"),
            ],
        )

    def test_plan_turns_share_ask_outline(self) -> None:
        """计划轮次走同一套近详远略：最近全文，远处一行，点名后再升全文。"""

        print("\n[TestAiAskEngine] 计划轮次共用提纲裁剪")
        from qteasy_ai.ask_engine import build_ask_history_index, render_session_outline

        messages = []
        for number in range(1, 7):
            messages.append({
                "kind": "user_text",
                "text": f"USER-{number}-" + ("甲" * 100),
                "payload": {},
            })
            messages.append({
                "kind": "plan_ready",
                "text": f"PLAN-{number}-HEAD" + ("乙" * 280) + f"PLAN-{number}-TAIL",
                "payload": {"plan_id": f"p{number}"},
            })
        index = build_ask_history_index(messages, self.kb)
        print(" turns:", [(card.turn, card.kind) for card in index])
        self.assertEqual([(card.turn, card.kind) for card in index], [(n, "plan") for n in range(1, 7)])
        context = render_session_outline(index, fidelity="context")
        print(" context outline:\n", context)
        self.assertIn("user: USER-6-" + ("甲" * 100), context)
        self.assertIn("plan: p6 pending", context)
        self.assertIn("plan: p2 pending", context)
        self.assertNotIn("PLAN-6-TAIL", context)
        self.assertNotIn("PLAN-2-TAIL", context)
        self.assertIn("user: " + ("USER-2-" + ("甲" * 100))[:40], context)
        self.assertNotIn("user: USER-2-" + ("甲" * 100), context)
        promoted = render_session_outline(index, fidelity="context", promoted_turns=[2])
        print(" promoted outline has turn 2 tail:", "PLAN-2-TAIL" in promoted)
        print(" promoted outline has full turn 2 user:", "user: USER-2-" + ("甲" * 100) in promoted)
        self.assertNotIn("PLAN-2-TAIL", promoted)
        self.assertIn("user: USER-2-" + ("甲" * 100), promoted)
        self.assertIn("plan: p2 pending", promoted)
        self.assertIn("plan: p6 pending", promoted)
        topic = render_session_outline(index, fidelity="topic")
        print(" topic outline:\n", topic)
        self.assertNotIn("Answer shown:", topic)
        self.assertNotIn("PLAN-1-TAIL", topic)
        self.assertNotIn("PLAN-6-TAIL", topic)
        self.assertIn("User: " + ("USER-6-" + ("甲" * 100))[:40], topic)
        self.assertNotIn("甲" * 100, topic)

    def test_prior_excerpt_menu_stays_in_named_topic(self) -> None:
        """指代前文时，点卡才看到被点名轮次；菜单不并入 session 里的其它主题。"""

        print("\n[TestAiAskEngine] 指代只展开被点名轮次")
        from qteasy_ai.app import QteasyAssistant
        from qteasy_ai.memory_store import MemoryStore
        from qteasy_ai.provider import FakeLLMProvider

        nan_line = _ask_index_line(1, "common_errors_nan", _NAN_TITLE, _NAN_SUMMARY)
        data_line = _ask_index_line(2, "data_three_entries", _DATA_TITLE, _DATA_SUMMARY)
        fake = FakeLLMProvider(replies=[
            '{"topics":["backtest"]}',
            '{"ids":["common_errors_nan"]}',
            _NAN_ANSWER,
            '{"topics":["data-analysis"]}',
            '{"ids":["data_three_entries"]}',
            _DATA_ANSWER,
            '{"prior":[{"turn":1,"sources":["common_errors_nan"]}]}',
            '{"ids":["common_errors_nan"]}',
            "WRITER-FINE",
        ])
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                memory_store=MemoryStore(base_dir=temp_dir),
                provider=fake,
            )
            first = assistant.ask("停牌", response_style="raw", session_id="a7-prior")
            second = assistant.ask("参考数据", response_style="raw", session_id="a7-prior")
            print(" first sources:", first.get("sources"))
            print(" second sources:", second.get("sources"))
            self.assertEqual(first.get("sources"), ["common_errors_nan"])
            self.assertEqual(second.get("sources"), ["data_three_entries"])
            before = len(fake.prompts)
            third = assistant.ask(
                "把你前面讲过的限制再讲一遍",
                response_style="raw",
                session_id="a7-prior",
            )
            topic_prompt = fake.prompts[before]
            card_prompt = fake.prompts[before + 1]
            writer_prompt = fake.prompts[before + 2]
            menu_ids = set(_menu_line_ids(card_prompt))
            focus = (third.get("raw") or {}).get("ask_focus") or {}
            print(" topic prompt:", topic_prompt)
            print(" card prompt:", card_prompt)
            print(" menu ids:", sorted(menu_ids))
            print(" sources:", third.get("sources"))
            print(
                " writer has history answers:",
                _NAN_ANSWER in writer_prompt,
                _DATA_ANSWER in writer_prompt,
            )
            self._assert_no_plan_execution(third)
            self.assertEqual(len(fake.prompts) - before, 3)
            self.assertIn(nan_line, topic_prompt)
            self.assertIn(data_line, topic_prompt)
            self.assertIn("Session outline:", topic_prompt)
            self.assertIn("User: 停牌", topic_prompt)
            self.assertIn("User: 参考数据", topic_prompt)
            self.assertNotIn(_NAN_ANSWER, topic_prompt)
            self.assertNotIn(_DATA_ANSWER, topic_prompt)
            self.assertNotIn("ask_focus", topic_prompt)
            self.assertNotIn("The engine should not trade that symbol on that bar", topic_prompt)
            self.assertIn("User: 停牌", card_prompt)
            self.assertIn(f"Answer shown: {_NAN_ANSWER}", card_prompt)
            self.assertIn("User: 参考数据", card_prompt)
            self.assertIn(f"Answer shown: {_DATA_ANSWER}", card_prompt)
            self.assertEqual(
                menu_ids,
                {
                    "backtest_intro",
                    "backtest_config",
                    "backtest_result",
                    "backtest_trade_log",
                    "backtest_engine",
                    "common_errors_nan",
                },
            )
            self.assertNotIn("data_three_entries", card_prompt)
            self.assertIn("optimize_intro", card_prompt)
            self.assertIn("Session outline:", writer_prompt)
            self.assertIn(_NAN_ANSWER, writer_prompt)
            self.assertIn(_DATA_ANSWER, writer_prompt)
            self.assertIn("The engine should not trade that symbol on that bar", writer_prompt)
            self.assertEqual(third.get("sources"), ["common_errors_nan"])
            self.assertEqual(focus.get("topic"), "backtest")
            self.assertEqual(focus.get("sources"), ["common_errors_nan"])
            self.assertIsNone(assistant.session_store.load("a7-prior").task)
            self.assertNotIn("plan_id", third.get("answer") or "")

    def test_new_question_topic_prompt_is_one_line_index(self) -> None:
        """已有成功 Ask 时，判成新问题的定主题提示只有一句话索引。"""

        print("\n[TestAiAskEngine] 新问题只带一句话索引")
        from qteasy_ai.app import QteasyAssistant
        from qteasy_ai.memory_store import MemoryStore
        from qteasy_ai.provider import FakeLLMProvider

        nan_line = _ask_index_line(1, "common_errors_nan", _NAN_TITLE, _NAN_SUMMARY)
        fake = FakeLLMProvider(replies=[
            '{"topics":["backtest"]}',
            '{"ids":["common_errors_nan"]}',
            _NAN_ANSWER,
            '{"topics":["backtest"]}',
            '{"ids":["backtest_intro"]}',
            "回测需要明确的 strategy_id 和日期窗口。",
        ])
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                memory_store=MemoryStore(base_dir=temp_dir),
                provider=fake,
            )
            first = assistant.ask("停牌", response_style="raw", session_id="a7-new")
            print(" first sources:", first.get("sources"))
            self.assertEqual(first.get("sources"), ["common_errors_nan"])
            before = len(fake.prompts)
            second = assistant.ask("如何用qteasy回测", response_style="raw", session_id="a7-new")
            topic_prompt = fake.prompts[before]
            card_prompt = fake.prompts[before + 1]
            writer_prompt = fake.prompts[before + 2]
            print(" topic prompt:", topic_prompt)
            print(" card has named turns:", "Named turns:" in card_prompt)
            print(" sources:", second.get("sources"))
            self._assert_no_plan_execution(second)
            self.assertTrue(topic_prompt.startswith("Topic registry:"))
            self.assertIn("Ask history index:", topic_prompt)
            self.assertIn(nan_line, topic_prompt)
            self.assertIn("Session outline:", topic_prompt)
            self.assertIn("User: 停牌", topic_prompt)
            self.assertNotIn(_NAN_ANSWER, topic_prompt)
            self.assertNotIn("ask_focus", topic_prompt)
            self.assertNotIn("A built-in backtest Job needs", topic_prompt)
            self.assertNotIn("Named turns:", card_prompt)
            self.assertNotIn("Answer shown:", card_prompt)
            self.assertNotIn(_NAN_ANSWER, card_prompt)
            self.assertNotIn("停牌", card_prompt)
            self.assertNotIn(_NAN_ANSWER, writer_prompt)
            self.assertIn("A built-in backtest Job needs", writer_prompt)
            self.assertEqual(second.get("sources"), ["backtest_intro"])

    def test_button_question_prompts_name_onboarding_and_workbench(self) -> None:
        """问网页按钮时，定主题提示带 onboarding，点卡提示选 workbench_entry。"""

        print("\n[TestAiAskEngine] 网页按钮走已有工作台卡")
        fake = self._protocol(
            ["optimize", "onboarding"],
            ["optimize_intro", "workbench_entry"],
            answer="在作曲区的模式徽章里选 Plan。",
        )
        payload = AskEngine(knowledge_base=self.kb, provider=fake).ask(
            "优化在网页上点哪个按钮"
        ).to_dict()
        print(" topic hint:", "include onboarding as the second topic" in fake.prompts[0])
        print(" card hint:", "select workbench_entry" in fake.prompts[1])
        print(" sources:", payload.get("sources"))
        self._assert_no_plan_execution(payload)
        self.assertIn("include onboarding as the second topic", fake.prompts[0])
        self.assertIn("点哪个", fake.prompts[0])
        self.assertIn("select workbench_entry", fake.prompts[1])
        self.assertEqual(payload.get("sources"), ["optimize_intro", "workbench_entry"])

    def test_bad_prior_or_uncertain_does_not_call_writer(self) -> None:
        """没有 topics 时，点名对不上或 uncertain 不调用作家。"""

        print("\n[TestAiAskEngine] 没有 topics 的非法点名不调用作家")
        from qteasy_ai.app import QteasyAssistant
        from qteasy_ai.memory_store import MemoryStore
        from qteasy_ai.provider import FakeLLMProvider

        cases = (
            ('{"prior":[{"turn":9,"sources":["common_errors_nan"]}]}', "轮次不在索引"),
            ('{"prior":[{"turn":1,"sources":["data_three_entries"]}]}', "source 不属于该轮"),
            ('{"uncertain": true}', "uncertain"),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                memory_store=MemoryStore(base_dir=temp_dir),
                provider=FakeLLMProvider(replies=[
                    '{"topics":["backtest"]}',
                    '{"ids":["common_errors_nan"]}',
                    _NAN_ANSWER,
                ]),
            )
            first = assistant.ask("停牌", response_style="raw", session_id="a7-miss")
            print(" first sources:", first.get("sources"))
            self.assertEqual(first.get("sources"), ["common_errors_nan"])
            for reply, label in cases:
                probe = FakeLLMProvider(replies=[reply, "SHOULD-NOT-WRITE"])
                assistant.ask_engine.provider = probe
                missed = assistant.ask(label, response_style="raw", session_id="a7-miss")
                print(" case:", label)
                print(" prompts:", len(probe.prompts), "code:", (missed.get("error") or {}).get("code"))
                print(" leftover replies:", probe.replies)
                print(" sources:", missed.get("sources"))
                self.assertEqual(len(probe.prompts), 1)
                self.assertEqual(probe.replies, ["SHOULD-NOT-WRITE"])
                self.assertNotIn("SHOULD-NOT-WRITE", probe.prompts[0])
                self.assertFalse(missed.get("ok"))
                self.assertEqual((missed.get("error") or {}).get("code"), "NOT_FOUND")
                self.assertEqual((missed.get("error") or {}).get("message"), _OFFLINE_NOT_FOUND_MESSAGE)
                self.assertEqual(missed.get("sources"), [])
                self.assertNotIn("data-downloading", missed.get("answer") or "")

    def test_topics_and_prior_menu_follows_topics(self) -> None:
        """topics 与 prior 同时出现时，菜单听 topics，上文是被点名的轮次。"""

        print("\n[TestAiAskEngine] topics 加 prior：菜单听 topics")
        from qteasy_ai.app import QteasyAssistant
        from qteasy_ai.memory_store import MemoryStore
        from qteasy_ai.provider import FakeLLMProvider

        fake = FakeLLMProvider(replies=[
            '{"topics":["backtest"]}',
            '{"ids":["common_errors_nan"]}',
            _NAN_ANSWER,
            '{"topics":["data-analysis"]}',
            '{"ids":["data_three_entries"]}',
            _DATA_ANSWER,
            '{"topics":["data-analysis"],"prior":[{"turn":1,"sources":["common_errors_nan"]}]}',
            '{"ids":["data_three_entries"]}',
            "WRITER-BOTH",
        ])
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                memory_store=MemoryStore(base_dir=temp_dir),
                provider=fake,
            )
            first = assistant.ask("停牌", response_style="raw", session_id="a7-both")
            second = assistant.ask("参考数据", response_style="raw", session_id="a7-both")
            print(" first sources:", first.get("sources"))
            print(" second sources:", second.get("sources"))
            self.assertEqual(first.get("sources"), ["common_errors_nan"])
            self.assertEqual(second.get("sources"), ["data_three_entries"])
            before = len(fake.prompts)
            third = assistant.ask(
                "把第一轮再用数据的说法讲一遍",
                response_style="raw",
                session_id="a7-both",
            )
            topic_prompt = fake.prompts[before]
            card_prompt = fake.prompts[before + 1]
            writer_prompt = fake.prompts[before + 2]
            menu_ids = set(_menu_line_ids(card_prompt))
            focus = (third.get("raw") or {}).get("ask_focus") or {}
            print(" menu ids:", sorted(menu_ids))
            print(" sources:", third.get("sources"))
            print(" focus:", focus)
            print(
                " writer turns:",
                _NAN_ANSWER in writer_prompt,
                _DATA_ANSWER in writer_prompt,
            )
            self._assert_no_plan_execution(third)
            self.assertEqual(len(fake.prompts) - before, 3)
            self.assertIn("Ask history index:", topic_prompt)
            self.assertNotIn(_NAN_ANSWER, topic_prompt)
            self.assertNotIn(_DATA_ANSWER, topic_prompt)
            self.assertIn("data_three_entries", menu_ids)
            self.assertNotIn("backtest_intro", menu_ids)
            self.assertNotIn("common_errors_nan", menu_ids)
            self.assertIn("User: 停牌", card_prompt)
            self.assertIn(f"Answer shown: {_NAN_ANSWER}", card_prompt)
            self.assertIn("User: 参考数据", card_prompt)
            self.assertIn(f"Answer shown: {_DATA_ANSWER}", card_prompt)
            self.assertIn("Session outline:", writer_prompt)
            self.assertIn(_NAN_ANSWER, writer_prompt)
            self.assertIn(_DATA_ANSWER, writer_prompt)
            self.assertEqual(third.get("sources"), ["data_three_entries"])
            self.assertEqual(focus.get("topic"), "data-analysis")
            self.assertTrue(third.get("ok"))

    def test_referential_question_without_prior_uses_latest_turn(self) -> None:
        """只有 topics 且问句像指代时，附上近两轮全文，菜单仍听 topics。"""

        print("\n[TestAiAskEngine] 指代问句没有 prior 时附最近两轮")
        from qteasy_ai.app import QteasyAssistant
        from qteasy_ai.memory_store import MemoryStore
        from qteasy_ai.provider import FakeLLMProvider

        fake = FakeLLMProvider(replies=[
            '{"topics":["backtest"]}',
            '{"ids":["common_errors_nan"]}',
            _NAN_ANSWER,
            '{"topics":["data-analysis"]}',
            '{"ids":["data_three_entries"]}',
            _DATA_ANSWER,
            '{"topics":["backtest"]}',
            '{"ids":["backtest_intro"]}',
            "WRITER-HEUR",
        ])
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                memory_store=MemoryStore(base_dir=temp_dir),
                provider=fake,
            )
            first = assistant.ask("停牌", response_style="raw", session_id="a7-heur")
            second = assistant.ask("参考数据", response_style="raw", session_id="a7-heur")
            print(" first sources:", first.get("sources"))
            print(" second sources:", second.get("sources"))
            self.assertEqual(first.get("sources"), ["common_errors_nan"])
            self.assertEqual(second.get("sources"), ["data_three_entries"])
            before = len(fake.prompts)
            third = assistant.ask(
                "刚才说的第2条",
                response_style="raw",
                session_id="a7-heur",
            )
            card_prompt = fake.prompts[before + 1]
            writer_prompt = fake.prompts[before + 2]
            menu_ids = set(_menu_line_ids(card_prompt))
            focus = (third.get("raw") or {}).get("ask_focus") or {}
            print(" menu ids:", sorted(menu_ids))
            print(" sources:", third.get("sources"))
            print(" focus:", focus)
            self._assert_no_plan_execution(third)
            self.assertEqual(len(fake.prompts) - before, 3)
            self.assertIn("backtest_intro", menu_ids)
            self.assertIn("common_errors_nan", menu_ids)
            self.assertNotIn("data_three_entries", menu_ids)
            self.assertIn("User: 参考数据", card_prompt)
            self.assertIn(f"Answer shown: {_DATA_ANSWER}", card_prompt)
            self.assertIn("User: 停牌", card_prompt)
            self.assertIn(f"Answer shown: {_NAN_ANSWER}", card_prompt)
            self.assertIn("Session outline:", writer_prompt)
            self.assertIn(_DATA_ANSWER, writer_prompt)
            self.assertIn(_NAN_ANSWER, writer_prompt)
            self.assertEqual(third.get("sources"), ["backtest_intro", "backtest_result"])
            self.assertEqual(focus.get("topic"), "backtest")
            self.assertTrue(third.get("ok"))

    def test_invalid_prior_with_topics_falls_back_to_heuristic(self) -> None:
        """topics 有效但 prior 对不上索引时不失败，指代问句改附最近一轮。"""

        print("\n[TestAiAskEngine] 非法 prior 有 topics 时退回启发式")
        from qteasy_ai.app import QteasyAssistant
        from qteasy_ai.memory_store import MemoryStore
        from qteasy_ai.provider import FakeLLMProvider

        fake = FakeLLMProvider(replies=[
            '{"topics":["backtest"]}',
            '{"ids":["common_errors_nan"]}',
            _NAN_ANSWER,
            '{"topics":["backtest"],"prior":[{"turn":9,"sources":["common_errors_nan"]}]}',
            '{"ids":["backtest_intro"]}',
            "WRITER-FALLBACK",
        ])
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                memory_store=MemoryStore(base_dir=temp_dir),
                provider=fake,
            )
            first = assistant.ask("停牌", response_style="raw", session_id="a7-fallback")
            print(" first sources:", first.get("sources"))
            self.assertEqual(first.get("sources"), ["common_errors_nan"])
            before = len(fake.prompts)
            second = assistant.ask(
                "刚才说的第2条",
                response_style="raw",
                session_id="a7-fallback",
            )
            card_prompt = fake.prompts[before + 1]
            writer_prompt = fake.prompts[before + 2]
            menu_ids = set(_menu_line_ids(card_prompt))
            print(" menu ids:", sorted(menu_ids))
            print(" sources:", second.get("sources"))
            print(" ok:", second.get("ok"))
            self._assert_no_plan_execution(second)
            self.assertEqual(len(fake.prompts) - before, 3)
            self.assertTrue(second.get("ok"))
            self.assertIn("backtest_intro", menu_ids)
            self.assertNotIn("data_three_entries", menu_ids)
            self.assertIn(f"Answer shown: {_NAN_ANSWER}", card_prompt)
            self.assertIn(_NAN_ANSWER, writer_prompt)
            self.assertEqual(second.get("sources"), ["backtest_intro", "backtest_result"])

    def test_topic_outline_names_plan_user_without_card_body(self) -> None:
        """非指代时，定主题提纲带上计划轮的用户句，不带无编号的卡片正文。"""

        print("\n[TestAiAskEngine] 定主题提纲只点出计划轮用户句")
        from qteasy_ai.app import QteasyAssistant
        from qteasy_ai.memory_store import MemoryStore
        from qteasy_ai.provider import FakeLLMProvider

        fake = FakeLLMProvider(replies=[
            '{"topics":["backtest"]}',
            '{"ids":["common_errors_nan"]}',
            _NAN_ANSWER,
            '{"topics":["backtest"]}',
            '{"ids":["backtest_intro"]}',
            "回测需要明确的日期窗口。",
        ])
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                memory_store=MemoryStore(base_dir=temp_dir),
                provider=fake,
            )
            first = assistant.ask("停牌", response_style="raw", session_id="a7-kinds")
            print(" first sources:", first.get("sources"))
            self.assertEqual(first.get("sources"), ["common_errors_nan"])
            state = assistant.session_store.load("a7-kinds")
            state.append_messages([
                {"kind": "user_text", "text": "回测这份计划用最近三年", "payload": {}},
                {"kind": "plan_ready", "text": _PLAN_READY_BODY, "payload": {"plan_id": "p-a7"}},
            ])
            assistant.session_store.save(state)
            before = len(fake.prompts)
            second = assistant.ask("如何用qteasy回测", response_style="raw", session_id="a7-kinds")
            topic_prompt = fake.prompts[before]
            index_lines = [
                line for line in topic_prompt.splitlines() if line.startswith("- turn ")
            ]
            print(" index lines:", index_lines)
            print(" topic prompt has plan user:", "回测这份计划用最近三年" in topic_prompt)
            print(" topic prompt has plan body:", _PLAN_READY_BODY in topic_prompt)
            print(" sources:", second.get("sources"))
            self.assertEqual(
                index_lines,
                [_ask_index_line(1, "common_errors_nan", _NAN_TITLE, _NAN_SUMMARY)],
            )
            self.assertNotIn(" id= ", topic_prompt)
            self.assertIn("turn 2", topic_prompt)
            self.assertIn("User: 回测这份计划用最近三年", topic_prompt)
            self.assertNotIn(_PLAN_READY_BODY, topic_prompt)
            self.assertNotIn(_PLAN_READY_BODY, fake.prompts[before + 1])
            self.assertNotIn(_PLAN_READY_BODY, fake.prompts[before + 2])
            self.assertEqual(second.get("sources"), ["backtest_intro"])

    def test_referential_ask_shows_recent_plan_in_full(self) -> None:
        """指代前文时，点卡和作家看到最近计划轮的全文，菜单仍听主题。"""

        print("\n[TestAiAskEngine] 指代时展开最近的计划轮")
        from qteasy_ai.app import QteasyAssistant
        from qteasy_ai.memory_store import MemoryStore
        from qteasy_ai.provider import FakeLLMProvider

        fake = FakeLLMProvider(replies=[
            '{"topics":["backtest"]}',
            '{"ids":["common_errors_nan"]}',
            _NAN_ANSWER,
            '{"topics":["backtest"]}',
            '{"ids":["backtest_intro"]}',
            "WRITER-PLAN-REF",
        ])
        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(
                memory_store=MemoryStore(base_dir=temp_dir),
                provider=fake,
            )
            first = assistant.ask("停牌", response_style="raw", session_id="a7-plan-ref")
            print(" first sources:", first.get("sources"))
            self.assertEqual(first.get("sources"), ["common_errors_nan"])
            state = assistant.session_store.load("a7-plan-ref")
            state.append_messages([
                {"kind": "user_text", "text": "回测这份计划用最近三年", "payload": {}},
                {"kind": "plan_ready", "text": _PLAN_READY_BODY, "payload": {"plan_id": "p-ref"}},
            ])
            assistant.session_store.save(state)
            before = len(fake.prompts)
            third = assistant.ask(
                "刚才那份计划里的限制",
                response_style="raw",
                session_id="a7-plan-ref",
            )
            card_prompt = fake.prompts[before + 1]
            writer_prompt = fake.prompts[before + 2]
            menu_ids = set(_menu_line_ids(card_prompt))
            print(" menu ids:", sorted(menu_ids))
            print(" card has plan body:", _PLAN_READY_BODY in card_prompt)
            print(" writer has plan body:", _PLAN_READY_BODY in writer_prompt)
            print(" card has plan line:", "plan: p-ref pending" in card_prompt)
            print(" sources:", third.get("sources"))
            self._assert_no_plan_execution(third)
            self.assertIn("user: 回测这份计划用最近三年", card_prompt)
            self.assertIn("plan: p-ref pending", card_prompt)
            self.assertNotIn(_PLAN_READY_BODY, card_prompt)
            self.assertIn("user: 回测这份计划用最近三年", writer_prompt)
            self.assertIn("plan: p-ref pending", writer_prompt)
            self.assertNotIn(_PLAN_READY_BODY, writer_prompt)
            self.assertEqual(
                menu_ids,
                {
                    "backtest_intro",
                    "backtest_config",
                    "backtest_result",
                    "backtest_trade_log",
                    "backtest_engine",
                    "common_errors_nan",
                },
            )
            self.assertNotIn("data_three_entries", card_prompt)
            self.assertEqual(third.get("sources"), ["backtest_intro"])
            self.assertNotIn("plan_id", third.get("answer") or "")

    def test_second_item_follows_model_json(self) -> None:
        """「第二项」菜单仍听模型 JSON；sources 带上该条的 details 子卡。"""

        print("\n[TestAiAskEngine] 第二项跟随 JSON")
        from qteasy_ai.app import QteasyAssistant
        from qteasy_ai.memory_store import MemoryStore
        from qteasy_ai.provider import FakeLLMProvider

        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(base_dir=temp_dir)
            fake = FakeLLMProvider(replies=[
                '{"topics":["backtest"]}',
                '{"ids":["common_errors_nan"]}',
                _NAN_ANSWER,
                '{"topics":["backtest"]}',
                '{"ids":["backtest_intro"]}',
                "回测需要明确的日期窗口。",
            ])
            assistant = QteasyAssistant(memory_store=store, provider=fake)
            first = assistant.ask("停牌", response_style="raw", session_id="a7-ordinal")
            print(" first sources:", first.get("sources"))
            self.assertEqual(first.get("sources"), ["common_errors_nan"])
            before = len(fake.prompts)
            second = assistant.ask("第二项", response_style="raw", session_id="a7-ordinal")
            topic_prompt = fake.prompts[before]
            card_prompt = fake.prompts[before + 1]
            menu_ids = set(_menu_line_ids(card_prompt))
            print(" topic prompt starts:", topic_prompt.splitlines()[0])
            print(" menu ids:", sorted(menu_ids))
            print(" sources:", second.get("sources"))
            self._assert_no_plan_execution(second)
            self.assertEqual(len(fake.prompts) - before, 3)
            self.assertTrue(topic_prompt.startswith("Topic registry:"))
            self.assertIn("Ask history index:", topic_prompt)
            self.assertEqual(
                menu_ids,
                {
                    "backtest_intro",
                    "backtest_config",
                    "backtest_result",
                    "backtest_trade_log",
                    "backtest_engine",
                    "common_errors_nan",
                },
            )
            self.assertNotIn("data-downloading", card_prompt)
            self.assertNotIn("data-analysis", card_prompt)
            self.assertNotIn("data_three_entries", card_prompt)
            self.assertNotIn("env_ready", card_prompt)
            self.assertNotIn("Resolved ask_focus:", card_prompt)
            self.assertEqual(second.get("sources"), ["backtest_intro", "backtest_result"])

            plain = self._protocol(["backtest"], ["backtest_intro"], answer="回测需要明确的日期窗口。")
            bare = QteasyAssistant(memory_store=store, provider=plain)
            payload = bare.ask("第二项", response_style="raw")
            print(" no-session topic prompt:", plain.prompts[0])
            print(" no-session sources:", payload.get("sources"))
            self.assertEqual(len(plain.prompts), 3)
            self.assertTrue(plain.prompts[0].startswith("Topic registry:"))
            self.assertNotIn("Ask history index:", plain.prompts[0])
            self.assertNotIn('"prior"', plain.prompts[0])
            self.assertNotIn("ask_focus", plain.prompts[0])
            self.assertEqual(
                set(_menu_line_ids(plain.prompts[1])),
                {
                    "backtest_intro",
                    "backtest_config",
                    "backtest_result",
                    "backtest_trade_log",
                    "backtest_engine",
                    "common_errors_nan",
                },
            )
            self.assertNotIn("data_three_entries", plain.prompts[1])
            self.assertEqual(payload.get("sources"), ["backtest_intro", "backtest_result"])
            self.assertNotIn("session", payload)

    def test_offline_self_contained_hit_and_history_miss(self) -> None:
        """无 Provider：自足金句仍命中；有历史但本句未命中时说明需要大模型。"""

        print("\n[TestAiAskEngine] 无 Provider 的单句天花板")
        from qteasy_ai.app import QteasyAssistant
        from qteasy_ai.memory_store import MemoryStore

        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(memory_store=MemoryStore(base_dir=temp_dir))
            empty = assistant.ask("第二项", response_style="raw", session_id="a7-offline-empty")
            print(" empty code:", (empty.get("error") or {}).get("code"))
            print(" empty message:", (empty.get("error") or {}).get("message"))
            print(" empty answer:", empty.get("answer"))
            self.assertFalse(empty.get("ok"))
            self.assertEqual((empty.get("error") or {}).get("code"), "NOT_FOUND")
            self.assertEqual((empty.get("error") or {}).get("message"), _OFFLINE_NOT_FOUND_MESSAGE)
            self.assertEqual(empty.get("answer"), _OFFLINE_NOT_FOUND_ANSWER_ZH)
            self.assertEqual(empty.get("sources"), [])
            self.assertNotIn("data-downloading", empty.get("answer") or "")
            empty_session = assistant.session_store.load("a7-offline-empty")
            empty_kinds = [str(item.get("kind") or "") for item in empty_session.messages]
            print(" empty session kinds:", empty_kinds)
            self.assertNotIn("error", empty_kinds)
            self.assertEqual(empty_kinds.count("ask"), 1)
            self.assertIsNone(empty_session.task)

            hit = assistant.ask("停牌", response_style="raw", session_id="a7-offline-hist")
            print(" gold sources:", hit.get("sources"))
            print(" gold answer:", (hit.get("answer") or "")[:180])
            self.assertTrue(hit.get("ok"))
            self.assertEqual(hit.get("sources"), ["common_errors_nan"])
            self.assertIn("must not be filled with 1", hit.get("answer") or "")
            missed = assistant.ask("第二项", response_style="raw", session_id="a7-offline-hist")
            print(" history miss message:", (missed.get("error") or {}).get("message"))
            print(" history miss answer:", missed.get("answer"))
            print(" history miss sources:", missed.get("sources"))
            self.assertFalse(missed.get("ok"))
            self.assertEqual((missed.get("error") or {}).get("code"), "NOT_FOUND")
            self.assertEqual((missed.get("error") or {}).get("message"), _NEEDS_PROVIDER_MESSAGE)
            self.assertEqual(missed.get("answer"), _NEEDS_PROVIDER_ANSWER_ZH)
            self.assertEqual(missed.get("sources"), [])
            self.assertNotIn("data-downloading", missed.get("answer") or "")
            self.assertNotIn("data-analysis", missed.get("answer") or "")
            self.assertNotIn("data_three_entries", missed.get("answer") or "")
            hist_session = assistant.session_store.load("a7-offline-hist")
            hist_kinds = [str(item.get("kind") or "") for item in hist_session.messages]
            print(" hist session kinds:", hist_kinds)
            self.assertNotIn("error", hist_kinds)
            self.assertEqual(hist_kinds.count("ask"), 2)
            again = assistant.ask("停牌", response_style="raw", session_id="a7-offline-hist")
            print(" gold again sources:", again.get("sources"))
            self.assertTrue(again.get("ok"))
            self.assertEqual(again.get("sources"), ["common_errors_nan"])
            self.assertIn("must not be filled with 1", again.get("answer") or "")
            self.assertIsNone(assistant.session_store.load("a7-offline-hist").task)

    def test_zh_kb_miss_one_ask_bubble_no_error_card(self) -> None:
        """中文空库问句 → 中文静态答文；session 仅一条 ask，无 kind=error。"""

        print("\n[TestAiAskEngine] R1 中文空库单气泡")
        from qteasy_ai.app import QteasyAssistant
        from qteasy_ai.memory_store import MemoryStore

        with tempfile.TemporaryDirectory() as temp_dir:
            assistant = QteasyAssistant(memory_store=MemoryStore(base_dir=temp_dir))
            payload = assistant.ask(
                "量子泡沫的人生意义 xyzzy-no-match",
                response_style="raw",
                session_id="r1-zh-miss",
            )
            print(" ok:", payload.get("ok"))
            print(" answer:", payload.get("answer"))
            print(" error:", payload.get("error"))
            self.assertFalse(payload.get("ok"))
            self.assertEqual((payload.get("error") or {}).get("code"), "NOT_FOUND")
            self.assertEqual((payload.get("error") or {}).get("message"), _OFFLINE_NOT_FOUND_MESSAGE)
            self.assertEqual(payload.get("answer"), _OFFLINE_NOT_FOUND_ANSWER_ZH)
            self.assertEqual(payload.get("sources"), [])
            session = assistant.session_store.load("r1-zh-miss")
            kinds = [str(item.get("kind") or "") for item in session.messages]
            print(" session kinds:", kinds)
            self.assertNotIn("error", kinds)
            self.assertEqual(kinds.count("ask"), 1)
            ask_card = next(item for item in session.messages if item.get("kind") == "ask")
            self.assertEqual(ask_card.get("text"), _OFFLINE_NOT_FOUND_ANSWER_ZH)

    def test_provider_depth1_neighbor_is_allowed_only_with_menu_card(self) -> None:
        """深度 1 邻居可与菜单卡一起入选；只点邻居则 NOT_FOUND。"""

        print("\n[TestAiAskEngine] 深度 1 邻居降为邀请")
        with tempfile.TemporaryDirectory() as temp_dir:
            kb_dir = _write_neighbor_kb(Path(temp_dir))
            kb = KnowledgeBase(kb_dir=kb_dir, list_func=lambda: [], doc_func=lambda sid: "")
            paired = self._protocol(["backtest"], ["menu_card", "neighbor_card"], answer="只答菜单卡")
            paired_payload = AskEngine(knowledge_base=kb, provider=paired).ask("回测和旁边那张").to_dict()
            see_also = _see_also_line("Neighbor title", "Neighbor summary.")
            print(" paired sources:", paired_payload.get("sources"))
            print(" card prompt:", paired.prompts[1])
            print(" writer has neighbor body:", "NEIGHBOR BODY" in paired.prompts[2])
            print(" writer has see_also:", see_also in paired.prompts[2])
            self.assertEqual(paired_payload["sources"], ["menu_card"])
            self.assertIn("edge see_also -> neighbor_card: Neighbor title", paired.prompts[1])
            self.assertIn("edge see_also <- incoming_card: Incoming title", paired.prompts[1])
            self.assertNotIn("NEIGHBOR BODY", paired.prompts[1])
            self.assertNotIn("NEIGHBOR BODY", paired.prompts[2])
            self.assertIn("MENU BODY", paired.prompts[2])
            self.assertIn(see_also, paired.prompts[2])
            self.assertNotIn("没有策展关联", paired.prompts[2])

            alone = FakeLLMProvider(replies=[
                '{"topics":["backtest"]}',
                '{"ids":["neighbor_card"]}',
                "should not write",
            ])
            alone_payload = AskEngine(knowledge_base=kb, provider=alone).ask("只点邻居").to_dict()
            print(" alone prompts:", len(alone.prompts), "sources:", alone_payload.get("sources"))
            self.assertFalse(alone_payload["ok"])
            self.assertEqual(len(alone.prompts), 2)
            self.assertNotIn("NEIGHBOR BODY", "".join(alone.prompts))

            incoming = self._protocol(
                ["backtest"],
                ["menu_card", "incoming_card"],
                answer="只答菜单卡",
            )
            incoming_payload = AskEngine(knowledge_base=kb, provider=incoming).ask("入边邻居").to_dict()
            incoming_line = _see_also_line("Incoming title", "Incoming summary.")
            print(" incoming sources:", incoming_payload.get("sources"))
            print(" writer has incoming body:", "INCOMING BODY" in incoming.prompts[2])
            self.assertEqual(incoming_payload["sources"], ["menu_card"])
            self.assertIn(incoming_line, incoming.prompts[2])
            self.assertNotIn("INCOMING BODY", incoming.prompts[2])

    def test_relation_compose_clauses_cover_four_rels(self) -> None:
        """四种 rel 各按注册表合编；不看问句表面。"""

        print("\n[TestAiAskEngine] 四种 rel 只邀请或列举")
        cases = (
            {
                "rel": "see_also",
                "target": "beta",
                "title": "Beta title",
                "narrative": "NARR-BETA",
                "line": _see_also_line("Beta title", "Beta title summary."),
                "answer": "主答之后列举一句。",
            },
            {
                "rel": "next_topic",
                "target": "gamma",
                "title": "Gamma title",
                "narrative": "NARR-GAMMA",
                "line": _invite_line("Gamma title"),
                "answer": "主答之后邀请下一张。",
            },
            {
                "rel": "contrasts_with",
                "target": "delta",
                "title": "Delta title",
                "narrative": "NARR-DELTA",
                "line": _invite_line("Delta title"),
                "answer": "只问一侧时不展开对照。",
            },
            {
                "rel": "plan_handoff",
                "target": "epsilon",
                "title": "Epsilon title",
                "narrative": "NARR-EPSILON",
                "line": _plan_invite_line("Epsilon title"),
                "answer": "解释之后可以切到 Plan。",
            },
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for case in cases:
                kb = KnowledgeBase(
                    kb_dir=_write_pair_kb(
                        root / case["rel"],
                        case["rel"],
                        case["target"],
                        case["title"],
                        case["narrative"],
                    ),
                    list_func=lambda: [],
                    doc_func=lambda sid: "",
                )
                query = f"probe {case['rel']} without special casing"
                fake = self._protocol(["backtest"], ["alpha", case["target"]], answer=case["answer"])
                payload = AskEngine(knowledge_base=kb, provider=fake).ask(query).to_dict()
                encoded = json.dumps(payload, ensure_ascii=False)
                print(" rel:", case["rel"])
                print(" sources:", payload.get("sources"))
                print(" writer has line:", case["line"] in fake.prompts[2])
                print(" writer has narrative:", case["narrative"] in fake.prompts[2])
                self._assert_no_plan_execution(payload)
                self.assertEqual(payload["sources"], ["alpha"])
                self.assertNotIn(case["target"], payload["sources"])
                self.assertIn(case["line"], fake.prompts[2])
                self.assertNotIn(case["narrative"], fake.prompts[2])
                self.assertNotIn("没有策展关联", fake.prompts[2])
                self.assertNotIn(_CONTRAST_CLAUSE, fake.prompts[2])
                self.assertEqual(payload["answer"], case["answer"])
                self.assertNotIn("plan_id", payload["answer"])
                self.assertNotIn("plan_id", encoded)

    def test_selected_cards_without_edge_state_no_curated_relation(self) -> None:
        """选中集内部没有边时各自作答，不对用户说策展关联。"""

        print("\n[TestAiAskEngine] 无策展边")
        with tempfile.TemporaryDirectory() as temp_dir:
            kb = KnowledgeBase(
                kb_dir=_write_relation_kb(Path(temp_dir)),
                list_func=lambda: [],
                doc_func=lambda sid: "",
            )
            fake = self._protocol(
                ["backtest"],
                ["alpha", "zeta"],
                answer="这两张说明各自讲一件事。",
            )
            payload = AskEngine(knowledge_base=kb, provider=fake).ask("alpha 和 zeta 有什么关系").to_dict()
            print(" sources:", payload.get("sources"))
            print(" writer:", fake.prompts[2])
            self._assert_no_plan_execution(payload)
            self.assertEqual(payload["sources"], ["alpha", "zeta"])
            self.assertIn("Answer each selected card on its own", fake.prompts[2])
            self.assertIn("Do not tell the user the words 策展关联", fake.prompts[2])
            self.assertNotIn("say that there is no curated relation", fake.prompts[2])
            self.assertNotIn(_CONTRAST_CLAUSE, fake.prompts[2])
            self.assertNotIn("NARR-ZETA", fake.prompts[1])
            self.assertIn("NARR-ZETA", fake.prompts[2])
            self.assertEqual(payload["answer"], "这两张说明各自讲一件事。")

    def test_depth2_id_is_dropped_and_body_stays_out(self) -> None:
        """深度 2 的 id 丢掉，正文不进作家提示。"""

        print("\n[TestAiAskEngine] 深度 2 不爬")
        with tempfile.TemporaryDirectory() as temp_dir:
            kb = KnowledgeBase(
                kb_dir=_write_relation_kb(Path(temp_dir)),
                list_func=lambda: [],
                doc_func=lambda sid: "",
            )
            fake = self._protocol(
                ["backtest"],
                ["alpha", "beta", "eta"],
                answer="只保留一跳。",
            )
            payload = AskEngine(knowledge_base=kb, provider=fake).ask("沿边再看一张").to_dict()
            print(" sources:", payload.get("sources"))
            print(" prompts mention NARR-ETA:", "NARR-ETA" in "".join(fake.prompts))
            print(" writer has beta body:", "NARR-BETA" in fake.prompts[2])
            self._assert_no_plan_execution(payload)
            self.assertEqual(payload["sources"], ["alpha"])
            self.assertNotIn("beta", payload["sources"])
            self.assertNotIn("eta", payload["sources"])
            self.assertNotIn("NARR-ETA", "".join(fake.prompts))
            self.assertNotIn("NARR-BETA", fake.prompts[2])
            self.assertIn(_see_also_line("Beta title", "Beta title summary."), fake.prompts[2])

    def test_official_contrast_sources_include_both_cards(self) -> None:
        """实库 contrasts_with：两边 id 都在 sources，合编句不依赖问句原文。"""

        print("\n[TestAiAskEngine] 实库 contrasts_with")
        queries = ("回测和优化有什么差别", "surface wording is not the route")
        for query in queries:
            fake = self._protocol(
                ["backtest", "optimize"],
                ["backtest_intro", "optimize_intro"],
                answer="回测跑一次，优化搜索参数。",
            )
            payload = AskEngine(knowledge_base=self.kb, provider=fake).ask(query).to_dict()
            encoded = json.dumps(payload, ensure_ascii=False)
            print(" query:", query)
            print(" sources:", payload.get("sources"))
            print(" writer has contrast:", _CONTRAST_CLAUSE in fake.prompts[2])
            print(" writer has optimize narrative:", "qt.ai.optimize.run_builtin" in fake.prompts[2])
            self._assert_no_plan_execution(payload)
            self.assertEqual(payload["sources"], ["backtest_intro", "optimize_intro"])
            self.assertIn("backtest_intro", payload["sources"])
            self.assertIn("optimize_intro", payload["sources"])
            self.assertIn(_CONTRAST_CLAUSE, fake.prompts[2])
            self.assertIn("qt.ai.optimize.run_builtin", fake.prompts[2])
            self.assertNotIn("没有策展关联", fake.prompts[2])
            self.assertNotIn("plan_id", payload["answer"])
            self.assertNotIn("plan_id", encoded)

    def test_backtest_only_demotes_optimize_to_invitation(self) -> None:
        """只点回测主题时，模型返回的优化卡不进正文，只留邀请。"""

        print("\n[TestAiAskEngine] 回测题不展开优化正文")
        fake = self._protocol(
            ["backtest"],
            ["backtest_intro", "optimize_intro"],
            answer="回测需要 strategy_id。",
        )
        payload = AskEngine(knowledge_base=self.kb, provider=fake).ask("如何进行回测").to_dict()
        invite = _invite_line("Built-in parameter optimization")
        print(" sources:", payload.get("sources"))
        print(" writer has optimize narrative:", "qt.ai.optimize.run_builtin" in fake.prompts[2])
        print(" writer has invite:", invite in fake.prompts[2])
        self._assert_no_plan_execution(payload)
        self.assertEqual(payload["sources"], ["backtest_intro"])
        self.assertIn("A built-in backtest Job needs", fake.prompts[2])
        self.assertNotIn("qt.ai.optimize.run_builtin", fake.prompts[2])
        self.assertIn(invite, fake.prompts[2])
        self.assertNotIn(_CONTRAST_CLAUSE, fake.prompts[2])
        self.assertNotIn("没有策展关联", fake.prompts[2])
        self.assertNotIn("plan_id", payload["answer"])
        self.assertNotIn("plan_id", json.dumps(payload, ensure_ascii=False))

    def test_optimize_menu_shows_backtest_and_does_not_deny_relation(self) -> None:
        """只点优化主题时，菜单能看见回测边，答案不说没有策展关联。"""

        print("\n[TestAiAskEngine] 优化题邀请回测")
        fake = self._protocol(["optimize"], ["optimize_intro"], answer="优化需要 strategy_id。")
        payload = AskEngine(knowledge_base=self.kb, provider=fake).ask("如何进行优化").to_dict()
        invite = _invite_line("Built-in strategy backtest")
        print(" sources:", payload.get("sources"))
        print(" card prompt:", fake.prompts[1])
        print(" writer has backtest narrative:", "A built-in backtest Job needs" in fake.prompts[2])
        self._assert_no_plan_execution(payload)
        self.assertIn("backtest_intro", fake.prompts[1])
        self.assertIn("contrasts_with", fake.prompts[1])
        self.assertEqual(payload["sources"], ["optimize_intro"])
        self.assertIn(invite, fake.prompts[2])
        self.assertNotIn("A built-in backtest Job needs", fake.prompts[2])
        self.assertNotIn("没有策展关联", fake.prompts[2])
        self.assertNotIn("plan_id", payload["answer"])
        self.assertNotIn("plan_id", json.dumps(payload, ensure_ascii=False))

    def test_offline_backtest_stays_on_one_card(self) -> None:
        """无模型回测金句仍只定 backtest_intro，不沿边对比。"""

        print("\n[TestAiAskEngine] 无模型不沿边")
        payload = AskEngine(knowledge_base=self.kb).ask("how to backtest").to_dict()
        print(" sources:", payload.get("sources"))
        print(" answer has 没有策展关联:", "没有策展关联" in payload.get("answer", ""))
        self._assert_no_plan_execution(payload)
        self.assertEqual(payload["sources"], ["backtest_intro"])
        self.assertNotIn("optimize_intro", payload["sources"])
        self.assertNotIn("没有策展关联", payload["answer"])

    def test_outline_keeps_old_numbered_item_and_promotes_named_turn(self) -> None:
        """六轮之后，简略提纲仍留第 4 项；prior 点名后该轮升为全文。"""

        print("\n[TestAiAskEngine] 远轮提纲与点名升全文")
        from qteasy_ai.app import QteasyAssistant
        from qteasy_ai.memory_store import MemoryStore
        from qteasy_ai.provider import FakeLLMProvider

        turn1 = (
            "1. 概念问答\n"
            "2. 获取数据\n"
            "3. 回测策略\n"
            "4. 参数优化\n"
            "TURN1-TAIL-NOT-IN-BRIEF\n"
        )
        replies = []
        answers = [turn1]
        for index in range(2, 7):
            answers.append(f"TURN{index}-FULL-BODY " + ("近文。" * 20))
        for answer in answers:
            replies.extend([
                '{"topics":["backtest"]}',
                '{"ids":["common_errors_nan"]}',
                answer,
            ])
        replies.extend([
            '{"topics":["backtest"]}',
            '{"ids":["backtest_intro"]}',
            "WRITER-BRIEF",
            '{"topics":["backtest"],"prior":[{"turn":1,"sources":["common_errors_nan"]}]}',
            '{"ids":["backtest_intro"]}',
            "WRITER-PROMOTED",
        ])
        with tempfile.TemporaryDirectory() as temp_dir:
            fake = FakeLLMProvider(replies=replies)
            assistant = QteasyAssistant(
                memory_store=MemoryStore(base_dir=temp_dir),
                provider=fake,
            )
            for index, answer in enumerate(answers, start=1):
                payload = assistant.ask(
                    f"第{index}问",
                    response_style="raw",
                    session_id="a7-outline",
                )
                print(" turn", index, "sources:", payload.get("sources"), "ok:", payload.get("ok"))
                self.assertTrue(payload.get("ok"))
            before = len(fake.prompts)
            brief = assistant.ask(
                "之前说的第四点",
                response_style="raw",
                session_id="a7-outline",
            )
            writer_prompt = fake.prompts[before + 2]
            card_prompt = fake.prompts[before + 1]
            menu_ids = set(_menu_line_ids(card_prompt))
            print(" brief ok:", brief.get("ok"))
            print(" brief has item:", "4. 参数优化" in writer_prompt)
            print(" brief has tail:", "TURN1-TAIL-NOT-IN-BRIEF" in writer_prompt)
            print(" brief has turn6:", "TURN6-FULL-BODY" in writer_prompt)
            self.assertTrue(brief.get("ok"))
            self.assertIn("backtest_intro", menu_ids)
            self.assertNotIn("data_three_entries", menu_ids)
            self.assertIn("4. 参数优化", writer_prompt)
            self.assertNotIn("TURN1-TAIL-NOT-IN-BRIEF", writer_prompt)
            self.assertIn("Answer shown: TURN5-FULL-BODY", writer_prompt)
            self.assertIn("Answer shown: TURN6-FULL-BODY", writer_prompt)
            self.assertEqual(brief.get("sources"), ["backtest_intro", "backtest_engine"])
            promoted = assistant.ask(
                "把第一轮再说一遍",
                response_style="raw",
                session_id="a7-outline",
            )
            promoted_writer = fake.prompts[before + 5]
            print(" promoted ok:", promoted.get("ok"))
            print(" promoted has tail:", "TURN1-TAIL-NOT-IN-BRIEF" in promoted_writer)
            self.assertTrue(promoted.get("ok"))
            self.assertIn("Answer shown: " + turn1.strip(), promoted_writer)
            self.assertIn("TURN1-TAIL-NOT-IN-BRIEF", promoted_writer)

    def test_details_edge_load_rules(self) -> None:
        """details 缺 item、重复、其它边带 item、目标不存在，都在装载时失败。"""

        print("\n[TestAiAskEngine] details 装载校验")
        cases = (
            ("missing-item", [{"rel": "details", "to": "child"}], "missing a positive item"),
            (
                "duplicate-item",
                [
                    {"rel": "details", "to": "child", "item": 2},
                    {"rel": "details", "to": "other", "item": 2},
                ],
                "repeats details item",
            ),
            (
                "item-on-see-also",
                [{"rel": "see_also", "to": "child", "item": 2}],
                "must not include item",
            ),
            (
                "missing-target",
                [{"rel": "details", "to": "missing_card", "item": 2}],
                "does not exist",
            ),
        )
        for label, relations, message in cases:
            with tempfile.TemporaryDirectory() as temp_dir:
                kb_dir = _write_details_kb(Path(temp_dir), relations, include_other=(label == "duplicate-item"))
                print(" case:", label)
                with self.assertRaises(ValueError) as caught:
                    KnowledgeBase(kb_dir=kb_dir, list_func=lambda: [], doc_func=lambda sid: "")
                print(" error:", caught.exception)
                self.assertIn(message, str(caught.exception))
        with tempfile.TemporaryDirectory() as temp_dir:
            kb_dir = _write_details_kb(
                Path(temp_dir),
                [{"rel": "details", "to": "child", "item": 2}],
            )
            kb = KnowledgeBase(kb_dir=kb_dir, list_func=lambda: [], doc_func=lambda sid: "")
            stored = kb._by_id["parent"].relations
            print(" loaded item:", stored)
            self.assertEqual(stored, [{"rel": "details", "to": "child", "item": 2}])

    def test_details_item_inserts_child_and_stops_at_one_hop(self) -> None:
        """第 2 项把子卡插到父卡后；没有编号不插；孙子卡不进命中。"""

        print("\n[TestAiAskEngine] details 下钻一跳")
        with tempfile.TemporaryDirectory() as temp_dir:
            kb_dir = _write_details_kb(
                Path(temp_dir),
                [{"rel": "details", "to": "child", "item": 2}],
                child_relations=[{"rel": "details", "to": "grand", "item": 1}],
                extra_menu=("filler_a", "filler_b"),
            )
            kb = KnowledgeBase(kb_dir=kb_dir, list_func=lambda: [], doc_func=lambda sid: "")
            drilled = self._protocol(["backtest"], ["parent"], answer="展开第2项")
            payload = AskEngine(knowledge_base=kb, provider=drilled).ask("上面说的第二点").to_dict()
            writer = drilled.prompts[2]
            print(" sources:", payload.get("sources"))
            print(" card edge:", "edge details -> child item=2" in drilled.prompts[1])
            print(" writer has child:", "CHILD-BODY" in writer)
            print(" writer has grand:", "GRAND-BODY" in writer)
            self._assert_no_plan_execution(payload)
            self.assertEqual(payload.get("sources"), ["parent", "child"])
            self.assertLessEqual(len(payload.get("sources") or []), 3)
            self.assertIn("edge details -> child item=2:", drilled.prompts[1])
            self.assertIn("CHILD-BODY", writer)
            self.assertNotIn("GRAND-BODY", writer)
            self.assertIn("Detail item 2 of parent is expanded by child.", writer)
            self.assertIn("Explain that item from child.", writer)
            self.assertIn("Do not restate the other items of parent.", writer)
            plain = self._protocol(["backtest"], ["parent"], answer="只答父卡")
            plain_payload = AskEngine(knowledge_base=kb, provider=plain).ask("如何用qteasy回测").to_dict()
            print(" plain sources:", plain_payload.get("sources"))
            self.assertEqual(plain_payload.get("sources"), ["parent"])
            self.assertNotIn("CHILD-BODY", plain.prompts[2])
            crowded = self._protocol(
                ["backtest"],
                ["parent", "filler_a", "filler_b"],
                answer="仍只留三张",
            )
            crowded_payload = AskEngine(knowledge_base=kb, provider=crowded).ask("展开第二点").to_dict()
            print(" crowded sources:", crowded_payload.get("sources"))
            self.assertEqual(crowded_payload.get("sources"), ["parent", "child", "filler_a"])
            self.assertNotIn("filler_b", crowded_payload.get("sources"))
            self.assertNotIn("grand", crowded_payload.get("sources"))

    def test_capability_map_details_match_hierarchy(self) -> None:
        """官方能力地图的六条 details 按编号指向下一层卡。"""

        print("\n[TestAiAskEngine] capability_map 六条 details")
        raw = json.loads(
            (Path(__file__).resolve().parents[1] / "qteasy_ai" / "kb" / "capability_map.json").read_text(
                encoding="utf-8",
            )
        )
        details = [item for item in raw.get("relations") or [] if item.get("rel") == "details"]
        print(" details:", details)
        self.assertEqual(
            details,
            [
                {"rel": "details", "to": "what_is_qteasy", "item": 1},
                {"rel": "details", "to": "data_intro", "item": 2},
                {"rel": "details", "to": "backtest_intro", "item": 3},
                {"rel": "details", "to": "optimize_intro", "item": 4},
                {"rel": "details", "to": "live_what", "item": 5},
                {"rel": "details", "to": "what_is_qteasy_ai", "item": 6},
            ],
        )

    def test_official_details_reach_every_card(self) -> None:
        """从三扇纯入口沿 details 能走到其余每一张官方卡。"""

        print("\n[TestAiAskEngine] details 图覆盖全部官方卡")
        kb = KnowledgeBase()
        by_id = {entry.id: entry for entry in kb._entries}
        roots = ("what_is_qteasy", "capability_map", "getting_started")
        seen = set(roots)
        pending = list(roots)
        while pending:
            current = pending.pop()
            for item in by_id[current].relations:
                if item.get("rel") != "details":
                    continue
                child = item["to"]
                prefix = f"{item['item']}."
                numbered = [
                    line.strip() for line in by_id[current].narrative.splitlines()
                ]
                print(" edge:", current, prefix, "->", child)
                self.assertTrue(
                    any(line.startswith(prefix) for line in numbered),
                    f"{current} narrative missing {prefix}",
                )
                if child not in seen:
                    seen.add(child)
                    pending.append(child)
        missing = sorted(set(by_id) - seen)
        print(" card count:", len(by_id), "reached:", len(seen), "missing:", missing)
        self.assertEqual(missing, [])


_CONTRAST_CLAUSE = (
    "Composition contrast: organize the answer as a contrast between the linked cards."
)


def _invite_line(title: str) -> str:
    """默认邀请金句。"""

    return (
        f"Invitation: if you want to know more about {title}, you can ask next. "
        "Do not expand that card in this answer."
    )


def _plan_invite_line(title: str) -> str:
    """plan_handoff 邀请金句。"""

    return (
        "Invitation plan_handoff: you can switch to Plan to go further. "
        "Do not emit plan_id, steps, or a confirmable plan. "
        f"Related title: {title}."
    )


def _see_also_line(title: str, summary: str) -> str:
    """see_also 列举金句。"""

    return f"Related see_also: {title}. {summary}"


def _ask_index_line(turn: int, card_id: str, title: str, summary: str) -> str:
    """定主题提示里的一句话索引金标准。"""

    return f"- turn {turn} kind=ask id={card_id} title={title} summary={summary}"



def _menu_line_ids(prompt: str) -> list:
    """点卡提示里以「- id:」开头的菜单 id，不含边行。"""

    found = []
    for line in str(prompt or "").splitlines():
        if not line.startswith("- ") or ":" not in line:
            continue
        found.append(line[2:].split(":", 1)[0].strip())
    return found


def _write_neighbor_kb(root: Path) -> Path:
    """临时库：回测菜单卡指向 strategy 邻居，另一张卡反向指向菜单卡。"""

    kb_dir = root / "kb"
    kb_dir.mkdir()
    source = kb_dir / "_source"
    source.mkdir()
    registry = {
        "topics": [
            {"id": "backtest", "scope": "回测解释"},
            {"id": "strategy", "scope": "策略、信号、Operator"},
        ]
    }
    (source / "topic_registry.json").write_text(json.dumps(registry, ensure_ascii=False), encoding="utf-8")
    (source / "relation_registry.json").write_text(
        json.dumps(_RELATION_REGISTRY, ensure_ascii=False),
        encoding="utf-8",
    )
    cards = (
        {
            "id": "menu_card",
            "title": "Menu title",
            "summary": "Menu summary.",
            "narrative": "MENU BODY",
            "type": "concept",
            "topics": ["backtest"],
            "manual_anchor": "",
            "relations": [{"rel": "see_also", "to": "neighbor_card"}],
        },
        {
            "id": "neighbor_card",
            "title": "Neighbor title",
            "summary": "Neighbor summary.",
            "narrative": "NEIGHBOR BODY",
            "type": "concept",
            "topics": ["strategy"],
            "manual_anchor": "",
            "relations": [],
        },
        {
            "id": "incoming_card",
            "title": "Incoming title",
            "summary": "Incoming summary.",
            "narrative": "INCOMING BODY",
            "type": "concept",
            "topics": ["strategy"],
            "manual_anchor": "",
            "relations": [{"rel": "see_also", "to": "menu_card"}],
        },
    )
    for card in cards:
        (kb_dir / f"{card['id']}.json").write_text(
            json.dumps(card, ensure_ascii=False),
            encoding="utf-8",
        )
    return kb_dir


def _write_pair_kb(root: Path, rel: str, target_id: str, title: str, narrative: str) -> Path:
    """临时库：回测菜单上的 alpha 用一条边连到 strategy 上的对方。"""

    kb_dir = root / "kb"
    kb_dir.mkdir(parents=True)
    source = kb_dir / "_source"
    source.mkdir()
    registry = {
        "topics": [
            {"id": "backtest", "scope": "回测解释"},
            {"id": "strategy", "scope": "策略、信号、Operator"},
        ]
    }
    (source / "topic_registry.json").write_text(
        json.dumps(registry, ensure_ascii=False),
        encoding="utf-8",
    )
    (source / "relation_registry.json").write_text(
        json.dumps(_RELATION_REGISTRY, ensure_ascii=False),
        encoding="utf-8",
    )
    cards = (
        _relation_card(
            "alpha",
            "Alpha title",
            "NARR-ALPHA",
            ["backtest"],
            [{"rel": rel, "to": target_id}],
        ),
        _relation_card(target_id, title, narrative, ["strategy"], []),
    )
    for card in cards:
        (kb_dir / f"{card['id']}.json").write_text(
            json.dumps(card, ensure_ascii=False),
            encoding="utf-8",
        )
    return kb_dir


def _write_relation_kb(root: Path) -> Path:
    """临时库：alpha 用四条已注册边连到邻居，zeta 无边，eta 在第二跳。"""

    kb_dir = root / "kb"
    kb_dir.mkdir()
    source = kb_dir / "_source"
    source.mkdir()
    registry = {
        "topics": [
            {"id": "backtest", "scope": "回测解释"},
            {"id": "strategy", "scope": "策略、信号、Operator"},
        ]
    }
    (source / "topic_registry.json").write_text(
        json.dumps(registry, ensure_ascii=False),
        encoding="utf-8",
    )
    (source / "relation_registry.json").write_text(
        json.dumps(_RELATION_REGISTRY, ensure_ascii=False),
        encoding="utf-8",
    )
    cards = (
        _relation_card(
            "alpha",
            "Alpha title",
            "NARR-ALPHA",
            ["backtest"],
            [
                {"rel": "see_also", "to": "beta"},
                {"rel": "next_topic", "to": "gamma"},
                {"rel": "contrasts_with", "to": "delta"},
                {"rel": "plan_handoff", "to": "epsilon"},
            ],
        ),
        _relation_card("beta", "Beta title", "NARR-BETA", ["strategy"], [
            {"rel": "see_also", "to": "eta"},
        ]),
        _relation_card("gamma", "Gamma title", "NARR-GAMMA", ["strategy"], []),
        _relation_card("delta", "Delta title", "NARR-DELTA", ["strategy"], []),
        _relation_card("epsilon", "Epsilon title", "NARR-EPSILON", ["strategy"], []),
        _relation_card("zeta", "Zeta title", "NARR-ZETA", ["backtest"], []),
        _relation_card("eta", "Eta title", "NARR-ETA", ["strategy"], []),
    )
    for card in cards:
        (kb_dir / f"{card['id']}.json").write_text(
            json.dumps(card, ensure_ascii=False),
            encoding="utf-8",
        )
    return kb_dir


def _relation_card(
        card_id: str,
        title: str,
        narrative: str,
        topics: list,
        relations: list,
) -> dict:
    """一张临时策展卡。"""

    return {
        "id": card_id,
        "title": title,
        "summary": f"{title} summary.",
        "narrative": narrative,
        "type": "concept",
        "topics": topics,
        "manual_anchor": "",
        "relations": relations,
    }


_RELATION_REGISTRY = {
    "relations": [
        {"id": "see_also", "compose": "appendix"},
        {"id": "next_topic", "compose": "next_card"},
        {"id": "contrasts_with", "compose": "contrast"},
        {"id": "plan_handoff", "compose": "plan_switch"},
    ]
}


def _write_details_kb(
        root: Path,
        parent_relations: list,
        *,
        include_other: bool = False,
        child_relations: list = None,
        extra_menu: tuple = (),
) -> Path:
    """临时库：父卡在回测菜单，子卡在另一个主题。"""

    kb_dir = root / "kb"
    kb_dir.mkdir(parents=True)
    source = kb_dir / "_source"
    source.mkdir()
    registry = {
        "topics": [
            {"id": "backtest", "scope": "回测解释"},
            {"id": "strategy", "scope": "策略、信号、Operator"},
        ]
    }
    (source / "topic_registry.json").write_text(
        json.dumps(registry, ensure_ascii=False),
        encoding="utf-8",
    )
    relations = list(_RELATION_REGISTRY["relations"]) + [
        {"id": "details", "compose": "detail"},
    ]
    (source / "relation_registry.json").write_text(
        json.dumps({"relations": relations}, ensure_ascii=False),
        encoding="utf-8",
    )
    cards = [
        _relation_card("parent", "Parent title", "PARENT-BODY", ["backtest"], parent_relations),
    ]
    targets = {str(item.get("to") or "") for item in parent_relations}
    if "child" in targets or child_relations is not None:
        cards.append(
            _relation_card(
                "child",
                "Child title",
                "CHILD-BODY",
                ["strategy"],
                list(child_relations or []),
            )
        )
    if include_other or "other" in targets:
        cards.append(_relation_card("other", "Other title", "OTHER-BODY", ["strategy"], []))
    if child_relations:
        cards.append(_relation_card("grand", "Grand title", "GRAND-BODY", ["strategy"], []))
    for name in extra_menu:
        cards.append(_relation_card(name, f"{name} title", f"{name}-BODY", ["backtest"], []))
    for card in cards:
        (kb_dir / f"{card['id']}.json").write_text(
            json.dumps(card, ensure_ascii=False),
            encoding="utf-8",
        )
    return kb_dir


if __name__ == "__main__":
    unittest.main()
