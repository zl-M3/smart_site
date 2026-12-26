import json
import time

import numpy as np
from fastapi.testclient import TestClient

import dashboard_server
from features.alert_store import AlertStore


def test_signal_info_states():
    now = 1_700_000_000.0
    fresh = {"status": "running", "health": "online", "updated_ts": now - 1}
    assert dashboard_server._signal_info(fresh, 5.0, now)["code"] == "online"
    stale = {"status": "running", "health": "online", "updated_ts": now - 10}
    assert dashboard_server._signal_info(stale, 5.0, now)["code"] == "no_signal"
    offline_running = {"status": "running", "health": "offline", "updated_ts": now - 1}
    assert dashboard_server._signal_info(offline_running, 5.0, now)["code"] == "offline_running"
    disconnected = {"status": "disconnected", "updated_ts": now - 1}
    assert dashboard_server._signal_info(disconnected, 5.0, now)["code"] == "no_signal"
    assert dashboard_server._signal_info({"status": "completed", "updated_ts": now}, 5.0, now)["code"] == "completed"
    assert dashboard_server._signal_info({"status": "stopped", "updated_ts": now}, 5.0, now)["code"] == "stopped"
    assert dashboard_server._signal_info({"status": "error", "updated_ts": now}, 5.0, now)["code"] == "error"
    paused = dashboard_server._signal_info({"status": "paused", "updated_ts": now - 100}, 5.0, now)
    assert paused["code"] == "paused" and paused["label"] == "已暂时关闭" and not paused["is_live"]
    assert dashboard_server._signal_info(None, 5.0, now)["code"] == "offline"


