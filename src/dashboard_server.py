# -*- coding: utf-8 -*-
"""智慧工地 FastAPI 服务与大屏数据汇总。"""
import argparse
import asyncio
import csv
import json
import logging
import math
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, Annotated

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field

from features.alert_rules import ALERT_LABELS, alert_type_for_detection
from features.alert_store import AlertStore
from features.camera_control import read_paused, write_paused, camera_control_lock
from features.image_inference import (
    DEFAULT_TEST_IMGSZ, MAX_TEST_BYTES, TAG_WEIGHT_KEYS, ImageInferenceService,
)
from features.model_eval import EVAL_CONF, EVAL_IOU, evaluate_dataset, ingest_uploads
from features.monitoring import count_current
from features.remote_cameras import MAX_FRAME_BYTES, RemoteCameraHub, remote_spool_root
from runtime_config import load_runtime_config, update_thresholds

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_DIR = PROJECT_ROOT / "dashboard"
DEMO_DIR = PROJECT_ROOT / "demo"
RUNS_DIR = PROJECT_ROOT / "runs"
CONFIG_PATH = PROJECT_ROOT / "configs" / "runtime.yaml"
TRAIN_MODELS = ("PPE", "FireSmoke")
RETENTION_INTERVAL_S = 6 * 3600

# 训练指标来自静态 results.csv，按文件 mtime 缓存，避免每次轮询重复解析
_MODELS_CACHE = {"key": None, "value": None}
# 输出目录检测图列表按目录 mtime 缓存
_IMAGES_CACHE = {"key": None, "value": []}


def load_dashboard_config():
    return load_runtime_config(CONFIG_PATH)


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _to_float(value):
    try:
        num = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _mark_url(name, version=None, prefix=""):
    url = f"/infer/{prefix}{name}"
    if version is not None:
        url += f"?v={version}"
    return url


def _normalize_alert(ev, default_type=None):
    alert_type = ev.get("alert_type") or ev.get("type") or default_type
    frame = ev.get("frame", ev.get("frame_id"))
    return {
        **ev,
        "type": alert_type,
        "alert_type": alert_type,
        "label": ALERT_LABELS.get(alert_type, alert_type),
        "frame": frame,
    }


def _signal_info(state, stale_s, now):
    """结合当前时间与 status/health 判断在线、离线处理、无信号或终态。"""
    if not isinstance(state, dict):
        return {
            "code": "offline",
            "label": "离线数据",
            "is_live": False,
            "stale": False,
            "age_s": None,
        }
    updated = _to_float(state.get("updated_ts"))
    if updated is None:
        updated = _to_float(state.get("latest_image_ts_epoch"))
    age = round(max(0.0, now - updated), 1) if updated is not None else None
    status = str(state.get("status") or "unknown")
    health = str(state.get("health") or "offline")
    stale = age is None or age > stale_s
    if status in ("running", "starting"):
        if stale:
            return {
                "code": "no_signal",
                "label": "无信号（心跳超时）",
                "is_live": False,
                "stale": True,
                "age_s": age,
            }
        if health == "online":
            return {"code": "online", "label": "实时在线", "is_live": True,
                    "stale": False, "age_s": age}
        return {"code": "offline_running", "label": "离线处理中", "is_live": True,
                "stale": False, "age_s": age}
    if status == "disconnected":
        return {"code": "no_signal", "label": "无信号（连接断开）", "is_live": False,
                "stale": True, "age_s": age}
    if status == "completed":
        return {"code": "completed", "label": "已完成", "is_live": False,
                "stale": stale, "age_s": age}
    if status == "stopped":
        return {"code": "stopped", "label": "已停止", "is_live": False,
                "stale": stale, "age_s": age}
    if status == "error":
        return {"code": "error", "label": "运行异常", "is_live": False,
                "stale": stale, "age_s": age}
    if status == "paused":
        return {"code": "paused", "label": "已暂时关闭", "is_live": False,
                "stale": False, "age_s": age}
    return {"code": "no_signal", "label": "无信号", "is_live": False,
            "stale": stale, "age_s": age}


