import json
import threading
import time

import numpy as np
import pytest

import infer
from features.publishing import RuntimePublisher
from features.vision import (
    analyze_detections,
    classify_detection,
    filter_fire_smoke_conf,
    fire_smoke_confirmed,
    is_plausible_no_hardhat_box,
    parse_polygon,
    zone_status,
)


def test_zone_status_and_parse_polygon():
    polygon = parse_polygon("[[0,0],[1,0],[1,1],[0,1]]", 100, 100)
    assert zone_status((40, 40, 60, 90), polygon) == "IN_ZONE"
    assert zone_status((0, 0, 10, 10), polygon) == "IN_ZONE"
    assert zone_status((120, 120, 140, 150), polygon) == "OUT_ZONE"
    assert zone_status((40, 40, 60, 90), None) == "NO_ZONE"
    with pytest.raises(ValueError):
        parse_polygon("[[0,0],[1,1]]", 100, 100)


def test_is_plausible_no_hardhat_box():
    assert is_plausible_no_hardhat_box((0, 0, 20, 30))
    assert not is_plausible_no_hardhat_box((0, 0, 200, 10))
    assert not is_plausible_no_hardhat_box((0, 0, 1, 1))


def test_classify_detection_and_filter_conf():
    polygon = parse_polygon("[[0,0],[1,0],[1,1],[0,1]]", 100, 100)
    status, alert_type = classify_detection("ppe", 1, "NO-Hardhat", (10, 10, 30, 50), polygon, 2)
    assert (status, alert_type) == ("PPE_VIOLATION", "PPE_NO_HARDHAT")
    # 人员越界功能已取消：Person 无论框在围栏内外都不产生 ZONE_OUT 告警
    status, alert_type = classify_detection("ppe", 2, "Person", (40, 40, 60, 90), polygon, 2)
    assert (status, alert_type) == ("", None)
    status, alert_type = classify_detection("ppe", 2, "Person", (120, 120, 140, 150), polygon, 2)
    assert (status, alert_type) == ("", None)
    status, alert_type = classify_detection("fire_smoke", 0, "Fire", (1, 1, 10, 10), polygon, 2,
                                            fire_alert=False)
    assert (status, alert_type) == ("PENDING", None)
    status, alert_type = classify_detection("fire_smoke", 0, "Fire", (1, 1, 10, 10), polygon, 2)
    assert (status, alert_type) == ("ALERT", "FIRE_SMOKE")
    assert classify_detection("equipment", 0, "Crane", (1, 1, 10, 10), polygon, 2) == ("", None)

    dets = np.array([
        [0, 0, 10, 10, 0.30, 0],  # Fire 低于 0.35
        [0, 0, 10, 10, 0.36, 0],  # Fire 达标
        [0, 0, 10, 10, 0.41, 1],  # Smoke 达标
        [0, 0, 10, 10, 0.41, 2],  # distractor 干扰类始终丢弃
        [0, 0, 10, 10, 0.41, 3],  # 未知类别按较低阈值 0.35 保留
    ])
    kept = filter_fire_smoke_conf(dets, ["fire", "smoke", "distractor", "Other"], 0.35, 0.40)
    assert kept.shape == (3, 6)


def test_fire_smoke_confirmed_requires_same_class_and_iou():
    prev = [{"class": "Fire", "bbox": [10, 10, 50, 50]}]
    assert fire_smoke_confirmed("Fire", (12, 12, 52, 52), prev)
    assert not fire_smoke_confirmed("Smoke", (12, 12, 52, 52), prev)
    assert not fire_smoke_confirmed("Fire", (200, 200, 240, 240), prev)
    assert not fire_smoke_confirmed("Fire", (12, 12, 52, 52), [])


