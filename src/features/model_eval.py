# -*- coding: utf-8 -*-
"""模型验证集评估：上传 YOLO 格式验证集，计算 mAP / P / R 与单张处理速度。"""

import io
import math
import shutil
import time
import zipfile
from pathlib import Path

import cv2
import numpy as np

from detectors.yolov5 import ensure_yolo_backend, load_model, to_tensor

MAX_EVAL_IMAGES = 300
MAX_UPLOAD_BYTES = 300 * 1024 * 1024
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
META_EXTS = {".yaml", ".yml"}
ALLOWED_EXTS = IMAGE_EXTS | {".txt"} | META_EXTS
DEFAULT_CLASS_NAMES = {
    "ppe": ["Hardhat", "NO-Hardhat", "Person"],
    "fire_smoke": ["fire", "smoke", "distractor"],
    "equipment": [
        "bull_dozer", "dump_truck", "excavator", "front_end_loader", "grader",
        "light_vehicle", "person", "truck", "concrete_mixer",
    ],
}
EVAL_CONF = 0.001
EVAL_IOU = 0.6
IOU_THRESHOLDS = np.round(np.arange(0.5, 0.96, 0.05), 2)


def _safe_basename(name):
    text = str(name or "").replace("\\", "/").strip()
    if not text:
        return ""
    base = Path(text).name.strip()
    if not base or base in (".", "..") or base.startswith("."):
        return ""
    return base


