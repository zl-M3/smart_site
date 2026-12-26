from unittest.mock import Mock
import numpy as np
from infer import run_detection
from features.vision import analyze_detections
from features.tracking import AlertTracker


def test_fire_independent_stills_and_real_video_confirmation(tmp_path):
    img = np.zeros((120, 160, 3), dtype=np.uint8)
    fire = ("fire_smoke", [[10, 10, 40, 40, .96, 0]], ["fire"])
    clear = ("fire_smoke", [], ["fire"])
    cfg = dict(fire_interval=2, conf_fire=.4, conf_smoke=.4)
    for video, results in [(False, [fire, clear]), (True, [fire, fire])]:
        detector = Mock()
        detector.detect.side_effect = results
        state = {}
        frames = [run_detection(cfg, {"fire_smoke": detector}, {}, None, tmp_path,
                                i, img, state, None, require_confirm=video)[1]["detections"]
                  for i in range(3 if video else 2)]
        assert detector.detect.call_count == 2
        if video:
            assert [d[0]["status"] for d in frames] == ["PENDING", "PENDING", "ALERT"]
        else:
            assert frames[0][0]["is_alert"] and not frames[1]


def test_machine_near_person_and_cooldown():
    tracker = AlertTracker(cooldown_s=60)
    for x, expected in [(150, False), (70, True), (70, True)]:
        _, record = analyze_detections(
            0, np.zeros((160, 200, 3), dtype=np.uint8),
            [[20, 30, 40, 130, .95, 0]], None, ["Person"], [], 0, None,
            raw_equipment=[[x, 30, 190, 130, .89, 0]], equipment_names=["excavator"])
        det = record["detections"]
        assert det[0]["is_alert"] == expected
        if expected:
            assert det[0]["alert_type"] == "EQUIPMENT_NEAR"
    assert tracker.update(det, "cam1", 100)[0]["type"] == "EQUIPMENT_NEAR"
    assert not tracker.update(det, "cam1", 101)
