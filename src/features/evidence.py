# -*- coding: utf-8 -*-
"""告警发生时保存一张本地证据图，同帧多个告警共享。"""
from pathlib import Path
from uuid import uuid4

import cv2


def save_evidence(canvas, folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    name = uuid4().hex + ".jpg"
    ok, encoded = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    if not ok:
        raise OSError("告警图片编码失败")
    (folder / name).write_bytes(encoded.tobytes())
    return "/evidence/" + name
