# -*- coding: utf-8 -*-
"""单帧检测结果分析：围栏判定、状态分类、画框与告警证据图生成。"""

import cv2
import numpy as np

from features.alert_rules import is_no_hardhat, VEST_CLASSES, normalize_class_name
from runtime_config import normalize_polygon_points

FIRE_CONFIRM_IOU = 0.25
# NO-Hardhat 人头框合理几何范围：宽/高比或高/宽比极端失衡的是天空/火光横向条带误报
NO_HARDHAT_MAX_ASPECT = 3.0
NO_HARDHAT_MIN_ASPECT = 1.0 / 3.5
# PPE 框按类别固定配色（OpenCV BGR）：人员蓝、已戴安全帽绿、未戴安全帽红
PPE_BOX_COLORS = {
    "person": (255, 110, 0),
    "hardhat": (0, 200, 0),
    "nohardhat": (0, 0, 255),
}
# 设备检测模型各类别配色（OpenCV BGR），与人员/安全帽配色区分
EQUIPMENT_BOX_COLORS = {
    "bulldozer": (0, 165, 255),
    "dumptruck": (255, 255, 0),
    "excavator": (0, 255, 255),
    "frontendloader": (255, 0, 255),
    "grader": (255, 200, 0),
    "lightvehicle": (200, 220, 0),
    "truck": (255, 128, 0),
    "concretemixer": (255, 0, 200),
}


def ppe_box_color(name):
    key = str(name or "").strip().lower().replace("-", "").replace("_", "").replace(" ", "")
    return PPE_BOX_COLORS.get(key)


def equipment_box_color(name):
    key = normalize_class_name(name)
    return EQUIPMENT_BOX_COLORS.get(key)


def parse_polygon(text, width, height):
    """把归一化围栏 JSON/列表转为像素点集，并校验归一范围。"""
    points = normalize_polygon_points(text)
    if points is None:
        return None
    if width <= 0 or height <= 0:
        raise ValueError("图像宽高必须为正数")
    return np.array(
        [[int(round(x * width)), int(round(y * height))] for x, y in points],
        np.int32,
    )


def zone_status(box, polygon):
    """按 Person 框底部中心点判断是否在围栏内；越界保留告警语义。"""
    if polygon is None:
        return "NO_ZONE"
    x1, y1, x2, y2 = box
    inside = cv2.pointPolygonTest(polygon, ((x1 + x2) / 2.0, y2), False) >= 0
    return "IN_ZONE" if inside else "OUT_ZONE"


def box_iou(a, b):
    """计算两个 [x1, y1, x2, y2] 检测框的 IoU。"""
    ax1, ay1, ax2, ay2 = [float(v) for v in a[:4]]
    bx1, by1, bx2, by2 = [float(v) for v in b[:4]]
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0.0 else 0.0


def fire_smoke_confirmed(name, box, fire_prev):
    """上一帧存在同类且 IoU 达标的框时，确认当前烟火框为告警。"""
    target = normalize_class_name(name)
    for prev in fire_prev or []:
        if not isinstance(prev, dict):
            continue
        if normalize_class_name(prev.get("class", "")) != target:
            continue
        pbox = prev.get("bbox")
        if isinstance(pbox, (list, tuple)) and len(pbox) >= 4:
            if box_iou(box, pbox) >= FIRE_CONFIRM_IOU:
                return True
    return False


def classify_detection(tag, cls_idx, name, box, polygon, person_idx, fire_alert=True):
    """按模型/类别/围栏确定状态与告警类型。"""
    status = ""
    alert_type = None
    if tag == "ppe":
        if person_idx is not None and cls_idx == person_idx:
            # 已取消人员越界功能：Person 仅统计人数与画框，不再做围栏判定/告警
            status = ""
        elif is_no_hardhat(name):
            status = "PPE_VIOLATION"
            alert_type = "PPE_NO_HARDHAT"
    elif tag == "fire_smoke":
        # 视频/摄像头需连续两帧同类别且 IoU 达标；首帧保留检测并标 PENDING
        if fire_alert:
            status = "ALERT"
            alert_type = "FIRE_SMOKE"
        else:
            status = "PENDING"
    return status, alert_type


def filter_fire_smoke_conf(dets, names, conf_fire, conf_smoke):
    """按 Fire / Smoke 各自阈值过滤检测框，并丢弃新烟火模型的 distractor 干扰类。"""
    if dets is None or len(dets) == 0:
        return np.zeros((0, 6), dtype=float)
    low = min(conf_fire, conf_smoke)
    kept = []
    for row in np.asarray(dets):
        cls_idx = int(row[5])
        name = names[cls_idx] if 0 <= cls_idx < len(names) else str(cls_idx)
        normalized = normalize_class_name(name)
        if normalized == "distractor":
            continue
        if normalized == "fire":
            threshold = conf_fire
        elif normalized == "smoke":
            threshold = conf_smoke
        else:
            threshold = low
        if float(row[4]) >= threshold:
            kept.append(row)
    return np.asarray(kept, dtype=float) if kept else np.zeros((0, 6), dtype=float)