def collect_live(output_dir, stale_s, url_prefix="", allow_fallback=True):
    """读取 src/infer.py 发布的 state.json 与 latest.jpg，缺失时回退离线 detections.json。"""
    now = time.time()
    state = read_json(output_dir / "state.json")
    if not isinstance(state, dict):
        state = None
    live_path = output_dir / "latest.jpg"

    if state is not None:
        signal = _signal_info(state, stale_s, now)
        alerts = []
        recent = state.get("recent_alerts")
        if isinstance(recent, list):
            alerts = [
                _normalize_alert(ev) for ev in recent
                if isinstance(ev, dict)
                and str(ev.get("status") or "").strip().upper() != "PENDING"
            ]
        class_counts = state.get("class_counts")
        if not isinstance(class_counts, dict):
            class_counts = {}
        image_ts = state.get("latest_image_ts_epoch")
        if image_ts is None:
            image_ts = state.get("updated_ts")
        frame_id = _to_float(state.get("frame_id"))
        latest_frame_id = _to_float(state.get("latest_image_frame_id"))
        has_current_frame = (
            (frame_id is not None and frame_id >= 0)
            or (latest_frame_id is not None and latest_frame_id >= 0)
        )
        image_url = None
        if has_current_frame and live_path.is_file():
            image_url = _mark_url("latest.jpg", image_ts or state.get("updated_at") or "live",
                                  prefix=url_prefix)
        frames = state.get("frames_processed") or (state.get("frame_id", -1) + 1)
        live = {
            "has_state": True,
            "source": state.get("source", ""),
            "mode": state.get("mode", ""),
            "status": state.get("status", ""),
            "health": state.get("health", ""),
            "reason": state.get("reason"),
            "error": state.get("error"),
            "started_at": state.get("started_at"),
            "updated_at": state.get("updated_at"),
            "ended_at": state.get("ended_at"),
            "frame_count": max(0, int(frames or 0)),
            "detection_count": int(state.get("detection_count") or 0),
            "total_alerts": int(state.get("total_alerts") or 0),
            "suppressed_alerts": int(state.get("suppressed_alerts") or 0),
            "class_counts": {str(k): int(v) for k, v in class_counts.items()},
            "current_counts": count_current(state.get("detections", [])),
            "alerts": alerts[-50:],
            "latest_image_url": image_url,
            "latest_image_ts": state.get("latest_image_ts"),
            "image_stale": bool(
                image_url is None or (
                    signal["stale"] or (
                        _to_float(state.get("latest_image_ts_epoch")) is not None
                        and now - _to_float(state.get("latest_image_ts_epoch")) > stale_s
                    )
                )
            ),
            "offline_fallback": False,
        }
        live.update(signal)
        live["signal"] = signal["code"]
        live["signal_label"] = signal["label"]
        return live, []

    if not allow_fallback:
        signal = {"code": "offline", "label": "等待接入", "is_live": False,
                  "stale": False, "age_s": None}
        return {
            "has_state": False, "offline_fallback": False, "source": "", "mode": "camera",
            "status": "starting", "health": "offline", "reason": None, "error": None,
            "started_at": None, "updated_at": None, "ended_at": None,
            "frame_count": 0, "detection_count": 0, "total_alerts": 0, "suppressed_alerts": 0,
            "class_counts": {}, "current_counts": {}, "alerts": [],
            "latest_image_url": None, "latest_image_ts": None, "image_stale": True,
            **signal, "signal": signal["code"], "signal_label": signal["label"],
        }, []

    # 无 state.json：才读取离线 detections.json 回退
    detections_path = output_dir / "detections.json"
    if not detections_path.is_file():
        detections_path = DEMO_DIR / "infer_out" / "detections.json"
    records = read_json(detections_path) or []
    if not isinstance(records, list):
        records = []
    alerts = []
    class_counts = {}
    for rec in records:
        if not isinstance(rec, dict):
            continue
        frame = rec.get("frame")
        source = rec.get("source", "")
        dets = rec.get("detections") or []
        for d in dets:
            if not isinstance(d, dict):
                continue
            name = d.get("class", "")
            class_counts[name] = class_counts.get(name, 0) + 1
            alert_type = alert_type_for_detection(d)
            if not alert_type:
                continue
            ev = dict(d)
            ev.update({"frame": frame, "source": source, "alert_type": alert_type})
            alerts.append(_normalize_alert(ev, alert_type))
    signal = {"code": "offline", "label": "离线数据", "is_live": False,
              "stale": False, "age_s": None}
    live = {
        "has_state": False,
        "offline_fallback": True,
        "source": "detections.json",
        "mode": "offline",
        "status": "offline",
        "health": "offline",
        "reason": None,
        "error": None,
        "started_at": None,
        "updated_at": None,
        "ended_at": None,
        "frame_count": len(records),
        "detection_count": sum(class_counts.values()),
        "total_alerts": len(alerts),
        "suppressed_alerts": 0,
        "class_counts": class_counts,
        "alerts": alerts[-50:],
        "latest_image_url": _mark_url("latest.jpg", "offline") if live_path.is_file() else None,
        "latest_image_ts": None,
        "image_stale": False,
        **signal,
        "signal": signal["code"],
        "signal_label": signal["label"],
    }
    return live, records


