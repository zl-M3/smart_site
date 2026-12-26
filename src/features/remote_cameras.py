# -*- coding: utf-8 -*-
"""远程浏览器摄像头接入：会话名额管理、帧落盘中转与推理端读取。"""

import hmac
import json
import threading
import time
from pathlib import Path

import cv2
import numpy as np

from features.publishing import atomic_write_bytes, atomic_write_text

MAX_FRAME_BYTES = 2 * 1024 * 1024


def remote_spool_root(output_dir):
    return Path(output_dir) / ".remote"


def camera_spool_dir(spool_root, camera_id):
    return Path(spool_root) / camera_id


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class RemoteCameraHub:
    """管理浏览器机位占用与最新帧落盘；推理进程通过 RemoteFrameReader 读取。"""

    def __init__(self, spool_root, access_code=""):
        self.spool_root = Path(spool_root)
        self.access_code = str(access_code or "")
        self._lock = threading.Lock()
        self._sessions = {}

    def authorize(self, token):
        if not self.access_code:
            return True
        return hmac.compare_digest(str(token or ""), self.access_code)

    def connected(self, camera_id):
        with self._lock:
            return camera_id in self._sessions

    def claim(self, camera_id, client_name=""):
        """占用一个浏览器机位；已被占用返回 None。"""
        with self._lock:
            if camera_id in self._sessions:
                return None
            session_id = f"{camera_id}:{time.time_ns()}"
            name = str(client_name or "未命名设备")[:40]
            self._sessions[camera_id] = {
                "session_id": session_id,
                "client": name,
                "connected_at": time.time(),
                "last_frame_at": None,
                "frames": 0,
                "seq": 0,
            }
            directory = camera_spool_dir(self.spool_root, camera_id)
            directory.mkdir(parents=True, exist_ok=True)
            try:
                (directory / "frame.jpg").unlink()
            except FileNotFoundError:
                pass
            atomic_write_text(directory / "status.json", json.dumps({
                "connected": True,
                "client": name,
                "connected_at": round(self._sessions[camera_id]["connected_at"], 3),
            }, ensure_ascii=False))
            return session_id

    def release(self, camera_id, session_id):
        with self._lock:
            session = self._sessions.get(camera_id)
            if not session or session["session_id"] != session_id:
                return
            self._sessions.pop(camera_id, None)
            directory = camera_spool_dir(self.spool_root, camera_id)
            directory.mkdir(parents=True, exist_ok=True)
            atomic_write_text(directory / "status.json", json.dumps({
                "connected": False, "client": "", "connected_at": None,
            }, ensure_ascii=False))

    def record_frame(self, camera_id, session_id, data):
        """写入一帧 JPEG 并更新序号（毫秒时间戳保证跨连接递增）。"""
        if not isinstance(data, (bytes, bytearray)):
            raise ValueError("画面数据格式错误")
        payload = bytes(data)
        if not payload or len(payload) > MAX_FRAME_BYTES or not payload.startswith(b"\xff\xd8"):
            raise ValueError("仅支持 2MB 以内的 JPEG 画面")
        with self._lock:
            session = self._sessions.get(camera_id)
            if not session or session["session_id"] != session_id:
                raise KeyError("会话已失效")
            now = time.time()
            seq = max(session["seq"] + 1, int(now * 1000))
            session["seq"] = seq
            session["frames"] += 1
            session["last_frame_at"] = now
            directory = camera_spool_dir(self.spool_root, camera_id)
            directory.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(directory / "frame.jpg", payload)
            atomic_write_text(directory / "frame.json", json.dumps({
                "seq": seq,
                "ts": round(now, 3),
                "camera_id": camera_id,
                "client": session["client"],
                "bytes": len(payload),
            }, ensure_ascii=False))
            return seq

    def snapshot(self):
        now = time.time()
        with self._lock:
            result = {}
            for camera_id, session in self._sessions.items():
                last = session["last_frame_at"]
                result[camera_id] = {
                    "connected": True,
                    "client": session["client"],
                    "connected_at": round(session["connected_at"], 3),
                    "last_frame_at": round(last, 3) if last else None,
                    "frames": session["frames"],
                    "age_s": round(max(0.0, now - last), 1) if last else None,
                }
            return result


class RemoteFrameReader:
    """推理端读取浏览器机位最新帧；仅在会话 connected=true 时接受新帧。"""

    def __init__(self, spool_dir, poll_interval=0.04):
        self.directory = Path(spool_dir)
        self.poll_interval = max(0.01, float(poll_interval))
        self.started_at = time.time()
        self._stopped = False

    def read(self, last_seq, timeout=0.05):
        deadline = time.monotonic() + max(float(timeout), self.poll_interval)
        while True:
            if self._stopped:
                return None, last_seq
            status = _read_json(self.directory / "status.json")
            if isinstance(status, dict) and status.get("connected"):
                meta = _read_json(self.directory / "frame.json")
                if isinstance(meta, dict):
                    try:
                        seq = int(meta.get("seq") or 0)
                        ts = float(meta.get("ts") or 0)
                    except (TypeError, ValueError):
                        seq, ts = 0, 0.0
                    if seq > last_seq and ts >= self.started_at - 0.001:
                        try:
                            buffer = np.fromfile(str(self.directory / "frame.jpg"), dtype=np.uint8)
                            img = cv2.imdecode(buffer, cv2.IMREAD_COLOR)
                        except (OSError, cv2.error):
                            img = None
                        if img is not None:
                            return img, seq
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None, last_seq
            time.sleep(min(self.poll_interval, remaining))

    def stop(self):
        self._stopped = True

    @property
    def failed(self):
        return self._stopped
