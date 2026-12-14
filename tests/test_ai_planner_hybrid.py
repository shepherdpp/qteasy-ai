# coding=utf-8
# ======================================
# File: test_ai_planner_hybrid.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-08-28
# Desc:
# Unittest for Hybrid Planner 方案 H′
# （Mode-D LLM 只出 Job ID）
# ======================================

import json
import unittest

from qteasy_ai.app import build_default_registry
from qteasy_ai.planner import Planner
from qteasy_ai.provider import FakeLLMProvider
from tests.parse_protocol import protocol_reply


def _llm_job(job: str) -> str:
    """构造 FakeLLM 分类 JSON。"""

    return json.dumps({"job": job}, ensure_ascii=False)


def _clause(text: str) -> str:
    """整句是办事，没有附带提问。"""

    return json.dumps({"task": text, "question": ""}, ensure_ascii=False)


class TestAiPlannerHybrid(unittest.TestCase):
    """测试 Job 分类 + 规则出图。"""

    def setUp(self) -> None:
        self.registry = build_default_registry()

    def test_llm_zero_hit_summary_job_uses_registry_side_effects(self) -> None:
        """0 命中 + LLM Job=data.summary：出图且 side_effects 来自 registry。"""

        print("\n[TestAiPlannerHybrid] llm summary job")
        query = "xyzzy unmatched formula 000300.SH"
        fake = FakeLLMProvider(
            replies=[
                protocol_reply(query, "data.summary"),
                json.dumps(
                    {"shares": "000300.SH", "confidence": {"shares": "confirmed"}},
                    ensure_ascii=False,
                ),
            ]
        )
        planner = Planner(self.registry, provider=fake, env_facts={})
        plan = planner.build_plan(query, mode="plan")
        step = plan.steps[0]
        print(" intent:", plan.planner_trace.get("intent_job"), plan.planner_trace.get("source"))
        print(" skills:", [item.skill_name for item in plan.steps])
        print(" side_effects:", step.side_effects)
        self.assertEqual(plan.planner_trace.get("intent_job"), "data.summary")
        self.assertEqual(plan.planner_trace.get("source"), "llm")
        names = [item.skill_name for item in plan.steps]
        self.assertEqual(names, ["qt.ai.data.kline"])
        self.assertEqual([item.get("code") for item in step.inputs.get("shares") or []], ["000300.SH"])
        registered = self.registry.get_metadata("qt.ai.data.kline")
        self.assertEqual(step.side_effects, registered.side_effects)
        self.assertFalse(step.side_effects.network)
        catalog = next(text for text in fake.prompts if text.startswith("Official jobs:"))
        self.assertTrue(any(text.startswith("Slot protocol") for text in fake.prompts))
        self.assertIn("data.summary:", catalog)
        self.assertNotIn("qt.ai.backtest.run_builtin:", catalog)

    def test_llm_unknown_job_clarifies_not_skill_menu(self) -> None:
        """未知 Job id → clarify，不得落到 skill 菜单。"""

        print("\n[TestAiPlannerHybrid] unknown job clarify")
        query = "xyzzy unmatched formula 12345"
        fake = FakeLLMProvider(replies=[_clause(query), _llm_job("qt.ai.invented.skill")])
        planner = Planner(self.registry, provider=fake, env_facts={})
        plan = planner.build_plan(query, mode="plan")
        print(" skills:", [s.skill_name for s in plan.steps])
        print(" intent:", plan.planner_trace.get("intent_job"), plan.steps[0].inputs)
        self.assertEqual(plan.steps[0].skill_name, "qt.ai.system.fallback")
        self.assertEqual(plan.steps[0].inputs.get("fallback_action"), "clarify_required")
        self.assertNotEqual(plan.planner_trace.get("intent_job"), "data.summary")

    def test_gold_refill_without_dates_still_clarify(self) -> None:
        """下载缺日期仍 clarify。模型没写题时 pending 为空，missing_info 仍是两端。"""

        print("\n[TestAiPlannerHybrid] refill missing dates")
        query = "download A-share daily data to local datasource"
        fake = FakeLLMProvider(replies=[protocol_reply(query, "data.refill")])
        planner = Planner(self.registry, provider=fake, env_facts={})
        plan = planner.build_plan(query, mode="plan")
        step = plan.steps[0]
        print(" skill:", step.skill_name, "inputs:", step.inputs)
        print(" intent:", plan.planner_trace.get("intent_job"), plan.planner_trace.get("source"))
        print(" prompts:", len(fake.prompts))
        self.assertEqual(plan.planner_trace.get("intent_job"), "data.refill")
        self.assertEqual(plan.planner_trace.get("source"), "llm")
        self.assertEqual(step.skill_name, "qt.ai.system.fallback")
        self.assertEqual(step.inputs.get("fallback_action"), "clarify_required")
        self.assertEqual(step.inputs.get("missing_info"), "start|end")
        pending = [
            str(item.get("name") or "")
            for item in ((plan.assumptions.get("clarification") or {}).get("pending") or [])
            if isinstance(item, dict)
        ]
        print(" pending:", pending)
        self.assertEqual(pending, [])
        self.assertTrue((plan.assumptions.get("clarification") or {}).get("fill_authored"))
        self.assertNotEqual(step.inputs.get("missing_info"), "date_range")
        self.assertTrue(fake.prompts)

    def test_no_provider_p0_skill_sequence_matches_rules(self) -> None:
        """无 Provider 时与规则路径 P0 DAG 技能序列一致。"""

        print("\n[TestAiPlannerHybrid] no provider P0")
        query = "用 macd 在沪深300上跑 2018–2023 回测，给我看年化与最大回撤"
        rule_plan = Planner(self.registry, env_facts={}).build_plan(query, mode="plan")
        hybrid_none = Planner(self.registry, provider=None, env_facts={}).build_plan(query, mode="plan")
        names_rule = [s.skill_name for s in rule_plan.steps]
        names_none = [s.skill_name for s in hybrid_none.steps]
        print(" rule:", names_rule)
        print(" none:", names_none)
        print(" intent:", rule_plan.planner_trace.get("intent_job"), rule_plan.planner_trace.get("source"))
        self.assertEqual(names_none, names_rule)
        self.assertEqual(names_none, ["qt.ai.system.fallback"])
        self.assertEqual(rule_plan.planner_trace.get("intent_job"), "backtest.builtin")
        self.assertEqual(rule_plan.planner_trace.get("source"), "rule")
        self.assertEqual(rule_plan.steps[0].inputs.get("missing_info"), "strategy_id")
        self.assertEqual(hybrid_none.steps[0].inputs.get("missing_info"), "strategy_id")

    def test_screen_paraphrase_mode_d_uses_llm_job(self) -> None:
        """筛股改写句：Mode-D 信 LLM Job，再走同一菜谱。"""

        print("\n[TestAiPlannerHybrid] screen Mode-D llm job")
        query = "请搜索过去半年内所有跌幅>20%，且行业属于公共交通的股票。"
        fake = FakeLLMProvider(replies=[protocol_reply(query, "research.screen")])
        hybrid = Planner(self.registry, provider=fake, env_facts={}).build_plan(query, mode="plan")
        names = [s.skill_name for s in hybrid.steps]
        print(" skills:", names)
        print(" intent:", hybrid.planner_trace.get("intent_job"), hybrid.planner_trace.get("source"))
        print(" universe inputs:", hybrid.steps[0].inputs)
        print(" prompts:", len(fake.prompts))
        self.assertEqual(hybrid.planner_trace.get("intent_job"), "research.screen")
        self.assertEqual(hybrid.planner_trace.get("source"), "llm")
        self.assertEqual(names, ["qt.ai.system.fallback"])
        self.assertEqual(hybrid.steps[0].inputs.get("missing_info"), "industry|threshold")
        self.assertTrue(any(text.startswith("Slot protocol") for text in fake.prompts))
        self.assertNotIn("recipe_slots_from", hybrid.planner_trace)

    def test_zero_hit_hello_clarifies(self) -> None:
        """无匹配寒暄 → clarify，不得 summary。"""

        print("\n[TestAiPlannerHybrid] hello clarify")
        plan = Planner(self.registry, env_facts={}).build_plan("你好吗？", mode="plan")
        print(" skill:", plan.steps[0].skill_name, plan.steps[0].inputs.get("fallback_action"))
        self.assertEqual(plan.steps[0].skill_name, "qt.ai.system.fallback")
        self.assertEqual(plan.steps[0].inputs.get("fallback_action"), "clarify_required")
        self.assertNotEqual(plan.steps[0].skill_name, "qt.ai.data.summary_kline")

    def test_classify_prompt_is_job_catalog(self) -> None:
        """分类 prompt 含 Job 一行定义，不含扁平 skill 菜单。"""

        print("\n[TestAiPlannerHybrid] job catalog prompt")
        query = "xyzzy unmatched formula 12345"
        fake = FakeLLMProvider(replies=[protocol_reply(query, "data.summary")])
        planner = Planner(self.registry, provider=fake, env_facts={})
        plan = planner.build_plan(query, mode="plan")
        prompt = next(text for text in fake.prompts if text.startswith("Official jobs:"))
        print(" prompt excerpt:", prompt[:400])
        print(" plan skill:", plan.steps[0].skill_name)
        self.assertIn("- data.summary:", prompt)
        self.assertIn("- backtest.builtin:", prompt)
        self.assertNotIn("- qt.ai.backtest.run_builtin:", prompt)
        self.assertNotIn("- qt.ai.data.refill_basic_equity_and_index:", prompt)


if __name__ == "__main__":
    unittest.main()