def _configured_cameras(config):
    return [camera for camera in config.get("cameras", []) if camera.get("enabled", True)]


def collect_cameras(config, remote_status=None):
    """返回每个机位的最新状态与画面地址；未配置多机位时返回单路兼容条目。"""
    output_dir = Path(config["output_dir"])
    stale_s = config.get("latest_stale_s", 5.0)
    cameras = _configured_cameras(config)
    remote_status = remote_status or {}
    if not cameras:
        live, _ = collect_live(output_dir, stale_s)
        return [{
            "id": "main", "name": "主监控", "code": "P1", "type": "local",
            "source": live.get("source", ""), "live": live,
            "latest_image_url": live.get("latest_image_url"),
        }]
    entries = []
    paused_ids = read_paused(output_dir)
    for index, camera in enumerate(cameras):
        cam_id = camera["id"]
        cam_dir = output_dir / "cameras" / cam_id
        live, _ = collect_live(
            cam_dir, stale_s, url_prefix=f"cameras/{cam_id}/", allow_fallback=False
        )
        live["camera_id"] = cam_id
        entry = {
            "id": cam_id,
            "name": camera.get("name") or cam_id,
            "code": camera.get("code") or f"P{index + 1}",
            "type": camera.get("type", "local"),
            "source": camera.get("source", ""),
            "fps": camera.get("fps"),
            "paused": cam_id in paused_ids,
            "live": live,
            "latest_image_url": live.get("latest_image_url"),
        }
        if entry["type"] == "browser":
            entry["remote"] = remote_status.get(cam_id, {
                "connected": False, "client": "", "connected_at": None,
                "last_frame_at": None, "frames": 0, "age_s": None,
            })
        entries.append(entry)
    return entries


def aggregate_camera_lives(lives):
    """把多机位实时状态聚合为兼容单路格式的总览状态。"""
    lives = [live for live in lives if isinstance(live, dict)]
    if not lives:
        return None
    active = [live for live in lives if live.get("is_live")]
    primary = active[0] if active else lives[0]
    statuses = [live.get("status") for live in lives]
    if any(status in ("running", "starting") for status in statuses):
        status = "running"
    elif statuses and all(status == "completed" for status in statuses):
        status = "completed"
    elif any(status == "error" for status in statuses):
        status = "error"
    else:
        status = primary.get("status", "stopped")
    if active:
        signal = {"code": "online", "label": f"实时在线 · {len(active)}/{len(lives)} 路",
                  "is_live": True, "stale": False, "age_s": primary.get("age_s")}
    else:
        signal = {key: primary.get(key) for key in ("code", "label", "is_live", "stale", "age_s")}
        signal["is_live"] = False
    class_counts = {}
    current_counts = {}
    for live in lives:
        for key, value in (live.get("class_counts") or {}).items():
            class_counts[key] = class_counts.get(key, 0) + int(value or 0)
        for key, value in (live.get("current_counts") or {}).items():
            current_counts[key] = current_counts.get(key, 0) + int(value or 0)
    alerts = []
    for live in lives:
        alerts.extend(live.get("alerts") or [])
    alerts.sort(key=lambda ev: str(ev.get("timestamp") or ""), reverse=True)
    aggregated = dict(primary)
    aggregated.update({
        "has_state": any(live.get("has_state") for live in lives),
        "offline_fallback": False,
        "source": "multi_camera",
        "mode": "multi_camera",
        "status": status,
        "health": "online" if active else "offline",
        "frame_count": sum(int(live.get("frame_count") or 0) for live in lives),
        "detection_count": sum(int(live.get("detection_count") or 0) for live in lives),
        "total_alerts": sum(int(live.get("total_alerts") or 0) for live in lives),
        "suppressed_alerts": sum(int(live.get("suppressed_alerts") or 0) for live in lives),
        "class_counts": class_counts,
        "current_counts": current_counts,
        "alerts": alerts[:50],
        "latest_image_url": primary.get("latest_image_url"),
        "latest_image_ts": primary.get("latest_image_ts"),
        "image_stale": primary.get("image_stale", True),
        "cameras_online": len(active),
        "cameras_total": len(lives),
        **signal,
        "signal": signal["code"],
        "signal_label": signal["label"],
    })
    return aggregated


