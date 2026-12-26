# -*- coding: utf-8 -*-
"""机位临时关闭控制：通过输出目录下的 camera_control.json 同步暂停状态。"""

import json
import time
import threading
from pathlib import Path

from features.publishing import atomic_write_text

CONTROL_FILENAME = "camera_control.json"


def control_path(output_dir):
    return Path(output_dir) / CONTROL_FILENAME


def read_paused(output_dir):
    """读取当前被暂时关闭的机位 id 集合；文件不存在或损坏时返回空集合。"""
    try:
        data = json.loads(control_path(output_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(data, dict) or not isinstance(data.get("paused"), list):
        return set()
    return {str(item) for item in data["paused"] if str(item or "").strip()}


def write_paused(output_dir, paused):
    """写入暂停机位集合（原子替换），返回规范化后的集合。"""
    items = sorted({str(item) for item in paused if str(item or "").strip()})
    atomic_write_text(
        control_path(output_dir),
        json.dumps({"paused": items, "updated_at": round(time.time(), 3)}, ensure_ascii=False),
    )
    return set(items)

camera_control_lock = threading.Lock()


def initialize_controls(cfg):
    """本机摄像头等待手动开启，视频文件和远程接入保留原行为。"""
    write_paused(cfg["output_dir"], {
        c["id"] for c in cfg.get("cameras", []) if c.get("enabled", True)
        and c.get("type") != "browser" and str(c.get("source", "")).isdigit()
    })
