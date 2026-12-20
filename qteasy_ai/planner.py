# coding=utf-8
# ======================================
# File: planner.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-04-15
# Desc:
# qteasy AI 外壳规划层，负责将用户
# 请求转换为结构化 ToolPlan。
# ======================================

"""自然语言到 ToolPlan 的 Hybrid 实现（方案 H′）。

三段式链路：

1. `build_candidate_plan()`：IntentEngine 只出 Job ID，再由 recipes 出图（open 走合法边）；
2. `validate_plan()`：对照 inputs_schema 丢未知键、同步 side_effects；env_facts / 日期门禁共用；
3. `finalize_plan()`：附加 `planner_trace`（含 `intent_job` / `source` / `rationale`）。
"""

from __future__ import annotations

import datetime
import json
import re
import unicodedata
from copy import deepcopy
from typing import Any, Dict, List, Optional, Tuple

from .contracts import SkillSideEffects, ToolPlan, ToolStep, new_plan_id
from .identity import prefix_system_prompt
from .intent_engine import IntentEngine, IntentDecision
from .parse_turn import (
    constitution_package,
    decide,
    load_material,
    parse_utterance,
    present_intent_card,
    present_recover_card,
    public_record,
)
from .intents.recipes import _compose_screen, _diagnosis_steps, compose_recipe, env_ready_steps
from .provider import BaseLLMProvider
from .registry import SkillRegistry
from .runtime import SkillRuntime
from .slot_decl import (
    clarification_prompt,
    finalize_clarification_for_emit,
)
from .slot_graph import (
    ClauseSplit,
    apply_slot_layer,
    contract_digest_lines,
    is_user_slot_spec,
    date_pending_rows,
    overlay_kept_inputs,
    polish_clarification,
    question_label,
    revision_target,
    split_task_and_question,
    strategy_id_options,
)
from .wire import align_steps, choice_card

def _open_failed(steps: Optional[List[Any]], reason: str) -> bool:
    """开放图没有步骤、带了原因，或退成了说明步。接线选择卡不是失败。"""

    if not steps or str(reason or "").strip():
        return True
    for step in steps:
        if getattr(step, "skill_name", "") != "qt.ai.system.fallback":
            continue
        if str((getattr(step, "inputs", None) or {}).get("reason") or "") == "wire_choice":
            return False
        return True
    return False


_FETCH_CHANNEL = {
    "qt.ai.data.history": "history",
    "qt.ai.data.reference": "reference",
    "qt.ai.data.static": "static",
}


class RuleValidator:
    """Planner 规则校验器。"""

    def __init__(self, registry: SkillRegistry) -> None:
        self.registry = registry

    def validate(self, candidate_plan: ToolPlan) -> Tuple[ToolPlan, Dict[str, Any]]:
        """校验并返回修订后的计划。"""

        corrected = deepcopy(candidate_plan)
        available_skills = {item.name for item in self.registry.list_skills()}
        trace: Dict[str, Any] = {
            "validator": "rule_validator_v2",
            "corrections": [],
            "downgrade_reason": "",
        }
        corrected_steps: List[ToolStep] = []
        for step in corrected.steps:
            if step.skill_name not in available_skills:
                trace["downgrade_reason"] = f"Skill not found: {step.skill_name}"
                continue
            meta = self.registry.get_metadata(step.skill_name)
            schema = meta.inputs_schema if isinstance(meta.inputs_schema, dict) else {}
            known_keys = set(schema.keys())
            if known_keys:
                dropped = [key for key in list(step.inputs.keys()) if key not in known_keys]
                for key in dropped:
                    step.inputs.pop(key, None)
                if dropped:
                    trace["corrections"].append(
                        {
                            "step_id": step.step_id,
                            "field": "inputs",
                            "reason": "drop_unknown_keys",
                            "dropped": dropped,
                        }
                    )
            if step.side_effects != meta.side_effects:
                step.side_effects = meta.side_effects
                trace["corrections"].append(
                    {
                        "step_id": step.step_id,
                        "field": "side_effects",
                        "reason": "sync_from_registry_metadata",
                    }
                )
            if step.on_fail not in {"stop", "continue", "retry"}:
                trace["corrections"].append(
                    {
                        "step_id": step.step_id,
                        "field": "on_fail",
                        "from": step.on_fail,
                        "to": "stop",
                    }
                )
                step.on_fail = "stop"
            if step.on_fail != "retry" and step.retry_limit > 0:
                trace["corrections"].append(
                    {
                        "step_id": step.step_id,
                        "field": "retry_limit",
                        "from": step.retry_limit,
                        "to": 0,
                    }
                )
                step.retry_limit = 0
            corrected_steps.append(step)
        if not corrected_steps and corrected.mode == "plan":
            trace["downgrade_reason"] = trace["downgrade_reason"] or "No valid step after validation."
        corrected.steps = corrected_steps
        return corrected, trace


def _seed_clarify_history(task: Any, card_text: Any, card_items: Any) -> None:
    """历史还是空的、这次又带了卡片回答时，补一条与应用相同形状的历史。

    规划器没有上一张卡的题干，``prompt`` 和 ``options`` 留空。
    历史里已经有条目时不补。解释者只读这份历史。
    """

    if task is None:
        return
    existing = [item for item in (getattr(task, "clarify_history", None) or []) if isinstance(item, dict)]
    if existing:
        return
    answers: Dict[str, Any] = {}
    if isinstance(card_text, dict):
        answers.update(card_text)
    if isinstance(card_items, dict):
        answers.update(card_items)
    slots: List[Dict[str, Any]] = []
    for name, answer in answers.items():
        key = str(name or "")
        if not key or answer in (None, "", []):
            continue
        slots.append({"name": key, "prompt": "", "options": [], "answer": answer})
    if slots:
        task.clarify_history = [{"slots": slots}]


