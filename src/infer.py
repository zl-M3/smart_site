# -*- coding: utf-8 -*-
"""施工安全双模型推理：PPE(3类)+FireSmoke(2类)，区域围栏判断与实时状态发布；仅本地画面，不上传。

# 1. 导包与路径常量
# 2. 配置加载、CLI 覆盖与围栏校验
# 3. 模型加载与推理
# 4. 输入源、摄像头最新帧读取与主流程
"""

# 1. 导包与路径常量
import argparse
import json
import os
import re
import threading
import time
from pathlib import Path

import cv2
import numpy as np

from runtime_config import (load_runtime_config, normalize_polygon_points,
                            resolve_cli_path, _as_float)
from features.helmet_postprocess import filter_helmet_boxes
from detectors.registry import load_detectors
from detectors.yolov5 import find_person_class
from features.alert_rules import (
    alert_type_for,
    alert_type_for_detection,
    is_no_hardhat as _is_no_hardhat,
    is_no_vest as _is_no_vest,
    normalize_class_name as _norm_class_name,
)
from features.camera_control import control_path, read_paused, write_paused, initialize_controls, camera_control_lock
from features.publishing import (
    RuntimePublisher,
    atomic_write_bytes,
    atomic_write_jpeg,
    atomic_write_text,
    now_iso,
)
from features.remote_cameras import RemoteFrameReader, remote_spool_root
from features.vision import (
    analyze_detections,
    box_iou as _box_iou,
    build_alert_evidence_canvas,
    classify_detection,
    draw_label_tag,
    draw_labeled_box,
    draw_zone_polygon,
    filter_fire_smoke_conf,
    fire_smoke_confirmed,
    is_plausible_no_hardhat_box,
    parse_polygon,
    rects_overlap,
    zone_status,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "configs" / "runtime.yaml"
DEFAULT_PPE_NAMES = ["Hardhat", "NO-Hardhat", "Person", "Safety Vest", "NO-Safety Vest"]
DEFAULT_FIRE_NAMES = ["fire", "smoke", "distractor"]
DEFAULT_EQUIPMENT_NAMES = [
    "bull_dozer", "dump_truck", "excavator", "front_end_loader", "grader",
    "light_vehicle", "person", "truck", "concrete_mixer",
]
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".bmp", ".webp")
STREAM_URL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")

# 延迟导入：避免仅需配置/离线数据时不加载 PyTorch 与 YOLOv5 vendor


# 2. 配置加载、CLI 覆盖与围栏校验
def _config_mtime(path):
    """读取配置文件修改时间；文件不可读时返回 None。"""
    try:
        return os.path.getmtime(path)
    except (OSError, TypeError):
        return None


def apply_cli_overrides(cfg, args, cwd=None):
    """命令行显式参数覆盖 runtime.yaml（细分阈值优先于旧的统一 --conf）。"""
    cfg = dict(cfg)
    if args.ppe_weights:
        cfg["ppe_weights"] = resolve_cli_path(args.ppe_weights, cwd)
    if args.fire_weights:
        cfg["fire_weights"] = resolve_cli_path(args.fire_weights, cwd)
    if args.equipment_weights:
        cfg["equipment_weights"] = resolve_cli_path(args.equipment_weights, cwd)
    if args.conf is not None:
        all_conf = _as_float(args.conf, "--conf")
        cfg["conf_ppe"] = cfg["conf_fire"] = cfg["conf_smoke"] = cfg["conf_equipment"] = all_conf
    for key, arg_value in (("conf_ppe", args.conf_ppe), ("conf_fire", args.conf_fire),
                           ("conf_smoke", args.conf_smoke), ("conf_equipment", args.conf_equipment)):
        if arg_value is not None:
            cfg[key] = _as_float(arg_value, f"--{key.replace('_', '-')}")
    if args.iou is not None:
        cfg["iou"] = _as_float(args.iou, "--iou")
    if args.imgsz is not None:
        try:
            imgsz = int(args.imgsz)
        except (TypeError, ValueError):
            raise ValueError(f"--imgsz 必须是正整数: {args.imgsz!r}")
        if imgsz <= 0:
            raise ValueError(f"--imgsz 必须是正整数: {imgsz}")
        cfg["imgsz"] = imgsz
    if args.polygon is not None:
        cfg["polygon"] = normalize_polygon_points(args.polygon)
    if args.output:
        cfg["output_dir"] = resolve_cli_path(args.output, cwd)
    return cfg