def test_analyze_detections_handles_equipment_without_alerts():
    img = np.zeros((60, 100, 3), dtype=np.uint8)
    names = ["bull_dozer", "dump_truck", "excavator", "person"]
    raw = np.array([
        [10, 10, 50, 50, 0.9, 0],  # 推土机
        [20, 20, 40, 55, 0.8, 3],  # person 由安全帽模型负责，设备模型忽略
    ])
    canvas, record = analyze_detections(
        0, img, None, None, [], [], None, None,
        raw_equipment=raw, equipment_names=names,
    )
    assert canvas.shape == img.shape
    assert len(record["detections"]) == 1
    det = record["detections"][0]
    assert det["model"] == "equipment" and det["class"] == "bull_dozer"
    assert det["alert_type"] is None and det["is_alert"] is False


def test_legacy_vest_detections_ignored():
    img = np.zeros((60, 100, 3), dtype=np.uint8)
    raw_ppe = np.array([[40, 40, 60, 90, 0.9, 4]])  # NO-Safety Vest
    canvas, record = analyze_detections(
        0, img, raw_ppe, None,
        ["Hardhat", "NO-Hardhat", "Person", "Safety Vest", "NO-Safety Vest"], ["Fire", "Smoke"],
        2, None,
    )
    assert canvas.shape == img.shape
    assert record["frame"] == 0
    assert record["detections"] == []


def test_finalize_streamed_records(tmp_path):
    stream = tmp_path / "records.stream"
    out = tmp_path / "detections.json"
    stream.write_text('{"frame": 0}\n{"frame": 1}\n', encoding="utf-8")
    infer.finalize_streamed_records(stream, out)
    assert not stream.exists()
    assert json.loads(out.read_text(encoding="utf-8")) == [{"frame": 0}, {"frame": 1}]


class _FakeCapture:
    def __init__(self, frames):
        self.frames = list(frames)
        self.lock = threading.Lock()

    def read(self):
        time.sleep(0.005)
        with self.lock:
            if not self.frames:
                return False, None
            return True, self.frames.pop(0)


def test_latest_frame_reader_keeps_latest_and_reports_disconnect():
    frames = [np.full((4, 4, 3), value, dtype=np.uint8) for value in (1, 2, 3)]
    reader = infer.LatestFrameReader(_FakeCapture(frames))
    reader.start()
    try:
        seen = []
        seq = 0
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            img, seq = reader.read(seq, timeout=1.0)
            if img is None:
                break
            seen.append(int(img[0, 0, 0]))
            time.sleep(0.03)  # 模拟慢速推理，采集端在此期间持续产帧
        assert seen, "应至少读取到一帧"
        assert seen == sorted(seen)
        assert seen[-1] == 3, "只保留最新帧，应能读到最后一帧"
        assert len(seen) < 3, "中间旧帧应被丢弃而不是逐帧排队"
    finally:
        reader.stop()


def _canvas():
    return np.zeros((32, 32, 3), dtype=np.uint8)


def test_publisher_throttles_and_flushes_on_finish(tmp_path):
    publisher = RuntimePublisher(
        tmp_path / "out", "camera", "camera:0", cooldown_s=0,
        alert_db=tmp_path / "alerts" / "events.sqlite3", snapshots=False,
        publish_interval_s=60,
    )
    publisher.start()
    publisher.mark_running(online=True)
    publisher.publish_frame(0, "camera:0", {"detections": []}, _canvas())
    first = json.loads(publisher.state_path.read_text(encoding="utf-8"))
    assert first["frame_id"] == 0
    assert "\n" not in publisher.state_path.read_text(encoding="utf-8")  # 紧凑 JSON

    publisher.publish_frame(1, "camera:0", {"detections": [
        {"model": "ppe", "class": "Person", "status": "IN_ZONE", "conf": 0.9, "bbox": [0, 0, 10, 10]}
    ]}, _canvas())
    # 未到发布间隔且无新告警：内存计数已更新，但暂不落盘
    throttled = json.loads(publisher.state_path.read_text(encoding="utf-8"))
    assert throttled["frame_id"] == 0
    assert publisher.frames_processed == 2

    publisher.finish("completed", reason="测试结束")
    final = json.loads(publisher.state_path.read_text(encoding="utf-8"))
    assert final["status"] == "completed"
    assert final["frame_id"] == 1
    assert final["frames_processed"] == 2
    assert (tmp_path / "out" / "latest.jpg").is_file()


