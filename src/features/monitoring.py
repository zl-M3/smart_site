# -*- coding: utf-8 -*-
"""实时当前帧的类别统计。"""
from collections import Counter


def count_current(detections):
    """仅统计当前帧检测框，避免将累计 Person 框误认为人数。"""
    counts = Counter(str(d.get("class")) for d in detections
                     if isinstance(d, dict) and d.get("class"))
    counts.setdefault("Person", 0)
    return dict(counts)
