import os
import sys
from pathlib import Path

import numpy as np

_BACKEND = {}

def ensure_yolo_backend():
    """按需加载兼容层与 YOLOv5 vendor，供模型加载/推理使用。"""
    if _BACKEND:
        return _BACKEND
    src_dir = str(Path(__file__).resolve().parent.parent)
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)
    from compat import setup_vendor_env, trusted_torch_load
    setup_vendor_env()
    from models.common import DetectMultiBackend
    from utils.augmentations import letterbox
    from utils.general import non_max_suppression, scale_boxes
    _BACKEND.update({
        "trusted_torch_load": trusted_torch_load,
        "DetectMultiBackend": DetectMultiBackend,
        "letterbox": letterbox,
        "non_max_suppression": non_max_suppression,
        "scale_boxes": scale_boxes,
    })
    return _BACKEND


def load_model(weights, default_names, device):
    """加载单个权重，返回 (模型, 类别名列表)。"""
    if not os.path.isfile(weights):
        raise FileNotFoundError(f"模型权重不存在: {weights}")
    backend = ensure_yolo_backend()
    # 仅在构建本地可信 YOLOv5 模型期间放开 weights_only 限制，避免全局改写 torch.load
    with backend["trusted_torch_load"]():
        model = backend["DetectMultiBackend"](weights, device=device, dnn=False, fp16=False)
    model.eval()
    names = getattr(model, "names", None) or default_names
    if isinstance(names, dict):
        names = [names[i] for i in sorted(names)]
    return model, list(names)


def find_person_class(names):
    """定位 PPE 中 Person 类别索引；缺失时直接报错，禁止回退其他类别。"""
    for idx, name in enumerate(names or []):
        if str(name).strip().lower() == "person":
            return idx
    raise ValueError(
        f"PPE 模型缺少 Person 类别，无法执行围栏判定（fail-fast）；当前类别: {list(names or [])}"
    )


def to_tensor(img, imgsz, stride, device):
    """letterbox 缩放并转换为模型输入张量。"""
    import torch
    letterbox = ensure_yolo_backend()["letterbox"]
    letter = letterbox(img, new_shape=(imgsz, imgsz), auto=False, stride=stride)[0]
    x = np.ascontiguousarray(letter[:, :, ::-1].transpose(2, 0, 1))
    x = torch.from_numpy(x).to(device).float() / 255.0
    return x.unsqueeze(0), letter.shape[:2]


def predict(model, img, conf, iou, imgsz):
    """单帧推理并把检测框还原到原图坐标。"""
    backend = ensure_yolo_backend()
    x, img1_shape = to_tensor(img, imgsz, model.stride, model.device)
    import torch
    with torch.inference_mode():
        pred = model(x, augment=False, visualize=False)[0]
    dets = backend["non_max_suppression"](pred, conf, iou, max_det=300)[0]
    if dets is None or len(dets) == 0:
        return np.zeros((0, 6), dtype=float)
    dets[:, :4] = backend["scale_boxes"](img1_shape, dets[:, :4], img.shape[:2]).round()
    return dets.cpu().numpy()