def test_ppe_box_colors_by_class():
    from features.vision import ppe_box_color, detection_box_color

    assert ppe_box_color("Person") == (255, 110, 0)
    assert ppe_box_color("Hardhat") == (0, 200, 0)
    assert ppe_box_color("NO-Hardhat") == (0, 0, 255)
    assert ppe_box_color("Fire") is None
    assert detection_box_color({"model": "ppe", "class": "Person"}) == (255, 110, 0)
    assert detection_box_color({"model": "ppe", "class": "Hardhat"}) == (0, 200, 0)
    assert detection_box_color({"model": "ppe", "class": "NO-Hardhat"}) == (0, 0, 255)
    assert detection_box_color({"model": "fire_smoke", "class": "Fire", "alert_type": "FIRE_SMOKE"}) == (0, 0, 255)


def test_run_detection_reuses_fire_cache_per_camera(tmp_path):
    class FakeDetector:
        def __init__(self, names):
            self.names = names
            self.calls = 0

        def detect(self, img):
            self.calls += 1
            return self.names, np.zeros((0, 6), dtype=float), self.names

    detectors = {
        "ppe": FakeDetector(["Hardhat", "NO-Hardhat", "Person"]),
        "fire_smoke": FakeDetector(["Fire", "Smoke"]),
    }
    cfg = {"fire_interval": 2, "conf_fire": 0.35, "conf_smoke": 0.40}
    state = {"prev": [], "cache": None}
    img = np.zeros((20, 20, 3), dtype=np.uint8)
    infer.run_detection(cfg, detectors, {}, 2, tmp_path, 0, img, state, None)
    assert detectors["fire_smoke"].calls == 1
    infer.run_detection(cfg, detectors, {}, 2, tmp_path, 1, img, state, None)
    assert detectors["fire_smoke"].calls == 1  # 间隔帧复用上次烟火结果
    infer.run_detection(cfg, detectors, {}, 2, tmp_path, 2, img, state, None)
    assert detectors["fire_smoke"].calls == 2


def test_open_capture_loops_local_video(tmp_path):
    import cv2

    video = tmp_path / "sample.mp4"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), 5, (32, 32))
    assert writer.isOpened()
    for value in (10, 20):
        frame = np.full((32, 32, 3), value, dtype=np.uint8)
        writer.write(frame)
    writer.release()
    capture, is_video = infer.open_capture(str(video), loop=True)
    try:
        assert is_video is True
        assert capture.capture is not None
        values = []
        for _ in range(4):
            ok, frame = capture.read()
            assert ok
            values.append(int(frame[0, 0, 0]))
        assert values[0] == values[2] and values[1] == values[3]
        assert values[0] != values[1]
    finally:
        capture.release()


def test_publisher_flushes_immediately_on_alert(tmp_path):
    publisher = RuntimePublisher(
        tmp_path / "out", "camera", "camera:0", cooldown_s=30,
        alert_db=tmp_path / "alerts" / "events.sqlite3", snapshots=False,
        publish_interval_s=60,
    )
    publisher.start()
    publisher.mark_running(online=True)
    publisher.publish_frame(0, "camera:0", {"detections": []}, _canvas())
    events = publisher.publish_frame(1, "camera:0", {"detections": [{
        "model": "ppe", "class": "NO-Hardhat", "status": "PPE_VIOLATION",
        "alert_type": "PPE_NO_HARDHAT", "conf": 0.9, "bbox": [10, 10, 30, 50],
    }]}, _canvas())
    assert len(events) == 1
    state = json.loads(publisher.state_path.read_text(encoding="utf-8"))
    assert state["frame_id"] == 1
    assert state["total_alerts"] == 1
    publisher.finish("stopped")
