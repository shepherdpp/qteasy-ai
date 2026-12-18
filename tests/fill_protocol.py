# coding=utf-8
# ======================================
# File: fill_protocol.py
# Author: Jackie PENG
# Contact: jackie.pengzhao@gmail.com
# Created: 2026-12-17
# Desc:
# 测试里的填槽回复：每一格一行。空值未提及。mode 写进 weights。
# ======================================

"""有模型填槽用例共用的一行协议。"""

import json
from typing import Any, Dict


def fill_protocol(payload: Dict[str, Any]) -> str:
    """把槽名到值收成一行。已经是 slots 列表时原样交回。

    空值是未提及。没写 confidence 时，非空格是 confirmed。
    写了 confidence 却漏掉某个非空格时，该格是 pending。
    ``mode`` 放进 weights 的 value，不单独立一行。

    Parameters
    ----------
    payload : dict
        旧的槽名到值，或已经含 slots 列表的协议。

    Returns
    -------
    str
        一行协议的 JSON。
    """

    if isinstance(payload.get("slots"), list):
        return json.dumps(payload, ensure_ascii=False)
    body = dict(payload)
    has_confidence = "confidence" in body
    confidence = body.pop("confidence", None) or {}
    if not isinstance(confidence, dict):
        confidence = {}
    mode = body.pop("mode", None)
    synthesized_weights = False
    if mode not in (None, ""):
        current = body.get("weights")
        if current in (None, "", []):
            body["weights"] = {"mode": str(mode)}
            synthesized_weights = True
        elif isinstance(current, dict):
            merged = dict(current)
            merged["mode"] = str(mode)
            body["weights"] = merged
        else:
            body["weights"] = {"mode": str(mode), "weights": current}
        if synthesized_weights and "weights" not in confidence:
            confidence = dict(confidence)
            confidence["weights"] = "confirmed"
    rows = []
    for name, value in body.items():
        if value in (None, "", []):
            rows.append(
                {
                    "name": name,
                    "value": "",
                    "quote": "",
                    "mentioned": False,
                    "certainty": "",
                    "basis": "",
                }
            )
            continue
        if has_confidence:
            mark = str(confidence.get(name) or "")
            certainty = mark if mark in {"confirmed", "pending"} else "pending"
        else:
            certainty = "confirmed"
        rows.append(
            {
                "name": name,
                "value": value,
                "quote": value if isinstance(value, str) else "",
                "mentioned": True,
                "certainty": certainty,
                "basis": "sentence",
            }
        )
    return json.dumps({"slots": rows}, ensure_ascii=False)