def _extract_zip(data, target_dir, uploaded_bytes):
    total = uploaded_bytes
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            base = _safe_basename(info.filename)
            if not base:
                continue
            ext = Path(base).suffix.lower()
            if ext not in ALLOWED_EXTS:
                continue
            if info.file_size > MAX_UPLOAD_BYTES:
                raise ValueError("ZIP 内单个文件超过大小限制")
            total += int(info.file_size or 0)
            if total > MAX_UPLOAD_BYTES:
                raise ValueError(
                    f"验证集总大小超过限制（{MAX_UPLOAD_BYTES // (1024 * 1024)} MB）"
                )
            with archive.open(info) as src, (target_dir / base).open("wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
    return total


def ingest_uploads(files, target_dir):
    """把上传的验证集文件（文件夹多选或 zip）保存到临时目录，返回保存数量。"""
    target = Path(target_dir)
    target.mkdir(parents=True, exist_ok=True)
    total = 0
    saved = 0
    for upload in files or []:
        base = _safe_basename(getattr(upload, "filename", ""))
        if not base:
            continue
        ext = Path(base).suffix.lower()
        stream = getattr(upload, "file", None)
        if stream is None:
            stream = upload
        if ext == ".zip":
            data = stream.read()
            total += len(data)
            if total > MAX_UPLOAD_BYTES:
                raise ValueError(
                    f"验证集总大小超过限制（{MAX_UPLOAD_BYTES // (1024 * 1024)} MB）"
                )
            total = _extract_zip(data, target, total)
            saved += 1
            continue
        if ext not in ALLOWED_EXTS:
            continue
        dest = target / base
        with dest.open("wb") as out:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise ValueError(
                        f"验证集总大小超过限制（{MAX_UPLOAD_BYTES // (1024 * 1024)} MB）"
                    )
                out.write(chunk)
        saved += 1
    return saved


def parse_yolo_label(text, width, height, num_classes, source_name=""):
    """解析 YOLO 检测标签（class cx cy w h，归一化坐标），返回 (class_id, xyxy)。"""
    boxes = []
    for line_no, raw_line in enumerate(str(text or "").splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 5:
            raise ValueError(
                f"标签格式错误 {source_name}:{line_no}，需要 5 列 class cx cy w h"
            )
        try:
            cls_val = float(parts[0])
            cx, cy, bw, bh = (float(v) for v in parts[1:5])
        except ValueError:
            raise ValueError(f"标签包含非数字内容 {source_name}:{line_no}")
        if not cls_val.is_integer():
            raise ValueError(f"类别编号必须为整数 {source_name}:{line_no}")
        cls_id = int(cls_val)
        if cls_id < 0 or cls_id >= num_classes:
            raise ValueError(
                f"标签类别 id={cls_id} 超出模型类别范围 0..{num_classes - 1}（{source_name}:{line_no}）"
            )
        if not all(math.isfinite(v) for v in (cx, cy, bw, bh)) or bw <= 0 or bh <= 0:
            raise ValueError(f"标签框尺寸无效 {source_name}:{line_no}")
        x1 = max(0.0, min(float(width), (cx - bw / 2.0) * width))
        y1 = max(0.0, min(float(height), (cy - bh / 2.0) * height))
        x2 = max(0.0, min(float(width), (cx + bw / 2.0) * width))
        y2 = max(0.0, min(float(height), (cy + bh / 2.0) * height))
        if x2 <= x1 or y2 <= y1:
            continue
        boxes.append((cls_id, (x1, y1, x2, y2)))
    return boxes


def _collect_dataset(dataset_dir):
    images = []
    labels = {}
    has_yaml = False
    for path in Path(dataset_dir).rglob("*"):
        if not path.is_file():
            continue
        ext = path.suffix.lower()
        if ext in IMAGE_EXTS:
            images.append(path)
        elif ext == ".txt":
            labels[path.stem.lower()] = path
        elif ext in META_EXTS:
            has_yaml = True
    images.sort(key=lambda p: str(p).lower())
    return images, labels, has_yaml


def _box_iou(a, b):
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0.0 else 0.0


def _compute_ap(recall, precision):
    """按召回率区间积分计算 AP（precision 取单调包络）。"""
    recall = np.asarray(recall, dtype=float)
    precision = np.asarray(precision, dtype=float)
    if recall.size == 0:
        return 0.0
    mrec = np.concatenate(([0.0], recall, [1.0]))
    mpre = np.concatenate(([0.0], precision, [0.0]))
    mpre = np.flip(np.maximum.accumulate(np.flip(mpre)))
    idx = np.where(mrec[1:] != mrec[:-1])[0]
    if idx.size == 0:
        return 0.0
    return float(np.sum((mrec[idx + 1] - mrec[idx]) * mpre[idx + 1]))


def _match_predictions(preds, gt_for_class, n_images, threshold):
    """把某一类按置信度排序的预测与同图 GT 做一对一匹配，返回 tp/fp 数组。"""
    tp = np.zeros(len(preds), dtype=float)
    fp = np.zeros(len(preds), dtype=float)
    used = {}
    for idx, (_, img_idx, box) in enumerate(preds):
        gt_boxes = gt_for_class[img_idx]
        if not gt_boxes:
            fp[idx] = 1.0
            continue
        ious = [_box_iou(box, gt) for gt in gt_boxes]
        order = np.argsort(ious)[::-1]
        matched = False
        used_set = used.setdefault(img_idx, set())
        for gt_idx in order:
            if ious[gt_idx] < threshold:
                break
            if int(gt_idx) in used_set:
                continue
            used_set.add(int(gt_idx))
            tp[idx] = 1.0
            matched = True
            break
        if not matched:
            fp[idx] = 1.0
    return tp, fp


def compute_metrics(gt_by_image, pred_by_image, class_names):
    """计算 mAP@0.5、mAP@0.5:0.95、P/R 各类别 AP；无标注类别不参与平均值。"""
    class_names = [str(name) for name in class_names]
    eps = 1e-16
    n_images = len(gt_by_image)
    per_class = []
    for class_id, class_name in enumerate(class_names):
        gt_for_class = [
            [gt[1] for gt in boxes if gt[0] == class_id]
            for boxes in gt_by_image
        ]
        n_gt = sum(len(boxes) for boxes in gt_for_class)
        preds = []
        for img_idx, plist in enumerate(pred_by_image):
            for cls_id, conf, box in plist:
                if int(cls_id) == class_id:
                    preds.append((float(conf), img_idx, box))
        preds.sort(key=lambda item: -item[0])
        if n_gt == 0:
            per_class.append({
                "class_id": class_id,
                "name": class_name,
                "instances": 0,
                "predictions": len(preds),
                "precision": None,
                "recall": None,
                "ap50": None,
                "ap50_95": None,
            })
            continue
        if not preds:
            per_class.append({
                "class_id": class_id,
                "name": class_name,
                "instances": n_gt,
                "predictions": 0,
                "precision": 0.0,
                "recall": 0.0,
                "ap50": 0.0,
                "ap50_95": 0.0,
            })
            continue
        aps = []
        precision_val = 0.0
        recall_val = 0.0
        for idx, threshold in enumerate(IOU_THRESHOLDS):
            tp, fp = _match_predictions(preds, gt_for_class, n_images, float(threshold))
            tpc = np.cumsum(tp)
            fpc = np.cumsum(fp)
            recall = tpc / (n_gt + eps)
            precision = tpc / (tpc + fpc + eps)
            aps.append(_compute_ap(recall, precision))
            if idx == 0:
                f1 = 2.0 * precision * recall / (precision + recall + eps)
                best = int(np.argmax(f1)) if len(f1) else 0
                precision_val = float(precision[best]) if len(precision) else 0.0
                recall_val = float(recall[best]) if len(recall) else 0.0
        per_class.append({
            "class_id": class_id,
            "name": class_name,
            "instances": n_gt,
            "predictions": len(preds),
            "precision": precision_val,
            "recall": recall_val,
            "ap50": aps[0],
            "ap50_95": float(np.mean(aps)),
        })

    valid = [item for item in per_class if item["instances"] > 0]
    if valid:
        overall = {
            "map50": float(np.mean([item["ap50"] for item in valid])),
            "map50_95": float(np.mean([item["ap50_95"] for item in valid])),
            "precision": float(np.mean([item["precision"] for item in valid])),
            "recall": float(np.mean([item["recall"] for item in valid])),
        }
    else:
        overall = {"map50": None, "map50_95": None, "precision": None, "recall": None}
    return overall, per_class


def _predict_one(model, img, imgsz, conf, iou):
    """单张图片预处理 / 推理 / 后处理并分别计时（毫秒）。"""
    backend = ensure_yolo_backend()
    import torch

    t0 = time.perf_counter()
    tensor, img1_shape = to_tensor(img, imgsz, model.stride, model.device)
    t1 = time.perf_counter()
    with torch.inference_mode():
        pred = model(tensor, augment=False, visualize=False)[0]
    t2 = time.perf_counter()
    dets = backend["non_max_suppression"](pred, conf, iou, max_det=300)[0]
    results = []
    if dets is not None and len(dets) > 0:
        dets[:, :4] = backend["scale_boxes"](
            img1_shape, dets[:, :4], img.shape[:2]
        ).round()
        for row in dets.cpu().numpy():
            results.append((
                int(row[5]),
                float(row[4]),
                (float(row[0]), float(row[1]), float(row[2]), float(row[3])),
            ))
    t3 = time.perf_counter()
    return results, (t1 - t0) * 1000.0, (t2 - t1) * 1000.0, (t3 - t2) * 1000.0


def _round(value, digits=4):
    if value is None:
        return None
    return round(float(value), digits)


def evaluate_dataset(dataset_dir, tag, weights_path, device="cpu", imgsz=320,
                     conf=EVAL_CONF, iou=EVAL_IOU):
    """在本地 YOLO 格式验证集上评估模型权重，返回指标与速度统计。"""
    images, labels, _has_yaml = _collect_dataset(dataset_dir)
    if not images:
        raise ValueError("验证集里没有找到图片（支持 jpg/jpeg/png/bmp/webp）")
    if len(images) > MAX_EVAL_IMAGES:
        raise ValueError(f"单次评估最多支持 {MAX_EVAL_IMAGES} 张图片，当前 {len(images)} 张")
    import torch
    device_text = str(device or "cpu")
    if device_text.startswith("cuda") and not torch.cuda.is_available():
        raise ValueError("当前环境没有可用 GPU，请将 device 设为 cpu")
    device_obj = torch.device(device_text)
    default_names = DEFAULT_CLASS_NAMES.get(tag, [])
    model, names = load_model(weights_path, default_names, device_obj)
    names = [str(name) for name in names]
    backend = ensure_yolo_backend()

    # 先做一次预热推理，排除首次前向的初始化耗时
    first_img = cv2.imread(str(images[0]))
    if first_img is None:
        raise ValueError(f"无法读取验证集图片: {images[0].name}")
    _predict_one(model, first_img, imgsz, conf, iou)

    gt_by_image = []
    pred_by_image = []
    speed = {"preprocess_ms": 0.0, "inference_ms": 0.0, "postprocess_ms": 0.0}
    labeled_images = 0
    missing_labels = 0
    instances = 0
    started = time.perf_counter()
    for idx, image_path in enumerate(images):
        img = first_img if idx == 0 else cv2.imread(str(image_path))
        if img is None:
            raise ValueError(f"无法读取验证集图片: {image_path.name}")
        height, width = img.shape[:2]
        label_path = labels.get(image_path.stem.lower())
        gt_boxes = []
        if label_path is None:
            missing_labels += 1
        else:
            labeled_images += 1
            try:
                text = label_path.read_text(encoding="utf-8-sig")
            except OSError:
                raise ValueError(f"无法读取标签文件: {label_path.name}")
            gt_boxes = parse_yolo_label(
                text, width, height, len(names), source_name=label_path.name
            )
        instances += len(gt_boxes)
        gt_by_image.append(gt_boxes)
        preds, pre_ms, inf_ms, post_ms = _predict_one(model, img, imgsz, conf, iou)
        speed["preprocess_ms"] += pre_ms
        speed["inference_ms"] += inf_ms
        speed["postprocess_ms"] += post_ms
        pred_by_image.append(preds)
    elapsed = time.perf_counter() - started

    overall, per_class = compute_metrics(gt_by_image, pred_by_image, names)
    n_images = len(images)
    avg_pre = speed["preprocess_ms"] / n_images
    avg_inf = speed["inference_ms"] / n_images
    avg_post = speed["postprocess_ms"] / n_images
    avg_total = avg_pre + avg_inf + avg_post
    warnings = []
    if missing_labels:
        warnings.append(f"{missing_labels} 张图片没有同名 .txt 标签，已按无标注图片参与统计")
    if instances == 0:
        warnings.append("验证集缺少可用标签，仅返回处理速度，无法计算 mAP")

    cleaned_classes = []
    for item in per_class:
        cleaned_classes.append({
            "class_id": item["class_id"],
            "name": item["name"],
            "instances": item["instances"],
            "predictions": item["predictions"],
            "precision": _round(item["precision"]),
            "recall": _round(item["recall"]),
            "ap50": _round(item["ap50"]),
            "ap50_95": _round(item["ap50_95"]),
        })
    return {
        "model": tag,
        "classes": names,
        "images": n_images,
        "labeled_images": labeled_images,
        "instances": instances,
        "predictions": sum(len(item) for item in pred_by_image),
        "map50": _round(overall["map50"]),
        "map50_95": _round(overall["map50_95"]),
        "precision": _round(overall["precision"]),
        "recall": _round(overall["recall"]),
        "per_class": cleaned_classes,
        "speed": {
            "preprocess_ms": round(avg_pre, 2),
            "inference_ms": round(avg_inf, 2),
            "postprocess_ms": round(avg_post, 2),
            "total_ms": round(avg_total, 2),
            "fps": round(1000.0 / avg_total, 2) if avg_total > 0 else 0.0,
        },
        "settings": {
            "imgsz": int(imgsz),
            "conf": float(conf),
            "iou": float(iou),
            "device": device_text,
        },
        "elapsed_s": round(elapsed, 2),
        "warnings": warnings,
    }
