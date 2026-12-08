# coding=utf-8
# ======================================
# File: contracts.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-04-15
# Desc:
# qteasy AI 外壳核心契约定义，统一
# 计划、执行、技能输出的数据结构。
# ======================================

"""qteasy AI 外壳核心契约定义。

本模块是阶段A的“统一数据语言”，用于约束：

1. 规划层（Planner）如何表达待执行计划；
2. 执行层（Executor）如何记录执行过程；
3. 技能层（Skills）如何返回结构化结果；
4. 前端层（Notebook/CLI）如何稳定解析输出。

设计原则：
- 结构化优先：避免自由文本导致解析歧义；
- 向前兼容：新增字段可扩展，已有字段语义尽量稳定；
- 可追溯：plan_id/run_id 和时间戳贯穿全链路。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4


def _utc_now_iso() -> str:
    """返回当前 UTC 时间的 ISO 字符串。

    Notes
    -----
    统一采用 UTC + `Z` 的字符串形式，避免本地时区差异导致
    的日志排序与跨机器调试问题。
    """

    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


@dataclass
class SkillSideEffects:
    """技能副作用描述。

    该结构用于在 ToolPlan 阶段明确告知用户：
    当前技能是否会触发网络、写文件、修改本地状态或重计算。
    在阶段B接入高副作用技能后，该结构会成为“确认执行”的关键依据。
    """

    network: bool = False
    filesystem_write: bool = False
    local_state_change: bool = False
    heavy_compute: bool = False
    description: str = ""


@dataclass(frozen=True)
class Wire:
    """步骤之间的一条线：payload 键、Python 类型名，数组可再加 dtype。

    组图时对象还没算出来，所以这里记类型的稳定名字，不做 ``isinstance``。
    """

    key: str
    py_type: str
    dtype: str = ""


@dataclass
class SkillMetadata:
    """技能元数据契约。

    一个技能最核心的“自描述信息”。
    Planner/Executor/前端都依赖该结构判断：
    - 技能能做什么（summary）；
    - 需要什么输入（inputs_schema）；
    - 返回什么输出（outputs_schema）；
    - 风险与依赖（side_effects / required_capabilities）；
    - 对应 qteasy 的确定性入口（qteasy_entrypoints）；
    - 人读预期产物（expected_artifact），供 plan.md 投影。
    """

    name: str
    version: str
    summary: str
    inputs_schema: Dict[str, Any]
    outputs_schema: Dict[str, Any]
    side_effects: SkillSideEffects = field(default_factory=SkillSideEffects)
    required_capabilities: List[str] = field(default_factory=list)
    qteasy_entrypoints: List[str] = field(default_factory=list)
    skill_kind: str = "api"
    """技能子标签：``api``（默认 L1 原子）、``guide``（环境引导）、``insight``（只读归因）。"""
    expected_artifact: str = ""
    """plan.md 人读预期：产物形态与 Artifacts 位置。空串时由渲染器用 summary 与入口名合成。"""
    any_of: List[List[str]] = field(default_factory=list)
    """每组至少填一个。组内全空时追问，填上任意一个即通过。"""
    consumes: Optional[Tuple[Wire, ...]] = None
    """必须从上游读到的线。``None`` 表示这条边不参加检查；空元组表示不读上游产物。"""
    produces: Optional[Tuple[Wire, ...]] = None
    """形状开关没写时交出的线。``None`` 表示不参加检查；空元组表示没有可传递的产物。"""
    produces_when: Dict[str, Dict[str, Tuple[Wire, ...]]] = field(default_factory=dict)
    """某个入参取某值时改交哪些线。键是入参名，内层键是取值记号。"""
    consumes_any: Optional[Tuple[Wire, ...]] = None
    """备选线：组内有一条能从依赖里找到即可。"""
    consumes_any_when: Dict[str, Dict[str, Tuple[Wire, ...]]] = field(default_factory=dict)
    """某个入参为空或取某值时，再要求备选组里有一条能接上。空串记号表示该入参没填。"""


@dataclass
class ToolStep:
    """计划中的单步调用。

    ToolPlan 可由一个或多个 ToolStep 组成。A0 起支持最小 DAG 字段：
    - `depends_on`：依赖前置步骤；
    - `run_if`：条件执行表达式（最小语义）；
    - `on_fail`：失败策略（stop/continue/retry）。
    """

    step_id: str
    skill_name: str
    inputs: Dict[str, Any]
    side_effects: SkillSideEffects = field(default_factory=SkillSideEffects)
    estimated_cost: str = "low"
    depends_on: List[str] = field(default_factory=list)
    run_if: str = ""
    on_fail: str = "stop"
    retry_limit: int = 0
    slot_decls: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolPlan:
    """工具调用计划。

    ToolPlan 是用户可审阅的“执行合同”。
    任何高副作用动作都应先转成 ToolPlan，再交由用户确认后执行。
    """

    plan_id: str
    user_query: str
    steps: List[ToolStep]
    assumptions: Dict[str, Any] = field(default_factory=dict)
    planner_trace: Dict[str, Any] = field(default_factory=dict)
    execution_mode: str = "dry_run"
    mode: str = "plan"
    created_at: str = field(default_factory=_utc_now_iso)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "ToolPlan":
        """从 ``runs/`` JSON 的 plan 对象反序列化。

        Parameters
        ----------
        raw : dict
            Executor 落盘的 plan 字典。

        Returns
        -------
        ToolPlan
            可交给 Executor 的计划。
        """

        steps: List[ToolStep] = []
        for item in raw.get("steps") or []:
            if not isinstance(item, dict):
                continue
            side_raw = item.get("side_effects") or {}
            if not isinstance(side_raw, dict):
                side_raw = {}
            steps.append(
                ToolStep(
                    step_id=str(item.get("step_id") or ""),
                    skill_name=str(item.get("skill_name") or ""),
                    inputs=dict(item.get("inputs") or {}),
                    side_effects=SkillSideEffects(
                        network=bool(side_raw.get("network")),
                        filesystem_write=bool(side_raw.get("filesystem_write")),
                        local_state_change=bool(side_raw.get("local_state_change")),
                        heavy_compute=bool(side_raw.get("heavy_compute")),
                        description=str(side_raw.get("description") or ""),
                    ),
                    estimated_cost=str(item.get("estimated_cost") or "low"),
                    depends_on=list(item.get("depends_on") or []),
                    run_if=str(item.get("run_if") or ""),
                    on_fail=str(item.get("on_fail") or "stop"),
                    retry_limit=int(item.get("retry_limit") or 0),
                )
            )
            # 旧计划里的 slot_decls 读出来即丢，新步骤不再写入。
            item.get("slot_decls")
        return cls(
            plan_id=str(raw.get("plan_id") or ""),
            user_query=str(raw.get("user_query") or ""),
            steps=steps,
            assumptions=dict(raw.get("assumptions") or {}),
            planner_trace=dict(raw.get("planner_trace") or {}),
            execution_mode=str(raw.get("execution_mode") or "dry_run"),
            mode=str(raw.get("mode") or "plan"),
            created_at=str(raw.get("created_at") or _utc_now_iso()),
        )


@dataclass
class StrategyParameterSpec:
    """StrategySpec 中的单个可调参数。"""

    name: str
    default: Any
    range: List[Any] = field(default_factory=list)
    par_type: str = "int"
    opt_tag: int = 1


@dataclass
class StrategySpec:
    """NL→代码 的机器可读策略规格（阶段 D）。

    歧义规则必须进入 ``assumptions``，禁止 silently 编造标的池或信号类型。
    """

    signal_type: str
    run_freq: str
    run_timing: str
    asset_pool: str
    htypes: List[str]
    window_length: int
    use_latest_data_cycle: bool
    parameters: List[Dict[str, Any]]
    risk_decl: Dict[str, Any]
    template_id: str
    assumptions: List[str]
    source_query: str
    invest_start: str = ""
    invest_end: str = ""
    class_name: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """转为 JSON 友好字典。"""

        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "StrategySpec":
        """从字典恢复规格。"""

        payload = dict(raw or {})
        return cls(
            signal_type=str(payload.get("signal_type") or ""),
            run_freq=str(payload.get("run_freq") or "d"),
            run_timing=str(payload.get("run_timing") or "close"),
            asset_pool=str(payload.get("asset_pool") or ""),
            htypes=list(payload.get("htypes") or []),
            window_length=int(payload.get("window_length") or 0),
            use_latest_data_cycle=bool(payload.get("use_latest_data_cycle")),
            parameters=list(payload.get("parameters") or []),
            risk_decl=dict(payload.get("risk_decl") or {}),
            template_id=str(payload.get("template_id") or ""),
            assumptions=list(payload.get("assumptions") or []),
            source_query=str(payload.get("source_query") or ""),
            invest_start=str(payload.get("invest_start") or ""),
            invest_end=str(payload.get("invest_end") or ""),
            class_name=str(payload.get("class_name") or ""),
        )


@dataclass
class SkillError:
    """技能错误信息。

    统一错误格式可支持：
    - 前端稳定展示；
    - 自动化统计和告警；
    - 后续错误恢复策略（按 code 分流）。
    """

    code: str
    message: str
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass
class SkillResult:
    """技能统一输出结构。

    约定输出字段：
    - `metrics`：可直接用于统计/排序/评估；
    - `data_summary`：用于快速理解数据规模、区间和质量；
    - `artifacts`：图像、报表、文件路径等可复用产物；
    - `payload`：具体业务载荷（按技能扩展）。
    """

    ok: bool
    skill_name: str
    run_id: str
    inputs_echo: Dict[str, Any] = field(default_factory=dict)
    artifacts: List[Dict[str, Any]] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)
    data_summary: Dict[str, Any] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    error: Optional[SkillError] = None
    payload: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """转为技能 handler 统一返回的字典。"""

        return {
            "ok": self.ok,
            "skill_name": self.skill_name,
            "run_id": self.run_id,
            "inputs_echo": self.inputs_echo,
            "metrics": self.metrics,
            "data_summary": self.data_summary,
            "payload": self.payload,
            "warnings": self.warnings,
            "error": None if self.error is None else self.error.__dict__,
            "artifacts": self.artifacts,
        }


@dataclass
class PlanStepRecord:
    """执行记录中的单步结果。

    一个 step 一条记录，保留开始/结束时间和结果快照，
    便于后续复盘“哪一步耗时、哪一步失败、失败时输入是什么”。
    """

    step_id: str
    skill_name: str
    started_at: str
    ended_at: str
    result: Dict[str, Any]


@dataclass
class PlanExecutionRecord:
    """计划执行记录。

    该结构是 runs 落盘的核心主体，代表一次完整执行会话。
    """

    run_id: str
    plan_id: str
    status: str
    mode: str
    created_at: str
    steps: List[PlanStepRecord] = field(default_factory=list)
    summary: Dict[str, Any] = field(default_factory=dict)


def new_plan_id() -> str:
    """生成 plan_id。

    Notes
    -----
    使用短 uuid 主要考虑可读性（日志、终端、文件名都更简洁）。
    """

    return f"plan_{uuid4().hex[:12]}"


def new_run_id() -> str:
    """生成 run_id。"""

    return f"run_{uuid4().hex[:12]}"


def to_dict(data: Any) -> Dict[str, Any]:
    """将 dataclass 契约对象转换为字典。

    Parameters
    ----------
    data : Any
        dataclass 实例或字典。

    Returns
    -------
    Dict[str, Any]
        序列化后的标准字典。

    Raises
    ------
    TypeError
        当传入对象既不是 dataclass 也不是 dict 时抛出。
    """

    if hasattr(data, "__dataclass_fields__"):
        return asdict(data)
    if isinstance(data, dict):
        return data
    raise TypeError(f"Unsupported data type for serialization: {type(data).__name__}")