def parse_results_csv(path):
    """解析 YOLOv5 官方 results.csv：剥除表头空白、epoch+1、训练三损失合计。"""
    epochs = []
    try:
        f = Path(path).open("r", newline="", encoding="utf-8-sig")
    except OSError:
        return epochs
    with f:
        reader = csv.reader(f)
        headers = None
        for row in reader:
            if any(str(c).strip() for c in row):
                headers = [str(c).strip() for c in row]
                break
        if not headers:
            return epochs
        index = {name: i for i, name in enumerate(headers)}

        def cell(row, key):
            i = index.get(key)
            return row[i] if i is not None and i < len(row) else ""

        for row in reader:
            if not row or not any(str(c).strip() for c in row):
                continue
            epoch_val = _to_float(cell(row, "epoch"))
            box = _to_float(cell(row, "train/box_loss"))
            obj = _to_float(cell(row, "train/obj_loss"))
            cls = _to_float(cell(row, "train/cls_loss"))
            if epoch_val is None or box is None or obj is None or cls is None:
                continue
            epochs.append({
                "epoch": int(round(epoch_val)) + 1,
                "loss_box": box,
                "loss_obj": obj,
                "loss_cls": cls,
                "loss_total": round(box + obj + cls, 6),
                "precision": _to_float(cell(row, "metrics/precision")),
                "recall": _to_float(cell(row, "metrics/recall")),
                "map50": _to_float(cell(row, "metrics/mAP_0.5")),
                "map50_95": _to_float(cell(row, "metrics/mAP_0.5:0.95")),
            })
    epochs.sort(key=lambda item: item["epoch"])
    return epochs


def _models_cache_key():
    parts = []
    for name in TRAIN_MODELS:
        path = RUNS_DIR / f"cloud_{name}" / "results.csv"
        try:
            parts.append((str(path), path.stat().st_mtime_ns))
        except OSError:
            parts.append((str(path), None))
    return tuple(parts)


def collect_models(use_cache=True):
    """仅从 runs/cloud_* 官方 results.csv 生成训练曲线，不回退旧 baseline。"""
    key = _models_cache_key()
    if use_cache and _MODELS_CACHE["key"] == key and _MODELS_CACHE["value"] is not None:
        return _MODELS_CACHE["value"]
    models = {}
    for name in TRAIN_MODELS:
        run_dir = RUNS_DIR / f"cloud_{name}"
        epochs = parse_results_csv(run_dir / "results.csv")
        summary = {}
        if epochs:
            best = max(
                (e for e in epochs if e.get("map50") is not None),
                key=lambda e: e["map50"],
                default=None,
            )
            final = epochs[-1]
            summary = {
                "epochs_recorded": len(epochs),
                "final_epoch": final["epoch"],
                "final_loss_total": final["loss_total"],
                "final_map50": final["map50"],
                "final_map50_95": final["map50_95"],
                "final_precision": final["precision"],
                "final_recall": final["recall"],
                "best_map50": best["map50"] if best else None,
                "best_epoch": best["epoch"] if best else None,
                "best_precision": best["precision"] if best else None,
                "best_recall": best["recall"] if best else None,
            }
        models[name] = {"summary": summary, "epochs": epochs}
    if use_cache:
        _MODELS_CACHE["key"] = key
        _MODELS_CACHE["value"] = models
    return models


