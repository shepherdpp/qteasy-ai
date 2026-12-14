# coding=utf-8
# ======================================
# File: test_ai_planner_e.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-09-02
# Desc:
# Unittest for Phase E 装配：trace / open / schema
# ======================================

import json
import tempfile
import unittest

from qteasy_ai.app import QteasyAssistant, build_default_registry
from qteasy_ai.memory_store import MemoryStore
from qteasy_ai.planner import Planner
from qteasy_ai.provider import FakeLLMProvider
from tests.parse_protocol import open_parsed, plan_job, protocol_reply
from qteasy_ai.session import SessionStore


class TestAiPlannerE(unittest.TestCase):
    """E.0 装配层：intent_job、open 合法边、schema。"""

    def setUp(self) -> None:
        self.registry = build_default_registry()

    def test_known_job_trace_fields(self) -> None:
        """已知 Job 的 planner_trace 含 intent_job / source / rationale。"""

        print("\n[TestAiPlannerE] trace fields")
        plan = Planner(self.registry, env_facts={}).build_plan("list built-in strategies", mode="plan")
        print(" trace:", plan.planner_trace)
        print(" skills:", [s.skill_name for s in plan.steps])
        self.assertEqual(plan.planner_trace.get("intent_job"), "strategy.meta")
        self.assertEqual(plan.planner_trace.get("source"), "rule")
        self.assertTrue(str(plan.planner_trace.get("rationale") or ""))
        self.assertNotIn("recipe_slots_from", plan.planner_trace)
        self.assertEqual(plan.steps[0].skill_name, "qt.ai.strategy_meta.list")

    def test_open_legal_summary_dag(self) -> None:
        """open 合法低副作用 DAG 放行，不压成官方菜谱。"""

        print("\n[TestAiPlannerE] open legal dag")
        query = "xyzzy unmatched formula 12345 000300.SH"
        fake = FakeLLMProvider(
            replies=[
                json.dumps(
                    {
                        "steps": [
                            {"skill_name": "qt.ai.strategy_meta.list", "inputs": {}},
                            {"skill_name": "qt.ai.data.kline", "inputs": {"shares": "000300.SH"}},
                        ]
                    }
                ),
                json.dumps({"shares": "000300.SH", "confidence": {"shares": "confirmed"}}),
            ]
        )
        plan = Planner(self.registry, provider=fake, env_facts={}).build_plan(
            query,
            mode="plan",
            parsed=open_parsed(query),
        )
        names = [s.skill_name for s in plan.steps]
        print(" skills:", names, "intent:", plan.planner_trace.get("intent_job"))
        print(" prompts:", len(fake.prompts))
        self.assertEqual(plan.planner_trace.get("intent_job"), "open")
        self.assertEqual(names, ["qt.ai.strategy_meta.list", "qt.ai.data.kline"])
        self.assertGreaterEqual(len(fake.prompts), 1)

    def test_open_drops_unknown_input_keys(self) -> None:
        """schema：丢掉未知键。代码写在原句里，shares 才进入可见计划；协议里的 strategy_id 不是用户提到。"""

        print("\n[TestAiPlannerE] drop unknown keys")
        query = "xyzzy unmatched formula 12345 000300.SH"
        fake = FakeLLMProvider(
            replies=[
                json.dumps(
                    {
                        "steps": [
                            {
                                "skill_name": "qt.ai.data.kline",
                                "inputs": {"shares": "000300.SH", "invented_key": 1},
                            }
                        ]
                    }
                ),
                json.dumps({"shares": "000300.SH", "confidence": {"shares": "confirmed"}}),
            ]
        )
        plan = Planner(self.registry, provider=fake, env_facts={}).build_plan(
            query,
            mode="plan",
            parsed=open_parsed(query),
        )
        print(" skills:", [s.skill_name for s in plan.steps])
        print(" inputs:", plan.steps[0].inputs)
        print(" corrections:", plan.planner_trace.get("validator_trace", {}).get("corrections"))
        self.assertEqual(plan.steps[0].skill_name, "qt.ai.data.kline")
        shares = plan.steps[0].inputs.get("shares")
        self.assertEqual([(item.get("code"), item.get("status")) for item in shares], [("000300.SH", "confirmed")])
        self.assertNotIn("invented_key", plan.steps[0].inputs)

    def test_data_read_job_routes(self) -> None:
        """data.read Job 出三入口 skill；原句已写全 industry 与代码，直接是 static 步。"""

        print("\n[TestAiPlannerE] data.read")
        plan = Planner(self.registry, env_facts={}).build_plan(
            "get_static_data industry for 000001.SZ", mode="plan"
        )
        print(" skill:", plan.steps[0].skill_name, plan.steps[0].inputs)
        print(" intent:", plan.planner_trace.get("intent_job"))
        self.assertEqual(plan.planner_trace.get("intent_job"), "data.read")
        self.assertEqual([s.skill_name for s in plan.steps], ["qt.ai.data.static"])
        self.assertEqual(plan.steps[0].inputs.get("names"), "industry")
        self.assertIn("000001.SZ", str(plan.steps[0].inputs.get("shares")))
        self.assertEqual((plan.assumptions or {}).get("intent_flags", {}).get("channel"), "static")

    def test_inverted_dates_clarify(self) -> None:
        """倒置日期区间 → clarify（日期已写入，被判定为倒置），start/end 不进可执行计划。"""

        print("\n[TestAiPlannerE] inverted dates")
        asked = "summary 000300.SH from 20241231 to 20240101"
        plan = plan_job(
            self.registry,
            asked,
            "data.summary",
            replies=[json.dumps(
                {
                    "shares": "000300.SH",
                    "start": "20241231",
                    "end": "20240101",
                    "confidence": {"shares": "confirmed", "start": "confirmed", "end": "confirmed"},
                },
                ensure_ascii=False,
            )],
        )
        print(" skill:", plan.steps[0].skill_name, plan.steps[0].inputs)
        print(" steps:", [s.skill_name for s in plan.steps])
        self.assertEqual([s.skill_name for s in plan.steps], ["qt.ai.system.fallback"])
        self.assertEqual(plan.steps[0].inputs.get("fallback_action"), "clarify_required")
        self.assertEqual(plan.steps[0].inputs.get("reason"), "invalid_date_range")
        self.assertEqual(plan.steps[0].inputs.get("missing_info"), "valid_date_range")
        executable = [s for s in plan.steps if s.skill_name != "qt.ai.system.fallback"]
        self.assertEqual(executable, [])
        for step in plan.steps:
            self.assertNotIn("start", step.inputs)
            self.assertNotIn("end", step.inputs)

    def test_invalid_freq_clarify(self) -> None:
        """协议交出的 freq 文本按现有收值留下，代码同时写入。"""

        print("\n[TestAiPlannerE] invalid freq")
        asked = "summary 000300.SH"
        plan = plan_job(
            self.registry,
            asked,
            "data.summary",
            replies=[json.dumps(
                {
                    "shares": "000300.SH",
                    "freq": "not_a_freq",
                    "confidence": {"shares": "confirmed", "freq": "confirmed"},
                },
                ensure_ascii=False,
            )],
        )
        print(" skill:", plan.steps[0].skill_name, plan.steps[0].inputs)
        accepted = (plan.assumptions or {}).get("accepted_steps") or []
        print(" accepted:", accepted)
        self.assertEqual(plan.steps[0].skill_name, "qt.ai.data.kline")
        self.assertEqual(plan.steps[0].inputs.get("freq"), "not_a_freq")
        self.assertEqual(
            [item.get("code") for item in plan.steps[0].inputs.get("shares") or []],
            ["000300.SH"],
        )
        self.assertEqual(accepted, [])

    def test_mode_r_reference_gold_keeps_channel(self) -> None:
        """Mode-R gold 句 cn_gdp 仍是 reference，不打进 history；句子已写全，直接是 reference 步。"""

        print("\n[TestAiPlannerE] mode-r cn_gdp channel")
        plan = Planner(self.registry, env_facts={}).build_plan(
            "get_reference_data cn_gdp from 20240101 to 20240131",
            mode="plan",
        )
        inputs = plan.steps[0].inputs
        print(" skill:", plan.steps[0].skill_name)
        print(" inputs:", inputs)
        self.assertEqual([s.skill_name for s in plan.steps], ["qt.ai.data.reference"])
        self.assertEqual(inputs.get("names"), "cn_gdp")
        self.assertEqual((plan.assumptions or {}).get("intent_flags", {}).get("channel"), "reference")
        self.assertNotIn("qt.ai.data.history", [s.skill_name for s in plan.steps])

    def test_provider_dtype_channel_persists_on_task(self) -> None:
        """有 Provider 时按 DataType 定 channel，并写入 task.flags，跟进不退回 history。"""

        print("\n[TestAiPlannerE] provider dtype channel")
        cases = (
            ("please fetch cn_gdp from 20240101 to 20240131", "reference", "cn_gdp", "qt.ai.data.reference", "names"),
            ("please fetch industry for 000001.SZ", "static", "industry", "qt.ai.data.static", "names"),
            (
                "please fetch close for 000300.SH from 20240101 to 20240131",
                "history",
                "close",
                "qt.ai.data.history",
                "htype_names",
            ),
        )
        for query, channel, names, skill_name, name_key in cases:
            fill = {
                "please fetch cn_gdp from 20240101 to 20240131": {
                    "names": "cn_gdp",
                    "start": "20240101",
                    "end": "20240131",
                    "confidence": {"names": "confirmed", "start": "confirmed", "end": "confirmed"},
                },
                "please fetch industry for 000001.SZ": {
                    "names": "industry",
                    "shares": "000001.SZ",
                    "confidence": {"names": "confirmed", "shares": "confirmed"},
                },
                "please fetch close for 000300.SH from 20240101 to 20240131": {
                    "htype_names": "close",
                    "shares": "000300.SH",
                    "start": "20240101",
                    "end": "20240131",
                    "confidence": {
                        "htype_names": "confirmed",
                        "shares": "confirmed",
                        "start": "confirmed",
                        "end": "confirmed",
                    },
                },
            }[query]
            fake = FakeLLMProvider(
                replies=[
                    protocol_reply(query, "data.read"),
                    json.dumps(fill, ensure_ascii=False),
                ]
            )
            plan = Planner(self.registry, provider=fake, env_facts={}).build_plan(query, mode="plan")
            inputs = plan.steps[0].inputs
            print(" query:", query)
            print(" inputs:", inputs)
            self.assertEqual(plan.steps[0].skill_name, skill_name)
            self.assertEqual(plan.planner_trace.get("intent_job"), "data.read")
            self.assertEqual((plan.assumptions or {}).get("intent_flags", {}).get("channel"), channel)
            self.assertEqual(inputs.get(name_key), names)
            self.assertNotIn("get_reference_data", query)
            self.assertNotIn("get_static_data", query)
            self.assertNotIn("get_history_data", query)

        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(base_dir=temp_dir)
            asked = "please fetch cn_gdp from 20240101 to 20240131"
            gdp = json.dumps(
                {
                    "names": "cn_gdp",
                    "start": "20240101",
                    "end": "20240131",
                    "confidence": {"names": "confirmed", "start": "confirmed", "end": "confirmed"},
                },
                ensure_ascii=False,
            )
            fake = FakeLLMProvider(
                replies=[
                    protocol_reply(asked, "data.read"),
                    gdp,
                    protocol_reply(asked, "data.read"),
                    gdp,
                ]
            )
            assistant = QteasyAssistant(
                memory_store=store,
                registry=self.registry,
                provider=fake,
            )
            sid = "s-gdp"
            first = assistant.plan(asked, response_style="raw", session_id=sid)
            read = [s for s in first["plan"]["steps"] if s["skill_name"] == "qt.ai.data.reference"]
            state = SessionStore(store).load(sid)
            print(" first inputs:", read[0]["inputs"] if read else None)
            print(" task flags:", state.task.flags if state.task else None)
            self.assertTrue(read)
            self.assertEqual(read[0]["inputs"].get("names"), "cn_gdp")
            self.assertEqual(state.task.flags.get("channel"), "reference")

            second = assistant.plan(
                "",
                response_style="raw",
                session_id=sid,
                patches={"end": "20240630"},
            )
            read2 = [s for s in second["plan"]["steps"] if s["skill_name"] == "qt.ai.data.reference"]
            print(" second inputs:", read2[0]["inputs"] if read2 else None)
            print(" second source:", second["plan"]["planner_trace"].get("source"))
            self.assertEqual(second["plan"]["planner_trace"].get("source"), "session")
            self.assertTrue(read2)
            self.assertEqual(read2[0]["inputs"].get("names"), "cn_gdp")
            self.assertNotIn("qt.ai.data.history", [s["skill_name"] for s in second["plan"]["steps"]])


if __name__ == "__main__":
    unittest.main()