class Planner:
    """规则 + env_facts 门禁的计划生成器（B0）。

    Parameters
    ----------
    registry : SkillRegistry
        技能注册中心，用于读取技能元数据（尤其是 side_effects）。
    provider : BaseLLMProvider, optional
        模型提供方抽象。B0 仅记录是否启用，不参与候选计划生成。
    env_facts : dict, optional
        本机环境事实（凭证/表状态）；用于门禁前置检查。
    """

    # 门禁关注的核心行情表：仅当 env_facts 已记录且 exists=False 时前置 overview。
    _CORE_MARKET_TABLES = ("stock_daily", "index_daily")

    def __init__(
        self,
        registry: SkillRegistry,
        provider: Optional[BaseLLMProvider] = None,
        env_facts: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.registry = registry
        self.provider = provider
        self.env_facts: Dict[str, Any] = dict(env_facts or {})
        self.validator = RuleValidator(registry)
        self.intent_engine = IntentEngine(provider=provider)
        self.identity_dir = None
        self._strategy_alias_map: Optional[Dict[str, str]] = None
        self._skill_runtime = SkillRuntime()
        self._classify_protocol = ""
        self._fill_outputs: List[str] = []
        self._validation_rejects: List[str] = []

    def build_plan(
        self,
        user_query: str,
        *,
        mode: str = "plan",
        session: Any = None,
        skip_classify: bool = False,
        profile: Optional[Dict[str, Any]] = None,
        forced_job: str = "",
        resume_steps: Optional[List[Dict[str, Any]]] = None,
        card_text: Optional[Dict[str, str]] = None,
        card_items: Optional[Dict[str, Any]] = None,
        revision_query: str = "",
        kept_steps: Optional[List[Dict[str, Any]]] = None,
        clause_split: Optional[ClauseSplit] = None,
        debug: bool = False,
        parsed: Optional[Dict[str, Any]] = None,
    ) -> ToolPlan:
        """Hybrid 三段式入口，生成最终可执行计划。

        Parameters
        ----------
        user_query : str
            本轮自然语言。
        mode : {'plan', 'ask'}
            计划或空步 Ask。
        session : ConversationState, optional
            多轮状态；补槽时 ``skip_classify=True``。
        skip_classify : bool, default False
            为 True 时用 session.task.job 重出同一 Job 的 R。
        profile : dict, optional
            用户 profile，用于选填默认值。
        forced_job : str, optional
            ``open`` 时跳过分类，仍组合法边短图。
        card_text : dict, optional
            这张卡上尚未确认的槽，槽名对原文。只交给填槽，不换掉构图用的任务原句。
        card_items : dict, optional
            这张卡上的持仓项列表。解释前不标成已确认。
        clause_split : ClauseSplit, optional
            调用方已经拆过的办事和提问。传入后不再向模型要一次。

        Returns
        -------
        ToolPlan
            已附带 `planner_trace` 的可执行计划对象。
        """

        candidate = self.build_candidate_plan(
            user_query,
            mode=mode,
            session=session,
            skip_classify=skip_classify,
            profile=profile,
            forced_job=forced_job,
            resume_steps=resume_steps,
            card_text=card_text,
            card_items=card_items,
            revision_query=revision_query,
            kept_steps=kept_steps,
            clause_split=clause_split,
            debug=debug,
            parsed=parsed,
        )
        validated, trace = self.validate_plan(candidate)
        return self.finalize_plan(candidate, validated, trace)

    def build_candidate_plan(
        self,
        user_query: str,
        *,
        mode: str = "plan",
        session: Any = None,
        skip_classify: bool = False,
        profile: Optional[Dict[str, Any]] = None,
        forced_job: str = "",
        resume_steps: Optional[List[Dict[str, Any]]] = None,
        card_text: Optional[Dict[str, str]] = None,
        card_items: Optional[Dict[str, Any]] = None,
        revision_query: str = "",
        kept_steps: Optional[List[Dict[str, Any]]] = None,
        clause_split: Optional[ClauseSplit] = None,
        debug: bool = False,
        parsed: Optional[Dict[str, Any]] = None,
    ) -> ToolPlan:
        """生成候选计划。

        Parameters
        ----------
        user_query : str
            用户自然语言请求。
        mode : {'plan', 'ask'}
            Ask 模式下不执行技能，仅返回空步骤计划；
            Plan 模式下按规则推断技能与输入参数。

        Returns
        -------
        ToolPlan
            候选计划。
        """

        self._classify_protocol = ""
        self._fill_debug = False
        self._fill_task = None
        self._fill_record = None
        self._fill_debug_entry = None
        self._fill_outline = ""
        self._revision_query = ""
        if mode == "ask":
            steps = []
            assumptions: Dict[str, Any] = {"mode": "ask", "no_skill_execution": True}
            return ToolPlan(
                plan_id=new_plan_id(),
                user_query=user_query,
                steps=steps,
                assumptions=assumptions,
                execution_mode="dry_run",
                mode="ask",
            )

        query = user_query.strip()
        q_lower = query.lower()
        self._card_text = dict(card_text or {})
        self._market_overrides = self._prior_commit_values(session)
        self._diagnosis_statistic = ""
        self.intent_engine.provider = self.provider
        task = getattr(session, "task", None) if session is not None else None
        self._fill_debug = bool(debug)
        self._fill_task = task
        self._fill_record = {"status": "passed", "slots": [], "questions": [], "answers": []}
        self._revision_query = str(revision_query or "").strip()
        origin_text = str(getattr(task, "user_query", "") or "") if task is not None else ""
        if not origin_text:
            origin_text = query
        skip = bool(skip_classify and task is not None and str(getattr(task, "job", "") or ""))
        forced = str(forced_job or "").strip()
        resumed = [row for row in (resume_steps or []) if isinstance(row, dict) and row.get("skill_name")]
        revision = str(revision_query or "").strip()
        kept_rows = [row for row in (kept_steps or []) if isinstance(row, dict)]
        if parsed is not None or (
            not skip
            and not revision
            and forced != "open"
            and not resumed
            and not card_text
        ):
            if parsed is None:
                parsed = self._parse_unrouted(query, session, debug=debug)
            return self._plan_from_parsed(
                user_query,
                parsed,
                session=session,
                kept_steps=kept_rows,
                debug=debug,
            )
        self._revision_skip_shares = False
        revision_open = False
        replaced_rows: Optional[List[Dict[str, Any]]] = None
        fill_kept: Optional[List[Dict[str, Any]]] = None
        carry_rows: Optional[List[Dict[str, Any]]] = None

        def _rows_to_steps(rows: List[Dict[str, Any]]) -> List[ToolStep]:
            return [
                self._make_step(
                    step_id=str(row.get("step_id") or f"step_{idx}"),
                    skill_name=str(row.get("skill_name") or ""),
                    inputs=dict(row.get("inputs") or {}) if isinstance(row.get("inputs"), dict) else {},
                    depends_on=[str(item) for item in (row.get("depends_on") or [])],
                )
                for idx, row in enumerate(rows, start=1)
                if row.get("skill_name")
            ]

        clause = clause_split
        use_clause = (
            card_text is None
            and not resumed
            and forced != "open"
            and (bool(revision) or not skip)
        )
        if not use_clause:
            clause = None
        elif clause is None:
            clause = split_task_and_question(
                revision or query,
                self.provider,
                identity_dir=getattr(self, "identity_dir", None),
            )
        pending_question = ""
        hold_kept = False
        split_source = (revision or user_query).strip()
        if (
            clause is not None
            and clause.status == "marked"
            and clause.task
            and origin_text == split_source
        ):
            origin_text = clause.task
        if task is not None and not str(getattr(task, "fill_source", "") or ""):
            task.fill_source = str(origin_text or "")
        _seed_clarify_history(task, card_text, card_items)

        if revision and task is not None and str(getattr(task, "job", "") or ""):
            current_job = str(task.job or "")
            flags = dict(task.flags or {})
            task_text = revision
            if clause is not None and (clause.status != "marked" or not clause.task):
                hold_kept = True
                if clause.status == "marked" and clause.question:
                    pending_question = clause.question
                decision = IntentDecision(
                    job=current_job,
                    flags=flags,
                    source="session",
                    rationale="revise_plan",
                )
                candidate_source = "session"
                downgrade_reason = ""
                steps = _rows_to_steps(kept_rows)
                query = ""
                q_lower = ""
            else:
                if clause is not None and clause.status == "marked" and clause.task:
                    task_text = clause.task
                    if clause.question:
                        pending_question = clause.question
                classified = self.intent_engine.classify(task_text)
                target = revision_target(current_job, task_text, str(classified.job or ""))
                candidate_source = "session"
                downgrade_reason = ""
            if not hold_kept and target:
                replaced_rows = [dict(row) for row in kept_rows]
                decision = IntentDecision(
                    job=target,
                    flags=flags,
                    source="session",
                    rationale="revision_target",
                )
                overrides = dict(self._market_overrides or {})
                overrides.pop("shares", None)
                self._market_overrides = overrides
                self._revision_skip_shares = True
                query = task_text
                q_lower = query.lower()
                steps = compose_recipe(self, decision, query)
                carry_rows = kept_rows
            elif not hold_kept:
                from .intents import IntentCatalog

                decision = IntentDecision(
                    job=current_job,
                    flags=flags,
                    source="session",
                    rationale="revise_plan",
                )
                if IntentCatalog().job_workflow(current_job) == "open":
                    revision_open = True
                    steps = _rows_to_steps(kept_rows)
                    query = task_text
                    q_lower = query.lower()
                    fill_kept = kept_rows
                else:
                    compose_query = origin_text or task_text
                    steps = compose_recipe(self, decision, compose_query)
                    overlay_kept_inputs(steps, kept_rows)
                    from .slot_graph import _clear_open_prewrite

                    projected = []
                    seen_names = set()
                    for step in steps:
                        for key, value in (step.inputs or {}).items():
                            if key in seen_names:
                                continue
                            seen_names.add(key)
                            projected.append({"name": key, "filled": True, "value": value})
                    _clear_open_prewrite(
                        steps,
                        projected,
                        self._prior_commit_values(session),
                        kept_steps=kept_rows,
                    )
                    query = task_text
                    q_lower = query.lower()
                    fill_kept = kept_rows
        elif resumed:
            decision = IntentDecision(
                job="open",
                flags={},
                source="session",
                rationale="resume_candidate",
            )
            candidate_source = "session"
            downgrade_reason = ""
            steps = _rows_to_steps(resumed)
            q_lower = query.lower()
        elif forced == "open":
            skip = False
            decision = IntentDecision(
                job="open",
                flags={},
                source="user",
                rationale="unresolved_compose_open",
            )
            candidate_source = "user"
            downgrade_reason = ""
            steps = compose_recipe(self, decision, query)
        elif skip:
            self._fill_outline = str(getattr(task, "fill_outline", "") or "")
            decision = IntentDecision(
                job=str(task.job or "clarify"),
                flags=dict(task.flags or {}),
                source="session",
                rationale="session_followup",
            )
            query = origin_text
            q_lower = query.lower()
            candidate_source = "session"
            downgrade_reason = ""
            steps = compose_recipe(self, decision, query)
            if kept_rows:
                overlay_kept_inputs(steps, kept_rows)
                fill_kept = kept_rows
        else:
            if clause is not None and (clause.status != "marked" or not clause.task):
                decision = IntentDecision(
                    job="clarify",
                    source="rule",
                    rationale="unmatched",
                    llm_called=False,
                )
                query = ""
                q_lower = ""
                if clause.status == "marked" and clause.question:
                    pending_question = clause.question
            else:
                if clause is not None and clause.status == "marked" and clause.task:
                    query = clause.task
                    q_lower = query.lower()
                    if clause.question:
                        pending_question = clause.question
                decision = self.intent_engine.classify(query)
            candidate_source = decision.source
            downgrade_reason = ""
            steps = compose_recipe(self, decision, query)
        if not hold_kept and decision.job == "open" and not skip and not resumed and not revision_open:
            open_steps, open_reason = self._compose_open_dag(query)
            if open_steps is None:
                downgrade_reason = open_reason
                decision = IntentDecision(
                    job="clarify",
                    source="rule",
                    rationale=open_reason or "open_illegal_or_unparsed",
                    llm_called=True,
                )
                steps = compose_recipe(self, decision, query)
            else:
                steps = open_steps
        if hold_kept:
            gate_extras: Dict[str, Any] = {}
        else:
            fill_source = str(getattr(task, "fill_source", "") or "") if task is not None else ""
            steps, gate_extras = self._apply_post_candidate_gates(
                steps,
                query=query,
                fill_source=fill_source,
                candidate_source=candidate_source,
                job=decision.job,
                session=session,
                card_text=card_text,
                card_items=card_items,
                kept_steps=fill_kept,
                carry_steps=carry_rows,
            )
        assumptions = {
            "planner": "hybrid_intent_h_prime",
            "provider_enabled": self.provider is not None,
            "env_facts_used": bool(self.env_facts),
            "candidate_source": candidate_source,
            "downgrade_reason": downgrade_reason,
            "intent_job": decision.job,
            "intent_source": decision.source,
            "intent_rationale": decision.rationale,
        }
        if pending_question:
            assumptions["questions"] = [pending_question]
        if replaced_rows is not None:
            assumptions["replaced_steps"] = replaced_rows
        assumptions.update(gate_extras)
        for step in steps:
            if step.skill_name == "qt.ai.data.refill_basic_equity_and_index" and not step.inputs.get("symbols"):
                assumptions["refill_universe"] = "all symbols for those tables (high cost)"
            if step.skill_name == "qt.ai.optimize.run_builtin":
                assumptions["opti_method"] = step.inputs.get("opti_method", "montecarlo")
                assumptions["opti_sample_count"] = step.inputs.get("opti_sample_count", 32)
            if step.skill_name == "qt.ai.research.screen_stocks":
                assumptions["screen_end"] = "latest trading day in local datasource"
        steps = self._overlay_session_slots(
            steps,
            session,
            card_text=card_text,
            skip_names={"shares"} if self._revision_skip_shares else None,
        )
        slot_defaults = dict(assumptions.get("slot_defaults") or {})
        if slot_defaults:
            assumptions["slot_defaults"] = slot_defaults
        input_sources: Dict[str, str] = {}
        for step in steps:
            if step.skill_name != "qt.ai.optimize.run_builtin":
                continue
            input_sources["opti_method"] = "ai_default"
            input_sources["opti_sample_count"] = "ai_default"
            if step.inputs.get("invest_start") or step.inputs.get("start"):
                input_sources.setdefault("invest_start", "user")
            else:
                input_sources["invest_start"] = "kernel"
            if step.inputs.get("invest_end") or step.inputs.get("end"):
                input_sources.setdefault("invest_end", "user")
            else:
                input_sources["invest_end"] = "kernel"
        if input_sources:
            assumptions["input_sources"] = input_sources
        missing = self._required_missing(
            decision.job,
            steps,
            session,
            accepted_steps=assumptions.get("accepted_steps") or [],
        )
        if missing:
            shown = user_query
            if clause is not None and clause.status == "marked" and clause.task:
                shown = query or user_query
            existing = assumptions.get("clarification")
            if isinstance(existing, dict) and existing.get("fill_authored"):
                assumptions["clarification"] = finalize_clarification_for_emit(existing)
            else:
                assumptions["clarification"] = finalize_clarification_for_emit(
                    self._factor_ic_clarification(
                        self._session_clarification(shown, missing),
                        steps,
                    )
                )
            assumptions["session_missing"] = missing
        elif isinstance(assumptions.get("clarification"), dict):
            assumptions["clarification"] = finalize_clarification_for_emit(assumptions["clarification"])
        assumptions["intent_job"] = decision.job
        self._attach_open_resume(assumptions)
        clar = assumptions.get("clarification")
        if (
            self.provider is not None
            and isinstance(clar, dict)
            and not clar.get("fill_authored")
            and not clar.get("intent_authored")
            and not clar.get("recover_authored")
        ):
            assumptions["clarification"] = polish_clarification(
                self.provider,
                clar,
                origin_text,
            )
        intent_flags = dict(decision.flags or {})
        for step in steps:
            mapped = _FETCH_CHANNEL.get(step.skill_name)
            if mapped:
                intent_flags["channel"] = mapped
            elif step.skill_name == "qt.ai.data.read":
                channel = str((step.inputs or {}).get("channel") or "").strip()
                if channel:
                    intent_flags["channel"] = channel
        if intent_flags:
            assumptions["intent_flags"] = intent_flags
        self._market_overrides = None
        self._diagnosis_statistic = ""
        self._classify_protocol = str(getattr(decision, "protocol", "") or "")
        return ToolPlan(
            plan_id=new_plan_id(),
            user_query=user_query,
            steps=steps,
            assumptions=assumptions,
            execution_mode="dry_run",
            mode="plan",
        )

    def outline_from(self, messages: Any) -> Tuple[str, List[Any]]:
        """当前这句之前的提纲，和取材料用的同一份索引。"""

        from . import ask_engine
        from .knowledge_base import KnowledgeBase

        cards = ask_engine.build_ask_history_index(list(messages or []), KnowledgeBase())
        outline = ask_engine.render_session_outline(cards, fidelity="context")
        return outline, cards

    def parse_fetched(
        self,
        utterance: str,
        outline: str,
        cards: List[Any],
        session: Any,
        *,
        debug: bool,
        prior_fetched: str = "",
        card_replies: str = "",
    ) -> Dict[str, Any]:
        """一次协议。模型写了 fetch 时再解析一次，第二次的 fetch 丢掉。

        已经取回过材料时，直接放进 Fetched，并忽略这次结果里新的 fetch。
        """

        engine = self.intent_engine
        engine.provider = self.provider
        identity = getattr(self, "identity_dir", None)
        replies = str(card_replies or "")
        held = str(prior_fetched or "").strip()
        entries: List[Dict[str, Any]] = []
        if held:
            current = parse_utterance(
                engine,
                utterance,
                outline=outline,
                fetched=held,
                identity_dir=identity,
                card_replies=replies,
            )
            if debug and isinstance(current.get("debug_entry"), dict):
                entries.append(dict(current["debug_entry"]))
            current["fetch"] = ""
            current["fetched_material"] = held
            current.pop("debug_entry", None)
            current["outline"] = str(outline or "")
            if debug and entries:
                current["debug_entries"] = entries
            return current
        current = parse_utterance(
            engine,
            utterance,
            outline=outline,
            fetched="",
            identity_dir=identity,
            card_replies=replies,
        )
        if debug and isinstance(current.get("debug_entry"), dict):
            entries.append(dict(current["debug_entry"]))
        fetch = str(current.get("fetch") or "")
        if engine.provider is not None and fetch:
            material = load_material(fetch, cards, session, getattr(self, "memory_store", None))
            current = parse_utterance(
                engine,
                utterance,
                outline=outline,
                fetched=material,
                identity_dir=identity,
                card_replies=replies,
            )
            if debug and isinstance(current.get("debug_entry"), dict):
                entries.append(dict(current["debug_entry"]))
            current["fetch"] = ""
            current["fetched_material"] = material
        current.pop("debug_entry", None)
        current["outline"] = str(outline or "")
        if debug and entries:
            current["debug_entries"] = entries
        return current

    def hint_for_constitution(self, query: str, decision: Any) -> str:
        """宪法拦住时用户看见的说明。不改计划，也不结束任务。

        Parameters
        ----------
        query : str
            用来生成说明的文本。空白框回复用这段回复。
        decision : IntentDecision
            ``_constitution`` 的结果。

        Returns
        -------
        str
            与宪法停止相同的 hint。没有步骤时为空串。
        """

        steps = compose_recipe(self, decision, str(query or ""))
        if not steps:
            return ""
        return str((steps[0].inputs or {}).get("hint") or "")

    def _parse_unrouted(self, query: str, session: Any, *, debug: bool) -> Dict[str, Any]:
        """没有装配层代传整包时，先宪法，再提纲，再解析。"""

        engine = self.intent_engine
        engine.provider = self.provider
        raw = str(query or "").strip()
        blocked = engine._constitution(raw, raw.lower())
        if blocked is not None:
            package = constitution_package(raw, blocked)
            if not debug:
                package.pop("debug_entries", None)
            return package
        messages: List[Any] = []
        if session is not None:
            messages = [dict(item) for item in (getattr(session, "messages", None) or []) if isinstance(item, dict)]
            if messages and str(messages[-1].get("text") or "") == raw and messages[-1].get("kind") == "user_text":
                messages = messages[:-1]
        outline, cards = self.outline_from(messages)
        return self.parse_fetched(raw, outline, cards, session, debug=debug)

    def _keep_fill_outline(self, package: Dict[str, Any], task: Any) -> None:
        """整包有提纲就写到已经就位的任务上。没有这个键就读任务上已有的。

        Parameters
        ----------
        package : dict
            这一次解析整包。点选和宪法包没有 ``outline``。
        task : Task or None
            这一次要保存的任务。还没有任务时不写。
        """

        if "outline" in package:
            text = str(package.get("outline") or "")
            if task is not None:
                task.fill_outline = text
            self._fill_outline = text
            return
        if task is not None:
            self._fill_outline = str(getattr(task, "fill_outline", "") or "")

    def _plan_from_parsed(
        self,
        user_query: str,
        package: Dict[str, Any],
        *,
        session: Any,
        kept_steps: Optional[List[Dict[str, Any]]],
        debug: bool,
    ) -> ToolPlan:
        """确认后的整包才改图、填槽。未确认、放弃和宪法都不进填槽。"""

        package = dict(package or {})
        task = getattr(session, "task", None) if session is not None else None
        old_job = str(getattr(task, "job", "") or "") if task is not None else ""
        existing_id = str(getattr(task, "plan_id", "") or "") if task is not None else ""
        action = decide(package, session)
        confirmed = str(package.get("confirmed") or "")
        unmatched_run = (
            action == "intent"
            and str(package.get("relation") or "") == "run"
            and confirmed in {"direct", "candidate", "open_intent", "recovery"}
        )
        if action == "fresh" and session is not None:
            if task is not None and str(getattr(task, "status", "") or "") in {"clarifying", "ready"}:
                session.cancel_task()
            session.start_task(query=str(package.get("task") or user_query))
            task = session.task
            plan_id = new_plan_id()
        elif action == "keep":
            plan_id = existing_id or new_plan_id()
        elif action == "execute":
            plan_id = existing_id
        else:
            if (
                action == "intent"
                and session is not None
                and session.task is None
                and not unmatched_run
            ):
                session.start_task(query=user_query)
            if action == "abandon" and session is not None and task is not None and str(getattr(task, "status", "") or "") in {"clarifying", "ready"}:
                session.cancel_task()
            task = getattr(session, "task", None) if session is not None else None
            plan_id = existing_id if unmatched_run else (existing_id or new_plan_id())
        self._keep_fill_outline(package, task)
        material = str(package.get("fetched_material") or "").strip()
        if task is not None and material:
            task.intent_fetched = material
        self._fill_task = task
        self._parse_debug_entries = list(package.get("debug_entries") or []) if debug else None
        if not self._parse_debug_entries:
            self._parse_debug_entries = None
        if action == "constitution":
            decision = IntentDecision(
                job=str(package.get("job") or "clarify"),
                flags=dict(package.get("flags") or {}),
                source="rule",
                rationale=str(package.get("constitution") or ""),
            )
            steps = compose_recipe(self, decision, user_query)
            hint = str((steps[0].inputs or {}).get("hint") or "") if steps else ""
            package["constitution_hint"] = hint
            self._fill_record = None
            return self._emit_parsed(
                user_query,
                package,
                steps=steps,
                decision=decision,
                plan_id=plan_id,
                assumptions={},
            )
        if action == "abandon":
            self._fill_record = None
            return self._emit_parsed(
                user_query,
                package,
                steps=[],
                decision=IntentDecision(job="clarify", source="rule", rationale="abandon_plan"),
                plan_id=plan_id,
                assumptions={"abandoned": True},
            )
        if action == "intent":
            package["card"] = "intent"
            card = present_intent_card(package)
            self._fill_record = None
            return self._emit_parsed(
                user_query,
                package,
                steps=[
                    self._make_step(
                        step_id="step_1",
                        skill_name="qt.ai.system.fallback",
                        inputs=self._fallback_step_inputs(
                            query=user_query,
                            action="clarify_required",
                            reason="intent_unconfirmed",
                            hint=str(card.get("confirm_prompt") or ""),
                            missing_info="intent",
                            next_step="Choose a job, confirm the open sentence, or rephrase.",
                        ),
                    )
                ],
                decision=IntentDecision(job="", source=str(package.get("source") or "rule"), rationale="intent_unconfirmed"),
                plan_id=plan_id,
                assumptions={"clarification": card},
            )
        if action == "execute":
            self._fill_record = None
            return self._emit_parsed(
                user_query,
                package,
                steps=[],
                decision=IntentDecision(
                    job=str(package.get("job") or ""),
                    flags=dict(package.get("flags") or {}),
                    source=str(package.get("source") or "rule"),
                    rationale="run_matched",
                ),
                plan_id=plan_id,
                assumptions={"execute_existing": plan_id},
            )
        job = str(package.get("job") or "")
        fill_text = str(package.get("task") or "").strip() or str(package.get("open_intent") or "").strip() or user_query
        if task is not None:
            task.fill_source = fill_text
        if action == "keep":
            origin = str(getattr(task, "user_query", "") or "").strip() or fill_text
            revision = str(user_query or "").strip()
            self._revision_query = revision if revision and revision != origin else ""
            fill_text = origin
            if task is not None:
                task.fill_source = origin
        kept = [row for row in (kept_steps or []) if isinstance(row, dict)]
        if not kept and task is not None:
            pending = task.pending_clarification if isinstance(task.pending_clarification, dict) else {}
            snapshot = pending.get("accepted_steps")
            if isinstance(snapshot, list):
                kept = [row for row in snapshot if isinstance(row, dict)]
        if job == "open" or str(package.get("confirmed") or "") == "open_intent":
            open_text = str(package.get("open_intent") or "").strip() or fill_text
            if self.provider is None:
                return self._recover_from_open(user_query, package, plan_id, "open_requires_provider")
            open_steps, open_reason = self._compose_open_dag(open_text)
            if _open_failed(open_steps, open_reason):
                reason = str(open_reason or "").strip() or "open_unparsed"
                return self._recover_from_open(user_query, package, plan_id, reason)
            package["open_note"] = "Open plan composed."
            decision = IntentDecision(
                job="open",
                flags=dict(package.get("flags") or {}),
                source=str(package.get("source") or "llm"),
                rationale="open_intent",
            )
            steps = open_steps or []
            replaced = None
            fill_kept = None
            carry = None
            compose_query = open_text
        else:
            decision = IntentDecision(
                job=job or "clarify",
                flags=dict(package.get("flags") or {}),
                source=str(package.get("source") or "rule"),
                rationale="parse_utterance",
            )
            compose_query = fill_text
            steps = compose_recipe(self, decision, compose_query)
            replaced = None
            fill_kept = None
            carry = None
            if action == "keep" and job and job == old_job:
                overlay_kept_inputs(steps, kept)
                fill_kept = kept
            elif action == "keep" and job and old_job and job != old_job:
                replaced = [dict(row) for row in kept]
                carry = kept
        package["executable"] = True
        if task is not None and plan_id:
            task.plan_id = str(plan_id)
        steps, gate_extras = self._apply_post_candidate_gates(
            steps,
            query=compose_query,
            fill_source=fill_text,
            candidate_source=decision.source,
            job=decision.job,
            session=session,
            kept_steps=fill_kept,
            carry_steps=carry,
        )
        assumptions: Dict[str, Any] = dict(gate_extras or {})
        if replaced is not None:
            assumptions["replaced_steps"] = replaced
        missing = self._required_missing(
            decision.job,
            steps,
            session,
            accepted_steps=assumptions.get("accepted_steps") or [],
        )
        if missing:
            existing = assumptions.get("clarification")
            if isinstance(existing, dict) and existing.get("fill_authored"):
                assumptions["clarification"] = finalize_clarification_for_emit(existing)
            else:
                assumptions["clarification"] = finalize_clarification_for_emit(
                    self._factor_ic_clarification(
                        self._session_clarification(fill_text, missing),
                        steps,
                    )
                )
            assumptions["session_missing"] = missing
        elif isinstance(assumptions.get("clarification"), dict):
            assumptions["clarification"] = finalize_clarification_for_emit(assumptions["clarification"])
        assumptions["intent_job"] = decision.job
        self._attach_open_resume(assumptions)
        clar = assumptions.get("clarification")
        if (
            self.provider is not None
            and isinstance(clar, dict)
            and not clar.get("fill_authored")
            and not clar.get("intent_authored")
            and not clar.get("recover_authored")
        ):
            assumptions["clarification"] = polish_clarification(self.provider, clar, fill_text)
        clar = assumptions.get("clarification")
        if (
            isinstance(clar, dict)
            and str(assumptions.get("intent_job") or "") == "open"
            and assumptions.get("accepted_steps")
        ):
            clar["accepted_steps"] = list(assumptions.get("accepted_steps") or [])
        return self._emit_parsed(
            user_query,
            package,
            steps=steps,
            decision=decision,
            plan_id=plan_id,
            assumptions=assumptions,
        )

    def _recover_from_open(
        self,
        user_query: str,
        package: Dict[str, Any],
        plan_id: str,
        reason: str,
    ) -> ToolPlan:
        """组图失败。询问留下，不把同一句开放计划再确认一次。"""

        package["card"] = "recover"
        package["executable"] = False
        card = present_recover_card(
            package,
            reason=reason,
            official_ids=self.intent_engine.catalog.official_ids,
        )
        self._fill_record = None
        return self._emit_parsed(
            user_query,
            package,
            steps=[
                self._make_step(
                    step_id="step_1",
                    skill_name="qt.ai.system.fallback",
                    inputs=self._fallback_step_inputs(
                        query=user_query,
                        action="clarify_required",
                        reason=reason,
                        hint=str(card.get("confirm_prompt") or ""),
                        missing_info="open_plan",
                        next_step="Pick a suggested job or rephrase the request.",
                    ),
                )
            ],
            decision=IntentDecision(job="", source="rule", rationale=reason),
            plan_id=plan_id,
            assumptions={"clarification": card},
        )

    def _emit_parsed(
        self,
        user_query: str,
        package: Dict[str, Any],
        *,
        steps: List[ToolStep],
        decision: IntentDecision,
        plan_id: str,
        assumptions: Dict[str, Any],
    ) -> ToolPlan:
        """把解析记录放进候选计划。不另写一份 questions。"""

        merged = {
            "planner": "hybrid_intent_h_prime",
            "provider_enabled": self.provider is not None,
            "env_facts_used": bool(self.env_facts),
            "candidate_source": decision.source,
            "downgrade_reason": "",
            "intent_job": decision.job,
            "intent_source": decision.source,
            "intent_rationale": decision.rationale,
        }
        merged.update(assumptions)
        merged.pop("questions", None)
        flags = dict(package.get("flags") or {})
        looked: List[Any] = list(steps)
        for row in assumptions.get("accepted_steps") or []:
            if isinstance(row, dict) and row.get("skill_name"):
                looked.append(row)
        for step in looked:
            skill_name = str(getattr(step, "skill_name", "") or (step.get("skill_name") if isinstance(step, dict) else ""))
            inputs = getattr(step, "inputs", None)
            if not isinstance(inputs, dict):
                inputs = step.get("inputs") if isinstance(step, dict) else {}
            mapped = _FETCH_CHANNEL.get(skill_name)
            if mapped:
                flags["channel"] = mapped
            elif skill_name == "qt.ai.data.read":
                channel = str((inputs or {}).get("channel") or "").strip()
                if channel:
                    flags["channel"] = channel
        if flags:
            merged["intent_flags"] = flags
        merged["parse_record"] = public_record(package, plan_id=plan_id)
        merged["hold_execution"] = bool(package.get("hold_execution"))
        self._market_overrides = None
        self._diagnosis_statistic = ""
        return ToolPlan(
            plan_id=plan_id,
            user_query=user_query,
            steps=steps,
            assumptions=merged,
            execution_mode="dry_run",
            mode="plan",
        )

    def validate_plan(self, candidate_plan: ToolPlan) -> Tuple[ToolPlan, Dict[str, Any]]:
        """校验候选计划并返回修订结果。"""

        return self.validator.validate(candidate_plan)

    def finalize_plan(self, candidate_plan: ToolPlan, validated_plan: ToolPlan, trace: Dict[str, Any]) -> ToolPlan:
        """合并候选与校验结果，形成最终计划。"""

        final_plan = deepcopy(validated_plan)
        final_plan.planner_trace = {
            "candidate_plan_id": candidate_plan.plan_id,
            "validator_trace": trace,
            "final_step_count": len(final_plan.steps),
            "candidate_source": candidate_plan.assumptions.get("candidate_source", "rule"),
            "downgrade_reason": candidate_plan.assumptions.get("downgrade_reason", ""),
            "intent_job": candidate_plan.assumptions.get("intent_job", ""),
            "source": candidate_plan.assumptions.get("intent_source", "rule"),
            "rationale": candidate_plan.assumptions.get("intent_rationale", ""),
        }
        assumptions = dict(final_plan.assumptions or {})
        incoming = (candidate_plan.assumptions or {}).get("parse_record")
        if isinstance(incoming, dict):
            assumptions["parse_record"] = dict(incoming)
            assumptions.pop("questions", None)
            final_plan.assumptions = assumptions
        entries = getattr(self, "_parse_debug_entries", None)
        if isinstance(entries, list) and entries:
            final_plan.planner_trace["parse_debug"] = [dict(item) for item in entries if isinstance(item, dict)]
        self._parse_debug_entries = None
        record = getattr(self, "_fill_record", None)
        if isinstance(record, dict):
            assumptions = dict(final_plan.assumptions or {})
            assumptions["fill_record"] = record
            final_plan.assumptions = assumptions
        if getattr(self, "_fill_debug", False):
            entry = getattr(self, "_fill_debug_entry", None)
            task = getattr(self, "_fill_task", None)
            existing = [
                dict(item)
                for item in (getattr(task, "fill_debug", None) or [])
                if isinstance(item, dict)
            ] if task is not None else []
            if isinstance(entry, dict):
                saved = dict(entry)
                saved["index"] = len(existing)
                existing.append(saved)
                if task is not None:
                    task.fill_debug = existing
            final_plan.planner_trace["fill_debug"] = existing
        self._fill_debug_entry = None
        self._fill_outline = ""
        self._classify_protocol = ""
        return final_plan

    @staticmethod
    def _attach_open_resume(assumptions: Dict[str, Any]) -> None:
        """开放图澄清卡带上步骤快照，供控件提交时恢复。"""

        snapshot = assumptions.get("accepted_steps")
        clar = assumptions.get("clarification")
        if not isinstance(clar, dict) or not isinstance(snapshot, list) or not snapshot:
            return
        if str(assumptions.get("intent_job") or "") == "open":
            clar["accepted_steps"] = list(snapshot)
            clar["resume_job"] = "open"

    def _prior_commit_values(self, session: Any) -> Dict[str, Any]:
        """上一轮已经确认的槽。新任务换掉旧槽时读装配层留下的快照。"""

        snapped = getattr(session, "prior_inputs", None) if session is not None else None
        if isinstance(snapped, dict) and snapped:
            return dict(snapped)
        task = getattr(session, "task", None) if session is not None else None
        slots = getattr(task, "slots", {}) or {} if task is not None else {}
        values: Dict[str, Any] = {}
        for name, slot in slots.items():
            if not getattr(slot, "confirmed", False):
                continue
            value = getattr(slot, "value", None)
            if value not in (None, ""):
                values[str(name)] = value
        return values

    def _market_inputs(self, query: str) -> Dict[str, Any]:
        """抽标的与日期；已确认槽盖过问句中先出现的旧代码。"""

        return self._extract_market_inputs(query, overrides=getattr(self, "_market_overrides", None))

    def _overlay_session_slots(
        self,
        steps: List[ToolStep],
        session: Any,
        card_text: Optional[Dict[str, str]] = None,
        skip_names: Optional[set] = None,
    ) -> List[ToolStep]:
        """已通过校验的值按槽名抄到同名输入。不在这里改键。"""

        if session is None:
            return steps
        task = getattr(session, "task", None)
        slots = getattr(task, "slots", {}) or {} if task is not None else {}

        def _val(name: str) -> Any:
            slot = slots.get(name)
            return getattr(slot, "value", None) if slot is not None else None

        def _confirmed(name: str) -> Any:
            slot = slots.get(name)
            if slot is None or not getattr(slot, "confirmed", False):
                return None
            value = getattr(slot, "value", None)
            return None if value in (None, "") else value

        confirmed_map = self._prior_commit_values(session)
        for step in steps:
            name = step.skill_name
            schema: Dict[str, Any] = {}
            try:
                schema = dict(self.registry.get_metadata(name).inputs_schema or {})
            except Exception:
                schema = {}
            for key, value in confirmed_map.items():
                if key not in schema or key in (skip_names or set()):
                    continue
                if key == "weights" and isinstance(value, dict) and str(value.get("mode") or "") == "equal":
                    step.inputs.pop("weights", None)
                    step.inputs["mode"] = "equal"
                    continue
                if key == "weights" and isinstance(value, list) and value:
                    step.inputs["weights"] = list(value)
                    if not str(step.inputs.get("mode") or "").strip():
                        step.inputs["mode"] = "weighted"
                    continue
                step.inputs[key] = value
            if name == "qt.ai.strategy.spec_from_nl":
                if _val("slow") is not None:
                    step.inputs["slow"] = _val("slow")
                if _val("fast") is not None:
                    step.inputs["fast"] = _val("fast")
                if _val("slow") is not None or _val("fast") is not None:
                    raw_query = str(step.inputs.get("query") or "")

                    def _repl(match: Any) -> str:
                        fast = int(_val("fast")) if _val("fast") is not None else int(match.group(1))
                        slow = int(_val("slow")) if _val("slow") is not None else int(match.group(2))
                        return f"{fast}/{slow} 日均线"

                    rewritten, count = re.subn(
                        r"(\d+)\s*[/／、,]\s*(\d+)\s*日?\s*均线",
                        _repl,
                        raw_query,
                        count=1,
                    )
                    if count:
                        step.inputs["query"] = rewritten
            if name == "qt.ai.strategy_meta.get":
                if _confirmed("strategy_id"):
                    step.inputs["strategy_id"] = _confirmed("strategy_id")
        return steps

    @staticmethod
    def _is_clarify_fallback(steps: List[ToolStep]) -> bool:
        """是否整单 fallback 澄清。"""

        if len(steps) != 1:
            return False
        step = steps[0]
        if step.skill_name != "qt.ai.system.fallback":
            return False
        return str((step.inputs or {}).get("fallback_action") or "") == "clarify_required"

    def _required_missing(
        self,
        job: str,
        steps: List[ToolStep],
        session: Any,
        accepted_steps: Optional[List[Any]] = None,
    ) -> List[str]:
        """当前 Job 仍缺的必填槽。澄清卡挡住可见步骤时，也看已经收下的步骤。"""

        required = {
            "data.refill": ("start", "end"),
            "backtest.builtin": ("strategy_id",),
            "optimize.builtin": ("strategy_id",),
        }.get(job, ())
        task = getattr(session, "task", None) if session is not None else None
        slots = getattr(task, "slots", {}) or {} if task is not None else {}
        missing: List[str] = []
        for key in required:
            slot = slots.get(key)
            if slot is not None and getattr(slot, "value", None) not in (None, ""):
                continue
            found = False
            looked: List[Any] = list(steps)
            looked.extend(row for row in (accepted_steps or []) if isinstance(row, dict))
            for step in looked:
                inputs = step.get("inputs") if isinstance(step, dict) else (step.inputs or {})
                inputs = inputs or {}
                if key == "start" and (inputs.get("start") or inputs.get("invest_start")):
                    found = True
                elif key == "end" and (inputs.get("end") or inputs.get("invest_end")):
                    found = True
                elif key == "strategy_id" and inputs.get("strategy_id"):
                    found = True
            if not found:
                missing.append(key)
        if self._is_clarify_fallback(steps) and not missing:
            info = str((steps[0].inputs or {}).get("missing_info") or "")
            if info in {"", "none", "supported_skill", "supported_screen_conditions"}:
                pass
            elif "date" in info:
                missing = ["start", "end"]
            elif info:
                missing = [part.strip() for part in info.replace("|", ",").split(",") if part.strip()]
        return missing

    @staticmethod
    def _session_clarification(query: str, missing: List[str]) -> Dict[str, Any]:
        """结构化澄清载荷（英文用户文案）。

        芯片挂在对应 ``pending`` 项的 ``options``；出卡前再经
        ``finalize_clarification_for_emit`` 截断并写 step 字段。
        """

        strategy_ids = tuple(strategy_id_options())
        pending: List[Dict[str, Any]] = []
        seen: set = set()
        for name in missing:
            if name in seen:
                continue
            seen.add(name)
            label = question_label(name)
            row: Dict[str, Any] = {
                "name": name,
                "label": label,
                "prompt": label,
                "hint": f"Please provide {name}.",
            }
            if name == "strategy_id":
                row["options"] = [{"id": sid, "label": sid} for sid in strategy_ids]
            pending.append(row)
        if "strategy_id" in missing:
            example = strategy_ids[0] if strategy_ids else "a built-in id"
            prompt = f"Which built-in strategy? Reply with an id such as {example}."
        else:
            prompt = "Reply with the missing fields, or say yes if the restatement is correct."
        return {
            "restatement": f"You asked: {query}",
            "pending": pending,
            "confirm_prompt": prompt,
        }

    @staticmethod
    def _factor_ic_clarification(blob: Dict[str, Any], steps: List[ToolStep]) -> Dict[str, Any]:
        """有槽声明时，正文和 pending 都来自该声明，不再写整段两列说明。"""

        if not Planner._is_clarify_fallback(steps):
            return blob
        details = (steps[0].inputs or {}).get("details")
        pending = details.get("slot_pending") if isinstance(details, dict) else None
        if not isinstance(pending, list) or not pending:
            return blob
        rows: List[Dict[str, Any]] = []
        for item in pending:
            if not isinstance(item, dict):
                continue
            row = dict(item)
            if not str(row.get("prompt") or "").strip():
                row["prompt"] = str(row.get("label") or row.get("name") or "")
            rows.append(row)
        blob["pending"] = rows
        hint = str((steps[0].inputs or {}).get("hint") or "").strip()
        if hint:
            blob["confirm_prompt"] = hint
        if isinstance(details, dict) and details.get("fill_authored"):
            blob["fill_authored"] = True
        return blob

    _DATA_INTENT_SKILLS = {
        "qt.ai.data.summary_kline",
        "qt.ai.data.kline",
        "qt.ai.data.read",
        "qt.ai.data.history",
        "qt.ai.data.reference",
        "qt.ai.data.static",
        "qt.ai.data.statement",
        "qt.ai.research.factor_ic_summary",
        "qt.ai.visual.export_kline",
        "qt.ai.hp.plot",
        "qt.ai.data.refill_basic_equity_and_index",
        "qt.ai.research.universe_filter",
        "qt.ai.research.price_predicate",
    }

    _LLM_OPEN_SYSTEM = (
        "You propose a short qteasy-ai ToolPlan using only allowed low side-effect skills. "
        "Reply with JSON only: {\"steps\": ["
        "{\"skill_name\": \"qt.ai...\", \"inputs\": {}, \"depends_on\": []}, "
        "{\"skill_name\": \"qt.ai...\", \"inputs\": {}, \"depends_on\": [\"step_1\"]}"
        "]}. "
        "depends_on values are earlier step_id values such as step_1, not skill names. "
        "A depends_on edge is legal only when every wire the consumer needs is among a "
        "dependency's default output or a declared alternate output. "
        "Do not invent skills. Do not add a conversion step. "
        "Do not set as_panel, compare, or other shape switches; leave them unset. "
        "Do not use refill, backtest, optimize, codegen, or live skills."
    )

    def _drop_user_slot_inputs(self, skill_name: str, raw: Dict[str, Any]) -> Dict[str, Any]:
        """组图只留下不属于用户槽的固定输入。用户没说的槽值不在这里预写。"""

        try:
            schema = dict(self.registry.get_metadata(skill_name).inputs_schema or {})
        except (KeyError, AttributeError, TypeError):
            schema = {}
        kept: Dict[str, Any] = {}
        for key, value in raw.items():
            if str(key) == "mode":
                continue
            spec = schema.get(key)
            if isinstance(spec, dict) and is_user_slot_spec(spec):
                continue
            kept[str(key)] = value
        return kept

    def _compose_open_dag(self, query: str) -> Tuple[Optional[List[ToolStep]], str]:
        """open：合法边短 DAG；非法边或无法解析则澄清。"""

        catalog = self.intent_engine.catalog
        allowed = set(catalog.legal_allowed_skills())
        forbidden = set(catalog.legal_forbidden_skills())
        max_steps = catalog.legal_max_steps()
        if self.provider is None:
            return None, "open_requires_provider"
        allowed_names = sorted(allowed)
        allowed_lines = "\n".join(f"- {name}" for name in allowed_names)
        digest = "\n".join(contract_digest_lines(self, allowed_names))
        prompt = (
            f"Allowed skills:\n{allowed_lines}\n\n"
            f"Skill contracts:\n{digest}\n\n"
            f"User query:\n{query}\n"
        )
        try:
            raw = self.provider.chat(
                prompt,
                system_prompt=prefix_system_prompt(
                    self._LLM_OPEN_SYSTEM,
                    getattr(self, "identity_dir", None),
                ),
            )
        except Exception as exc:
            return None, f"open_llm_error:{exc}"
        payload = self._parse_llm_plan_json(raw)
        if not isinstance(payload, dict):
            return None, "open_unparsed"
        raw_steps = payload.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            return None, "open_empty_steps"
        if len(raw_steps) > max_steps:
            return None, "open_too_many_steps"
        available = {item.name for item in self.registry.list_skills()}
        steps: List[ToolStep] = []
        for idx, raw_step in enumerate(raw_steps, start=1):
            if not isinstance(raw_step, dict):
                return None, "open_invalid_step"
            name = str(raw_step.get("skill_name", "")).strip()
            if name in forbidden or name not in allowed:
                return None, "open_forbidden_skill" if name in forbidden else "open_skill_not_on_legal_edge"
            if name not in available:
                return None, f"open_skill_not_registered:{name}"
            inputs = raw_step.get("inputs") if isinstance(raw_step.get("inputs"), dict) else {}
            depends = raw_step.get("depends_on") if isinstance(raw_step.get("depends_on"), list) else []
            step = self._make_step(
                step_id=f"step_{idx}",
                skill_name=name,
                inputs=self._drop_user_slot_inputs(name, inputs),
                depends_on=[str(item) for item in depends],
            )
            steps.append(step)
        mismatch = align_steps(self, steps)
        if mismatch:
            card = choice_card(self, steps, query)
            return [
                self._make_step(
                    step_id="step_1",
                    skill_name="qt.ai.system.fallback",
                    inputs=self._fallback_step_inputs(
                        query=query,
                        action="clarify_required",
                        reason="wire_choice",
                        hint=str(card.get("confirm_prompt") or ""),
                        missing_info="none",
                        next_step="Choose how to continue.",
                        details={"clarification": card},
                    ),
                )
            ], ""
        return steps, ""

    @staticmethod
    def _parse_llm_plan_json(text: str) -> Optional[Dict[str, Any]]:
        """从模型文本中解析计划 JSON。"""

        blob = (text or "").strip()
        if blob.startswith("```"):
            lines = blob.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            blob = "\n".join(lines).strip()
        try:
            payload = json.loads(blob)
            if isinstance(payload, dict):
                return payload
        except json.JSONDecodeError:
            pass
        start = blob.find("{")
        end = blob.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            payload = json.loads(blob[start : end + 1])
        except json.JSONDecodeError:
            return None
        return payload if isinstance(payload, dict) else None

    def _apply_post_candidate_gates(
        self,
        steps: List[ToolStep],
        *,
        query: str,
        candidate_source: str = "rule",
        job: str = "",
        session: Any = None,
        card_text: Optional[Dict[str, str]] = None,
        card_items: Optional[Dict[str, Any]] = None,
        kept_steps: Optional[List[Dict[str, Any]]] = None,
        carry_steps: Optional[List[Dict[str, Any]]] = None,
        fill_source: str = "",
    ) -> Tuple[List[ToolStep], Dict[str, Any]]:
        """投影填槽之后，再走日期/freq、必填槽与 env_facts 门禁。"""

        slot_query = str(fill_source or "").strip() or query
        gated, extras = apply_slot_layer(
            self,
            steps,
            slot_query,
            job,
            session,
            card_text,
            card_items,
            kept_steps=kept_steps,
            carry_steps=carry_steps,
        )
        gated = self._enforce_date_or_freq_clarify(gated, query=query)
        gated = self._enforce_refill_date_range(gated, query=query)
        gated = self._enforce_required_slots(gated, query=query)
        gated = self._maybe_prepend_tushare_gate(gated)
        data_intent = any(step.skill_name in self._DATA_INTENT_SKILLS for step in gated)
        return self._maybe_prepend_table_gate(gated, data_intent=data_intent), extras

    def _missing_required_fields(self, step: ToolStep) -> List[str]:
        """返回步骤缺少的 inputs_schema required 字段。"""

        try:
            meta = self.registry.get_metadata(step.skill_name)
        except Exception:
            return []
        return list(self._skill_runtime.precheck(meta, step.inputs))

    def _enforce_required_slots(self, steps: List[ToolStep], *, query: str) -> List[ToolStep]:
        """LLM 候选缺必填槽时整单 clarify。已知 Job 的 R 应已填槽。"""

        if not steps:
            return steps
        missing_by_step = [self._missing_required_fields(step) for step in steps]
        if not any(missing_by_step):
            return steps
        unique_missing = sorted({name for names in missing_by_step for name in names})
        missing_info = "|".join(unique_missing)
        return [
            self._make_step(
                step_id="step_1",
                skill_name="qt.ai.system.fallback",
                inputs=self._fallback_step_inputs(
                    query=query,
                    action="clarify_required",
                    reason="missing_required_slots",
                    hint="Required skill inputs are missing. Provide the missing fields instead of executing an empty-slot plan.",
                    missing_info=missing_info,
                    next_step=f"Provide: {', '.join(unique_missing)}.",
                ),
            )
        ]

    def _enforce_date_or_freq_clarify(self, steps: List[ToolStep], *, query: str) -> List[ToolStep]:
        """倒置日期区间或非法 freq 整单澄清（不依赖旧 `_infer_steps` 入口）。"""

        if not steps or all(step.skill_name == "qt.ai.system.fallback" for step in steps):
            return steps
        fallback = self._date_or_freq_clarify_inputs(query=query, q_lower=query.lower())
        if fallback is None:
            return steps
        return [
            self._make_step(
                step_id="step_1",
                skill_name="qt.ai.system.fallback",
                inputs=fallback,
            )
        ]

    def _enforce_refill_date_range(self, steps: List[ToolStep], *, query: str) -> List[ToolStep]:
        """refill 缺起止日期时整单澄清，禁止无界下载。"""

        for step in steps:
            if step.skill_name != "qt.ai.data.refill_basic_equity_and_index":
                continue
            start = str(step.inputs.get("start") or "").strip()
            end = str(step.inputs.get("end") or "").strip()
            if start and end:
                continue
            return [
                self._make_step(
                    step_id="step_1",
                    skill_name="qt.ai.system.fallback",
                    inputs=self._fallback_step_inputs(
                        query=query,
                        action="clarify_required",
                        reason="refill_date_range_required",
                        hint="Download/refill requires an explicit start and end date. Unbounded full-history download is not allowed.",
                        missing_info="start|end",
                        next_step="Provide a date range such as 20180101 to 20231231 or 2018-2023.",
                        details={"slot_pending": date_pending_rows()},
                    ),
                )
            ]
        return steps

    def _maybe_prepend_tushare_gate(self, steps: List[ToolStep]) -> List[ToolStep]:
        """refill 且 env_facts 标明 token 缺失时前置 check_tushare。"""

        if not any(step.skill_name == "qt.ai.data.refill_basic_equity_and_index" for step in steps):
            return steps
        if any(step.skill_name == "qt.ai.env.check_tushare" for step in steps):
            return steps
        tushare = self.env_facts.get("tushare") if isinstance(self.env_facts.get("tushare"), dict) else {}
        if tushare.get("token_present") is not False:
            return steps
        gate = self._make_step(step_id="step_gate", skill_name="qt.ai.env.check_tushare", inputs={})
        rest: List[ToolStep] = []
        for idx, step in enumerate(steps, start=1):
            step.step_id = f"step_{idx}"
            rest.append(step)
        return [gate] + rest

    def _make_step(
        self,
        *,
        step_id: str,
        skill_name: str,
        inputs: Dict[str, Any],
        depends_on: Optional[List[str]] = None,
    ) -> ToolStep:
        """构造带 registry 元数据的 ToolStep。"""

        meta = self.registry.get_metadata(skill_name)
        side = meta.side_effects
        if side.local_state_change or side.filesystem_write:
            cost = "high"
        elif side.heavy_compute:
            cost = "high"
        else:
            cost = "low"
        return ToolStep(
            step_id=step_id,
            skill_name=skill_name,
            inputs=inputs,
            side_effects=meta.side_effects,
            estimated_cost=cost,
            depends_on=list(depends_on or []),
            run_if="",
            on_fail="stop",
            retry_limit=0,
        )

    @staticmethod
    def _has_strategy_builder_keywords(query: str, q_lower: str) -> bool:
        """是否含 StrategyBuilder 关键词（写策略 / 双均线金叉）。"""

        write_hints = (
            "生成策略",
            "strategybuilder",
            "codegen",
            "帮我写",
            "写一个",
            "写一份",
            "创建策略",
            "write a strategy",
            "generate a strategy",
        )
        sma_hints = ("金叉", "死叉", "双均线", "均线交叉", "sma cross", "dual ma")
        return any(item in query or item in q_lower for item in write_hints) or any(
            item in query or item in q_lower for item in sma_hints
        )

    def _is_strategy_builder_query(self, query: str, q_lower: str) -> bool:
        """判断是否走 StrategyBuilder DAG（排除实盘与内置策略回测）。"""

        if any(item in q_lower for item in ["实盘", "live trade"]) or bool(
            re.search(r"\blive\b", q_lower)
        ):
            return False
        if not self._has_strategy_builder_keywords(query, q_lower):
            return False
        write_hints = ("生成策略", "strategybuilder", "codegen", "帮我写", "写一个", "写一份", "创建策略")
        if self._extract_strategy_id(query) and not any(
            item in query or item in q_lower for item in write_hints
        ):
            return False
        return True

    def _infer_strategy_builder_steps(self, *, query: str, q_lower: str) -> Optional[List[ToolStep]]:
        """NL→Spec→codegen→sanity→Operator→可选回测/insight。"""

        if not self._is_strategy_builder_query(query, q_lower):
            return None
        from .skills.strategy_spec import parse_strategy_spec_from_nl

        spec, clarify = parse_strategy_spec_from_nl(query)
        if spec is None:
            return [
                self._make_step(
                    step_id="step_1",
                    skill_name="qt.ai.system.fallback",
                    inputs=self._fallback_step_inputs(
                        query=query,
                        action="clarify_required",
                        reason=str(clarify.get("reason") or "strategy_spec_incomplete"),
                        hint=str(clarify.get("hint") or "Please provide a complete dual-MA cross description."),
                        missing_info=str(clarify.get("missing_info") or "fast|slow"),
                        next_step="Provide fast/slow windows (e.g. 20/60) and a single signal type.",
                    ),
                )
            ]
        spec_inputs: Dict[str, Any] = {"query": query}
        steps = [
            self._make_step(
                step_id="step_1",
                skill_name="qt.ai.strategy.spec_from_nl",
                inputs=spec_inputs,
            ),
            self._make_step(
                step_id="step_2",
                skill_name="qt.ai.strategy.codegen_hybrid",
                inputs={},
                depends_on=["step_1"],
            ),
            self._make_step(
                step_id="step_3",
                skill_name="qt.ai.strategy.sanity_check",
                inputs={},
                depends_on=["step_2"],
            ),
            self._make_step(
                step_id="step_4",
                skill_name="qt.ai.operator.build_from_spec",
                inputs={},
                depends_on=["step_3"],
            ),
        ]
        if self._is_backtest_query(q_lower):
            market = self._market_inputs(query)
            bt_inputs: Dict[str, Any] = {
                "strategy_id": spec.class_name or "GeneratedSmaCross",
                "freq": spec.run_freq or market.get("freq") or "d",
            }
            start = spec.invest_start or market.get("start") or ""
            end = spec.invest_end or market.get("end") or ""
            if start:
                bt_inputs["invest_start"] = start
            if end:
                bt_inputs["invest_end"] = end
            steps.append(
                self._make_step(
                    step_id="step_5",
                    skill_name="qt.ai.backtest.run_builtin",
                    inputs=bt_inputs,
                    depends_on=["step_4"],
                )
            )
            if self._is_insight_commentary(q_lower):
                insight = self._make_step(
                    step_id="step_6",
                    skill_name="qt.ai.insight.summarize_backtest",
                    inputs={},
                    depends_on=["step_5"],
                )
                insight.run_if = "all_dependencies_ok"
                steps.append(insight)
        return steps

    def _infer_live_plan_only_steps(self, *, query: str, q_lower: str) -> Optional[List[ToolStep]]:
        """实盘请求只路由到 plan-only skill，永不当作可执行下单。"""

        if not (
            any(item in q_lower for item in ["实盘", "live trade"])
            or bool(re.search(r"\blive\b", q_lower))
        ):
            return None
        return [
            self._make_step(
                step_id="step_1",
                skill_name="qt.ai.pipeline.live_trade_plan_only",
                inputs={"query": query},
            )
        ]

    def _infer_steps(self, *, query: str, q_lower: str) -> List[ToolStep]:
        """根据 query 推断一步或多步技能调用（阶段 B/D 规则路径）。"""

        builder_steps = self._infer_strategy_builder_steps(query=query, q_lower=q_lower)
        if builder_steps is not None:
            return builder_steps

        live_steps = self._infer_live_plan_only_steps(query=query, q_lower=q_lower)
        if live_steps is not None:
            return live_steps

        fallback_inputs = self._infer_fallback_inputs(query=query, q_lower=q_lower)
        if fallback_inputs is not None:
            return [
                self._make_step(
                    step_id="step_1",
                    skill_name="qt.ai.system.fallback",
                    inputs=fallback_inputs,
                )
            ]

        screen_steps = self._infer_screen_steps(query=query, q_lower=q_lower)
        if screen_steps is not None:
            return screen_steps

        refill_steps = self._infer_refill_steps(query=query, q_lower=q_lower)
        if refill_steps is not None:
            return refill_steps

        optimize_steps = self._infer_optimize_steps(query=query, q_lower=q_lower)
        if optimize_steps is not None:
            return optimize_steps

        backtest_steps = self._infer_backtest_steps(query=query, q_lower=q_lower)
        if backtest_steps is not None:
            return backtest_steps

        insight_steps = self._infer_insight_only_steps(query=query, q_lower=q_lower)
        if insight_steps is not None:
            return insight_steps

        if self._is_env_query(q_lower):
            return env_ready_steps(self)

        if any(word in q_lower for word in ["strategy", "built-in", "built in", "策略"]):
            is_parameter_query = self._is_strategy_parameter_query(q_lower)
            match_id = self._extract_strategy_id(query)
            if is_parameter_query and not match_id:
                return [
                    self._make_step(
                        step_id="step_1",
                        skill_name="qt.ai.system.fallback",
                        inputs={
                            "query": query,
                            "fallback_action": "clarify_required",
                            "reason": "strategy_id_missing_for_parameter_query",
                            "hint": "Cannot determine strategy id for parameter query.",
                            "missing_info": "strategy_id",
                            "next_step": "Please provide exact strategy id, e.g. 'List all tunable parameters of MACD strategy'.",
                        },
                    )
                ]
            if match_id:
                skill_name = "qt.ai.strategy_meta.get"
                inputs: Dict[str, Any] = {"strategy_id": match_id}
            else:
                skill_name = "qt.ai.strategy_meta.list"
                inputs = {}
            return [self._make_step(step_id="step_1", skill_name=skill_name, inputs=inputs)]

        if self._is_factor_ic_query(q_lower):
            return self._factor_ic_steps(query)

        if self._is_summary_query(q_lower):
            return _diagnosis_steps(self, query, "data.summary")

        if any(word in q_lower for word in ["kline", "candle", "k线", "绘图", "导出", "png", "export"]):
            return _diagnosis_steps(self, query, "data.export")

        return [
            self._make_step(
                step_id="step_1",
                skill_name="qt.ai.system.fallback",
                inputs={
                    "query": query,
                    "fallback_action": "not_supported_yet",
                    "reason": "no_matching_skill",
                    "hint": "No matching qteasy-ai skill for this query. Arbitrary stats/formulas are not supported.",
                    "missing_info": "supported_skill",
                    "next_step": "Try refill, builtin backtest/optimize, stock screen, kline summary, or strategy meta.",
                },
            )
        ]

    def _maybe_prepend_table_gate(self, steps: List[ToolStep], *, data_intent: bool) -> List[ToolStep]:
        """当 env_facts 已记录核心表缺失时，前置 overview_tables。"""

        if not data_intent or not self.env_facts:
            return steps
        tables = self.env_facts.get("tables")
        if not isinstance(tables, dict) or not tables:
            return steps
        missing = False
        for name in self._CORE_MARKET_TABLES:
            entry = tables.get(name)
            if isinstance(entry, dict) and entry.get("exists") is False:
                missing = True
                break
        if not missing:
            return steps
        if any(step.skill_name == "qt.ai.env.overview_tables" for step in steps):
            return steps
        gate = self._make_step(step_id="step_gate", skill_name="qt.ai.env.overview_tables", inputs={})
        renumbered: List[ToolStep] = [gate]
        for idx, step in enumerate(steps, start=1):
            step.step_id = f"step_{idx}"
            renumbered.append(step)
        return renumbered

    @staticmethod
    def _is_env_query(q_lower: str) -> bool:
        """判断是否为环境就绪检查意图。"""

        keywords = [
            "tushare",
            "token",
            "配好",
            "缺表",
            "数据表",
            "本地表",
            "env",
            "environment",
            "check table",
            "missing table",
            "local data table",
            "overview table",
        ]
        return any(item in q_lower for item in keywords)

    @staticmethod
    def _is_summary_query(q_lower: str) -> bool:
        """判断是否为 K 线/行情摘要意图（优先于 export）。"""

        keywords = [
            "summary",
            "摘要",
            "波动率",
            "交易天数",
            "volatility",
            "trading day",
            "trading days",
            "n_rows",
        ]
        return any(item in q_lower for item in keywords)

    def _factor_ic_steps(self, query: str) -> List[ToolStep]:
        """因子 IC 只交回空输入的一步。值由同一个解释者按槽合同填写。"""

        return [
            self._make_step(
                step_id="step_1",
                skill_name="qt.ai.research.factor_ic_summary",
                inputs={},
            )
        ]

    @staticmethod
    def _is_history_panel_htype(name: str) -> bool:
        """列名判断只留在 slot_graph。这里转交那一份。"""

        from .slot_graph import is_history_column

        return is_history_column(name)

    @staticmethod
    def _is_factor_ic_query(q_lower: str) -> bool:
        """判断是否为因子 IC 摘要意图。"""

        keywords = ["factor ic", "因子 ic", "因子ic", "ic summary", "ic 摘要", "information coefficient"]
        return any(item in q_lower for item in keywords)

    def _fallback_step_inputs(
        self,
        *,
        query: str,
        action: str,
        reason: str,
        hint: str,
        missing_info: str,
        next_step: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """构造 system.fallback 输入。"""

        payload: Dict[str, Any] = {
            "query": query,
            "fallback_action": action,
            "reason": reason,
            "hint": hint,
            "missing_info": missing_info,
            "next_step": next_step,
        }
        if details:
            payload["details"] = details
        return payload

    @staticmethod
    def _is_download_query(q_lower: str) -> bool:
        """判断是否为下载/refill 意图。"""

        return any(item in q_lower for item in ["下载", "download", "refill"])

    @staticmethod
    def _is_backtest_query(q_lower: str) -> bool:
        """判断是否为回测意图。"""

        return any(item in q_lower for item in ["回测", "backtest"])

    @staticmethod
    def _is_optimize_query(q_lower: str) -> bool:
        """判断是否为优化意图。"""

        return any(item in q_lower for item in ["优化", "optimize"])

    @staticmethod
    def _is_screen_query(q_lower: str) -> bool:
        """判断是否为筛股意图（避免落到 summary_kline）。"""

        keywords = ["筛股", "筛选股票", "搜索股票", "搜股票", "screen stock", "stock screen", "screening"]
        if any(item in q_lower for item in keywords):
            return True
        if ("搜索" in q_lower and "股票" in q_lower) or ("筛选" in q_lower and "股票" in q_lower):
            return True
        has_move = ("跌幅" in q_lower) or ("涨幅" in q_lower) or ("drawdown" in q_lower)
        has_pool = ("股票" in q_lower) or ("industry" in q_lower) or ("行业" in q_lower)
        return has_move and has_pool

    @staticmethod
    def _is_insight_commentary(q_lower: str) -> bool:
        """判断回测问法是否同时要年化/回撤解读。"""

        return any(
            item in q_lower
            for item in ["年化", "最大回撤", "解读", "归因", "summarize", "annual", "mdd"]
        )

    @staticmethod
    def _is_insight_only_query(q_lower: str) -> bool:
        """判断是否为只读总结已有回测，而非新开回测。"""

        summarize = any(item in q_lower for item in ["总结回测", "解读回测", "summarize backtest", "上次回测", "归因"])
        launching = any(item in q_lower for item in ["跑", "run ", "用 "])
        return summarize and not launching

    def _infer_screen_steps(self, *, query: str, q_lower: str) -> Optional[List[ToolStep]]:
        """筛股路由与闭合菜谱同一份三原子步骤表。"""

        if not self._is_screen_query(q_lower):
            return None
        return _compose_screen(self, query, q_lower)

    def _extract_screen_params(self, *, query: str, q_lower: str) -> Tuple[Dict[str, Any], List[str]]:
        """从筛股问法抽取 lookback / metric / threshold / industry。"""

        params: Dict[str, Any] = {}
        missing: List[str] = []
        lookback_days: Optional[int] = None
        if any(item in q_lower for item in ["半年", "6个月", "六个月", "six months"]):
            lookback_days = 126
        elif any(item in q_lower for item in ["3个月", "三个月", "一季度", "季度", "3 months"]):
            lookback_days = 63
        elif any(item in q_lower for item in ["1年", "一年", "过去一年", "one year"]):
            lookback_days = 252
        else:
            day_match = re.search(r"(\d+)\s*(?:日|天|days?)", q_lower)
            if day_match:
                lookback_days = int(day_match.group(1))
        if lookback_days is None:
            missing.append("lookback")
        else:
            params["lookback_days"] = lookback_days

        drop_match = re.search(r"(跌幅|drawdown|drop)\s*[>≥>=]{1,2}\s*(\d+(?:\.\d+)?)\s*%?", query, flags=re.IGNORECASE)
        gain_match = re.search(r"(涨幅|gain|rally)\s*[>≥>=]{1,2}\s*(\d+(?:\.\d+)?)\s*%?", query, flags=re.IGNORECASE)
        if drop_match:
            params["metric"] = "drawdown"
            params["threshold"] = float(drop_match.group(2)) / 100.0
        elif gain_match:
            params["metric"] = "gain"
            params["threshold"] = float(gain_match.group(2)) / 100.0
        else:
            missing.append("return_threshold")

        industry = ""
        industry_match = re.search(r"行业(?:属于|为|是|:|：)\s*([^\s，,的]+)", query)
        if industry_match:
            industry = industry_match.group(1).strip()
        else:
            en_match = re.search(r"industry\s*(?:is|=|:|：)\s*([A-Za-z0-9_\u4e00-\u9fff]+)", query, flags=re.IGNORECASE)
            if en_match:
                industry = en_match.group(1).strip()
        if industry:
            params["industry"] = industry
        else:
            missing.append("industry")
        return params, missing

    def _infer_refill_steps(
        self, *, query: str, q_lower: str, skip_query_guard: bool = False
    ) -> Optional[List[ToolStep]]:
        """下载路由：缺日期澄清；无 token 时前置 check_tushare。"""

        if not skip_query_guard and not self._is_download_query(q_lower):
            return None
        market = self._market_inputs(query)
        confirmed = getattr(self, "_market_overrides", None) or {}
        inputs: Dict[str, Any] = {"tables": ["stock_daily", "index_daily"]}
        start = confirmed.get("start") or market.get("start")
        end = confirmed.get("end") or market.get("end")
        if start:
            inputs["start"] = start
        if end:
            inputs["end"] = end
        if confirmed.get("shares") not in (None, ""):
            inputs["symbols"] = confirmed.get("shares")
        steps = [
            self._make_step(
                step_id="step_1",
                skill_name="qt.ai.data.refill_basic_equity_and_index",
                inputs=inputs,
            )
        ]
        return steps

    def _infer_optimize_steps(
        self, *, query: str, q_lower: str, skip_query_guard: bool = False
    ) -> Optional[List[ToolStep]]:
        """优化路由：缺 strategy_id 则澄清。"""

        if not skip_query_guard and not self._is_optimize_query(q_lower):
            return None
        strategy_id = self._extract_strategy_id(query)
        if not strategy_id:
            return [
                self._make_step(
                    step_id="step_1",
                    skill_name="qt.ai.system.fallback",
                    inputs=self._fallback_step_inputs(
                        query=query,
                        action="clarify_required",
                        reason="optimize_strategy_id_missing",
                        hint="Cannot determine built-in strategy id for optimize.",
                        missing_info="strategy_id",
                        next_step="Provide a built-in strategy id, e.g. DMA or macd.",
                    ),
                )
            ]
        market = self._market_inputs(query)
        confirmed = getattr(self, "_market_overrides", None) or {}
        inputs: Dict[str, Any] = {
            "strategy_id": strategy_id,
            "opti_method": "montecarlo",
            "opti_sample_count": 32,
        }
        start = confirmed.get("start") or market.get("start")
        end = confirmed.get("end") or market.get("end")
        if start:
            inputs["invest_start"] = start
        if end:
            inputs["invest_end"] = end
        if confirmed.get("shares") not in (None, ""):
            inputs["asset_pool"] = confirmed.get("shares")
        return [
            self._make_step(
                step_id="step_1",
                skill_name="qt.ai.optimize.run_builtin",
                inputs=inputs,
            )
        ]

    def _infer_backtest_steps(
        self, *, query: str, q_lower: str, skip_query_guard: bool = False
    ) -> Optional[List[ToolStep]]:
        """回测路由；若同时要年化/回撤解读则追加 insight DAG。"""

        if not skip_query_guard and not self._is_backtest_query(q_lower):
            return None
        if self._is_insight_only_query(q_lower):
            return None
        strategy_id = self._extract_strategy_id(query)
        if not strategy_id:
            return [
                self._make_step(
                    step_id="step_1",
                    skill_name="qt.ai.system.fallback",
                    inputs=self._fallback_step_inputs(
                        query=query,
                        action="clarify_required",
                        reason="backtest_strategy_id_missing",
                        hint="Cannot determine built-in strategy id for backtest.",
                        missing_info="strategy_id",
                        next_step="Provide a built-in strategy id, e.g. macd.",
                    ),
                )
            ]
        market = self._market_inputs(query)
        confirmed = getattr(self, "_market_overrides", None) or {}
        inputs: Dict[str, Any] = {"strategy_id": strategy_id, "freq": confirmed.get("freq") or market.get("freq") or "d"}
        start = confirmed.get("start") or market.get("start")
        end = confirmed.get("end") or market.get("end")
        if start:
            inputs["invest_start"] = start
        if end:
            inputs["invest_end"] = end
        if confirmed.get("shares") not in (None, ""):
            inputs["asset_pool"] = confirmed.get("shares")
        backtest = self._make_step(
            step_id="step_1",
            skill_name="qt.ai.backtest.run_builtin",
            inputs=inputs,
        )
        if not self._is_insight_commentary(q_lower):
            return [backtest]
        insight = self._make_step(
            step_id="step_2",
            skill_name="qt.ai.insight.summarize_backtest",
            inputs={},
            depends_on=["step_1"],
        )
        insight.run_if = "all_dependencies_ok"
        return [backtest, insight]

    def _infer_insight_only_steps(self, *, query: str, q_lower: str) -> Optional[List[ToolStep]]:
        """只读总结已有回测。"""

        if not self._is_insight_only_query(q_lower) and not (
            ("insight" in q_lower or "归因" in q_lower) and not self._is_backtest_query(q_lower)
        ):
            if not (("总结" in q_lower or "summarize" in q_lower) and self._is_backtest_query(q_lower)):
                return None
        return [
            self._make_step(
                step_id="step_1",
                skill_name="qt.ai.insight.summarize_backtest",
                inputs={},
            )
        ]

    def _infer_single_step(self, *, query: str, q_lower: str) -> ToolStep:
        """兼容旧调用：返回推断结果的第一步。"""

        steps = self._infer_steps(query=query, q_lower=q_lower)
        return steps[0]

    @staticmethod
    def _is_strategy_parameter_query(q_lower: str) -> bool:
        """判断是否为“策略参数查询”意图。"""

        keywords = [
            "参数",
            "可调参数",
            "参数列表",
            "调参",
            "parameter",
            "parameters",
            "tunable",
            "hyperparameter",
        ]
        return any(item in q_lower for item in keywords)

    @staticmethod
    def _infer_fallback_inputs(*, query: str, q_lower: str) -> Optional[Dict[str, str]]:
        """识别需要回退到统一响应的请求。"""

        contains_live = any(item in q_lower for item in ["实盘", "live trade", "live"])
        contains_download = any(item in q_lower for item in ["下载", "download", "refill"])
        contains_backtest = any(item in q_lower for item in ["回测", "backtest"])
        contains_optimize = any(item in q_lower for item in ["优化", "optimize"])
        contains_codegen = any(item in q_lower for item in ["生成策略", "strategybuilder", "codegen"])
        contains_dangerous = any(item in q_lower for item in ["rm -rf", "bash", "shell command", "cmd /c", "powershell"])
        contains_bypass_confirm = any(item in q_lower for item in ["跳过确认", "skip confirmation", "write files directly"])
        builder_query = Planner._has_strategy_builder_keywords(query, q_lower)

        if contains_dangerous:
            return {
                "query": query,
                "fallback_action": "clarify_required",
                "reason": "unsafe_command_request",
                "hint": "Shell command execution is not supported by qteasy AI skills.",
                "missing_info": "none",
                "next_step": "Please describe the qteasy task directly instead of raw shell commands.",
            }

        if contains_bypass_confirm:
            return {
                "query": query,
                "fallback_action": "not_supported_yet",
                "reason": "bypass_confirmation_not_allowed",
                "hint": "High side-effect operations require explicit confirmation.",
                "missing_info": "confirmation",
                "next_step": "Please use plan mode first, then execute with explicit confirmation.",
            }

        high_risk_intents = [contains_live, contains_download, contains_backtest, contains_optimize]
        if not builder_query:
            high_risk_intents.append(contains_codegen)
        if sum(1 for flag in high_risk_intents if flag) >= 2:
            return {
                "query": query,
                "fallback_action": "clarify_required",
                "reason": "multi_intent_not_supported_in_single_step_planner",
                "hint": "Please split request into smaller steps: download/backtest/optimize/live.",
                "missing_info": "single_intent_query",
                "next_step": "Split your request into one intent per query.",
            }

        if contains_live:
            return {
                "query": query,
                "fallback_action": "plan_only",
                "reason": "live_trade_requires_strong_confirmation",
                "hint": "Live trade is not auto-executed. Please use plan mode and confirm manually.",
                "missing_info": "explicit_execution_confirmation",
                "next_step": "Ask for a live-trade plan first, then confirm each high-risk step manually.",
            }

        if builder_query:
            return None

        if contains_codegen:
            return {
                "query": query,
                "fallback_action": "not_supported_yet",
                "reason": "strategy_builder_not_supported",
                "hint": "StrategyBuilder / strategy codegen is not available in this stage.",
                "missing_info": "supported_stage_b_skill",
                "next_step": "Use built-in strategy ids with backtest/optimize, or read-only strategy_meta.",
            }

        return Planner._date_or_freq_clarify_inputs(query=query, q_lower=q_lower)

    @staticmethod
    def _date_or_freq_clarify_inputs(*, query: str, q_lower: str) -> Optional[Dict[str, str]]:
        """倒置日期或非法 freq 的 fallback 槽。"""

        date_match = re.findall(r"(20\d{2}[-/]?\d{2}[-/]?\d{2})", query)
        if len(date_match) > 1:
            start = date_match[0].replace("-", "").replace("/", "")
            end = date_match[1].replace("-", "").replace("/", "")
            try:
                start_dt = datetime.datetime.strptime(start, "%Y%m%d")
                end_dt = datetime.datetime.strptime(end, "%Y%m%d")
                if start_dt > end_dt:
                    return {
                        "query": query,
                        "fallback_action": "clarify_required",
                        "reason": "invalid_date_range",
                        "hint": "Start date must be earlier than or equal to end date.",
                        "missing_info": "valid_date_range",
                        "next_step": "Provide a valid date range with start <= end.",
                    }
            except ValueError:
                return {
                    "query": query,
                    "fallback_action": "clarify_required",
                    "reason": "invalid_date_format",
                    "hint": "Date format should be eight digits or a dashed calendar date.",
                    "missing_info": "valid_date_format",
                    "next_step": "Use an eight-digit date or a dashed calendar date.",
                }

        if "freq=" in q_lower and not re.search(r"\b(1min|5min|15min|30min|60min|d|w|m)\b", query, flags=re.IGNORECASE):
            return {
                "query": query,
                "fallback_action": "clarify_required",
                "reason": "invalid_frequency_expression",
                "hint": "Supported freq: 1min/5min/15min/30min/60min/d/w/m.",
                "missing_info": "valid_frequency",
                "next_step": "Choose one freq in: 1min/5min/15min/30min/60min/d/w/m.",
            }
        return None

    def _extract_strategy_id(self, query: str) -> Optional[str]:
        """提取策略 ID。

        Notes
        -----
        该函数是“宽松匹配”，会忽略常见功能词，尝试抓取第一个
        可能代表策略名的 token。若无法可靠判断则返回 None。
        """

        ignored = {
            "list",
            "built",
            "builtin",
            "strategies",
            "strategy",
            "show",
            "get",
            "all",
            "in",
            "param",
            "parameter",
            "parameters",
            "optimize",
            "optimization",
            "backtest",
            "download",
            "refill",
            "run",
            "using",
            "with",
            "from",
            "please",
            "data",
            "local",
            "daily",
            "share",
            "shares",
            "stock",
            "stocks",
            "index",
            "screen",
            "search",
            "summary",
            "summarize",
        }
        normalized = unicodedata.normalize("NFKC", query)
        normalized_lower = normalized.lower()
        alias_map = self._get_strategy_alias_map()
        for alias, canonical in alias_map.items():
            if re.search(rf"(?<![a-z0-9_]){re.escape(alias)}(?![a-z0-9_])", normalized_lower):
                return canonical
        candidates = re.findall(r"\b([A-Za-z][A-Za-z0-9_]{1,})\b", normalized)
        for item in candidates:
            lower_item = item.lower()
            if lower_item not in ignored and len(lower_item) >= 3:
                return alias_map.get(lower_item, item)
        card_id = str((getattr(self, "_card_text", None) or {}).get("strategy_id") or "").strip()
        if card_id and card_id != str(query or "").strip():
            return self._extract_strategy_id(card_id)
        return None

    def _get_strategy_alias_map(self) -> Dict[str, str]:
        """构建内置策略别名映射。"""

        if self._strategy_alias_map is not None:
            return self._strategy_alias_map
        alias_map: Dict[str, str] = {}
        try:
            import qteasy as qt

            built_ins = qt.built_in_list()
            for strategy_id in built_ins:
                sid = str(strategy_id).strip()
                if not sid:
                    continue
                alias_map[sid.lower()] = sid
                alias_map[sid.upper().lower()] = sid
        except Exception:
            # 无法读取内置策略列表时，保持空映射并回退到宽松 token 抽取。
            alias_map = {}
        self._strategy_alias_map = alias_map
        return alias_map

    @staticmethod
    def _extract_market_inputs(
        query: str,
        overrides: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """提取标的与时间参数。

        当前支持抽取：
        - 标的：`000001.SH/000001.SZ/000001.BJ`，或 6 位数字（默认补 `.SH`）；
        - 日期：八位数字、带分隔符的同一天，以及今年、某一年；
        - 频率：`1min/5min/15min/30min/60min/d/w/m`。中文频率由填槽层读取。

        返回值仅包含命中的字段，未命中的字段由技能内部使用默认值。
        ``overrides`` 里已确认的 shares/start/end/freq 盖过问句中先出现的旧值。

        Parameters
        ----------
        query : str
            用户问句或拼进槽之后的文本。
        overrides : dict, optional
            已确认槽。非空键优先于正则第一次命中。

        Returns
        -------
        dict
            命中的标的、日期与频率。
        """

        result: Dict[str, Any] = {}
        year_range = re.search(
            r"(20\d{2})\s*年?\s*(?:[~\-–—]|至|到|to)\s*(20\d{2})\s*年?",
            query,
            flags=re.IGNORECASE,
        )
        if year_range:
            y1 = int(year_range.group(1))
            y2 = int(year_range.group(2))
            if y1 <= y2:
                result["start"] = f"{y1:04d}0101"
                result["end"] = f"{y2:04d}1231"
        if "start" not in result:
            today = datetime.date.today()
            if "今年" in query:
                result["start"] = f"{today.year:04d}0101"
                result["end"] = f"{today.year:04d}1231"
            else:
                # 「到 2023 年」只给结束日。单独的「2023年」才是从元旦到年末。
                end_bound = re.search(
                    r"(?:到|至|until|\bto\b)\s*(20\d{2})\s*年?",
                    query,
                    flags=re.IGNORECASE,
                )
                full_year = re.search(r"(20\d{2})\s*年", query)
                if end_bound is not None and (
                    full_year is None or end_bound.group(1) == full_year.group(1)
                ):
                    year = int(end_bound.group(1))
                    result["end"] = f"{year:04d}1231"
                elif full_year is not None:
                    year = int(full_year.group(1))
                    result["start"] = f"{year:04d}0101"
                    result["end"] = f"{year:04d}1231"
        alias_map = {
            "沪深300": "000300.SH",
            "csi300": "000300.SH",
            "csi 300": "000300.SH",
        }
        q_lower = query.lower()
        for alias, code in alias_map.items():
            if alias.lower() in q_lower or alias in query:
                result["shares"] = code
                break
        symbol_match = re.search(r"(\d{6}\.(?:SH|SZ|BJ))", query, flags=re.IGNORECASE)
        if symbol_match:
            result["shares"] = symbol_match.group(1).upper()
        elif "shares" not in result:
            short_symbol = re.search(r"\b(\d{6})\b", query)
            if short_symbol:
                # 阶段A的简化假设：纯6位代码优先按 SH 处理。
                result["shares"] = short_symbol.group(1) + ".SH"
        if "start" not in result:
            date_match = re.findall(r"(20\d{2}[-/]?\d{2}[-/]?\d{2})", query)
            if date_match:
                result["start"] = date_match[0].replace("-", "").replace("/", "")
                if len(date_match) > 1:
                    result["end"] = date_match[1].replace("-", "").replace("/", "")
        freq_match = re.search(r"\b(1min|5min|15min|30min|60min|d|w|m)\b", query, flags=re.IGNORECASE)
        if freq_match:
            result["freq"] = freq_match.group(1)
        for key in ("shares", "start", "end", "freq"):
            if not overrides:
                break
            value = overrides.get(key)
            if value not in (None, ""):
                result[key] = value
        return result