def list_detection_images(output_dir):
    """列出输出目录检测图（按目录 mtime 缓存）。"""
    try:
        mtime = Path(output_dir).stat().st_mtime_ns
    except OSError:
        return []
    key = (str(output_dir), mtime)
    if _IMAGES_CACHE["key"] == key:
        return _IMAGES_CACHE["value"]
    names = sorted(p.name for p in Path(output_dir).glob("*_det.jpg"))
    _IMAGES_CACHE["key"] = key
    _IMAGES_CACHE["value"] = names
    return names


def collect_status(config=None, remote_status=None):
    """汇总大屏所需状态：实时/离线检测、多机位画面、告警列表与训练指标曲线。"""
    config = config or load_dashboard_config()
    output_dir = Path(config["output_dir"])
    stale_s = config["latest_stale_s"]
    camera_entries = collect_cameras(config, remote_status)
    if _configured_cameras(config):
        live = aggregate_camera_lives([entry["live"] for entry in camera_entries])
        records = []
        image_urls = []
        for entry in camera_entries:
            url = entry["live"].get("latest_image_url")
            if url and url not in image_urls:
                image_urls.append(url)
    else:
        live, records = collect_live(output_dir, stale_s)
        images = list_detection_images(output_dir)
        image_urls = [_mark_url(name) for name in images[-30:]]
        if live.get("latest_image_url"):
            image_urls = [live["latest_image_url"]] + [u for u in image_urls if "latest.jpg" not in u]

    return {
        "frame_count": live.get("frame_count", len(records)),
        "detection_count": live.get("detection_count", 0),
        "class_counts": live.get("class_counts", {}),
        "alerts": live.get("alerts", []),
        "images": image_urls,
        "latest_image_url": live.get("latest_image_url"),
        "live": live,
        "cameras": camera_entries,
        "max_cameras": config.get("max_cameras", 3),
        "signal": live.get("signal"),
        "signal_label": live.get("signal_label"),
        "total_alerts": live.get("total_alerts", 0),
        "suppressed_alerts": live.get("suppressed_alerts", 0),
        "models": collect_models(),
        "server_ts": round(time.time(), 3),
    }


def cleanup_old_data(store, db_path, retention_days):
    """删除超过保留期的告警记录与对应证据图，返回删除的告警条数。"""
    if retention_days is None or retention_days <= 0:
        return 0
    cutoff = time.time() - float(retention_days) * 86400.0
    result = store.prune(cutoff)
    evidence_dir = Path(db_path).parent / "evidence"
    removed_files = 0
    for url in result.get("snapshot_urls", []):
        match = re.fullmatch(r"/evidence/([0-9a-f]{32}\.jpg)", url or "")
        if not match:
            continue
        target = evidence_dir / match.group(1)
        try:
            target.unlink()
            removed_files += 1
        except FileNotFoundError:
            pass
        except OSError:
            pass
    if result.get("deleted") or removed_files:
        logging.getLogger(__name__).info(
            "已清理过期告警 %s 条、证据图 %s 张（保留 %s 天）",
            result.get("deleted", 0), removed_files, retention_days,
        )
    return result.get("deleted", 0)


class ClosureUpdate(BaseModel):
    status: Literal["unprocessed", "processing", "closed"]
    operator: str = Field(default="", max_length=40)
    note: str = Field(default="", max_length=300)


class LegacyClosure(ClosureUpdate):
    event_id: str = Field(min_length=1)


class ThresholdUpdate(BaseModel):
    ppe: float | None = Field(default=None, ge=0.05, le=0.95)
    fire: float | None = Field(default=None, ge=0.05, le=0.95)
    smoke: float | None = Field(default=None, ge=0.05, le=0.95)
    equipment: float | None = Field(default=None, ge=0.05, le=0.95)


class CameraPowerUpdate(BaseModel):
    paused: bool


