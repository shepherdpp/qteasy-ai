# coding=utf-8
# ======================================
# File: session.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-09-05
# Desc:
# 多轮 ConversationState：messages[] + 单 Task 落盘。
# ======================================

"""闭合 Job 的多轮会话状态。

权威字段：``session_id`` / ``task`` / ``messages`` / ``attachments`` / ``agent_auto``
/ ``ask_plain_language`` 加可选用户标签 ``name``（不是 DTO 投影）。
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .human_card import HUMAN_CARD_KINDS, SKIP_MESSAGE_KINDS, normalize_card_kind
from .memory_store import MemoryStore, _json_safe
from .session_attachments import normalize_attachment, remove_session_blob_dir

SLOT_SOURCES = frozenset({"user", "profile", "env_facts", "default", "extracted"})
VISIBLE_MESSAGE_KINDS = HUMAN_CARD_KINDS
_SKIP_MESSAGE_KINDS = SKIP_MESSAGE_KINDS
TASK_STATUSES = frozenset({"clarifying", "ready", "running", "done", "cancelled"})
STATE_KEYS = frozenset({
    "session_id",
    "task",
    "messages",
    "attachments",
    "agent_auto",
    "ask_plain_language",
    "name",
})
_NAME_MAX = 80
STALE_RUNNING_NOTICE = "Execution interrupted. Confirm again to retry, or start a new topic."


@dataclass
class _LiveSnap:
    """进程内活执行快照：计时、步态、步内进度。不落盘。"""

    started_at: float
    generation: str = ""
    task_id: str = ""
    backgrounded: bool = False
    cancel_event: threading.Event = field(default_factory=threading.Event)
    steps: List[Dict[str, Any]] = field(default_factory=list)
    step_index: int = 0
    step_total: int = 0
    progress: Optional[Dict[str, Any]] = None


_LIVE_RUNNING: Dict[str, _LiveSnap] = {}
_LIVE_LOCK = threading.Lock()
_CANCELLED_TASK_IDS: set = set()
_DEFERRED_RUNS: Dict[str, str] = {}

CANCEL_RUN_NOTICE = (
    "Run cancelled. You can send another request. A step already inside the engine "
    "may finish; its result will not update this session."
)
BACKGROUND_RUN_NOTICE = (
    "This run continues in the background. You can ask or plan something else. "
    "A new run starts after this one finishes."
)
DEFERRED_RUN_NOTICE = "A run is still in progress. This request will start after it finishes."
DEFERRED_REPLACED_NOTICE = (
    "A run is still in progress. This request replaces the one already waiting "
    "and will start after the current run finishes."
)


def _normalize_live_steps(steps: Optional[List[Any]]) -> List[Dict[str, Any]]:
    """plan 步清单 → 快照 steps（默认 pending）。"""

    out: List[Dict[str, Any]] = []
    for raw in steps or []:
        if isinstance(raw, dict):
            step_id = str(raw.get("step_id") or "")
            skill_name = str(raw.get("skill_name") or "")
            status = str(raw.get("status") or "pending") or "pending"
            ok = raw.get("ok")
        else:
            step_id = str(getattr(raw, "step_id", "") or "")
            skill_name = str(getattr(raw, "skill_name", "") or "")
            status = "pending"
            ok = None
        out.append(
            {
                "step_id": step_id,
                "skill_name": skill_name,
                "status": status,
                "ok": ok,
            }
        )
    return out


def register_live_running(
    session_id: str,
    steps: Optional[List[Any]] = None,
    task_id: str = "",
) -> str:
    """登记本进程正在执行的 session；首次记下 started_at，重复登记不覆盖。

    Returns
    -------
    str
        本次 generation。空 session_id 返回空串。
    """

    sid = str(session_id or "").strip()
    if not sid:
        return ""
    with _LIVE_LOCK:
        existing = _LIVE_RUNNING.get(sid)
        if existing is not None:
            if steps is not None:
                existing.steps = _normalize_live_steps(steps)
                existing.step_total = len(existing.steps)
            if task_id and not existing.task_id:
                existing.task_id = str(task_id)
            return existing.generation
        snap = _LiveSnap(
            started_at=time.monotonic(),
            generation=uuid.uuid4().hex,
            task_id=str(task_id or ""),
        )
        if steps is not None:
            snap.steps = _normalize_live_steps(steps)
            snap.step_total = len(snap.steps)
        _LIVE_RUNNING[sid] = snap
        return snap.generation


def clear_live_running(session_id: str, generation: Optional[str] = None) -> None:
    """清除本进程活执行登记。generation 不匹配时保留更新的 run。"""

    sid = str(session_id or "").strip()
    with _LIVE_LOCK:
        snap = _LIVE_RUNNING.get(sid)
        if snap is None:
            return
        if generation is not None and snap.generation != str(generation):
            return
        _LIVE_RUNNING.pop(sid, None)


def live_generation(session_id: str) -> str:
    """当前 live generation；没有则空串。"""

    snap = _LIVE_RUNNING.get(str(session_id or "").strip())
    return str(snap.generation) if snap is not None else ""


def live_task_id(session_id: str) -> str:
    """当前 live 绑定的 task id；没有则空串。"""

    snap = _LIVE_RUNNING.get(str(session_id or "").strip())
    return str(snap.task_id) if snap is not None else ""


def live_cancel_event(session_id: str) -> Optional[threading.Event]:
    """当前 live 的取消事件。Stop 置位后，执行线程里的检查函数会返回真。"""

    snap = _LIVE_RUNNING.get(str(session_id or "").strip())
    return snap.cancel_event if snap is not None else None


def is_live_backgrounded(session_id: str) -> bool:
    """该 live run 是否已放到后台（不锁 Composer）。"""

    snap = _LIVE_RUNNING.get(str(session_id or "").strip())
    return bool(snap is not None and snap.backgrounded)


def mark_live_background(session_id: str) -> bool:
    """把当前 live run 标为后台。没有 live 时返回假。"""

    with _LIVE_LOCK:
        snap = _LIVE_RUNNING.get(str(session_id or "").strip())
        if snap is None:
            return False
        snap.backgrounded = True
        return True


def note_cancelled_task(task_id: str) -> None:
    """记下已取消的 task id，迟到回写必须丢弃。"""

    tid = str(task_id or "").strip()
    if tid:
        _CANCELLED_TASK_IDS.add(tid)


def task_was_cancelled(task_id: str) -> bool:
    """该 task id 是否已被 Stop 取消。"""

    return str(task_id or "").strip() in _CANCELLED_TASK_IDS


def request_live_cancel(session_id: str) -> str:
    """置取消事件、记下 task id，并清掉当前 live。返回被取消的 task id。"""

    sid = str(session_id or "").strip()
    with _LIVE_LOCK:
        snap = _LIVE_RUNNING.get(sid)
        task_id = str(snap.task_id) if snap is not None else ""
        if task_id:
            _CANCELLED_TASK_IDS.add(task_id)
        if snap is not None:
            snap.cancel_event.set()
        _LIVE_RUNNING.pop(sid, None)
        _DEFERRED_RUNS.pop(sid, None)
        return task_id


def set_deferred_run(session_id: str, plan_id: str) -> bool:
    """记下一条等待中的 execute。已有等待时覆盖，返回是否发生覆盖。"""

    sid = str(session_id or "").strip()
    pid = str(plan_id or "").strip()
    if not sid or not pid:
        return False
    with _LIVE_LOCK:
        replaced = sid in _DEFERRED_RUNS
        _DEFERRED_RUNS[sid] = pid
        return replaced


def pop_deferred_run(session_id: str) -> str:
    """取出并清除等待中的 plan_id。没有则空串。"""

    with _LIVE_LOCK:
        return str(_DEFERRED_RUNS.pop(str(session_id or "").strip(), "") or "")


def is_live_running(session_id: str) -> bool:
    """该 session 是否有进程内未结束的执行。"""

    return str(session_id or "").strip() in _LIVE_RUNNING


def live_elapsed_s(session_id: str) -> Optional[int]:
    """活执行已过秒数；未登记返回 None。"""

    snap = _LIVE_RUNNING.get(str(session_id or "").strip())
    if snap is None:
        return None
    return max(0, int(time.monotonic() - snap.started_at))


def live_snapshot(session_id: str) -> Optional[Dict[str, Any]]:
    """GET / heartbeat 用的活执行投影；未登记返回 None。"""

    sid = str(session_id or "").strip()
    with _LIVE_LOCK:
        snap = _LIVE_RUNNING.get(sid)
        if snap is None:
            return None
        out: Dict[str, Any] = {
            "elapsed_s": max(0, int(time.monotonic() - snap.started_at)),
            "step_index": snap.step_index,
            "step_total": snap.step_total,
            "steps": [dict(row) for row in snap.steps],
            "backgrounded": bool(snap.backgrounded),
            "blocks_composer": not bool(snap.backgrounded),
            "task_id": str(snap.task_id or ""),
        }
        if snap.progress:
            out["progress"] = dict(snap.progress)
        return out


def mark_live_step_start(
    session_id: str,
    *,
    step_id: str,
    skill_name: str,
    index: int,
    total: int,
) -> None:
    """步开始：当前步 running，清掉上一步 progress。"""

    sid = str(session_id or "").strip()
    with _LIVE_LOCK:
        snap = _LIVE_RUNNING.get(sid)
        if snap is None:
            return
        snap.step_index = int(index)
        snap.step_total = int(total)
        snap.progress = None
        found = False
        for row in snap.steps:
            if str(row.get("step_id") or "") == str(step_id):
                row["status"] = "running"
                if skill_name:
                    row["skill_name"] = skill_name
                found = True
                break
        if not found:
            snap.steps.append(
                {
                    "step_id": str(step_id),
                    "skill_name": str(skill_name or ""),
                    "status": "running",
                    "ok": None,
                }
            )


def mark_live_step_end(
    session_id: str,
    *,
    step_id: str,
    status: str,
    ok: Any = None,
) -> None:
    """步结束：写入 done / error / skipped，清 progress。"""

    sid = str(session_id or "").strip()
    with _LIVE_LOCK:
        snap = _LIVE_RUNNING.get(sid)
        if snap is None:
            return
        snap.progress = None
        for row in snap.steps:
            if str(row.get("step_id") or "") == str(step_id):
                row["status"] = str(status or "done")
                row["ok"] = ok
                return
        snap.steps.append(
            {
                "step_id": str(step_id),
                "skill_name": "",
                "status": str(status or "done"),
                "ok": ok,
            }
        )


def mark_live_progress(
    session_id: str,
    *,
    done: int,
    total: int,
    label: str = "",
) -> None:
    """步内 tqdm 进度写入快照。"""

    sid = str(session_id or "").strip()
    with _LIVE_LOCK:
        snap = _LIVE_RUNNING.get(sid)
        if snap is None:
            return
        snap.progress = {
            "done": int(done),
            "total": int(total),
            "label": str(label or ""),
        }


def _new_task_id() -> str:
    """生成短 task id。"""

    return "task_" + uuid.uuid4().hex[:12]


def _utc_now_iso() -> str:
    """UTC ISO 秒精度，末尾 ``Z``（与 ``saved_at`` 同写法）。"""

    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def normalize_message(raw: Any) -> Optional[Dict[str, Any]]:
    """把一条可见对话规范成 ``kind`` / ``text`` / ``payload``，可选 ``created_at``。

    Parameters
    ----------
    raw : Any
        原始消息。

    Returns
    -------
    dict or None
        非法或应跳过的 kind 返回 None。
    """

    if not isinstance(raw, dict):
        return None
    kind = normalize_card_kind(raw.get("kind"))
    if kind in _SKIP_MESSAGE_KINDS or not kind:
        return None
    if kind not in HUMAN_CARD_KINDS:
        return None
    text = str(raw.get("text") or "")
    payload = dict(raw.get("payload") or {}) if isinstance(raw.get("payload"), dict) else {}
    out: Dict[str, Any] = {"kind": kind, "text": text, "payload": payload}
    created = str(raw.get("created_at") or "").strip()
    if created:
        out["created_at"] = created
    return out


def _coerce_messages(raw: Any) -> List[Dict[str, Any]]:
    """从 JSON 恢复 messages 列表。"""

    out: List[Dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        row = normalize_message(item)
        if row is not None:
            out.append(row)
    return out


@dataclass
class Slot:
    """单个槽位：值、来源、是否已确认。不含 confidence。"""

    value: Any = None
    source: str = "user"
    confirmed: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """序列化为字典。"""

        source = self.source if self.source in SLOT_SOURCES else "user"
        return {"value": self.value, "source": source, "confirmed": bool(self.confirmed)}

    @classmethod
    def from_dict(cls, raw: Any) -> "Slot":
        """从字典恢复；丢弃 confidence 等未知键。"""

        data = raw if isinstance(raw, dict) else {"value": raw}
        source = str(data.get("source") or "user")
        if source not in SLOT_SOURCES:
            source = "user"
        return cls(
            value=data.get("value"),
            source=source,
            confirmed=bool(data.get("confirmed", False)),
        )


@dataclass
class Task:
    """当前闭合办事（1.0 同时最多一个）。"""

    id: str = ""
    user_query: str = ""
    job: str = ""
    flags: Dict[str, Any] = field(default_factory=dict)
    status: str = ""
    slots: Dict[str, Slot] = field(default_factory=dict)
    missing: List[str] = field(default_factory=list)
    pending_clarification: Optional[Dict[str, Any]] = None
    clarify_round: int = 0
    fill_source: str = ""
    clarify_history: List[Dict[str, Any]] = field(default_factory=list)
    fill_record: Dict[str, Any] = field(default_factory=dict)
    fill_debug: List[Dict[str, Any]] = field(default_factory=list)
    parse_record: Dict[str, Any] = field(default_factory=dict)
    parse_debug: List[Dict[str, Any]] = field(default_factory=list)
    intent_history: List[Dict[str, Any]] = field(default_factory=list)
    intent_card_replies: List[Dict[str, Any]] = field(default_factory=list)
    intent_fetched: str = ""
    fill_outline: str = ""
    plan_id: str = ""
    revision: int = 0
    run_id: str = ""
    high_side_effect: bool = False

    def apply_slots(self, slots: Dict[str, Slot]) -> None:
        """覆盖全部槽。"""

        self.slots = dict(slots or {})

    def set_missing(self, names: List[str]) -> None:
        """写入 missing 并按副作用改 status。"""

        self.missing = [str(item) for item in (names or [])]
        if self.missing:
            if self.status not in {"running", "done", "cancelled"}:
                self.status = "clarifying"
        elif self.status == "clarifying" and not self.pending_clarification:
            if self.plan_id or self.job:
                self.status = "ready"

    def set_pending(self, value: Optional[Dict[str, Any]]) -> None:
        """写入待答澄清。"""

        self.pending_clarification = dict(value) if isinstance(value, dict) else None
        if self.pending_clarification or self.missing:
            if self.status not in {"running", "done", "cancelled"}:
                self.status = "clarifying"

    def cancel(self) -> None:
        """标为 cancelled 并清澄清。"""

        if self.status not in {"done", "cancelled"}:
            self.status = "cancelled"
        self.pending_clarification = None
        self.missing = []

    def mark_ready(self) -> None:
        """未终态则标 ready。"""

        if self.status not in {"running", "done", "cancelled"}:
            self.status = "ready"

    def mark_running(self) -> None:
        """标 running。"""

        self.status = "running"

    def mark_done(self) -> None:
        """未取消则标 done。"""

        if self.status != "cancelled":
            self.status = "done"

    def to_dict(self) -> Dict[str, Any]:
        """序列化 Task。"""

        status = str(self.status or "")
        if status not in TASK_STATUSES:
            status = ""
        return {
            "id": str(self.id or ""),
            "user_query": str(self.user_query or ""),
            "job": str(self.job or ""),
            "flags": dict(self.flags or {}),
            "status": status,
            "slots": {key: slot.to_dict() for key, slot in self.slots.items()},
            "missing": list(self.missing),
            "pending_clarification": dict(self.pending_clarification)
            if isinstance(self.pending_clarification, dict)
            else None,
            "clarify_round": int(self.clarify_round or 0),
            "fill_source": str(self.fill_source or ""),
            "clarify_history": [dict(item) for item in (self.clarify_history or []) if isinstance(item, dict)],
            "fill_record": dict(self.fill_record or {}),
            "fill_debug": [dict(item) for item in (self.fill_debug or []) if isinstance(item, dict)],
            "parse_record": dict(self.parse_record or {}),
            "parse_debug": [dict(item) for item in (self.parse_debug or []) if isinstance(item, dict)],
            "intent_history": [dict(item) for item in (self.intent_history or []) if isinstance(item, dict)],
            "intent_card_replies": [
                dict(item) for item in (self.intent_card_replies or []) if isinstance(item, dict)
            ],
            "intent_fetched": str(self.intent_fetched or ""),
            "fill_outline": str(self.fill_outline or ""),
            "plan_id": str(self.plan_id or ""),
            "revision": int(self.revision or 0),
            "run_id": str(self.run_id or ""),
            "high_side_effect": bool(self.high_side_effect),
        }

    @classmethod
    def from_dict(cls, raw: Any) -> Optional["Task"]:
        """从字典恢复；非法则 None。"""

        if not isinstance(raw, dict) or not raw:
            return None
        slots_raw = raw.get("slots") if isinstance(raw.get("slots"), dict) else {}
        slots = {str(key): Slot.from_dict(value) for key, value in slots_raw.items()}
        pending = raw.get("pending_clarification")
        if not isinstance(pending, dict):
            pending = None
        status = str(raw.get("status") or "")
        if status not in TASK_STATUSES:
            status = ""
        flags = raw.get("flags") if isinstance(raw.get("flags"), dict) else {}
        return cls(
            id=str(raw.get("id") or "") or _new_task_id(),
            user_query=str(raw.get("user_query") or ""),
            job=str(raw.get("job") or ""),
            flags=dict(flags),
            status=status,
            slots=slots,
            missing=[str(item) for item in (raw.get("missing") or [])],
            pending_clarification=pending,
            clarify_round=int(raw.get("clarify_round") or 0),
            fill_source=str(raw.get("fill_source") or ""),
            clarify_history=[
                dict(item) for item in (raw.get("clarify_history") or []) if isinstance(item, dict)
            ],
            fill_record=dict(raw.get("fill_record") or {}) if isinstance(raw.get("fill_record"), dict) else {},
            fill_debug=[dict(item) for item in (raw.get("fill_debug") or []) if isinstance(item, dict)],
            parse_record=dict(raw.get("parse_record") or {}) if isinstance(raw.get("parse_record"), dict) else {},
            parse_debug=[dict(item) for item in (raw.get("parse_debug") or []) if isinstance(item, dict)],
            intent_history=[dict(item) for item in (raw.get("intent_history") or []) if isinstance(item, dict)],
            intent_card_replies=[
                dict(item) for item in (raw.get("intent_card_replies") or []) if isinstance(item, dict)
            ],
            intent_fetched=str(raw.get("intent_fetched") or ""),
            fill_outline=str(raw.get("fill_outline") or ""),
            plan_id=str(raw.get("plan_id") or ""),
            revision=int(raw.get("revision") or 0),
            run_id=str(raw.get("run_id") or ""),
            high_side_effect=bool(raw.get("high_side_effect", False)),
        )


def _migrate_task_from_flat(data: Dict[str, Any]) -> Optional[Task]:
    """把旧扁平字段收成一个 Task。"""

    intent = data.get("active_intent") if isinstance(data.get("active_intent"), dict) else None
    job = str((intent or {}).get("job") or "")
    flags = dict((intent or {}).get("flags") or {}) if intent else {}
    slots_raw = data.get("slots") if isinstance(data.get("slots"), dict) else {}
    slots = {str(key): Slot.from_dict(value) for key, value in slots_raw.items()}
    pending = data.get("pending_clarification")
    if not isinstance(pending, dict):
        pending = None
    missing = [str(item) for item in (data.get("missing") or [])]
    plan_id = str(data.get("current_plan_id") or "")
    query = str(data.get("original_query") or "")
    complete = bool(data.get("task_complete", False))
    if not job and not plan_id and not pending and not slots and not query:
        return None
    if pending or missing:
        status = "clarifying"
    elif complete:
        status = "done"
    elif plan_id:
        status = "ready"
    elif job:
        status = "ready"
    else:
        status = ""
    return Task(
        id=_new_task_id(),
        user_query=query,
        job=job,
        flags=flags,
        status=status,
        slots=slots,
        missing=missing,
        pending_clarification=pending,
        clarify_round=int(data.get("clarify_round") or 0),
        plan_id=plan_id,
    )


def _user_texts(messages: List[Dict[str, Any]]) -> List[str]:
    """抽出 ``user_text`` 正文，保持时间顺序。"""

    out: List[str] = []
    for row in messages or []:
        if str(row.get("kind") or "") != "user_text":
            continue
        text = str(row.get("text") or "").strip()
        if text:
            out.append(text)
    return out


def _new_web_session_id() -> str:
    """工作台会话 id：``web-``、毫秒的 base36、4 位十六进制。均可做文件名。"""

    alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
    number = int(time.time() * 1000)
    chars: List[str] = []
    if number <= 0:
        chars.append("0")
    else:
        while number:
            number, rem = divmod(number, 36)
            chars.append(alphabet[rem])
        chars.reverse()
    return "web-" + "".join(chars) + uuid.uuid4().hex[:4]


def clip_session_name(raw: Any) -> str:
    """规范化用户标签：去空白，最长 80。空串表示回退默认。"""

    return str(raw or "").strip()[:_NAME_MAX]


def _plan_fact_text(text: str) -> str:
    """计划卡上用来判断槽位是否变化的事实行。

    Artifact、风险和执行提示不参与比较。没有这些行时，正文本身就是事实。
    """

    kept: List[str] = []
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if (
            stripped.startswith("Artifact:")
            or stripped.startswith("Risk:")
            or stripped.startswith("To execute")
            or stripped.startswith("To discuss only")
            or stripped == "Plan ready."
            or stripped.startswith("plan_id:")
        ):
            continue
        if stripped:
            kept.append(stripped)
    return "\n".join(kept)


@dataclass
class ConversationState:
    """一次会话：日志 + 至多一个 Task。"""

    session_id: str
    task: Optional[Task] = None
    messages: List[Dict[str, Any]] = field(default_factory=list)
    attachments: List[Dict[str, Any]] = field(default_factory=list)
    agent_auto: bool = False
    ask_plain_language: bool = False
    name: str = ""

    @classmethod
    def empty(cls, session_id: str) -> "ConversationState":
        """新建空会话。"""

        return cls(session_id=str(session_id or "").strip() or "default")

    def to_dict(self) -> Dict[str, Any]:
        """只写权威字段 + 可选 ``name``。"""

        return {
            "session_id": self.session_id,
            "task": self.task.to_dict() if self.task is not None else None,
            "messages": list(self.messages),
            "attachments": list(self.attachments),
            "agent_auto": bool(self.agent_auto),
            "ask_plain_language": bool(self.ask_plain_language),
            "name": clip_session_name(self.name),
        }

    @classmethod
    def from_dict(cls, raw: Any, *, session_id: str = "") -> "ConversationState":
        """从 JSON 恢复；忽略未知键；扁平旧字段降级为 task。"""

        data = raw if isinstance(raw, dict) else {}
        sid = str(data.get("session_id") or session_id or "").strip() or "default"
        # attachments：会话上下文槽；Ask/Plan/Agent 消费层本阶段未接线。
        attachments: List[Dict[str, Any]] = []
        for item in data.get("attachments") or []:
            att = normalize_attachment(item)
            if att is not None:
                attachments.append(att)
        task = Task.from_dict(data.get("task"))
        if task is None:
            task = _migrate_task_from_flat(data)
        elif task.clarify_round == 0:
            top = int(data.get("clarify_round") or 0)
            if top:
                task.clarify_round = top
        return cls(
            session_id=sid,
            task=task,
            messages=_coerce_messages(data.get("messages")),
            attachments=attachments,
            agent_auto=bool(data.get("agent_auto", False)),
            ask_plain_language=bool(data.get("ask_plain_language", False)),
            name=clip_session_name(data.get("name")),
        )

    def task_status(self) -> str:
        """当前 Task 状态；无 Task 为空串。"""

        if self.task is None:
            return ""
        return str(self.task.status or "")

    def task_incomplete(self) -> bool:
        """仅 clarifying 为未完成（PlanReady 不是 incomplete）。"""

        return self.task_status() == "clarifying"

    def set_slot(self, name: str, value: Any, *, source: str, confirmed: bool) -> None:
        """写入或覆盖一个槽；无 Task 则忽略。"""

        if self.task is None:
            return
        self.task.slots[str(name)] = Slot(value=value, source=source, confirmed=confirmed)

    def start_task(self, *, query: str, job: str = "", flags: Optional[Dict[str, Any]] = None) -> Task:
        """开一个新 Task。"""

        self.task = Task(
            id=_new_task_id(),
            user_query=str(query or ""),
            job=str(job or ""),
            flags=dict(flags or {}),
            status="ready",
        )
        return self.task

    def cancel_task(self) -> None:
        """将当前 Task 标为 cancelled。"""

        if self.task is None:
            return
        self.task.cancel()

    def heal_stale_running(self, *, live: bool = False) -> bool:
        """孤儿 ``running`` 降为 ``ready`` 并追加 notice；不续跑。"""

        if live or self.task is None or self.task.status != "running":
            return False
        self.task.status = "ready"
        self.append_messages(
            [
                {
                    "kind": "mode_notice",
                    "text": STALE_RUNNING_NOTICE,
                    "payload": {"reason": "stale_running"},
                }
            ]
        )
        return True

    def append_user_text(self, query: str) -> None:
        """Composer 原文写入 messages（控件路径不要调用）。"""

        text = str(query or "").strip()
        if not text:
            return
        self.append_messages([{"kind": "user_text", "text": text, "payload": {}}])

    @staticmethod
    def _message_dedupe_key(row: Dict[str, Any]) -> tuple:
        """去重键：同文案但不同 plan_id/run_id 视为不同条。"""

        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        return (
            row.get("kind"),
            row.get("text"),
            str(payload.get("plan_id") or ""),
            str(payload.get("run_id") or ""),
        )

    def append_messages(self, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """追加可见对话；尾部同 kind+text+plan/run 跳过。最多 120 条。

        同一 ``plan_id`` 的 ``plan_ready`` 就地替换。每次替换另追加一条
        ``Plan <plan_id> was updated.``，这句不走尾部去重。

        Parameters
        ----------
        rows : list of dict
            本轮消息。

        Returns
        -------
        list of dict
            追加后的 ``messages``。
        """

        seen = {self._message_dedupe_key(row) for row in self.messages[-8:]}
        for raw in rows or []:
            item = normalize_message(raw)
            if item is None:
                continue
            if not str(item.get("text") or "") and item.get("kind") != "error":
                continue
            if not str(item.get("created_at") or "").strip():
                item["created_at"] = _utc_now_iso()
            if str(item.get("kind") or "") == "plan_ready":
                pid = str((item.get("payload") or {}).get("plan_id") or "")
                replaced = False
                old_text = ""
                if pid:
                    for idx in range(len(self.messages) - 1, -1, -1):
                        row = self.messages[idx]
                        if str(row.get("kind") or "") != "plan_ready":
                            continue
                        old_pid = str((row.get("payload") or {}).get("plan_id") or "")
                        if old_pid == pid:
                            old_text = str(row.get("text") or "")
                            self.messages[idx] = item
                            replaced = True
                            break
                if replaced:
                    if _plan_fact_text(old_text) != _plan_fact_text(str(item.get("text") or "")):
                        notice = normalize_message(
                            {
                                "kind": "mode_notice",
                                "text": f"Plan {pid} was updated.",
                                "payload": {"plan_id": pid},
                                "created_at": _utc_now_iso(),
                            }
                        )
                        if notice is not None:
                            self.messages.append(notice)
                    continue
            if item.get("kind") != "user_text":
                key = self._message_dedupe_key(item)
                if key in seen:
                    continue
                seen.add(key)
            self.messages.append(item)
        self.messages = self.messages[-120:]
        return list(self.messages)

    def close_open_card(
        self,
        answer: str,
        *,
        status: str = "answered",
        answer_label: str = "",
        answers: Optional[List[Dict[str, Any]]] = None,
    ) -> bool:
        """就地关闭最近一张未答开卡（优先 clarify，其次 plan_ready）。

        Parameters
        ----------
        answer : str
            选项 id 或用户原文，写入 ``payload.answer``。多题时改看 ``answers``。
        status : str, optional
            ``answered`` 或 ``skipped``。
        answer_label : str, optional
            用户看见的标签。有则写入 ``payload.answer_label``。
        answers : list of dict, optional
            与题同一顺序。每项含 ``prompt`` / ``answer`` / ``answer_label``。
            只有一题时同时写入原来的 ``answer`` / ``answer_label``。

        Returns
        -------
        bool
            是否改写了一张卡。
        """

        text = str(answer or "").strip()
        label = str(answer_label or "").strip()
        packed = [item for item in (answers or []) if isinstance(item, dict)]
        mark = str(status or "answered").strip() or "answered"
        for kind in ("clarify", "plan_ready"):
            for row in reversed(self.messages):
                if str(row.get("kind") or "") != kind:
                    continue
                payload = dict(row.get("payload") or {}) if isinstance(row.get("payload"), dict) else {}
                if str(payload.get("status") or "") in {"answered", "skipped"}:
                    continue
                if packed:
                    payload["answers"] = [
                        {
                            "prompt": str(item.get("prompt") or ""),
                            "answer": str(item.get("answer") or ""),
                            "answer_label": str(item.get("answer_label") or ""),
                        }
                        for item in packed
                    ]
                    if len(packed) == 1:
                        one_text = str(packed[0].get("answer") or "").strip()
                        one_label = str(packed[0].get("answer_label") or "").strip()
                        if one_text:
                            payload["answer"] = one_text
                        if one_label:
                            payload["answer_label"] = one_label
                else:
                    if text:
                        payload["answer"] = text
                    if label:
                        payload["answer_label"] = label
                payload["status"] = mark
                row["payload"] = payload
                return True
        return False

    def rewind_from_user_index(self, message_index: int, *, discard: bool = False) -> Dict[str, Any]:
        """裁掉指定用户句之后的对话；不替换该句文本。

        Parameters
        ----------
        message_index : int
            ``messages`` 中目标 ``user_text`` 的下标。
        discard : bool, optional
            后缀含已执行 run 时须为 True，否则只报告需要确认。

        Returns
        -------
        dict
            ``ok`` / ``needs_confirm`` / ``executed_run_ids``。
        """

        idx = int(message_index)
        if idx < 0 or idx >= len(self.messages):
            return {"ok": False, "needs_confirm": False, "executed_run_ids": [], "error": "MESSAGE_INDEX_INVALID"}
        if str(self.messages[idx].get("kind") or "") != "user_text":
            return {"ok": False, "needs_confirm": False, "executed_run_ids": [], "error": "NOT_USER_MESSAGE"}
        suffix = self.messages[idx + 1 :]
        executed = []
        for row in suffix:
            payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
            rid = str(payload.get("run_id") or "").strip()
            if rid and payload.get("executed"):
                executed.append(rid)
        if executed and not discard:
            return {"ok": False, "needs_confirm": True, "executed_run_ids": executed}
        self.messages = list(self.messages[:idx])
        self.task = None
        return {"ok": True, "needs_confirm": False, "executed_run_ids": executed}


def latest_ask_focus(state: Optional["ConversationState"]) -> Optional[Dict[str, Any]]:
    """最近一张带 ``ask_focus`` 的 ask 卡。

    失败的 Ask 卡不写焦点，读取时跳过。不新增会话字段。

    Parameters
    ----------
    state : ConversationState, optional
        已加载的会话。空则无焦点。

    Returns
    -------
    dict or None
        ``topic`` / ``menu_item`` / ``sources``。没有则 ``None``。
    """

    if state is None:
        return None
    for row in reversed(state.messages or []):
        if str(row.get("kind") or "") != "ask":
            continue
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        focus = payload.get("ask_focus")
        if isinstance(focus, dict) and focus.get("topic"):
            return {
                "topic": focus.get("topic"),
                "menu_item": focus.get("menu_item"),
                "sources": [str(item) for item in (focus.get("sources") or []) if str(item)],
            }
    return None


class SessionStore:
    """读写 ``sessions/{session_id}.json``。"""

    def __init__(self, memory_store: MemoryStore) -> None:
        self.memory_store = memory_store
        self.sessions_dir = memory_store.sessions_dir
        self.sessions_dir.mkdir(parents=True, exist_ok=True)

    def path_for(self, session_id: str) -> Path:
        """会话文件路径。"""

        safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(session_id or "default"))
        return self.sessions_dir / f"{safe}.json"

    def exists(self, session_id: str) -> bool:
        """落盘文件是否存在。"""

        return self.path_for(session_id).is_file()

    def delete(self, session_id: str) -> bool:
        """删除 session JSON、旁路目录，以及该会话拥有的 run / plan / pinned / PNG。"""

        path = self.path_for(session_id)
        if not path.is_file():
            return False
        extra_run_ids: List[str] = []
        extra_plan_ids: List[str] = []
        try:
            conv = self.load(session_id)
        except Exception:
            conv = None
        if conv is not None:
            for row in conv.messages:
                payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
                rid = str(payload.get("run_id") or "").strip()
                pid = str(payload.get("plan_id") or "").strip()
                if rid:
                    extra_run_ids.append(rid)
                if pid:
                    extra_plan_ids.append(pid)
            if conv.task is not None:
                if str(conv.task.run_id or "").strip():
                    extra_run_ids.append(str(conv.task.run_id).strip())
                if str(conv.task.plan_id or "").strip():
                    extra_plan_ids.append(str(conv.task.plan_id).strip())
        self.memory_store.delete_session_owned_runs(
            session_id,
            extra_run_ids=extra_run_ids,
            extra_plan_ids=extra_plan_ids,
        )
        try:
            path.unlink()
        except OSError:
            return False
        transcript = path.with_name(f"{path.stem}.transcript.json")
        if transcript.is_file():
            try:
                transcript.unlink()
            except OSError:
                pass
        remove_session_blob_dir(self.memory_store, session_id)
        return True

    def create_empty(self) -> Dict[str, Any]:
        """新建空会话并立即落盘，返回列表摘要。

        典型调用方是工作台 ``POST /v1/sessions``。``name`` 留空，首条用户句仍可成为标题。

        Returns
        -------
        dict
            ``summarize_one`` 的摘要。文件已在 ``sessions/`` 下，``mtime`` 大于 0。
        """

        state: Optional[ConversationState] = None
        for _ in range(8):
            session_id = _new_web_session_id()
            if self.exists(session_id):
                continue
            state = ConversationState.empty(session_id)
            self.save(state)
            break
        if state is None:
            raise OSError("Could not allocate a new session id.")
        return self.summarize_one(state)

    def summarize_one(self, state: ConversationState) -> Dict[str, Any]:
        """单条列表摘要（与 ``list_summaries`` 同行形状）。"""

        texts = _user_texts(state.messages)
        last_user = texts[-1][:_NAME_MAX] if texts else ""
        custom = clip_session_name(state.name)
        if custom:
            name = custom
        elif texts:
            name = texts[0][:_NAME_MAX]
        else:
            name = str(state.session_id or "")
        job = str(state.task.job or "") if state.task is not None else ""
        path = self.path_for(state.session_id)
        mtime = path.stat().st_mtime if path.is_file() else 0.0
        return {
            "session_id": str(state.session_id or ""),
            "name": name,
            "last_user": last_user,
            "title": name,
            "job": job,
            "mtime": mtime,
        }

    def load(self, session_id: str) -> ConversationState:
        """读取会话；缺文件或损坏则空状态。"""

        path = self.path_for(session_id)
        if not path.exists():
            return ConversationState.empty(session_id)
        try:
            with path.open("r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
            backup = path.with_suffix(path.suffix + ".corrupt.json")
            try:
                if path.exists():
                    path.replace(backup)
            except OSError:
                pass
            print(
                f"[SessionStore] Warning: failed to read {path} ({exc}); "
                f"using empty session and moved corrupt file to {backup}."
            )
            return ConversationState.empty(session_id)
        state = ConversationState.from_dict(raw, session_id=session_id)
        if state.heal_stale_running(live=is_live_running(session_id)):
            self.save(state)
        return state

    def save(self, state: ConversationState) -> str:
        """落盘会话并返回路径。"""

        path = self.path_for(state.session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        with tmp_path.open("w", encoding="utf-8") as handle:
            json.dump(_json_safe(state.to_dict()), handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        tmp_path.replace(path)
        return str(path)

    def list_summaries(self) -> List[Dict[str, Any]]:
        """列举已落盘会话的摘要。

        Parameters
        ----------
        无

        Returns
        -------
        list of dict
            每项含 ``session_id`` / ``name`` / ``last_user`` / ``title`` / ``job`` / ``mtime``。
        """

        rows: List[Dict[str, Any]] = []
        paths = [
            path
            for path in self.sessions_dir.glob("*.json")
            if ".corrupt" not in path.name and not path.name.endswith(".transcript.json")
        ]
        paths.sort(key=lambda item: item.stat().st_mtime, reverse=True)
        for path in paths:
            rows.append(self.summarize_one(self.load(path.stem)))
        return rows