# 3. 模型加载与推理
# 4. 输入源、摄像头最新帧读取与主流程
class LatestFrameReader:
    """后台持续读取摄像头并只保留最新一帧，避免推理慢于采集时画面延迟累积。"""

    def __init__(self, capture):
        self.capture = capture
        self._condition = threading.Condition()
        self._latest = None
        self._seq = 0
        self._stopped = False
        self._failed = False
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name="camera-reader", daemon=True)
        self._thread.start()

    def _run(self):
        while True:
            with self._condition:
                if self._stopped:
                    return
            try:
                ok, img = self.capture.read()
            except Exception as exc:  # 采集异常按断开处理，避免后台线程静默退出
                with self._condition:
                    self._failed = True
                    self._last_error = str(exc)
                    self._condition.notify_all()
                return
            with self._condition:
                if self._stopped:
                    return
                if not ok:
                    self._failed = True
                    self._condition.notify_all()
                    return
                self._latest = img
                self._seq += 1
                self._condition.notify_all()

    def read(self, last_seq, timeout=5.0):
        """等待一帧新画面；超时或采集失败返回 (None, last_seq)。"""
        deadline = time.monotonic() + timeout
        with self._condition:
            while True:
                if self._stopped:
                    return None, last_seq
                if self._seq != last_seq and self._latest is not None:
                    return self._latest, self._seq
                if self._failed:
                    return None, last_seq
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None, last_seq
                self._condition.wait(min(remaining, 0.1))

    def stop(self):
        with self._condition:
            self._stopped = True
            self._condition.notify_all()

    @property
    def failed(self):
        with self._condition:
            return self._failed or self._stopped


class LoopingCapture:
    """本地视频循环采集：读到文件末尾自动回到第一帧，用于多机位模拟。"""

    def __init__(self, capture):
        self.capture = capture
        self._closed = False

    def read(self):
        ok, frame = self.capture.read()
        if not ok:
            try:
                self.capture.set(cv2.CAP_PROP_POS_FRAMES, 0)
            except cv2.error:
                pass
            ok, frame = self.capture.read()
        return ok, frame

    def release(self):
        if not self._closed:
            self._closed = True
            self.capture.release()


class ThrottledCapture:
    """本地视频模拟按目标帧率读取，避免后台解码线程空转占满 CPU。"""

    def __init__(self, capture, fps):
        self.capture = capture
        self.interval = 1.0 / max(0.1, float(fps))
        self._next = time.monotonic()

    def read(self):
        now = time.monotonic()
        if self._next > now:
            time.sleep(min(0.5, self._next - now))
        self._next = max(self._next + self.interval, time.monotonic())
        return self.capture.read()

    def release(self):
        self.capture.release()


def open_capture(source, loop=True, fps=None):
    """打开一个机位输入源，返回 (capture, is_local_video)。"""
    raw = str(source).strip()
    if raw.isdigit():
        cap = cv2.VideoCapture(int(raw))
        is_video = False
    elif STREAM_URL_RE.match(raw):
        cap = cv2.VideoCapture(raw)
        is_video = False
    else:
        path = Path(raw)
        if not path.is_file():
            raise FileNotFoundError(f"视频源不存在: {raw}")
        cap = cv2.VideoCapture(str(path))
        is_video = True
    if not cap.isOpened():
        cap.release()
        raise RuntimeError(f"摄像头打开失败: {raw}")
    try:
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    except cv2.error:
        pass
    if is_video:
        capture = LoopingCapture(cap) if loop else cap
        if fps:
            capture = ThrottledCapture(capture, fps)
        return capture, True
    return cap, False