def create_app(config=None):
    """创建大屏服务，使用统一运行配置，可注入独立数据库进行验收。"""
    config = config or load_dashboard_config()
    db = Path(config["alert_db"])
    output_dir = Path(config["output_dir"])
    retention_days = float(config.get("alert_retention_days", 30) or 0)
    remote_hub = RemoteCameraHub(remote_spool_root(output_dir),
                                access_code=config.get("remote_access_code", ""))
    remote_cameras = {
        camera["id"]: camera for camera in _configured_cameras(config)
        if camera.get("type") == "browser"
    }
    store_lock = threading.Lock()
    store_holder = {"store": None}
    eval_lock = threading.Lock()
    image_service = ImageInferenceService(config)
    test_default_thresholds = {
        "ppe": float(config.get("conf_ppe", 0.25)),
        "fire_smoke": min(float(config.get("conf_fire", 0.35)), float(config.get("conf_smoke", 0.4))),
        "equipment": float(config.get("conf_equipment", 0.45)),
    }

    def get_store():
        store = store_holder["store"]
        if store is None:
            with store_lock:
                store = store_holder["store"]
                if store is None:
                    store = AlertStore(db)
                    store_holder["store"] = store
        return store

    async def retention_worker():
        try:
            while True:
                await asyncio.sleep(RETENTION_INTERVAL_S)
                try:
                    await asyncio.to_thread(cleanup_old_data, get_store(), db, retention_days)
                except Exception:
                    logging.getLogger(__name__).warning("过期告警清理失败", exc_info=True)
        except asyncio.CancelledError:
            return

    @asynccontextmanager
    async def lifespan(_app):
        task = None
        if retention_days > 0:
            try:
                await asyncio.to_thread(cleanup_old_data, get_store(), db, retention_days)
            except Exception:
                logging.getLogger(__name__).warning("启动时清理过期告警失败", exc_info=True)
            task = asyncio.create_task(retention_worker())
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
            store = store_holder.get("store")
            if store is not None:
                store.close()
                store_holder["store"] = None

    app = FastAPI(title="智慧工地 API", version="1.2", lifespan=lifespan)

    @app.exception_handler(ValueError)
    async def invalid_request(request: Request, exc: ValueError):
        return JSONResponse(status_code=400, content={"error": str(exc)})

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return JSONResponse(status_code=422, content={"error": "接口参数校验失败",
            "detail": [{"field": ".".join(map(str, e["loc"])), "message": e["msg"]} for e in exc.errors()]})

    @app.exception_handler(sqlite3.Error)
    async def database_error(request: Request, exc: sqlite3.Error):
        logging.getLogger(__name__).error("告警数据库错误: %s", exc)
        return JSONResponse(status_code=503, content={"error": "告警数据库暂不可用"})

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        logging.getLogger(__name__).error("接口处理失败", exc_info=exc)
        return JSONResponse(status_code=500, content={"error": "服务内部错误"})

    @app.middleware("http")
    async def cache_control(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path.startswith("/api/") or path.startswith("/evidence/") or path.startswith("/infer/"):
            response.headers["Cache-Control"] = "no-store"
        elif path == "/latest.jpg":
            response.headers["Cache-Control"] = "no-store"
        elif path.startswith("/dashboard/vendor/") or path.startswith("/dashboard/assets/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif path.startswith("/dashboard/") or path in ("/", "/index.html", "/model-check"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/", include_in_schema=False)
    @app.get("/index.html", include_in_schema=False)
    @app.get("/model-check", include_in_schema=False)
    def index():
        return FileResponse(DASHBOARD_DIR / "index.html")

    @app.get("/api/models/runtime")
    def runtime_models():
        path = output_dir
        directory = path.parent if path.suffix.lower() == ".json" else path
        return read_json(directory / "models.json") or {}

    @app.get("/api/models")
    def training_models():
        return collect_models()

    @app.post("/api/models/{tag}/test")
    def test_model_image(tag: str, file: UploadFile = File(...),
                         imgsz: int = Form(0), conf: float | None = Form(None)):
        if tag not in TAG_WEIGHT_KEYS:
            raise HTTPException(status_code=404, detail=f"模型 {tag} 不支持图片测试")
        size = imgsz or DEFAULT_TEST_IMGSZ.get(tag, 320)
        if size < 32 or size > 1280 or size % 32 != 0:
            raise HTTPException(status_code=422, detail="imgsz 需为 32 的倍数且在 32~1280 之间")
        threshold = test_default_thresholds.get(tag, 0.25) if conf is None else float(conf)
        if not 0.01 <= threshold <= 0.99:
            raise HTTPException(status_code=422, detail="conf 需在 0.01~0.99 之间")
        data = file.file.read(MAX_TEST_BYTES + 1)
        if not data:
            raise HTTPException(status_code=400, detail="上传图片为空")
        if len(data) > MAX_TEST_BYTES:
            raise HTTPException(status_code=400, detail="图片超过 10 MB 限制")
        try:
            return image_service.test(tag, data, threshold, imgsz=size)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/models/{tag}/evaluate")
    def evaluate_model(tag: str, files: list[UploadFile] = File(...),
                       imgsz: int = Form(320)):
        weight_keys = {
            "ppe": "ppe_weights",
            "fire_smoke": "fire_weights",
            "equipment": "equipment_weights",
        }
        if tag not in weight_keys:
            raise HTTPException(status_code=404, detail=f"模型 {tag} 不支持验证集评估")
        if imgsz < 32 or imgsz > 1280 or imgsz % 32 != 0:
            raise HTTPException(status_code=422, detail="imgsz 需为 32 的倍数且在 32~1280 之间")
        weights = Path(config[weight_keys[tag]])
        if not weights.is_file():
            raise HTTPException(status_code=400, detail=f"模型权重不存在: {weights.name}")
        if not eval_lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="已有验证集评估任务正在运行，请稍后再试")
        tmp_dir = None
        try:
            tmp_dir = Path(tempfile.mkdtemp(prefix=f"smart_site_eval_{tag}_"))
            ingest_uploads(files, tmp_dir)
            return evaluate_dataset(
                tmp_dir, tag, str(weights),
                device=config.get("device", "cpu"),
                imgsz=imgsz, conf=EVAL_CONF, iou=EVAL_IOU,
            )
        finally:
            eval_lock.release()
            if tmp_dir is not None:
                shutil.rmtree(tmp_dir, ignore_errors=True)

    threshold_cfg_path = Path(config.get("config_path") or CONFIG_PATH)

    @app.get("/api/config/thresholds")
    def get_thresholds():
        cfg = load_runtime_config(threshold_cfg_path)
        return {
            "ppe": cfg["conf_ppe"], "fire": cfg["conf_fire"],
            "smoke": cfg["conf_smoke"], "equipment": cfg["conf_equipment"],
        }

    @app.put("/api/config/thresholds")
    def put_thresholds(update: ThresholdUpdate):
        if all(value is None for value in (update.ppe, update.fire, update.smoke, update.equipment)):
            raise HTTPException(status_code=422, detail="至少提供一个阈值: ppe / fire / smoke / equipment")
        cfg = update_thresholds(
            threshold_cfg_path, ppe=update.ppe, fire=update.fire,
            smoke=update.smoke, equipment=update.equipment,
        )
        return {
            "ppe": cfg["conf_ppe"], "fire": cfg["conf_fire"],
            "smoke": cfg["conf_smoke"], "equipment": cfg["conf_equipment"],
        }

    @app.get("/api/cameras")
    def cameras():
        return {
            "max_cameras": config.get("max_cameras", 3),
            "cameras": collect_cameras(config, remote_hub.snapshot()),
        }

    @app.put("/api/cameras/{camera_id}/power")
    def set_camera_power(camera_id: str, update: CameraPowerUpdate):
        configured_ids = {camera["id"] for camera in _configured_cameras(config)}
        if camera_id not in configured_ids:
            raise HTTPException(status_code=404, detail="机位不存在")
        with camera_control_lock:
            paused = read_paused(output_dir)
            if update.paused:
                paused.add(camera_id)
            else:
                paused.discard(camera_id)
            paused = write_paused(output_dir, paused)
        return {
            "camera_id": camera_id,
            "paused": camera_id in paused,
            "paused_cameras": sorted(paused),
        }

    @app.get("/api/remote/info")
    def remote_info():
        return {
            "requires_code": bool(remote_hub.access_code),
            "slots": [
                {"id": camera["id"], "name": camera.get("name") or camera["id"],
                 "code": camera.get("code") or "", "fps": camera.get("fps"),
                 "paused": camera["id"] in read_paused(output_dir)}
                for camera in remote_cameras.values()
            ],
        }

    @app.websocket("/ws/camera/{camera_id}")
    async def camera_stream(websocket: WebSocket, camera_id: str):
        await websocket.accept()
        token = websocket.query_params.get("token", "")
        client = websocket.query_params.get("client", "")
        if camera_id not in remote_cameras:
            await websocket.close(code=4404, reason="机位不存在或不支持浏览器接入")
            return
        if camera_id in read_paused(output_dir):
            await websocket.close(code=4403, reason="该机位已被管理员暂时关闭")
            return
        if not remote_hub.authorize(token):
            await websocket.close(code=4401, reason="接入码错误")
            return
        session_id = remote_hub.claim(camera_id, client)
        if session_id is None:
            await websocket.close(code=4409, reason="该机位已被占用")
            return
        try:
            await websocket.send_json({
                "type": "ready",
                "camera_id": camera_id,
                "fps": remote_cameras[camera_id].get("fps") or config.get("camera_fps", 2.0),
            })
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    break
                data = message.get("bytes")
                if not data:
                    continue
                if camera_id in read_paused(output_dir):
                    await websocket.close(code=4403, reason="该机位已被管理员暂时关闭")
                    break
                if len(data) > MAX_FRAME_BYTES:
                    await websocket.close(code=4400, reason="单帧超过 2MB 限制")
                    break
                try:
                    remote_hub.record_frame(camera_id, session_id, data)
                except ValueError as exc:
                    await websocket.close(code=4400, reason=str(exc))
                    break
                except KeyError:
                    break
        except WebSocketDisconnect:
            pass
        finally:
            remote_hub.release(camera_id, session_id)

    @app.get("/api/status")
    def status():
        result = collect_status(config, remote_hub.snapshot())
        get_store().attach_closures(result["alerts"])
        return result

    @app.get("/api/alerts")
    def alerts(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
               type: str = "", source: str = "", start: str = "", end: str = "", closure_status: str = ""):
        return get_store().query(limit=limit, offset=offset, type=type, source=source,
                                 start=start, end=end, closure_status=closure_status)

    @app.get("/api/alerts/summary")
    def alert_summary(type: str = "", source: str = "", start: str = "", end: str = ""):
        return get_store().summary(type=type, source=source, start=start, end=end)

    @app.post("/api/alerts/closure/import")
    def import_closures(records: Annotated[list[LegacyClosure], Field(min_length=1, max_length=100)]):
        return get_store().import_closures([record.model_dump() for record in records])

    @app.put("/api/alerts/{event_id}/closure")
    def update_closure(event_id: str, update: ClosureUpdate):
        try:
            return get_store().set_closure(event_id, update.status, update.operator, update.note)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="告警记录不存在") from exc

    @app.get("/evidence/{name}", include_in_schema=False)
    def evidence(name: str):
        target = db.parent / "evidence" / name
        if not re.fullmatch(r"[0-9a-f]{32}\.jpg", name) or not target.is_file():
            raise HTTPException(status_code=404, detail="证据图不存在")
        return FileResponse(target, media_type="image/jpeg")

    @app.get("/latest.jpg", include_in_schema=False)
    def latest():
        target = output_dir / "latest.jpg"
        if not target.is_file():
            raise HTTPException(status_code=404, detail="检测画面不存在")
        try:
            return Response(target.read_bytes(), media_type="image/jpeg")
        except OSError as exc:
            raise HTTPException(status_code=503, detail="检测画面暂不可用") from exc

    app.mount("/dashboard", StaticFiles(directory=DASHBOARD_DIR), name="dashboard")
    app.mount("/demo", StaticFiles(directory=DEMO_DIR), name="demo")
    @app.get("/infer/{name:path}", include_in_schema=False)
    def infer_file(name: str):
        root = output_dir.resolve()
        target = (root / name).resolve()
        if root not in target.parents or not target.is_file():
            raise HTTPException(status_code=404, detail="检测文件不存在")
        if target == root / "latest.jpg":
            return latest()
        return FileResponse(target)
    return app


app = create_app()


# 6. 启动入口
def parse_args():
    parser = argparse.ArgumentParser(description="智慧工地 Web 大屏本地服务")
    parser.add_argument("--port", type=int, default=None, help="覆盖 runtime.yaml 的本地监听端口")
    return parser.parse_args()


def main():
    args = parse_args()
    cfg = load_dashboard_config()
    port = args.port if args.port is not None else cfg["dashboard_port"]
    host = cfg.get("dashboard_host", "127.0.0.1")
    uvicorn.run(app, host=host, port=port,
                ssl_certfile=cfg.get("ssl_certfile"), ssl_keyfile=cfg.get("ssl_keyfile"))


if __name__ == "__main__":
    main()