def is_plausible_no_hardhat_box(box):
    """判断 NO-Hardhat 框几何上是否像人头；拦截横跨天空等极端长宽比误报（纯函数）。"""
    x1, y1, x2, y2 = [float(v) for v in box[:4]]
    w = x2 - x1
    h = y2 - y1
    if w < 2 or h < 2:
        return False
    ratio = w / h
    return NO_HARDHAT_MIN_ASPECT <= ratio <= NO_HARDHAT_MAX_ASPECT


def rects_overlap(a, b, pad=2):
    """两个矩形 [x1,y1,x2,y2] 是否相交（含安全边距，纯函数）。"""
    return not (
        a[2] + pad <= b[0] or b[2] + pad <= a[0]
        or a[3] + pad <= b[1] or b[3] + pad <= a[1]
    )


def draw_label_tag(canvas, label, anchor_x, anchor_y, color, placed):
    """在画布上绘制带深色不透明底衬的文字标签，并避开已占用的标签矩形。"""
    h_img, w_img = canvas.shape[:2]
    font = cv2.FONT_HERSHEY_SIMPLEX
    scale = 0.48
    thick = 1
    (tw, th), _ = cv2.getTextSize(label, font, scale, thick)
    bw = min(tw + 8, w_img)
    bh = th + 8
    # 优先放锚点上方；靠近顶部（原实现 max(20,...) 会把多框压到同一行）改放框内侧或避让
    pref_y = int(anchor_y) - bh - 2
    left = int(min(max(0, int(anchor_x)), max(0, w_img - bw)))
    candidates = list(range(0, max(1, h_img - bh + 1), max(1, bh + 2)))
    if h_img - bh >= 0 and (h_img - bh) not in candidates:
        candidates.append(h_img - bh)
    ordered = sorted(candidates, key=lambda ty: (abs(ty - pref_y), abs(ty - int(anchor_y))))
    chosen_y = max(0, min(pref_y, max(0, h_img - bh)))
    for ty in ordered:
        rect = (left, ty, left + bw, ty + bh)
        if not any(rects_overlap(rect, r) for r in placed):
            chosen_y = ty
            break
    rect = (left, chosen_y, left + bw, chosen_y + bh)
    placed.append(rect)
    cv2.rectangle(canvas, (rect[0], rect[1]), (rect[2], rect[3]), (18, 18, 18), -1)
    cv2.putText(canvas, label, (rect[0] + 4, rect[1] + th + 4),
                font, scale, color, thick, cv2.LINE_AA)
    return rect


def draw_labeled_box(canvas, box, label, color, thickness, placed):
    """画检测框并把标签交给防重叠函数（标签位置始终限制在画布内）。"""
    x1, y1, x2, y2 = [int(v) for v in box[:4]]
    cv2.rectangle(canvas, (x1, y1), (x2, y2), color, thickness, cv2.LINE_AA)
    return draw_label_tag(canvas, label, x1, y1, color, placed)


def draw_zone_polygon(canvas, polygon, placed):
    """电子围栏用细青色线绘制，并加小标签 ZONE 与其他检测框区分。"""
    if polygon is None:
        return
    pts = np.asarray(polygon, dtype=np.int32).reshape(-1, 2)
    cv2.polylines(canvas, [pts], True, (255, 255, 0), 1, cv2.LINE_AA)
    zx, zy = int(pts[:, 0].min()), int(pts[:, 1].min())
    draw_label_tag(canvas, "ZONE", zx, zy, (255, 255, 0), placed)


def detection_box_color(det):
    """证据图/标注帧统一的检测框配色：Person 蓝、Hardhat 绿、NO-Hardhat 红，设备按类别配色。"""
    model = str(det.get("model") or "ppe")
    if model == "ppe":
        color = ppe_box_color(det.get("class"))
        if color is not None:
            return color
    elif model == "equipment":
        color = equipment_box_color(det.get("class"))
        if color is not None:
            return color
    if det.get("alert_type") or det.get("is_alert"):
        return (0, 0, 255)
    if det.get("status") == "PENDING":
        return (0, 165, 255)
    return (0, 200, 0)


def build_alert_evidence_canvas(raw_img, detections, target_event, polygon=None):
    """为单条告警生成独立证据图：全部检测按类别配色并标注，告警目标用加粗框突出。"""
    canvas = raw_img.copy()
    placed = []
    tx1, ty1, tx2, ty2 = [int(v) for v in target_event.get("bbox", [0, 0, 0, 0])[:4]]
    t_model = target_event.get("model")
    t_cls = target_event.get("class")
    for det in detections or []:
        if not isinstance(det, dict) or det.get("bbox") is None:
            continue
        bx1, by1, bx2, by2 = [int(v) for v in det["bbox"][:4]]
        is_target = (det.get("model") == t_model and det.get("class") == t_cls
                     and abs(bx1 - tx1) <= 2 and abs(by1 - ty1) <= 2
                     and abs(bx2 - tx2) <= 2 and abs(by2 - ty2) <= 2)
        if is_target:
            continue
        label = f"{det.get('class') or ''} {float(det.get('conf') or 0):.2f}".strip()
        draw_labeled_box(canvas, (bx1, by1, bx2, by2), label,
                         detection_box_color(det), 2, placed)
    target_color = detection_box_color(target_event)
    label = f"{t_cls or ''} {float(target_event.get('conf') or 0):.2f} {target_event.get('alert_type') or target_event.get('type') or ''}".strip()
    draw_labeled_box(canvas, (tx1, ty1, tx2, ty2), label, target_color, 3, placed)
    return canvas


