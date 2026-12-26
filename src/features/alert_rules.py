# -*- coding: utf-8 -*-
"""告警类型判定与类别名归一化的唯一规则来源（推理、去重跟踪、大屏接口共用）。"""

import re

ALERT_LABELS = {
    "EQUIPMENT_NEAR": "人机接近（画面估算）",
    "PPE_NO_HARDHAT": "未佩戴安全帽",
    "PPE_NO_SAFETY_VEST": "未穿反光背心",
    "ZONE_OUT": "人员越界",
    "FIRE_SMOKE": "烟火告警",
}

NO_HARDHAT_NAMES = ("nohardhat", "nohelmet", "nosafetyhelmet")
VEST_CLASSES = {"vest", "safetyvest", "reflectivevest", "nosafetyvest", "noreflectivevest", "novest"}
NO_VEST_NAMES = ("nosafetyvest", "noreflectivevest", "novest")


def normalize_class_name(name):
    """统一类别名：只保留小写字母与数字，便于匹配 NO-Hardhat / NO-Safety Vest 等写法。"""
    return re.sub(r"[^a-z0-9]", "", str(name or "").strip().lower())


def is_no_hardhat(name):
    return normalize_class_name(name) in NO_HARDHAT_NAMES


def is_no_vest(name):
    return normalize_class_name(name) in NO_VEST_NAMES


def alert_type_for(tag, name, status):
    """把模型标签、类别名与状态映射为告警类型；非告警返回 None。"""
    normalized_status = str(status or "").strip().upper()
    normalized_name = normalize_class_name(name)
    if tag == "ppe":
        if normalized_name in NO_HARDHAT_NAMES:
            return "PPE_NO_HARDHAT"
    elif tag == "fire_smoke" and normalized_status == "ALERT":
        return "FIRE_SMOKE"
    return None


def alert_type_for_detection(det, cls_name=None, norm_name=None):
    """从单条检测记录推断告警类型，兼容新旧字段写法。"""
    if not isinstance(det, dict):
        return None
    status = str(det.get("status") or "").strip().upper()
    if status == "PENDING":
        return None
    if cls_name is None:
        cls_name = str(det.get("class") or det.get("label") or "").strip()
    existing = det.get("alert_type")
    if existing is None:
        raw_type = det.get("type")
        if raw_type and str(raw_type).strip().lower() != str(cls_name).strip().lower():
            existing = raw_type
    if existing is not None and str(existing).strip():
        return str(existing).strip()
    if norm_name is None:
        norm_name = normalize_class_name(cls_name)
    if norm_name in NO_HARDHAT_NAMES:
        return "PPE_NO_HARDHAT"
    if norm_name in VEST_CLASSES:
        return None
    tag = str(det.get("model") or "").strip().lower()
    if tag == "fire_smoke" and status == "ALERT":
        return "FIRE_SMOKE"
    if status == "ALERT":
        return "FIRE_SMOKE"
    if det.get("is_alert") is True and norm_name:
        return cls_name
    return None


__all__ = [
    "ALERT_LABELS",
    "NO_HARDHAT_NAMES",
    "NO_VEST_NAMES",
    "normalize_class_name",
    "is_no_hardhat",
    "is_no_vest",
    "alert_type_for",
    "alert_type_for_detection",
]