def run_detection(cfg, detectors, model_status, person_idx, models_dir, idx, img,
                  fire_state, polygon, require_confirm=True):
    """对单帧执行双模型检测与规则分析；fire_state 保存该机位独立的抽帧缓存与前帧烟火结果。"""
    outputs = {}
    fire_interval = max(1, int(cfg.get("fire_interval", 1)))
    reused_fire = False
    for tag, detector in list(detectors.items()):
        if (require_confirm and tag == "fire_smoke" and fire_interval > 1 and fire_state.get("cache") is not None
                and idx % fire_interval != 0):
            # 间隔帧复用上一次烟火推理结果，降低 CPU 占用
            reused_fire = True
            outputs[tag] = fire_state["cache"]
            continue
        try:
            result = detector.detect(img)
        except Exception as exc:
            model_status[tag] = {"state": "error", "detail": str(exc)}
            detectors.pop(tag, None)
            if tag == "fire_smoke":
                fire_state["cache"] = None
            atomic_write_text(Path(models_dir) / "models.json", json.dumps(model_status, ensure_ascii=False))
            continue
        outputs[tag] = result
        if tag == "fire_smoke":
            fire_state["cache"] = result
    if not detectors:
        raise RuntimeError("没有可用的检测模块，请查看 models.json")
    _, raw_ppe, ppe_names = outputs.get("ppe", ("ppe", None, []))
    raw_ppe = filter_helmet_boxes(raw_ppe, ppe_names, cfg.get("conf_ppe"), cfg.get("class_conf", {}).get("ppe", {}))
    _, raw_fire, fire_names = outputs.get("fire_smoke", ("fire_smoke", None, []))
    _, raw_equipment, equipment_names = outputs.get("equipment", ("equipment", None, []))
    if raw_fire is not None:
        raw_fire = filter_fire_smoke_conf(raw_fire, fire_names, cfg["conf_fire"], cfg["conf_smoke"])
    canvas, record = analyze_detections(
        idx, img, raw_ppe, raw_fire, ppe_names, fire_names, person_idx, polygon,
        fire_prev=fire_state.get("before_last" if reused_fire else "prev", []), fire_require_confirm=require_confirm,
        raw_equipment=raw_equipment, equipment_names=equipment_names,
    )
    if require_confirm and not reused_fire:
        fire_state["before_last"] = fire_state.get("prev", [])
        fire_state["prev"] = [
            {"class": d.get("class", ""), "bbox": d.get("bbox")}
            for d in record.get("detections", [])
            if isinstance(d, dict) and d.get("model") == "fire_smoke" and d.get("bbox") is not None
        ]
    return canvas, record


def collect_sources(src):
    """把输入源展开为待处理图片列表，或直接返回摄像头/视频标记。"""
    src = str(src).strip()
    if src.isdigit():
        return "camera", [int(src)]
    path = Path(src)
    if not path.exists():
        raise FileNotFoundError(f"视频源不存在: {src}")
    if path.is_dir():
        imgs = sorted(p for p in path.iterdir() if p.suffix.lower() in IMAGE_EXTS)
        if not imgs:
            raise ValueError(f"图片目录中没有可用图像: {path}")
        return "images", [str(p) for p in imgs]
    if path.suffix.lower() in IMAGE_EXTS:
        return "images", [str(path)]
    return "video", [str(path)]


def _resolve_output_paths(output_value):
    """兼容目录、detections.json 或检测图片路径三种输出参数。"""
    out_path = Path(str(output_value)).expanduser()
    if out_path.suffix.lower() == ".json":
        json_path = out_path
        img_dir = out_path.parent
    elif out_path.suffix.lower() in IMAGE_EXTS:
        img_dir = out_path.parent
        json_path = out_path.with_suffix(".json")
    else:
        img_dir = out_path
        json_path = out_path / "detections.json"
    img_dir.mkdir(parents=True, exist_ok=True)
    return img_dir, json_path


