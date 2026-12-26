# -*- coding: utf-8 -*-
"""多目标报警跟踪与冷却去重。

职责：
1. Person 框按 IoU 做一对一跟踪；
2. 安全帽/背心违规优先关联空间包含或邻近的 Person，无 Person 时按同类别框独立跟踪；
3. 目标缺失超过 stale_s 秒过期；同一目标冷却期内只记录一次，并额外按空间位置合并
   碎裂/重建的同一人轨迹（避免同一个人因抖动换 track_id 后反复告警）；
4. 返回的报警检测字典附带 track_id，并累计 suppressed 次数；被冷却抑制的告警仍保留在
   当前帧检测结果中，因此监控画面会持续显示违规提示。
"""

import math
import threading
import time
from datetime import datetime, timezone

from features.alert_rules import (
    alert_type_for_detection,
    is_no_hardhat as _is_no_hardhat,
    is_no_vest as _is_no_vest,
    normalize_class_name as _norm_class_name,
)

STALE_AFTER_S = 1.0
IOU_THRESHOLD = 0.2
PROXIMITY_MARGIN = 0.5


def _to_float(value):
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _timestamp_to_epoch(value):
    """把数字时间戳、datetime 或 ISO 时间转换为 epoch 秒。"""
    if value is None:
        return time.time()
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    text = str(value).strip()
    if not text:
        return time.time()
    try:
        return float(text)
    except ValueError:
        pass
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return time.time()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _epoch_to_iso(ts):
    try:
        return (
            datetime.fromtimestamp(ts, timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
    except (OverflowError, OSError, ValueError):
        return str(ts)


def _parse_box(det):
    raw = det.get("bbox")
    if raw is None:
        raw = det.get("box")
    if raw is None and all(k in det for k in ("x1", "y1", "x2", "y2")):
        raw = [det.get("x1"), det.get("y1"), det.get("x2"), det.get("y2")]
    if not isinstance(raw, (list, tuple)) or len(raw) < 4:
        return None
    vals = []
    for value in raw[:4]:
        num = _to_float(value)
        if num is None:
            return None
        vals.append(num)
    x1, y1, x2, y2 = vals
    return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))


def _box_area(box):
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _box_iou(a, b):
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    union = _box_area(a) + _box_area(b) - inter
    return inter / union if union > 0.0 else 0.0


def _intersection_area(a, b):
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    return max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)


def _alert_type_for_detection(det, cls_name, norm_name):
    return alert_type_for_detection(det, cls_name=cls_name, norm_name=norm_name)


def _violation_score(vbox, pbox):
    """计算违规框与 Person 框的关联代价；无法关联返回 None。"""
    inter = _intersection_area(vbox, pbox)
    va = _box_area(vbox)
    pa = _box_area(pbox)
    cover_v = inter / va if va > 0.0 else 0.0
    vcx, vcy = (vbox[0] + vbox[2]) / 2.0, (vbox[1] + vbox[3]) / 2.0
    inside = pbox[0] <= vcx <= pbox[2] and pbox[1] <= vcy <= pbox[3]
    dx = max(pbox[0] - vcx, 0.0, vcx - pbox[2])
    dy = max(pbox[1] - vcy, 0.0, vcy - pbox[3])
    dist = math.hypot(dx, dy)
    pw, ph = pbox[2] - pbox[0], pbox[3] - pbox[1]
    vw, vh = vbox[2] - vbox[0], vbox[3] - vbox[1]
    scale = max(pw, ph, vw, vh, 1.0)
    if inside:
        return (0, -cover_v, dist / scale)
    if inter > 0.0 and (cover_v >= 0.3 or (pa > 0.0 and inter / pa >= 0.1)):
        return (1, -cover_v, dist / scale)
    if dist <= PROXIMITY_MARGIN * scale:
        return (2, dist / scale, 0.0)
    return None


