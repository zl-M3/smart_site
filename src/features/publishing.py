# -*- coding: utf-8 -*-
"""实时状态发布：原子写入 latest.jpg / state.json，限频落盘与告警证据入库。"""

import json
import os
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import cv2

from features.alert_rules import alert_type_for_detection
from features.alert_store import AlertStore
from features.evidence import save_evidence
from features.tracking import AlertTracker
from features.vision import build_alert_evidence_canvas
from runtime_config import PROJECT_ROOT

MAX_RECENT_ALERTS = 100
# 默认最多每 0.2 秒落盘一次画面与状态（出现新告警时立即落盘）
PUBLISH_INTERVAL_S = 0.2


def now_iso(ts=None):
    """返回带本地时区的 ISO 时间戳（毫秒精度）。"""
    dt = datetime.now().astimezone() if ts is None else datetime.fromtimestamp(ts).astimezone()
    return dt.isoformat(timespec="milliseconds")


def atomic_write_bytes(path, data, fsync=False):
    """同目录临时文件 + os.replace，保证读取方看到完整内容；默认不强制刷盘以降低 I/O。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with tmp.open("wb") as f:
            f.write(data)
            f.flush()
            if fsync:
                os.fsync(f.fileno())
        # Windows 读取方短暂持有文件时，等待释放后再原子替换。
        for attempt in range(30):
            try:
                os.replace(str(tmp), str(path))
                break
            except PermissionError:
                if attempt == 29:
                    raise
                time.sleep(0.02)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def atomic_write_text(path, text, fsync=False):
    """原子写入 UTF-8 文本。"""
    atomic_write_bytes(path, text.encode("utf-8"), fsync=fsync)


def atomic_write_jpeg(path, img, quality=85, fsync=False):
    """原子写入 JPEG（用于 latest.jpg 最新帧）。"""
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise RuntimeError("最新帧 JPEG 编码失败")
    atomic_write_bytes(path, buf.tobytes(), fsync=fsync)


class RuntimePublisher:
    """维护最新状态、累计统计与 latest.jpg，原子写入指定输出目录。

    state.json 与 latest.jpg 按 publish_interval_s 限频落盘（新告警立即落盘），
    finish() 会把尚未落盘的最后状态补写完整。
    """

    def __init__(self, output_dir, mode, source, cooldown_s=60.0, alert_db=None, snapshots=True,
                 publish_interval_s=PUBLISH_INTERVAL_S, track_stale_s=None):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.output_dir / "state.json"
        self.latest_image_path = self.output_dir / "latest.jpg"
        self.lock = threading.Lock()
        tracker_kwargs = {}
        if track_stale_s is not None:
            tracker_kwargs["stale_s"] = track_stale_s
        self.deduplicator = AlertTracker(cooldown_s, **tracker_kwargs)
        self.alert_db = Path(alert_db or PROJECT_ROOT / "runs" / "alerts" / "events.sqlite3")
        self.alert_store = AlertStore(self.alert_db)
        self.snapshots = snapshots
        try:
            interval = float(publish_interval_s)
        except (TypeError, ValueError):
            interval = PUBLISH_INTERVAL_S
        self.publish_interval_s = interval if interval >= 0 else PUBLISH_INTERVAL_S
        self._last_publish_ts = None
        self._pending_canvas = None
        self.session_id = uuid.uuid4().hex[:8]
        self.online = False
        self.started = False
        self.finished = False
        self.frames_processed = 0
        self.detection_count = 0
        self.total_alerts = 0
        self.recent_alerts = []
        self.class_counts = {}
        self.state = {
            "schema_version": 1,
            "mode": mode,
            "source": str(source),
            "status": "starting",
            "health": "offline",
            "started_at": None,
            "updated_at": None,
            "updated_ts": None,
            "ended_at": None,
            "reason": None,
            "error": None,
            "frame_id": -1,
            "frames_processed": 0,
            "detection_count": 0,
            "total_alerts": 0,
            "suppressed_alerts": 0,
            "class_counts": {},
            "recent_alerts": [],
            "detections": [],
            "latest_image": "latest.jpg",
            "latest_image_ts": None,
            "latest_image_ts_epoch": None,
            "latest_image_frame_id": None,
        }

    def _flush_state(self):
        """紧凑 JSON 写入 state.json，避免每帧大量缩进空白。"""
        atomic_write_text(
            self.state_path,
            json.dumps(self.state, ensure_ascii=False, separators=(",", ":")),
        )

    def _set_timestamp(self, ts):
        iso = now_iso(ts)
        self.state["updated_at"] = iso
        self.state["updated_ts"] = round(float(ts), 3)
        return iso

    def start(self):
        """记录启动时间与初始状态（starting/offline）。"""
        with self.lock:
            self.started = True
            ts = time.time()
            iso = self._set_timestamp(ts)
            self.state["started_at"] = iso
            self.state["status"] = "starting"
            self.state["health"] = "offline"
            self._flush_state()

    def mark_running(self, online=True):
        """标记运行状态；摄像头/视频在线，离线图片模式保持 offline。"""
        with self.lock:
            if self.finished:
                return
            self.online = bool(online)
            ts = time.time()
            self._set_timestamp(ts)
            self.state["status"] = "running"
            self.state["health"] = "online" if self.online else "offline"
            self.state["reason"] = None
            self._flush_state()

    def mark_paused(self, paused=True, reason="用户暂时关闭摄像头"):
        """写入/解除临时关闭状态；保留最近画面与累计统计，不写终态。"""
        with self.lock:
            if self.finished:
                return
            ts = time.time()
            self._set_timestamp(ts)
            if paused:
                self._flush_pending_canvas()
                self._pending_canvas = None
                self.state["status"] = "paused"
                self.state["health"] = "offline"
                self.state["reason"] = str(reason)
                self.state["detections"] = []
            else:
                self.state["status"] = "running"
                self.state["health"] = "online" if self.online else "offline"
                self.state["reason"] = None
            self._flush_state()

    def _flush_pending_canvas(self):
        if self._pending_canvas is None:
            return
        try:
            atomic_write_jpeg(self.latest_image_path, self._pending_canvas)
        except (OSError, cv2.error, RuntimeError) as exc:
            print(f"[warn] 最新画面写入失败: {exc}", flush=True)
        self._pending_canvas = None

    def publish_frame(self, frame_idx, source, record, canvas, raw_img=None, polygon=None):
        """发布单帧：限频原子写 latest.jpg 与 state.json，并生成去重后的告警事件。

        传入 raw_img（原始未标注帧）与 polygon 时，为每条新告警生成独立高亮证据图；
        未传时保持旧行为（多告警共用同一张 canvas 截图），兼容外部旧调用。
        """
        with self.lock:
            ts = time.time()
            iso = now_iso(ts)
            detections = record.get("detections", [])
            events = []
            for det in detections:
                name = det.get("class", "")
                self.class_counts[name] = self.class_counts.get(name, 0) + 1
            # 每个独立目标的违规状态有自己的冷却计时。
            for det in self.deduplicator.update(detections, str(source), ts):
                name = det.get("class", "")
                alert_type = det.get("alert_type") or alert_type_for_detection(det)
                if not alert_type:
                    continue
                event = {
                    "event_id": uuid.uuid4().hex,
                    "track_id": f"{self.session_id}:{det.get('track_id', 'unknown')}",
                    "type": alert_type,
                    "alert_type": alert_type,
                    "class": name,
                    "model": det.get("model"),
                    "status": det.get("status"),
                    "conf": det.get("conf"),
                    "bbox": det.get("bbox"),
                    "source": str(source),
                    "frame": frame_idx,
                    "frame_id": frame_idx,
                    "timestamp": iso,
                    "ts": round(ts, 3),
                }
                events.append(event)
            if events:
                if self.snapshots:
                    try:
                        if raw_img is not None:
                            for event in events:
                                ev_canvas = build_alert_evidence_canvas(
                                    raw_img, detections, event, polygon=polygon
                                )
                                event["snapshot_url"] = save_evidence(
                                    ev_canvas, self.alert_db.parent / "evidence"
                                )
                        else:
                            evidence_url = save_evidence(canvas, self.alert_db.parent / "evidence")
                            for event in events:
                                event["snapshot_url"] = evidence_url
                    except (OSError, cv2.error) as exc:
                        print(f"[warn] 告警截图未保存: {exc}", flush=True)
                self.alert_store.add(events)
                self.total_alerts += len(events)
                self.recent_alerts.extend(events)
                self.recent_alerts = self.recent_alerts[-MAX_RECENT_ALERTS:]
            self.detection_count += len(detections)
            self.frames_processed += 1

            self._set_timestamp(ts)
            self.state.update({
                "status": "running",
                "health": "online" if self.online else "offline",
                "frame_id": frame_idx,
                "frames_processed": self.frames_processed,
                "detection_count": self.detection_count,
                "total_alerts": self.total_alerts,
                "suppressed_alerts": self.deduplicator.suppressed,
                "class_counts": dict(self.class_counts),
                "recent_alerts": list(self.recent_alerts),
                "detections": detections,
                "latest_image": "latest.jpg",
                "latest_image_ts": iso,
                "latest_image_ts_epoch": round(ts, 3),
                "latest_image_frame_id": frame_idx,
            })
            due = (
                self._last_publish_ts is None
                or bool(events)
                or (ts - self._last_publish_ts) >= self.publish_interval_s
            )
            if due:
                atomic_write_jpeg(self.latest_image_path, canvas)
                self._flush_state()
                self._last_publish_ts = ts
                self._pending_canvas = None
            else:
                self._pending_canvas = canvas
            return events

    def finish(self, status, reason=None, error=None):
        """写入明确终态（stopped/disconnected/completed/error）与时间戳。"""
        with self.lock:
            if self.finished:
                return
            self.finished = True
            self._flush_pending_canvas()
            ts = time.time()
            iso = self._set_timestamp(ts)
            self.state["status"] = status
            self.state["health"] = "offline"
            self.state["ended_at"] = iso
            if reason:
                self.state["reason"] = str(reason)
            if error:
                self.state["error"] = str(error)
            self._flush_state()
            self.alert_store.close()