def test_collect_live_prefers_state_without_reading_detections(tmp_path):
    now = time.time()
    state = {
        "status": "running", "health": "online", "mode": "camera", "source": "camera:0",
        "updated_ts": now, "frame_id": 3, "frames_processed": 4,
        "detection_count": 1, "total_alerts": 0, "recent_alerts": [],
        "detections": [{"class": "Person"}],
        "latest_image_ts_epoch": now, "latest_image_frame_id": 3,
    }
    (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf-8")
    (tmp_path / "latest.jpg").write_bytes(b"jpg")
    live, records = dashboard_server.collect_live(tmp_path, 5.0)
    assert live["has_state"] is True
    assert live["signal"] == "online"
    assert live["current_counts"]["Person"] == 1
    assert records == []


def test_collect_live_falls_back_to_detections_json(tmp_path):
    records = [{
        "frame": 0, "source": "demo/a.jpg",
        "detections": [{
            "model": "ppe", "class": "NO-Hardhat", "status": "PPE_VIOLATION",
            "alert_type": "PPE_NO_HARDHAT", "conf": 0.9, "bbox": [0, 0, 10, 20],
        }],
    }]
    (tmp_path / "detections.json").write_text(json.dumps(records), encoding="utf-8")
    live, returned = dashboard_server.collect_live(tmp_path, 5.0)
    assert live["has_state"] is False
    assert live["offline_fallback"] is True
    assert live["total_alerts"] == 1
    assert live["alerts"][0]["type"] == "PPE_NO_HARDHAT"
    assert returned == records


def test_cleanup_old_data_removes_alerts_and_evidence(tmp_path):
    db = tmp_path / "events.sqlite3"
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()
    old_name = "a" * 32 + ".jpg"
    new_name = "b" * 32 + ".jpg"
    (evidence_dir / old_name).write_bytes(b"old")
    (evidence_dir / new_name).write_bytes(b"new")
    store = AlertStore(db)
    try:
        now = time.time()
        store.add([
            {"event_id": "old", "type": "ZONE_OUT", "source": "camera:0", "ts": now - 40 * 86400,
             "snapshot_url": f"/evidence/{old_name}"},
            {"event_id": "new", "type": "ZONE_OUT", "source": "camera:0", "ts": now,
             "snapshot_url": f"/evidence/{new_name}"},
        ])
        deleted = dashboard_server.cleanup_old_data(store, db, 30)
        assert deleted == 1
        assert not (evidence_dir / old_name).exists()
        assert (evidence_dir / new_name).exists()
        assert [item["event_id"] for item in store.query()["items"]] == ["new"]
    finally:
        store.close()


def test_api_routes_and_cache_headers(tmp_path):
    cfg = dashboard_server.load_runtime_config()
    cfg = dict(cfg)
    cfg["alert_db"] = str(tmp_path / "events.sqlite3")
    cfg["output_dir"] = str(tmp_path / "out")
    cfg["alert_retention_days"] = 0
    cfg_path = tmp_path / "runtime.yaml"
    cfg_path.write_text("conf:\n  ppe: 0.5\n  fire: 0.35\n  smoke: 0.4\n", encoding="utf-8")
    cfg["config_path"] = str(cfg_path)
    app = dashboard_server.create_app(cfg)
    with TestClient(app) as client:
        status_resp = client.get("/api/status")
        assert status_resp.status_code == 200
        body = status_resp.json()
        assert body["live"]["has_state"] is False
        assert status_resp.headers["cache-control"] == "no-store"

        models_resp = client.get("/api/models")
        assert models_resp.status_code == 200
        assert "PPE" in models_resp.json()

        get_thresholds = client.get("/api/config/thresholds")
        assert get_thresholds.json() == {"ppe": 0.5, "fire": 0.35, "smoke": 0.4, "equipment": 0.5}
        put_resp = client.put("/api/config/thresholds", json={"ppe": 0.6})
        assert put_resp.status_code == 200
        assert put_resp.json()["ppe"] == 0.6

        summary_resp = client.get("/api/alerts/summary")
        assert summary_resp.status_code == 200
        assert summary_resp.json()["total"] == 0

        index_resp = client.get("/")
        assert index_resp.status_code == 200
        assert index_resp.headers["cache-control"] == "no-cache"

        asset_resp = client.get("/dashboard/assets/mock/site-cam-2.webp")
        assert asset_resp.status_code == 200
        assert "immutable" in asset_resp.headers["cache-control"]


def test_multi_camera_status_and_infer_route(tmp_path):
    now = time.time()
    cameras = []
    for index, cam_id in enumerate(("cam1", "cam2", "cam3"), start=1):
        cam_dir = tmp_path / "cameras" / cam_id
        cam_dir.mkdir(parents=True)
        state = {
            "status": "running", "health": "online", "mode": "camera", "source": cam_id,
            "updated_ts": now, "frame_id": index, "frames_processed": index + 1,
            "detection_count": 1, "total_alerts": 0, "recent_alerts": [],
            "detections": [{"class": "Person", "conf": 0.9}],
            "latest_image_ts_epoch": now, "latest_image_frame_id": index,
        }
        (cam_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
        (cam_dir / "latest.jpg").write_bytes(f"jpg-{cam_id}".encode())
        cameras.append({
            "id": cam_id, "name": f"机位{cam_id[-1]}", "code": f"P{index}",
            "source": str(index), "enabled": True, "fps": 2.0, "loop": True, "polygon": None,
        })
    cfg = dict(dashboard_server.load_runtime_config())
    cfg["output_dir"] = str(tmp_path)
    cfg["alert_db"] = str(tmp_path / "events.sqlite3")
    cfg["alert_retention_days"] = 0
    cfg["cameras"] = cameras
    cfg["max_cameras"] = 3
    app = dashboard_server.create_app(cfg)
    with TestClient(app) as client:
        cameras_resp = client.get("/api/cameras")
        assert cameras_resp.status_code == 200
        cam_body = cameras_resp.json()
        assert cam_body["max_cameras"] == 3
        assert [item["id"] for item in cam_body["cameras"]] == ["cam1", "cam2", "cam3"]
        assert cam_body["cameras"][0]["live"]["signal"] == "online"
        assert cam_body["cameras"][0]["latest_image_url"].startswith("/infer/cameras/cam1/latest.jpg")

        status_body = client.get("/api/status").json()
        assert status_body["live"]["mode"] == "multi_camera"
        assert status_body["live"]["cameras_online"] == 3
        assert status_body["live"]["current_counts"]["Person"] == 3
        assert status_body["frame_count"] == 9
        assert len(status_body["cameras"]) == 3

        img_resp = client.get("/infer/cameras/cam2/latest.jpg")
        assert img_resp.status_code == 200
        assert img_resp.content == b"jpg-cam2"


def test_image_test_endpoint_uses_server_validation(tmp_path):
    cfg = dict(dashboard_server.load_runtime_config())
    cfg["output_dir"] = str(tmp_path / "out")
    cfg["alert_db"] = str(tmp_path / "events.sqlite3")
    cfg["alert_retention_days"] = 0
    app = dashboard_server.create_app(cfg)
    with TestClient(app) as client:
        unknown = client.post(
            "/api/models/unknown/test",
            files={"file": ("a.jpg", b"x", "image/jpeg")},
        )
        assert unknown.status_code == 404

        bad_image = client.post(
            "/api/models/ppe/test",
            files={"file": ("a.jpg", b"not-an-image", "image/jpeg")},
            data={"imgsz": "320", "conf": "0.5"},
        )
        assert bad_image.status_code == 400
        assert "无法解析" in bad_image.json()["error"]

        bad_size = client.post(
            "/api/models/ppe/test",
            files={"file": ("a.jpg", b"x", "image/jpeg")},
            data={"imgsz": "33"},
        )
        assert bad_size.status_code == 422

        empty = client.post(
            "/api/models/ppe/test",
            files={"file": ("a.jpg", b"", "image/jpeg")},
        )
        assert empty.status_code == 400


def test_camera_power_pause_and_resume(tmp_path):
    cfg = dict(dashboard_server.load_runtime_config())
    cfg["output_dir"] = str(tmp_path / "out")
    cfg["alert_db"] = str(tmp_path / "events.sqlite3")
    cfg["alert_retention_days"] = 0
    app = dashboard_server.create_app(cfg)
    with TestClient(app) as client:
        response = client.put("/api/cameras/cam1/power", json={"paused": True})
        assert response.status_code == 200
        assert response.json()["paused"] is True
        assert response.json()["paused_cameras"] == ["cam1"]
        assert (tmp_path / "out" / "camera_control.json").is_file()
        cameras = client.get("/api/cameras").json()["cameras"]
        assert next(cam for cam in cameras if cam["id"] == "cam1")["paused"] is True
        assert next(cam for cam in cameras if cam["id"] == "cam2")["paused"] is False

        assert client.put("/api/cameras/missing/power", json={"paused": True}).status_code == 404

        response = client.put("/api/cameras/cam1/power", json={"paused": False})
        assert response.status_code == 200
        assert response.json()["paused"] is False
        assert response.json()["paused_cameras"] == []
        cameras = client.get("/api/cameras").json()["cameras"]
        assert next(cam for cam in cameras if cam["id"] == "cam1")["paused"] is False


def test_publisher_mark_paused_and_resume(tmp_path):
    from features.publishing import RuntimePublisher

    db = tmp_path / "events.sqlite3"
    publisher = RuntimePublisher(tmp_path / "cam", "camera", "cam1", alert_db=db)
    try:
        publisher.start()
        publisher.mark_running(online=True)
        publisher.publish_frame(0, "cam1", {"detections": []}, np.zeros((8, 8, 3), dtype="uint8"))
        publisher.mark_paused(True)
        state = json.loads((tmp_path / "cam" / "state.json").read_text(encoding="utf-8"))
        assert state["status"] == "paused" and state["health"] == "offline"
        assert "关闭" in state["reason"] and state["detections"] == []
        live, _ = dashboard_server.collect_live(tmp_path / "cam", 5.0, allow_fallback=False)
        assert live["signal"] == "paused" and live["signal_label"] == "已暂时关闭"

        publisher.mark_paused(False)
        state = json.loads((tmp_path / "cam" / "state.json").read_text(encoding="utf-8"))
        assert state["status"] == "running" and state["health"] == "online"
        assert state["reason"] is None
    finally:
        publisher.finish("stopped")


def test_without_cameras_config_returns_single_compatible_camera(tmp_path):
    cfg = dict(dashboard_server.load_runtime_config())
    cfg["output_dir"] = str(tmp_path)
    cfg["alert_db"] = str(tmp_path / "events.sqlite3")
    cfg["alert_retention_days"] = 0
    cfg["cameras"] = []
    app = dashboard_server.create_app(cfg)
    with TestClient(app) as client:
        body = client.get("/api/cameras").json()
        assert [item["id"] for item in body["cameras"]] == ["main"]
        status_body = client.get("/api/status").json()
        assert status_body["live"]["offline_fallback"] is True
        assert len(status_body["cameras"]) == 1