def finalize_streamed_records(stream_path, json_path):
    """把逐帧流式写入的 JSONL 组装为 detections.json（数组格式）并原子替换。"""
    stream_path = Path(stream_path)
    if not stream_path.is_file():
        return
    json_path = Path(json_path)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = json_path.with_name(f".{json_path.name}.{os.getpid()}.tmp")
    try:
        with stream_path.open("r", encoding="utf-8") as src, tmp.open("w", encoding="utf-8") as dst:
            dst.write("[\n")
            first = True
            for line in src:
                line = line.strip()
                if not line:
                    continue
                if not first:
                    dst.write(",\n")
                dst.write(line)
                first = False
            dst.write("\n]\n")
        os.replace(str(tmp), str(json_path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        try:
            stream_path.unlink()
        except OSError:
            pass


def parse_args(argv=None):
    """解析命令行参数；未显式传入的项从 runtime.yaml 读取。"""
    p = argparse.ArgumentParser(description="施工安全双模型推理（PPE + FireSmoke）")
    p.add_argument("--config", default=None, help="runtime.yaml 路径（默认 configs/runtime.yaml）")
    p.add_argument("--ppe-weights", default=None, help="PPE 5类训练权重路径（覆盖配置）")
    p.add_argument("--fire-weights", default=None, help="FireSmoke 训练权重路径（覆盖配置）")
    p.add_argument("--equipment-weights", default=None, help="设备检测训练权重路径（覆盖配置）")
    p.add_argument("--source", default=None,
                   help="摄像头编号如 0，或本地图片/图片目录/视频路径；不传时优先使用配置中的多机位")
    p.add_argument("--polygon", default=None,
                   help="归一化围栏 JSON（覆盖配置；传空字符串可禁用围栏）")
    p.add_argument("--conf", type=float, default=None,
                   help="统一置信度阈值（兼容旧命令；同时覆盖 PPE/Fire/Smoke）")
    p.add_argument("--conf-ppe", type=float, default=None, help="PPE 置信度阈值")
    p.add_argument("--conf-fire", type=float, default=None, help="Fire 置信度阈值")
    p.add_argument("--conf-smoke", type=float, default=None, help="Smoke 置信度阈值")
    p.add_argument("--conf-equipment", type=float, default=None, help="设备检测置信度阈值")
    p.add_argument("--iou", type=float, default=None, help="非极大值抑制 IoU 阈值")
    p.add_argument("--imgsz", type=int, default=None, help="推理输入尺寸")
    p.add_argument("--headless", action="store_true", help="无 GUI 模式，不弹窗")
    p.add_argument("--output", default=None,
                   help="检测目录/JSON/图片路径（覆盖配置；实时输出 latest.jpg 与 state.json）")
    return p.parse_args(argv)


def main(argv=None, *, controls_ready=False):
    """主流程：统一配置 → 加载双模型 → 逐帧推理并发布实时/离线结果。"""
    launch_cwd = Path.cwd()
    args = parse_args(argv)
    cfg_path = None
    if args.config:
        cfg_path = Path(args.config).expanduser()
        if not cfg_path.is_absolute():
            cfg_path = launch_cwd / cfg_path
        cfg_path = cfg_path.resolve()
    cfg = load_runtime_config(cfg_path)
    cfg = apply_cli_overrides(cfg, args, launch_cwd)
    # 再次校验多边形（命令行覆盖后也要 fail-fast）
    normalize_polygon_points(cfg.get("polygon"))
    active_cameras = [dict(cam) for cam in cfg.get("cameras", []) if cam.get("enabled", True)]
    multi_mode = args.source is None and bool(active_cameras)
    publishers = []

    config_watch = {"mtime": _config_mtime(cfg.get("config_path"))}

    def reload_config_if_changed():
        """runtime.yaml 被修改后热更新运行期参数（命令行显式参数仍优先）。"""
        path = cfg.get("config_path")
        mtime = _config_mtime(path)
        if mtime is None or mtime == config_watch["mtime"]:
            return
        config_watch["mtime"] = mtime
        try:
            fresh = apply_cli_overrides(load_runtime_config(path), args, launch_cwd)
        except Exception as exc:
            print(f"[config] 配置热更新失败，保留原配置: {exc}", flush=True)
            return
        hot_keys = ("conf_ppe", "conf_fire", "conf_smoke", "conf_equipment", "iou", "imgsz",
                    "polygon", "alert_cooldown_s", "save_alert_snapshots", "fire_interval")
        changed = []
        for key in hot_keys:
            if cfg.get(key) != fresh.get(key):
                changed.append(key)
            cfg[key] = fresh[key]
        if not changed:
            return
        for tag, detector in detectors.items():
            if tag == "ppe":
                detector.conf = min([cfg["conf_ppe"], *cfg.get("class_conf", {}).get("ppe", {}).values()])
            elif tag == "fire_smoke":
                detector.conf = min(cfg["conf_fire"], cfg["conf_smoke"])
            elif tag == "equipment":
                detector.conf = cfg["conf_equipment"]
            detector.iou = cfg["iou"]
            detector.imgsz = cfg["imgsz"]
        for publisher in publishers:
            publisher.deduplicator.cooldown_s = max(0.0, float(cfg["alert_cooldown_s"]))
            publisher.snapshots = bool(cfg["save_alert_snapshots"])
        if multi_mode:
            fresh_cameras = {cam["id"]: cam for cam in fresh.get("cameras", [])}
            for camera in active_cameras:
                fresh_camera = fresh_cameras.get(camera["id"])
                if fresh_camera is not None:
                    camera["polygon"] = fresh_camera.get("polygon")
        print(
            f"[config] 已热更新 {','.join(changed)}: ppe={cfg['conf_ppe']} "
            f"fire={cfg['conf_fire']} smoke={cfg['conf_smoke']} "
            f"equipment={cfg['conf_equipment']} imgsz={cfg['imgsz']} "
            f"fire_interval={cfg['fire_interval']}",
            flush=True,
        )

    if multi_mode:
        img_dir, json_path = _resolve_output_paths(cfg["output_dir"])
        kind = "multi"
        sources = []
        source_label = "cameras:" + ",".join(cam["id"] for cam in active_cameras)
        publisher = None
    else:
        source_raw = (args.source if args.source is not None else "0").strip()
        if not source_raw.isdigit():
            source_path = Path(source_raw).expanduser()
            if not source_path.is_absolute():
                source_path = launch_cwd / source_path
            source_raw = str(source_path.resolve())
        kind, sources = collect_sources(source_raw)
        img_dir, json_path = _resolve_output_paths(cfg["output_dir"])
        source_label = (
            f"camera:{sources[0]}" if kind == "camera"
            else (str(sources[0]) if sources else source_raw)
        )
        publisher = RuntimePublisher(
            img_dir, kind, source_label, cooldown_s=cfg["alert_cooldown_s"],
            snapshots=cfg["save_alert_snapshots"], alert_db=cfg["alert_db"]
        )
        publisher.start()
        publishers.append(publisher)

    # 离线模式逐帧流式写临时文件，避免长视频把所有帧记录堆在内存里
    record_stream_path = None
    record_stream = None
    if kind in ("images", "video"):
        record_stream_path = json_path.with_name(f".{json_path.name}.{os.getpid()}.stream")
        record_stream_path.parent.mkdir(parents=True, exist_ok=True)
        record_stream = record_stream_path.open("w", encoding="utf-8")

    paused_watch = {"mtime": None, "paused": set(), "checked_at": 0.0}

    def paused_camera_ids():
        """限频读取机位临时关闭控制文件，返回当前暂停的机位 id 集合。"""
        now = time.monotonic()
        if now - paused_watch["checked_at"] < 0.15:
            return paused_watch["paused"]
        paused_watch["checked_at"] = now
        path = control_path(img_dir)
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            mtime = None
        if mtime != paused_watch["mtime"]:
            paused_watch["mtime"] = mtime
            paused_watch["paused"] = read_paused(img_dir) if mtime is not None else set()
        return paused_watch["paused"]

    cap = None
    camera_reader = None
    end_status = "completed" if kind in ("images", "video") else "stopped"
    end_reason = None
    error_to_raise = None
    frame_idx = 0
    detectors = {}
    model_status = {}
    person_idx = None
    fire_state = {"prev": [], "cache": None}

    def process_frame(idx, img, src_path, source_id):
        reload_config_if_changed()
        polygon = parse_polygon(cfg.get("polygon"), img.shape[1], img.shape[0])
        canvas, record = run_detection(
            cfg, detectors, model_status, person_idx, img_dir, idx, img, fire_state,
            polygon, require_confirm=kind in ("video", "camera"),
        )
        record["source"] = source_id
        if record_stream is not None:
            record_stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        events = publisher.publish_frame(
            idx, source_id, record, canvas, raw_img=img, polygon=polygon
        )
        for ev in events:
            print(f"[alert] {ev['timestamp']} {ev['type']} {ev['class']} "
                  f"source={ev['source']} frame={ev['frame_id']}", flush=True)
        if kind == "images":
            stem = Path(src_path).stem if src_path else f"frame_{idx}"
            cv2.imwrite(str(img_dir / f"{stem}_det.jpg"), canvas)
        elif kind == "video" and args.headless and idx % 30 == 0:
            cv2.imwrite(str(img_dir / f"frame_{idx:05d}_det.jpg"), canvas)
        if not args.headless:
            cv2.imshow("Safety Inference", canvas)
            if cv2.waitKey(1) & 0xFF == 27:
                return False
        return True

    try:
        import torch
        device = torch.device(cfg["device"])
        for tag, key in (("ppe", "ppe_weights"), ("fire_smoke", "fire_weights"),
                         ("equipment", "equipment_weights")):
            cfg["detectors"][tag]["weights"] = cfg[key]
        detectors, model_status = load_detectors(cfg, device)
        atomic_write_text(img_dir / "models.json", json.dumps(model_status, ensure_ascii=False))
        print(f"[模型] {model_status}", flush=True)
        if not detectors:
            raise RuntimeError("没有可用的检测模块，请查看 models.json")
        if "ppe" in detectors:
            # 缺少 Person 类别直接 fail-fast，避免静默失去围栏判定
            person_idx = find_person_class(detectors["ppe"].names)
            if person_idx is None:
                raise ValueError("PPE 模型缺少 Person 类别，无法执行围栏判定")
        if multi_mode:
            camera_states = []
            spool_root = remote_spool_root(img_dir)
            if not controls_ready:
                initialize_controls(cfg)
            for camera in active_cameras:
                camera_dir = img_dir / "cameras" / camera["id"]
                camera_fps = max(0.1, float(camera.get("fps") or cfg.get("camera_fps", 2.0)))
                camera_publisher = RuntimePublisher(
                    camera_dir, "camera", camera["id"], cooldown_s=cfg["alert_cooldown_s"],
                    snapshots=cfg["save_alert_snapshots"], alert_db=cfg["alert_db"],
                    # 低帧率多机位下目标可能隔 1~3 秒才再次出现，放宽跟踪过期避免重复建轨绕过冷却
                    track_stale_s=max(4.0, 3.0 / camera_fps),
                )
                publishers.append(camera_publisher)
                if camera.get("type") == "browser":
                    reader = RemoteFrameReader(spool_root / camera["id"])
                    camera_states.append({
                        "camera": camera, "publisher": camera_publisher, "reader": reader,
                        "capture": None, "is_video": False, "loop": False, "started": False,
                        "paused": False, "seq": 0, "frame_idx": 0, "last_infer": 0.0,
                        "fire_state": {"prev": [], "cache": None},
                    })
                    continue
                camera_publisher.start()
                camera_publisher.mark_paused(True, reason="已关闭，点击开启摄像头")
                camera_states.append({
                    "camera": camera, "publisher": camera_publisher, "reader": None,
                    "capture": None, "is_video": False, "loop": camera.get("loop", True),
                    "started": True, "paused": True, "seq": 0, "frame_idx": 0, "last_infer": 0.0,
                    "fire_state": {"prev": [], "cache": None},
                })
            if not camera_states:
                raise RuntimeError("所有机位均无法启动，请检查 cameras 配置或视频源")
            print(f"[多机位] 已启动 {len(camera_states)} 路: "
                  + ", ".join(s["camera"]["id"] + ("(等待浏览器接入)" if not s["started"] else "")
                              for s in camera_states), flush=True)
            try:
                while camera_states:
                    paused_ids = paused_camera_ids()
                    for state in list(camera_states):
                        camera = state["camera"]
                        should_pause = camera["id"] in paused_ids
                        if should_pause != bool(state.get("paused")):
                            if should_pause:
                                reader = state.get("reader")
                                if reader is not None:
                                    reader.stop()
                                capture = state.get("capture")
                                if capture is not None:
                                    try:
                                        capture.release()
                                    except Exception:
                                        pass
                                state["reader"] = None
                                state["capture"] = None
                                state["paused"] = True
                                state["seq"] = 0
                                state["fire_state"] = {"prev": [], "cache": None}
                                state["publisher"].mark_paused(True)
                                print(f"[多机位] {camera['name']} 已暂时关闭", flush=True)
                                continue
                            state["fire_state"] = {"prev": [], "cache": None}
                            state["seq"] = 0
                            state["last_infer"] = 0.0
                            if camera.get("type") == "browser":
                                state["reader"] = RemoteFrameReader(spool_root / camera["id"])
                                state["paused"] = False
                                state["started"] = False
                                state["publisher"].mark_running(online=False)
                                print(f"[多机位] {camera['name']} 已重新开启，等待浏览器接入", flush=True)
                                continue
                            camera_fps = max(0.1, float(camera.get("fps") or cfg.get("camera_fps", 2.0)))
                            try:
                                capture, is_video = open_capture(
                                    camera["source"], loop=camera.get("loop", True), fps=camera_fps
                                )
                            except Exception as exc:
                                with camera_control_lock:
                                    write_paused(img_dir, read_paused(img_dir) | {camera["id"]})
                                paused_watch["checked_at"] = 0.0
                                state["publisher"].mark_paused(True, reason=f"开启失败，请重试: {exc}")
                                print(f"[warn] 机位 {camera['id']} 重新开启失败: {exc}", flush=True)
                                continue
                            reader = LatestFrameReader(capture)
                            reader.start()
                            state["reader"] = reader
                            state["capture"] = capture
                            state["is_video"] = is_video
                            state["paused"] = False
                            state["publisher"].mark_running(online=True)
                            print(f"[多机位] {camera['name']} 已重新开启", flush=True)
                            continue
                        if should_pause:
                            continue
                        fps = max(0.1, float(camera.get("fps") or cfg.get("camera_fps", 2.0)))
                        if time.monotonic() - state["last_infer"] < 1.0 / fps:
                            continue
                        img, seq = state["reader"].read(state["seq"], timeout=0.03)
                        if img is None:
                            if not state["reader"].failed:
                                continue
                            state["reader"].stop()
                            if state["capture"] is not None:
                                state["capture"].release()
                            done = state["is_video"] and not state["loop"]
                            if not done and camera.get("type") != "browser":
                                state.update(reader=None, capture=None, paused=True)
                                with camera_control_lock:
                                    write_paused(img_dir, read_paused(img_dir) | {camera["id"]})
                                paused_watch["checked_at"] = 0.0
                                state["publisher"].mark_paused(True, reason="摄像头断开，请重新开启")
                                continue
                            state["publisher"].finish(
                                "completed" if done else "disconnected",
                                reason="视频读取结束" if done else "摄像头断开或读取失败",
                            )
                            if done:
                                print(f"[多机位] {camera['name']} 视频处理完成", flush=True)
                            else:
                                print(f"[多机位] {camera['name']} 断开", flush=True)
                            camera_states.remove(state)
                            continue
                        if seq == state["seq"]:
                            continue
                        state["seq"] = seq
                        if not state.get("started", True):
                            if not state["publisher"].started:
                                state["publisher"].start()
                            state["publisher"].mark_running(online=True)
                            state["started"] = True
                            print(f"[多机位] 浏览器机位接入: {camera['name']} ({camera['id']})", flush=True)
                        reload_config_if_changed()
                        idx = state["frame_idx"]
                        polygon = parse_polygon(
                            camera.get("polygon") or cfg.get("polygon"), img.shape[1], img.shape[0]
                        )
                        canvas, record = run_detection(
                            cfg, detectors, model_status, person_idx, img_dir, idx, img,
                            state["fire_state"], polygon, require_confirm=True,
                        )
                        record["source"] = camera["id"]
                        events = state["publisher"].publish_frame(
                            idx, camera["id"], record, canvas, raw_img=img, polygon=polygon
                        )
                        for ev in events:
                            print(f"[alert] {ev['timestamp']} {ev['type']} {ev['class']} "
                                  f"source={ev['source']} frame={ev['frame_id']}", flush=True)
                        state["frame_idx"] += 1
                        state["last_infer"] = time.monotonic()
                        if not args.headless:
                            cv2.imshow(f"Safety Inference - {camera['name']}", canvas)
                            if cv2.waitKey(1) & 0xFF == 27:
                                end_status = "stopped"
                                end_reason = "用户按 ESC 退出"
                                camera_states.clear()
                                break
                    if camera_states:
                        time.sleep(0.01)
            finally:
                for state in camera_states:
                    reader = state.get("reader")
                    if reader is not None:
                        reader.stop()
                    if state.get("capture") is not None:
                        try:
                            state["capture"].release()
                        except Exception:
                            pass
            if end_reason is None:
                end_status = "completed"
                end_reason = "所有机位处理完成"
        elif kind == "camera":
            cap = cv2.VideoCapture(sources[0])
            if not cap.isOpened():
                raise RuntimeError(f"摄像头打开失败: {sources[0]}")
            try:
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            except cv2.error:
                pass
            camera_reader = LatestFrameReader(cap)
            camera_reader.start()
            publisher.mark_running(online=True)
            seq = 0
            while True:
                img, seq = camera_reader.read(seq)
                if img is None:
                    end_status = "disconnected"
                    end_reason = "摄像头断开或读取失败"
                    break
                if not process_frame(frame_idx, img, None, f"camera:{sources[0]}"):
                    end_status = "stopped"
                    end_reason = "用户按 ESC 退出"
                    break
                frame_idx += 1
        elif kind == "video":
            cap = cv2.VideoCapture(sources[0])
            if not cap.isOpened():
                raise RuntimeError(f"视频打开失败: {sources[0]}")
            publisher.mark_running(online=True)
            while True:
                ok, img = cap.read()
                if not ok:
                    end_status = "completed"
                    end_reason = "视频读取结束"
                    break
                if not process_frame(frame_idx, img, None, str(sources[0])):
                    end_status = "stopped"
                    end_reason = "用户按 ESC 退出"
                    break
                frame_idx += 1
        else:
            publisher.mark_running(online=False)
            for idx, src in enumerate(sources):
                img = cv2.imread(src)
                if img is None:
                    try:
                        img = cv2.imdecode(np.fromfile(str(src), dtype=np.uint8), cv2.IMREAD_COLOR)
                    except (OSError, cv2.error):
                        img = None
                if img is None:
                    print(f"[warn] 无法读取图片: {src}")
                    continue
                if not process_frame(idx, img, src, src):
                    end_status = "stopped"
                    end_reason = "用户按 ESC 退出"
                    break
            else:
                end_status = "completed"
                end_reason = "离线图片处理完成"
    except KeyboardInterrupt:
        end_status = "stopped"
        end_reason = "用户中断"
    except Exception as exc:  # 先落盘错误状态，再向上抛出
        end_status = "error"
        end_reason = str(exc)
        error_to_raise = exc
    finally:
        if camera_reader is not None:
            camera_reader.stop()
        if cap is not None:
            cap.release()
        if record_stream is not None:
            record_stream.close()
            record_stream = None
        if not args.headless:
            try:
                cv2.destroyAllWindows()
            except cv2.error:
                pass
        for pub in publishers:
            if not getattr(pub, "started", True):
                # 浏览器机位从未接入时不写终态文件，保持大屏“等待接入”状态
                pub.alert_store.close()
                continue
            pub.finish(
                end_status,
                reason=end_reason,
                error=str(error_to_raise) if error_to_raise is not None else None,
            )

    # 离线图片/视频保留 detections.json；摄像头模式仅保留受控的 state.json/latest.jpg
    if kind in ("images", "video") and record_stream_path is not None:
        finalize_streamed_records(record_stream_path, json_path)
    if error_to_raise is not None:
        raise error_to_raise

    if multi_mode:
        total_frames = sum(pub.frames_processed for pub in publishers)
        total_detections = sum(pub.detection_count for pub in publishers)
        total_alerts = sum(pub.total_alerts for pub in publishers)
        print(
            f"完成: 模式=多机位({len(active_cameras)} 路配置)，处理 {total_frames} 帧，"
            f"检测框 {total_detections}，有效告警 {total_alerts}"
        )
        for pub in publishers:
            print(f"机位状态={pub.state_path}，最新画面={pub.latest_image_path}")
    else:
        print(
            f"完成: 模式={kind}，处理 {publisher.frames_processed} 帧，"
            f"检测框 {publisher.detection_count}，有效告警 {publisher.total_alerts}"
            f"（去重抑制 {publisher.deduplicator.suppressed}）"
        )
        if kind in ("images", "video"):
            print(f"结果 JSON={json_path}，检测图目录={img_dir}")
        print(f"实时状态={publisher.state_path}，最新画面={publisher.latest_image_path}")


if __name__ == "__main__":
    main()
