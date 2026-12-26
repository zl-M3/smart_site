# -*- coding: utf-8 -*-
"""服务端单图推理：模型管理图片测试与 AI 实验室都通过该服务在服务器用 PyTorch 模型推理。"""

import threading
import time
from pathlib import Path

import cv2
import numpy as np

from detectors.yolov5 import load_model, predict
from features.alert_rules import normalize_class_name
from features.model_eval import DEFAULT_CLASS_NAMES

# 支持上传图片测试的模型 tag 及其权重配置键
TAG_WEIGHT_KEYS = {
    "ppe": "ppe_weights",
    "fire_smoke": "fire_weights",
    "equipment": "equipment_weights",
}
DEFAULT_TEST_IMGSZ = {"ppe": 416, "fire_smoke": 320, "equipment": 320}
# 与实时推理保持一致：烟火忽略 distractor；设备忽略 person（由安全帽模型负责）
from features.alert_rules import VEST_CLASSES
IGNORED_TEST_CLASSES = {
    "ppe": VEST_CLASSES,
    "fire_smoke": {"distractor"},
    "equipment": {"person", "distractor"},
}
MAX_TEST_BYTES = 10 * 1024 * 1024


class ImageInferenceService:
    """按模型 tag 缓存已加载的 PyTorch 模型，串行执行单图推理并返回归一化检测框。"""

    def __init__(self, config):
        self.helmet_thresholds = config.get("class_conf", {}).get("ppe", {})
        self.weights = {}
        detectors_cfg = config.get("detectors") or {}
        for tag, key in TAG_WEIGHT_KEYS.items():
            value = config.get(key)
            if not value:
                value = (detectors_cfg.get(tag) or {}).get("weights")
            if value:
                self.weights[tag] = str(value)
        self.device = str(config.get("device", "cpu"))
        self.iou = float(config.get("iou", 0.45))
        self._lock = threading.Lock()
        self._models = {}

    def _get_model(self, tag):
        weights = self.weights.get(tag)
        if not weights:
            raise FileNotFoundError(f"模型 {tag} 未配置权重")
        path = Path(weights)
        if not path.is_file():
            raise FileNotFoundError(f"模型权重不存在: {path.name}")
        mtime = path.stat().st_mtime_ns
        cached = self._models.get(tag)
        if cached and cached[0] == weights and cached[1] == mtime:
            return cached[2], cached[3]
        import torch

        device = torch.device(self.device)
        model, names = load_model(weights, DEFAULT_CLASS_NAMES.get(tag, []), device)
        self._models[tag] = (weights, mtime, model, names)
        return model, names

    def test(self, tag, data, conf, imgsz=None, iou=None):
        """对上传图片执行服务端推理，返回归一化到原图尺寸的检测框与耗时。"""
        if tag not in TAG_WEIGHT_KEYS:
            raise ValueError(f"不支持的模型: {tag}")
        array = np.frombuffer(data, dtype=np.uint8)
        img = cv2.imdecode(array, cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("无法解析上传的图片，请更换 jpg / png / bmp / webp 图片重试")
        height, width = img.shape[:2]
        size = int(imgsz or DEFAULT_TEST_IMGSZ.get(tag, 320))
        use_iou = self.iou if iou is None else float(iou)
        with self._lock:
            model, names = self._get_model(tag)
            started = time.perf_counter()
            if tag == "ppe":
                from features.helmet_postprocess import filter_helmet_boxes
                candidate_conf = min([float(conf), *self.helmet_thresholds.values()])
                raw = predict(model, img, candidate_conf, use_iou, size)
                raw = filter_helmet_boxes(raw, names, conf, self.helmet_thresholds)
            else:
                raw = predict(model, img, float(conf), use_iou, size)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
        ignored = IGNORED_TEST_CLASSES.get(tag, set())
        boxes = []
        if raw is not None and len(raw):
            for row in np.asarray(raw, dtype=float):
                if len(row) < 6:
                    continue
                x1, y1, x2, y2, score, cls = row[:6]
                cls_idx = int(cls)
                name = names[cls_idx] if 0 <= cls_idx < len(names) else str(cls_idx)
                if normalize_class_name(name) in ignored:
                    continue
                left = max(0.0, min(1.0, float(x1) / width))
                top = max(0.0, min(1.0, float(y1) / height))
                right = max(0.0, min(1.0, float(x2) / width))
                bottom = max(0.0, min(1.0, float(y2) / height))
                bw = right - left
                bh = bottom - top
                if bw <= 0 or bh <= 0:
                    continue
                boxes.append([
                    name,
                    round(float(score), 3),
                    round(left, 4),
                    round(top, 4),
                    round(bw, 4),
                    round(bh, 4),
                ])
        boxes.sort(key=lambda item: -item[1])
        return {
            "tag": tag,
            "classes": [str(name) for name in names if tag != "ppe" or normalize_class_name(name) not in VEST_CLASSES],
            "width": int(width),
            "height": int(height),
            "count": len(boxes),
            "boxes": boxes,
            "ms": round(elapsed_ms, 1),
            "imgsz": size,
            "conf": float(conf),
            "iou": use_iou,
        }