def analyze_detections(frame_idx, img, raw_ppe, raw_fire, ppe_names, fire_names,
                       person_idx, polygon, fire_prev=None, fire_require_confirm=False,
                       raw_equipment=None, equipment_names=()):
    """根据已推理的原始框画框并整理单帧结果（标签防重叠，过滤极端长宽比裸头假框）。

    设备检测仅做目标框展示与计数，不产生告警；其中 person 类别由安全帽模型负责，
    为避免同一人员出现重复框，设备模型输出中的 person 框在此忽略。
    """
    canvas = img.copy()
    placed = []
    items = []
    models = (
        ("ppe", raw_ppe, ppe_names),
        ("fire_smoke", raw_fire, fire_names),
        ("equipment", raw_equipment, equipment_names),
    )
    for tag, raw, names in models:
        if raw is None:
            continue
        arr = np.asarray(raw, dtype=float)
        if arr.size == 0:
            continue
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)
        for row in arr:
            if len(row) < 6:
                continue
            x1, y1, x2, y2, score, cls = row[:6]
            cls_idx = int(cls)
            name = names[cls_idx] if 0 <= cls_idx < len(names) else str(cls_idx)
            if tag == "ppe" and normalize_class_name(name) in VEST_CLASSES:
                continue
            if tag == "ppe" and is_no_hardhat(name) and not is_plausible_no_hardhat_box((x1, y1, x2, y2)):
                continue
            if tag == "equipment" and normalize_class_name(name) in ("person", "distractor"):
                continue
            fire_alert = True
            if tag == "fire_smoke" and fire_require_confirm:
                fire_alert = fire_smoke_confirmed(name, (x1, y1, x2, y2), fire_prev)
            status, alert_type = classify_detection(
                tag, cls_idx, name, (x1, y1, x2, y2), polygon, person_idx,
                fire_alert=fire_alert,
            )
            is_alert = alert_type is not None
            if tag == "ppe":
                class_color = ppe_box_color(name)
            elif tag == "equipment":
                class_color = equipment_box_color(name)
            else:
                class_color = None
            if class_color is not None:
                color = class_color
            else:
                color = (0, 0, 255) if is_alert else (
                    (0, 165, 255) if status == "PENDING" else (0, 200, 0)
                )
            label = f"{name} {score:.2f}"
            if alert_type:
                label += f" {alert_type}"
            elif status == "PENDING":
                label += " PENDING"
            draw_labeled_box(canvas, (x1, y1, x2, y2), label, color,
                             2 if (tag in ("ppe", "equipment") or is_alert) else 1, placed)
            items.append({
                "model": tag,
                "class": name,
                "conf": round(float(score), 3),
                "bbox": [int(x1), int(y1), int(x2), int(y2)],
                "status": status,
                "alert_type": alert_type,
                "is_alert": is_alert,
            })
    mark_proximity(items, canvas)
    return canvas, {"frame": frame_idx, "detections": items}

def mark_proximity(items, canvas):
    """图像平面提示，按人员框高度归一化，不推断真实距离。"""
    machines = [d for d in items if d["model"] == "equipment"
                and normalize_class_name(d["class"]) in EQUIPMENT_BOX_COLORS]
    for person in items:
        if person["model"] != "ppe" or normalize_class_name(person["class"]) != "person":
            continue
        x1, y1, x2, y2 = person["bbox"]
        height = y2 - y1
        if height <= 0:
            continue
        foot = ((x1 + x2) // 2, y2)
        closest = None
        for machine in machines:
            left, top, right, bottom = machine["bbox"]
            point = (min(max(foot[0], left), right), bottom)
            ratio = float(np.hypot(foot[0] - point[0], foot[1] - bottom)) / height
            if ratio <= 0.5 and (closest is None or ratio < closest[0]):
                closest = ratio, point, machine
        if closest is None:
            continue
        ratio, point, machine = closest
        person.update(status="ALERT", alert_type="EQUIPMENT_NEAR", is_alert=True,
                      equipment_class=machine["class"], gap_person_heights=round(ratio, 3))
        cv2.line(canvas, foot, point, (0, 0, 255), 3)
        cv2.rectangle(canvas, (x1, y1), (x2, y2), (0, 0, 255), 2)
        cv2.putText(canvas, "NEAR", (x1, max(16, y2-4)), cv2.FONT_HERSHEY_SIMPLEX,
                    0.55, (0, 0, 255), 2)
