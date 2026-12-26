import pytest
import yaml

import runtime_config


def _write(tmp_path, text):
    path = tmp_path / "runtime.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_load_runtime_config_defaults(tmp_path):
    path = _write(tmp_path, "device: cpu\n")
    cfg = runtime_config.load_runtime_config(path)
    assert cfg["conf_ppe"] == 0.25
    assert cfg["conf_fire"] == 0.25
    assert cfg["conf_smoke"] == 0.25
    assert cfg["imgsz"] == 320
    assert cfg["fire_interval"] == 1
    assert cfg["alert_retention_days"] == 30.0
    assert set(cfg["detectors"]) == {"ppe", "fire_smoke", "equipment"}


def test_load_runtime_config_rejects_bad_values(tmp_path):
    bad_polygon = "polygon: [[0, 0], [1, 1], [2, 2]]\n"
    with pytest.raises(ValueError):
        runtime_config.load_runtime_config(_write(tmp_path, bad_polygon))
    with pytest.raises(ValueError):
        runtime_config.load_runtime_config(_write(tmp_path, "fire_interval: 0\n"))
    with pytest.raises(ValueError):
        runtime_config.load_runtime_config(_write(tmp_path, "alert_retention_days: -1\n"))
    with pytest.raises(ValueError):
        runtime_config.load_runtime_config(_write(tmp_path, "conf:\n  ppe: 1.5\n"))


def test_update_thresholds_preserves_comments_and_skips_unchanged(tmp_path):
    path = _write(
        tmp_path,
        "conf:\n  ppe: 0.69  # 安全帽阈值\n  fire: 0.35\n  smoke: 0.40\niou: 0.45\n",
    )
    cfg = runtime_config.update_thresholds(path, ppe=0.55)
    assert cfg["conf_ppe"] == 0.55
    assert cfg["conf_fire"] == 0.35
    text = path.read_text(encoding="utf-8")
    assert "ppe: 0.55  # 安全帽阈值" in text
    assert "iou: 0.45" in text

    mtime_before = path.stat().st_mtime_ns
    runtime_config.update_thresholds(path, ppe=0.55)
    assert path.stat().st_mtime_ns == mtime_before
    assert path.read_text(encoding="utf-8") == text


def test_update_thresholds_handles_inline_conf(tmp_path):
    path = _write(tmp_path, "conf: {ppe: 0.5, fire: 0.4, smoke: 0.3}\niou: 0.45\n")
    cfg = runtime_config.update_thresholds(path, fire=0.45)
    assert cfg["conf_ppe"] == 0.5
    assert cfg["conf_fire"] == 0.45
    assert cfg["conf_smoke"] == 0.3
    text = path.read_text(encoding="utf-8")
    assert sum(1 for line in text.splitlines() if line.startswith("conf:")) == 1
    raw = yaml.safe_load(text)
    assert raw["conf"] == {"ppe": 0.5, "fire": 0.45, "smoke": 0.3}
    assert raw["iou"] == 0.45


def test_update_thresholds_appends_missing_conf_block(tmp_path):
    path = _write(tmp_path, "iou: 0.45\n")
    cfg = runtime_config.update_thresholds(path, ppe=0.6, smoke=0.5, fire=0.6, equipment=0.45)
    assert (cfg["conf_ppe"], cfg["conf_fire"], cfg["conf_smoke"], cfg["conf_equipment"]) == (0.6, 0.6, 0.5, 0.45)
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["conf"] == {
        "ppe": 0.6, "fire": 0.6, "smoke": 0.5, "equipment": 0.45}


def test_update_thresholds_invalid_value(tmp_path):
    path = _write(tmp_path, "conf:\n  ppe: 0.5\n")
    with pytest.raises(ValueError):
        runtime_config.update_thresholds(path, ppe=2)


def test_load_runtime_config_parses_cameras(tmp_path):
    path = _write(tmp_path, """
max_cameras: 3
camera_fps: 2
cameras:
  - id: cam1
    name: 主入口
    source: dashboard/assets/training/0008.mp4
    enabled: true
  - id: cam2
    source: "0"
    enabled: true
    fps: 1.5
  - id: cam3
    source: rtsp://192.168.1.10/live
    enabled: false
""")
    cfg = runtime_config.load_runtime_config(path)
    assert cfg["max_cameras"] == 3
    assert cfg["camera_fps"] == 2.0
    assert [cam["id"] for cam in cfg["cameras"]] == ["cam1", "cam2", "cam3"]
    assert cfg["cameras"][0]["source"].replace("\\", "/").endswith("dashboard/assets/training/0008.mp4")
    assert cfg["cameras"][1]["source"] == "0" and cfg["cameras"][1]["fps"] == 1.5
    assert cfg["cameras"][2]["source"] == "rtsp://192.168.1.10/live"
    assert cfg["cameras"][2]["enabled"] is False


def test_load_runtime_config_rejects_more_than_three_cameras(tmp_path):
    block = "cameras:\n" + "".join(
        f"  - id: cam{i}\n    source: '{i}'\n    enabled: true\n" for i in range(1, 5)
    )
    with pytest.raises(ValueError):
        runtime_config.load_runtime_config(_write(tmp_path, block))
    with pytest.raises(ValueError):
        runtime_config.load_runtime_config(_write(tmp_path, "max_cameras: 4\n"))
    dup = "cameras:\n  - id: cam1\n    source: '0'\n  - id: cam1\n    source: '1'\n"
    with pytest.raises(ValueError):
        runtime_config.load_runtime_config(_write(tmp_path, dup))


def test_load_runtime_config_browser_camera_and_network_settings(tmp_path):
    cfg = runtime_config.load_runtime_config(_write(tmp_path, """
dashboard_host: 0.0.0.0
remote_access_code: "8888"
cameras:
  - id: cam1
    type: local
    source: "0"
  - id: cam2
    type: browser
    name: 2号位·远程接入
"""))
    assert cfg["dashboard_host"] == "0.0.0.0"
    assert cfg["remote_access_code"] == "8888"
    assert cfg["cameras"][0]["type"] == "local"
    assert cfg["cameras"][1]["type"] == "browser"
    assert cfg["cameras"][1]["source"] == "browser"
    with pytest.raises(ValueError):
        runtime_config.load_runtime_config(_write(tmp_path, "ssl_certfile: certs/a.pem\n"))
    with pytest.raises(ValueError):
        runtime_config.load_runtime_config(_write(tmp_path, "cameras:\n  - id: cam1\n    type: unknown\n"))