def _boxes_are_same_target(a, b):
    """判断两个框是否大概率属于同一目标（处理漏检重建、框抖动导致的换轨）。"""
    if a is None or b is None:
        return False
    inter = _intersection_area(a, b)
    if inter > 0.0:
        min_area = min(_box_area(a), _box_area(b))
        if min_area > 0.0 and inter / min_area >= 0.25:
            return True
        if _box_iou(a, b) >= IOU_THRESHOLD:
            return True
    aw, ah = a[2] - a[0], a[3] - a[1]
    bw, bh = b[2] - b[0], b[3] - b[1]
    scale = min(max(aw, ah), max(bw, bh))
    if scale <= 0.0:
        return False
    acx, acy = (a[0] + a[2]) / 2.0, (a[1] + a[3]) / 2.0
    bcx, bcy = (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0
    return math.hypot(acx - bcx, acy - bcy) <= 0.45 * scale


def _greedy_iou_match(tracks, boxes, threshold=IOU_THRESHOLD):
    """按 IoU 从高到低做一对一贪心匹配，返回 det_index -> track。"""
    pairs = []
    for ti, track in enumerate(tracks):
        for di, box in enumerate(boxes):
            iou = _box_iou(track.bbox, box)
            if iou >= threshold:
                pairs.append((iou, ti, di))
    pairs.sort(key=lambda item: (-item[0], item[1], item[2]))
    matched = {}
    used_tracks = set()
    used_dets = set()
    for _, ti, di in pairs:
        if ti in used_tracks or di in used_dets:
            continue
        used_tracks.add(ti)
        used_dets.add(di)
        matched[di] = tracks[ti]
    return matched


class _Track:
    __slots__ = ("track_id", "source", "is_person", "cls_key", "bbox",
                 "last_seen", "last_alert")

    def __init__(self, track_id, source, is_person, cls_key, bbox, now):
        self.track_id = track_id
        self.source = source
        self.is_person = is_person
        self.cls_key = cls_key
        self.bbox = bbox
        self.last_seen = now
        self.last_alert = {}


class AlertTracker:
    """带目标跟踪的报警检测器：Person 用 IoU 跟踪，违规优先挂到 Person 上。"""

    def __init__(self, cooldown_s=60, stale_s=STALE_AFTER_S):
        try:
            cooldown = float(cooldown_s)
        except (TypeError, ValueError):
            cooldown = 60.0
        self.cooldown_s = max(0.0, cooldown) if math.isfinite(cooldown) else 60.0
        try:
            stale = float(stale_s)
        except (TypeError, ValueError):
            stale = STALE_AFTER_S
        self.stale_s = stale if math.isfinite(stale) and stale > 0 else STALE_AFTER_S
        self.suppressed = 0
        self._tracks = {}
        self._episodes = {}
        self._next_track_id = 1
        self._event_seq = 0
        self._lock = threading.Lock()

    def _expire(self, now):
        expired = [
            tid for tid, track in self._tracks.items()
            if now - track.last_seen > self.stale_s
        ]
        for tid in expired:
            self._tracks.pop(tid, None)
        if self.cooldown_s <= 0.0:
            self._episodes.clear()
            return
        for key in list(self._episodes):
            episodes = [
                ep for ep in self._episodes[key]
                if (now - ep["first_ts"]) < self.cooldown_s
            ]
            if episodes:
                self._episodes[key] = episodes
            else:
                self._episodes.pop(key, None)

    def _find_episode(self, key, box, track, now):
        """查找冷却窗口内属于同一目标的历史告警记录。"""
        for episode in self._episodes.get(key, []):
            if (now - episode["first_ts"]) >= self.cooldown_s:
                continue
            if episode.get("track_id") == track.track_id:
                return episode
            if _boxes_are_same_target(episode.get("bbox"), box):
                return episode
        return None

    def _record_episode(self, key, box, track, now):
        episodes = self._episodes.setdefault(key, [])
        episodes.append({
            "first_ts": now,
            "bbox": box,
            "track_id": track.track_id,
        })
        # 同一 key 只保留当前窗口内的记录，避免长期运行无限增长
        self._episodes[key] = episodes[-64:]

    def _new_track(self, source, is_person, cls_key, bbox, now):
        tid = self._next_track_id
        self._next_track_id += 1
        track = _Track(tid, source, is_person, cls_key, bbox, now)
        self._tracks[tid] = track
        return track

    def _person_tracks(self, source):
        return [
            track for track in self._tracks.values()
            if track.source == source and track.is_person
        ]

    def _class_tracks(self, source, cls_key):
        return [
            track for track in self._tracks.values()
            if track.source == source and not track.is_person
            and track.cls_key == cls_key
        ]

    def _make_event(self, det, alert_type, track, source, now, raw_timestamp):
        self._event_seq += 1
        if isinstance(raw_timestamp, str) and raw_timestamp.strip():
            timestamp_value = raw_timestamp
        elif isinstance(raw_timestamp, datetime):
            timestamp_value = raw_timestamp.isoformat(timespec="milliseconds")
        else:
            timestamp_value = _epoch_to_iso(now)
        event = dict(det)
        event["track_id"] = track.track_id
        event["source"] = source
        event["type"] = alert_type
        event["alert_type"] = alert_type
        event["timestamp"] = timestamp_value
        event["ts"] = round(now, 3)
        event["event_id"] = (
            f"{source}:{track.track_id}:{alert_type}:"
            f"{round(now, 3)}:{self._event_seq}"
        )
        return event

    def _maybe_emit(self, det, alert_type, track, source, now, raw_timestamp, events, box=None):
        ident_box = track.bbox if track.is_person else (box or track.bbox)
        key = (source, alert_type)
        last = track.last_alert.get(alert_type)
        if self.cooldown_s > 0.0:
            track_cooling = last is not None and (now - last) < self.cooldown_s
            episode = self._find_episode(key, ident_box, track, now)
            if track_cooling or episode is not None:
                if episode is not None:
                    # 跟随同一目标移动更新位置，但不刷新首次告警时间
                    episode["bbox"] = ident_box
                    episode["track_id"] = track.track_id
                else:
                    self._record_episode(key, ident_box, track, last if last is not None else now)
                self.suppressed += 1
                return
        track.last_alert[alert_type] = now
        if self.cooldown_s > 0.0:
            self._record_episode(key, ident_box, track, now)
        events.append(
            self._make_event(det, alert_type, track, source, now, raw_timestamp)
        )

    def update(self, detections, source, timestamp):
        """处理一帧检测，返回带 track_id 的报警检测事件列表。"""
        src = str(source if source is not None else "")
        raw_timestamp = timestamp
        now = _timestamp_to_epoch(timestamp)
        if isinstance(detections, dict):
            detections = [detections]
        elif detections is None:
            detections = []
        else:
            detections = list(detections)

        with self._lock:
            self._expire(now)

            items = []
            for det in detections:
                if not isinstance(det, dict):
                    continue
                cls_name = str(det.get("class") or det.get("label") or "").strip()
                raw_type = det.get("type")
                if not cls_name and raw_type:
                    cls_name = str(raw_type).strip()
                norm_name = _norm_class_name(cls_name)
                box = _parse_box(det)
                alert_type = _alert_type_for_detection(det, cls_name, norm_name)
                is_person = norm_name == "person"
                if is_person and box is not None:
                    cls_key = "person"
                else:
                    cls_key = norm_name or _norm_class_name(alert_type or "") or "alert"
                items.append({
                    "det": det,
                    "box": box,
                    "cls_name": cls_name,
                    "norm_name": norm_name,
                    "cls_key": cls_key,
                    "alert_type": alert_type,
                    "is_person": is_person,
                    "track": None,
                })

            # 1. Person 框一对一 IoU 跟踪
            person_items = [
                item for item in items
                if item["is_person"] and item["box"] is not None
            ]
            person_tracks = self._person_tracks(src)
            person_boxes = [item["box"] for item in person_items]
            matched_persons = _greedy_iou_match(person_tracks, person_boxes)
            for di, item in enumerate(person_items):
                track = matched_persons.get(di)
                if track is None:
                    track = self._new_track(src, True, "person", item["box"], now)
                else:
                    track.bbox = item["box"]
                    track.last_seen = now
                item["track"] = track

            # 当前帧 Person 列表用于违规空间关联
            current_persons = [
                (item["box"], item["track"])
                for item in person_items
                if item["track"] is not None
            ]

            # Person 短时漏检时仍可使用未过期的上次位置，避免误建重复记录。
            current_ids = {track.track_id for _, track in current_persons}
            current_persons.extend(
                (track.bbox, track) for track in self._person_tracks(src)
                if track.track_id not in current_ids
            )

            # 2. 违规优先关联 Person；无 Person 关联时同类别独立 IoU 跟踪
            independent_groups = {}
            for item in items:
                if item["is_person"] or item["box"] is None:
                    continue
                alert_type = item["alert_type"]
                if not alert_type:
                    continue
                norm_name = item["norm_name"]
                is_violation = (
                    alert_type in ("PPE_NO_HARDHAT", "PPE_NO_SAFETY_VEST")
                    or _is_no_hardhat(norm_name)
                    or _is_no_vest(norm_name)
                )
                if is_violation and current_persons:
                    best = None
                    for pbox, p_track in current_persons:
                        score = _violation_score(item["box"], pbox)
                        if score is not None and (best is None or score < best[0]):
                            best = (score, p_track)
                    if best is not None:
                        item["track"] = best[1]
                if item["track"] is None:
                    independent_groups.setdefault(item["cls_key"], []).append(item)

            for cls_key, group in independent_groups.items():
                tracks = self._class_tracks(src, cls_key)
                boxes = [item["box"] for item in group]
                matched = _greedy_iou_match(tracks, boxes)
                for di, item in enumerate(group):
                    track = matched.get(di)
                    if track is None:
                        track = self._new_track(
                            src, False, cls_key, item["box"], now
                        )
                    else:
                        track.bbox = item["box"]
                        track.last_seen = now
                    item["track"] = track

            # 3. 按目标 + 告警类型做冷却判断
            events = []
            for item in items:
                alert_type = item["alert_type"]
                if not alert_type:
                    continue
                track = item["track"]
                if track is None:
                    continue
                self._maybe_emit(
                    item["det"], alert_type, track, src, now, raw_timestamp, events,
                    box=item["box"],
                )
            return events


__all__ = ["AlertTracker", "STALE_AFTER_S"]
