import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import dashboard_server
from features.remote_cameras import RemoteCameraHub, RemoteFrameReader


def _jpeg_bytes():
    ok, buffer = cv2.imencode(".jpg", np.zeros((32, 32, 3), dtype=np.uint8))
    assert ok
    return buffer.tobytes()


def test_hub_claim_duplicate_and_release(tmp_path):
    hub = RemoteCameraHub(tmp_path / ".remote", access_code="1234")
    assert hub.authorize("1234") is True
    assert hub.authorize("wrong") is False
    session = hub.claim("cam2", "设备A")
    assert session
    assert hub.claim("cam2", "设备B") is None
    assert hub.claim("cam3", "设备B")
    seq = hub.record_frame("cam2", session, _jpeg_bytes())
    assert seq > 0
    snapshot = hub.snapshot()
    assert snapshot["cam2"]["connected"] is True
    assert snapshot["cam2"]["frames"] == 1
    with pytest.raises(ValueError):
        hub.record_frame("cam2", session, b"not-a-jpeg")
    hub.release("cam2", session)
    assert hub.claim("cam2", "设备B")


def test_remote_frame_reader_only_reads_connected_new_frames(tmp_path):
    spool = tmp_path / ".remote"
    hub = RemoteCameraHub(spool)
    reader = RemoteFrameReader(spool / "cam2")
    img, seq = reader.read(0, timeout=0.06)
    assert img is None and seq == 0

    session = hub.claim("cam2", "测试电脑")
    first = hub.record_frame("cam2", session, _jpeg_bytes())
    img, seq = reader.read(0, timeout=0.2)
    assert img is not None and seq == first and img.shape[:2] == (32, 32)
    img2, seq2 = reader.read(seq, timeout=0.06)
    assert img2 is None and seq2 == seq

    hub.release("cam2", session)
    img3, seq3 = reader.read(seq, timeout=0.06)
    assert img3 is None and seq3 == seq

    time.sleep(0.01)
    session2 = hub.claim("cam2", "第二台电脑")
    second = hub.record_frame("cam2", session2, _jpeg_bytes())
    img4, seq4 = reader.read(seq, timeout=0.2)
    assert img4 is not None and seq4 == second and seq4 > seq


def test_browser_camera_websocket_and_api(tmp_path):
    cfg = dict(dashboard_server.load_runtime_config())
    cfg["output_dir"] = str(tmp_path)
    cfg["alert_db"] = str(tmp_path / "events.sqlite3")
    cfg["alert_retention_days"] = 0
    cfg["remote_access_code"] = "2468"
    cfg["cameras"] = [{
        "id": "cam2", "name": "2号位·远程接入", "code": "P2", "type": "browser",
        "source": "browser", "enabled": True, "fps": 2.0, "loop": True, "polygon": None,
    }]
    app = dashboard_server.create_app(cfg)
    with TestClient(app) as client:
        info = client.get("/api/remote/info").json()
        assert info["requires_code"] is True
        assert [slot["id"] for slot in info["slots"]] == ["cam2"]

        with pytest.raises(WebSocketDisconnect) as wrong_code:
            with client.websocket_connect("/ws/camera/cam2?token=bad") as ws:
                ws.receive_json()
        assert wrong_code.value.code == 4401

        with client.websocket_connect("/ws/camera/cam2?token=2468&client=测试电脑") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready" and ready["camera_id"] == "cam2"
            with pytest.raises(WebSocketDisconnect) as occupied:
                with client.websocket_connect("/ws/camera/cam2?token=2468") as second:
                    second.receive_json()
            assert occupied.value.code == 4409
            ws.send_bytes(_jpeg_bytes())
            time.sleep(0.1)
            cameras = client.get("/api/cameras").json()["cameras"]
            cam2 = next(item for item in cameras if item["id"] == "cam2")
            assert cam2["type"] == "browser"
            assert cam2["remote"]["connected"] is True
            assert cam2["remote"]["client"] == "测试电脑"
            assert cam2["remote"]["frames"] >= 1
        time.sleep(0.1)
        cameras = client.get("/api/cameras").json()["cameras"]
        cam2 = next(item for item in cameras if item["id"] == "cam2")
        assert cam2["remote"]["connected"] is False
