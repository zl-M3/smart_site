import io
import zipfile

import pytest
from fastapi.testclient import TestClient

import dashboard_server
from features.model_eval import (
    _compute_ap,
    compute_metrics,
    ingest_uploads,
    parse_yolo_label,
)


class _FakeUpload:
    def __init__(self, name, data):
        self.filename = name
        self.file = io.BytesIO(data)


def test_parse_yolo_label_converts_normalized_box():
    boxes = parse_yolo_label("0 0.5 0.5 0.5 0.5\n", 100, 200, 3, "a.txt")
    assert boxes == [(0, (25.0, 50.0, 75.0, 150.0))]


def test_parse_yolo_label_rejects_unknown_class_and_bad_format():
    with pytest.raises(ValueError, match="超出模型类别范围"):
        parse_yolo_label("3 0.5 0.5 0.2 0.2", 100, 100, 3, "bad.txt")
    with pytest.raises(ValueError, match="标签格式错误"):
        parse_yolo_label("0 0.5 0.5", 100, 100, 3, "bad.txt")


def test_ingest_uploads_zip_is_flattened_and_safe(tmp_path):
    files = [
        _FakeUpload("photo.jpg", b"image-bytes"),
        _FakeUpload("photo.txt", b"0 0.5 0.5 0.2 0.2"),
    ]
    assert ingest_uploads(files, tmp_path) == 2
    assert (tmp_path / "photo.jpg").read_bytes() == b"image-bytes"
    assert (tmp_path / "photo.txt").read_text() == "0 0.5 0.5 0.2 0.2"

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("images/val_a.jpg", b"jpg-a")
        archive.writestr("labels/val_a.txt", "0 0.5 0.5 0.1 0.1")
        archive.writestr("../../outside.jpg", b"jpg-b")
        archive.writestr("__MACOSX/._val_a.jpg", b"mac")
    zip_dir = tmp_path / "zip"
    saved = ingest_uploads([_FakeUpload("dataset.zip", buffer.getvalue())], zip_dir)
    assert saved == 1
    assert (zip_dir / "val_a.jpg").exists()
    assert (zip_dir / "val_a.txt").exists()
    assert (zip_dir / "outside.jpg").exists()
    assert not (tmp_path / "outside.jpg").exists()


def test_compute_metrics_exact_match():
    gt = [[(0, (0.0, 0.0, 10.0, 10.0))]]
    preds = [[(0, 0.9, (0.0, 0.0, 10.0, 10.0))]]
    overall, per_class = compute_metrics(gt, preds, ["Hardhat", "Person"])
    assert overall["map50"] == pytest.approx(1.0)
    assert overall["map50_95"] == pytest.approx(1.0)
    assert overall["precision"] == pytest.approx(1.0)
    assert overall["recall"] == pytest.approx(1.0)
    assert per_class[0]["instances"] == 1
    assert per_class[1]["instances"] == 0
    assert per_class[1]["ap50"] is None


def test_compute_metrics_partial_iou_average_over_thresholds():
    # IoU = 90 / 110 ≈ 0.818：0.50~0.80 共 7 个阈值命中，0.85~0.95 不命中
    gt = [[(0, (0.0, 0.0, 10.0, 10.0))]]
    preds = [[(0, 0.9, (1.0, 0.0, 11.0, 10.0))]]
    overall, per_class = compute_metrics(gt, preds, ["Hardhat"])
    assert overall["map50"] == pytest.approx(1.0)
    assert overall["map50_95"] == pytest.approx(0.7)
    assert per_class[0]["ap50_95"] == pytest.approx(0.7)


def test_compute_metrics_low_iou_and_false_positive():
    gt = [[(0, (0.0, 0.0, 10.0, 10.0))]]
    preds = [[
        (0, 0.9, (5.0, 0.0, 15.0, 10.0)),  # IoU = 1/3 < 0.5
        (0, 0.8, (0.0, 0.0, 10.0, 10.0)),
    ]]
    overall, _ = compute_metrics(gt, preds, ["Hardhat"])
    # 高置信度预测是 FP，第二个预测为 TP；AP 为 0.5，Precision 0.5 / Recall 1.0
    assert overall["precision"] == pytest.approx(0.5)
    assert overall["recall"] == pytest.approx(1.0)
    assert overall["map50"] == pytest.approx(0.5)


def test_compute_ap_empty_curve_is_zero():
    assert _compute_ap([], []) == pytest.approx(0.0)


def test_evaluate_endpoint_validates_tag_and_dataset(tmp_path):
    config = dashboard_server.load_dashboard_config()
    config = {
        **config,
        "output_dir": str(tmp_path / "out"),
        "alert_db": str(tmp_path / "events.sqlite3"),
    }
    app = dashboard_server.create_app(config)
    with TestClient(app) as client:
        unknown = client.post(
            "/api/models/unknown/evaluate",
            files=[("files", ("a.jpg", b"x", "image/jpeg"))],
            data={"imgsz": "320"},
        )
        assert unknown.status_code == 404

        text_only = client.post(
            "/api/models/ppe/evaluate",
            files=[("files", ("readme.txt", b"no images", "text/plain"))],
            data={"imgsz": "320"},
        )
        assert text_only.status_code == 400
        assert "没有找到图片" in text_only.json()["error"]
