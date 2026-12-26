from features.tracking import AlertTracker


def _no_hardhat(box):
    return {
        "model": "ppe",
        "class": "NO-Hardhat",
        "status": "PPE_VIOLATION",
        "alert_type": "PPE_NO_HARDHAT",
        "conf": 0.9,
        "bbox": list(box),
    }


def test_cooldown_per_target():
    tracker = AlertTracker(cooldown_s=10)
    det = [_no_hardhat((10, 10, 30, 50))]
    first = tracker.update(det, "camera:0", 100.0)
    assert len(first) == 1
    assert first[0]["alert_type"] == "PPE_NO_HARDHAT"
    assert first[0]["track_id"] == 1

    # 目标持续出现（间隔 <1s 不使其过期），冷却期内不再重复告警
    for step in range(1, 20):
        assert tracker.update(det, "camera:0", 100.0 + step * 0.5) == []
    assert tracker.suppressed == 19

    again = tracker.update(det, "camera:0", 110.0)
    assert len(again) == 1
    assert again[0]["track_id"] == 1


def test_two_targets_emit_independently_and_person_association():
    tracker = AlertTracker(cooldown_s=30)
    detections = [
        {"model": "ppe", "class": "Person", "status": "IN_ZONE", "conf": 0.9, "bbox": [0, 0, 100, 200]},
        _no_hardhat((40, 10, 60, 50)),
        _no_hardhat((300, 100, 320, 140)),
    ]
    events = tracker.update(detections, "camera:0", 100.0)
    assert len(events) == 2
    assert len({ev["track_id"] for ev in events}) == 2

    # 人员与违规框轻微移动，仍关联到原 Person 轨迹并在冷却期内被抑制
    moved = [
        {"model": "ppe", "class": "Person", "status": "IN_ZONE", "conf": 0.9, "bbox": [5, 0, 105, 200]},
        _no_hardhat((45, 10, 65, 50)),
    ]
    assert tracker.update(moved, "camera:0", 101.0) == []
    assert tracker.suppressed == 1


def test_same_person_retrack_is_suppressed_within_cooldown():
    tracker = AlertTracker(cooldown_s=60, stale_s=4)
    first = tracker.update([_no_hardhat((10, 10, 30, 50))], "camera:0", 100.0)
    assert len(first) == 1

    # 超过 stale_s 后同一目标框轻微抖动，即使重建了新 track_id 也不能重复计入
    assert tracker.update([_no_hardhat((14, 12, 36, 54))], "camera:0", 105.0) == []
    assert tracker.suppressed >= 1

    # 另一位位置较远的违规人员仍应正常产生一条新告警
    other = tracker.update([_no_hardhat((300, 100, 320, 140))], "camera:0", 106.0)
    assert len(other) == 1

    # 60 秒窗口结束后，同一目标仍在违规可再次计入一次
    again = tracker.update([_no_hardhat((16, 12, 38, 54))], "camera:0", 161.0)
    assert len(again) == 1


def test_track_expires_after_stale_timeout():
    tracker = AlertTracker(cooldown_s=0)
    det = [_no_hardhat((10, 10, 30, 50))]
    first = tracker.update(det, "camera:0", 100.0)[0]
    second = tracker.update(det, "camera:0", 103.0)[0]  # 超过 1 秒未出现，重新建轨
    assert second["track_id"] != first["track_id"]
