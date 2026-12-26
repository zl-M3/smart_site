"""统一运行配置，供大屏与推理共享。"""
import json
import math
import os
import re
import threading
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "configs" / "runtime.yaml"
_CONFIG_WRITE_LOCK = threading.Lock()
# 纯 CPU 场景硬性限制：同时接入的摄像头最多 3 路
MAX_CAMERAS = 3
_CAMERA_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_STREAM_URL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")

def resolve_project_path(value):
    """把配置中的相对路径解析为项目根目录下的绝对路径。"""
    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return str(path.resolve())


def resolve_cli_path(value, cwd=None):
    """把命令行中的相对路径解析为启动目录下的绝对路径（vendor chdir 前调用）。"""
    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        path = Path(cwd or Path.cwd()) / path
    return str(path.resolve())


def _as_float(value, name, low=0.0, high=1.0):
    """校验有限浮点数并限制范围。"""
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"配置项 {name} 必须是数字: {value!r}")
    if not math.isfinite(num) or num < low or num > high:
        raise ValueError(f"配置项 {name} 需在 [{low}, {high}] 范围内: {value!r}")
    return num


def normalize_polygon_points(polygon):
    """校验并规范化归一化围栏点；空值返回 None。"""
    if polygon is None:
        return None
    if isinstance(polygon, str):
        text = polygon.strip()
        if not text:
            return None
        try:
            polygon = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"polygon 不是合法 JSON: {exc}") from exc
    if not isinstance(polygon, (list, tuple)) or len(polygon) < 3:
        raise ValueError("polygon 需要至少 3 个 [[x, y], ...] 归一化点")
    points = []
    for idx, point in enumerate(polygon):
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            raise ValueError(f"polygon 第 {idx + 1} 个点需为 [x, y]: {point!r}")
        coords = []
        for value in point[:2]:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"polygon 第 {idx + 1} 个点坐标必须是数字: {point!r}")
            num = float(value)
            if not math.isfinite(num) or num < 0.0 or num > 1.0:
                raise ValueError(f"polygon 第 {idx + 1} 个点坐标需在 [0,1] 归一范围: {point!r}")
            coords.append(num)
        points.append((coords[0], coords[1]))
    area2 = 0.0
    for i, (x1, y1) in enumerate(points):
        x2, y2 = points[(i + 1) % len(points)]
        area2 += x1 * y2 - x2 * y1
    if abs(area2) < 1e-9:
        raise ValueError("polygon 面积近似为 0（点共线或重复），无法围栏判定")
    return points


def _load_yaml_file(path):
    """使用 PyYAML 读取配置文件。"""
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError("读取 runtime.yaml 需要 PyYAML，请先安装 pyyaml") from exc
    text = Path(path).read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError(f"配置文件顶层必须是映射: {path}")
    return data


def load_runtime_config(path=None):
    """加载 runtime.yaml 并校验、规范化所有配置项（统一供推理与大屏使用）。"""
    if path is None:
        cfg_path = DEFAULT_CONFIG_PATH
    else:
        cfg_path = Path(path).expanduser()
        if not cfg_path.is_absolute() and not cfg_path.is_file():
            alt = PROJECT_ROOT / cfg_path
            if alt.is_file():
                cfg_path = alt
        cfg_path = cfg_path.resolve()
    if not cfg_path.is_file():
        raise FileNotFoundError(f"运行配置文件不存在: {cfg_path}")
    raw = _load_yaml_file(cfg_path)

    conf_raw = raw.get("conf")
    if isinstance(conf_raw, dict):
        base_conf = conf_raw.get("ppe", raw.get("conf_ppe", 0.25))
        conf_ppe = conf_raw.get("ppe", raw.get("conf_ppe", base_conf))
        conf_fire = conf_raw.get("fire", raw.get("conf_fire", base_conf))
        conf_smoke = conf_raw.get("smoke", raw.get("conf_smoke", base_conf))
        conf_equipment = conf_raw.get("equipment", raw.get("conf_equipment", base_conf))
    else:
        base_conf = 0.25 if conf_raw is None else conf_raw
        conf_ppe = raw.get("conf_ppe", base_conf)
        conf_fire = raw.get("conf_fire", base_conf)
        conf_smoke = raw.get("conf_smoke", base_conf)
        conf_equipment = raw.get("conf_equipment", base_conf)

    conf_ppe = _as_float(conf_ppe, "conf.ppe")
    conf_fire = _as_float(conf_fire, "conf.fire")
    conf_smoke = _as_float(conf_smoke, "conf.smoke")
    conf_equipment = _as_float(conf_equipment, "conf.equipment")
    iou = _as_float(raw.get("iou", 0.45), "iou")
    try:
        imgsz = int(raw.get("imgsz", 320))
    except (TypeError, ValueError):
        raise ValueError(f"配置项 imgsz 必须是正整数: {raw.get('imgsz')!r}")
    if imgsz <= 0:
        raise ValueError(f"配置项 imgsz 必须是正整数: {imgsz}")
    cooldown_s = float(raw.get("alert_cooldown_s", 60.0))
    if not math.isfinite(cooldown_s) or cooldown_s < 0:
        raise ValueError(f"配置项 alert_cooldown_s 必须 >= 0: {cooldown_s}")
    stale_s = float(raw.get("latest_stale_s", 5.0))
    if not math.isfinite(stale_s) or stale_s <= 0:
        raise ValueError(f"配置项 latest_stale_s 必须 > 0: {stale_s}")
    try:
        port = int(raw.get("dashboard_port", 8765))
    except (TypeError, ValueError):
        raise ValueError(f"配置项 dashboard_port 必须是整数: {raw.get('dashboard_port')!r}")
    if not (1 <= port <= 65535):
        raise ValueError(f"配置项 dashboard_port 超出端口范围: {port}")

    try:
        fire_interval = int(raw.get("fire_interval", 1))
    except (TypeError, ValueError):
        raise ValueError(f"配置项 fire_interval 必须是正整数: {raw.get('fire_interval')!r}")
    if fire_interval <= 0:
        raise ValueError(f"配置项 fire_interval 必须是正整数: {fire_interval}")
    try:
        retention_days = float(raw.get("alert_retention_days", 30))
    except (TypeError, ValueError):
        raise ValueError(f"配置项 alert_retention_days 必须 >= 0: {raw.get('alert_retention_days')!r}")
    if not math.isfinite(retention_days) or retention_days < 0:
        raise ValueError(f"配置项 alert_retention_days 必须 >= 0: {retention_days}")

    polygon = normalize_polygon_points(raw.get("polygon"))
    max_cameras = _parse_max_cameras(raw.get("max_cameras", MAX_CAMERAS))
    try:
        camera_fps = float(raw.get("camera_fps", 2.0))
    except (TypeError, ValueError):
        raise ValueError(f"配置项 camera_fps 必须是数字: {raw.get('camera_fps')!r}")
    if not math.isfinite(camera_fps) or camera_fps <= 0 or camera_fps > 30:
        raise ValueError(f"配置项 camera_fps 需在 (0, 30] 范围内: {raw.get('camera_fps')!r}")
    cameras = _parse_cameras(raw.get("cameras", []), polygon, camera_fps, max_cameras)
    dashboard_host = str(raw.get("dashboard_host", "127.0.0.1")).strip() or "127.0.0.1"
    remote_access_code = str(raw.get("remote_access_code", "") or "")
    ssl_certfile = _optional_path(raw.get("ssl_certfile"))
    ssl_keyfile = _optional_path(raw.get("ssl_keyfile"))
    if bool(ssl_certfile) != bool(ssl_keyfile):
        raise ValueError("ssl_certfile 与 ssl_keyfile 必须同时提供或同时留空")
    specs = raw.get("detectors", {})
    defaults = {
        "ppe": ("helmet", True),
        "fire_smoke": ("fire_smoke", False),
        "equipment": ("equipment", True),
    }
    detectors = {}
    for tag, (folder, default_enabled) in defaults.items():
        spec = specs.get(tag, {})
        enabled = spec.get("enabled", default_enabled)
        if not isinstance(enabled, bool):
            raise ValueError(f"detectors.{tag}.enabled 必须为布尔值")
        weights = spec.get("weights", f"weights/{folder}/best.pt")
        detectors[tag] = {"enabled": enabled, "weights": resolve_project_path(weights)}
    return {
        "config_path": str(cfg_path),
        "ppe_weights": detectors["ppe"]["weights"],
        "fire_weights": detectors["fire_smoke"]["weights"],
        "equipment_weights": detectors["equipment"]["weights"],
        "detectors": detectors,
        "device": str(raw.get("device", "cpu")),
        "class_conf": {
            tag: {str(name): _as_float(value, f"class_conf.{tag}.{name}")
                  for name, value in raw.get("class_conf", {}).get(tag, {}).items()}
            for tag in ("ppe",)
        },
        "conf_ppe": conf_ppe,
        "conf_fire": conf_fire,
        "conf_smoke": conf_smoke,
        "conf_equipment": conf_equipment,
        "iou": iou,
        "imgsz": imgsz,
        "fire_interval": fire_interval,
        "alert_retention_days": retention_days,
        "polygon": polygon,
        "output_dir": resolve_project_path(raw.get("output_dir", "demo/infer_out")),
        "dashboard_port": port,
        "alert_db": resolve_project_path(raw.get("alert_db", "runs/alerts/events.sqlite3")),
        "alert_cooldown_s": cooldown_s,
        "save_alert_snapshots": bool(raw.get("save_alert_snapshots", True)),
        "latest_stale_s": stale_s,
        "max_cameras": max_cameras,
        "camera_fps": camera_fps,
        "cameras": cameras,
        "dashboard_host": dashboard_host,
        "remote_access_code": remote_access_code,
        "ssl_certfile": ssl_certfile,
        "ssl_keyfile": ssl_keyfile,
    }


def _optional_path(value):
    if value is None:
        return None
    text = str(value).strip()
    return resolve_project_path(text) if text else None


def _parse_max_cameras(value):
    """校验纯 CPU 多机位上限：不能超过硬上限 3 路。"""
    try:
        limit = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"配置项 max_cameras 必须是整数: {value!r}")
    if limit < 1 or limit > MAX_CAMERAS:
        raise ValueError(f"配置项 max_cameras 需在 [1, {MAX_CAMERAS}] 范围内: {limit}")
    return limit


def _normalize_camera_source(value):
    source = str(value).strip()
    if not source:
        raise ValueError("摄像头 source 不能为空")
    if source.isdigit() or _STREAM_URL_RE.match(source):
        return source
    return resolve_project_path(source)


def _parse_cameras(raw_cameras, global_polygon, default_fps, max_cameras):
    """校验多机位配置并限制实际启用数量不超过 max_cameras。"""
    if raw_cameras is None:
        raw_cameras = []
    if not isinstance(raw_cameras, (list, tuple)):
        raise ValueError("配置项 cameras 必须是列表")
    cameras = []
    seen = set()
    for index, item in enumerate(raw_cameras):
        if not isinstance(item, dict):
            raise ValueError(f"cameras 第 {index + 1} 项必须是映射")
        cam_id = str(item.get("id", "")).strip()
        if not _CAMERA_ID_RE.fullmatch(cam_id):
            raise ValueError(f"cameras 第 {index + 1} 项 id 需为字母/数字/_/- 且长度 1~32: {cam_id!r}")
        if cam_id in seen:
            raise ValueError(f"cameras 存在重复 id: {cam_id}")
        seen.add(cam_id)
        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError(f"cameras.{cam_id}.enabled 必须为布尔值")
        cam_type = str(item.get("type", "local")).strip().lower()
        if cam_type not in ("local", "browser"):
            raise ValueError(f"cameras.{cam_id}.type 仅支持 local / browser: {cam_type!r}")
        if cam_type == "browser":
            source = "browser"
        else:
            if "source" not in item:
                raise ValueError(f"cameras.{cam_id} 缺少 source")
            source = _normalize_camera_source(item["source"])
        try:
            fps = float(item.get("fps", default_fps))
        except (TypeError, ValueError):
            raise ValueError(f"cameras.{cam_id}.fps 必须是数字: {item.get('fps')!r}")
        if not math.isfinite(fps) or fps <= 0 or fps > 30:
            raise ValueError(f"cameras.{cam_id}.fps 需在 (0, 30] 范围内: {item.get('fps')!r}")
        loop = item.get("loop", True)
        if not isinstance(loop, bool):
            raise ValueError(f"cameras.{cam_id}.loop 必须为布尔值")
        polygon = normalize_polygon_points(item.get("polygon")) if item.get("polygon") is not None else None
        cameras.append({
            "id": cam_id,
            "name": str(item.get("name") or cam_id),
            "code": str(item.get("code") or f"P{index + 1}"),
            "type": cam_type,
            "source": source,
            "enabled": enabled,
            "fps": fps,
            "loop": loop,
            "polygon": polygon,
        })
    active = sum(1 for camera in cameras if camera["enabled"])
    if active > max_cameras:
        raise ValueError(f"已启用摄像头 {active} 路，超过上限 {max_cameras} 路（纯 CPU 最多支持 {MAX_CAMERAS} 路）")
    return cameras


def _format_threshold(value):
    return f"{value:g}"


def update_thresholds(cfg_path, ppe=None, fire=None, smoke=None, equipment=None):
    """把界面修改的置信度阈值写回 runtime.yaml 的 conf 块（保留注释与其它配置），返回最新配置。

    仅写回发生变化的键；值未变化时不改写文件。块风格与行内映射风格都可安全转换。
    """
    path = Path(cfg_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"运行配置文件不存在: {path}")
    updates = {}
    for key, value in (("ppe", ppe), ("fire", fire), ("smoke", smoke), ("equipment", equipment)):
        if value is not None:
            updates[key] = _as_float(value, f"conf.{key}")
    if not updates:
        return load_runtime_config(path)
    current_cfg = load_runtime_config(path)
    current = {"ppe": current_cfg["conf_ppe"], "fire": current_cfg["conf_fire"],
               "smoke": current_cfg["conf_smoke"], "equipment": current_cfg["conf_equipment"]}
    changed = {key: value for key, value in updates.items()
               if abs(current[key] - value) > 1e-9}
    if not changed:
        return current_cfg

    with _CONFIG_WRITE_LOCK:
        raw = _load_yaml_file(path)
        conf_raw = raw.get("conf")
        current_cfg = load_runtime_config(path)
        current = {"ppe": current_cfg["conf_ppe"], "fire": current_cfg["conf_fire"],
                   "smoke": current_cfg["conf_smoke"], "equipment": current_cfg["conf_equipment"]}
        # 进入锁后按最新值重新计算需要变更的项，避免并发写互相覆盖
        changed = {key: value for key, value in updates.items()
                   if abs(current[key] - value) > 1e-9}
        if not changed:
            return current_cfg
        lines = path.read_text(encoding="utf-8").splitlines()
        start = next((i for i, ln in enumerate(lines) if re.match(r"^conf\s*:\s*(#.*)?$", ln)), None)
        if start is None:
            inline_idx = next((i for i, ln in enumerate(lines) if re.match(r"^conf\s*:", ln)), None)
            if isinstance(conf_raw, dict):
                merged = dict(conf_raw)
                merged.update(changed)
                block = []
                for key, value in merged.items():
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        value = _format_threshold(float(value))
                    block.append(f"  {key}: {value}")
            else:
                merged = dict(current)
                merged.update(changed)
                block = [f"  {key}: {_format_threshold(value)}"
                         for key, value in merged.items()]
            if inline_idx is not None:
                lines[inline_idx:inline_idx + 1] = ["conf:"] + block
            else:
                lines.append("conf:")
                lines.extend(block)
        else:
            end = len(lines)
            for i in range(start + 1, len(lines)):
                line = lines[i]
                if line.strip() and not line[:1].isspace() and not line.lstrip().startswith("#"):
                    end = i
                    break
            for key, value in changed.items():
                pattern = re.compile(r"^(\s+)" + key + r"\s*:\s*[^#\n]*(#.*)?$")
                hit = False
                for i in range(start + 1, end):
                    match = pattern.match(lines[i])
                    if match:
                        comment = match.group(2)
                        lines[i] = (f"{match.group(1)}{key}: {_format_threshold(value)}"
                                    + (f"  {comment}" if comment else ""))
                        hit = True
                        break
                if not hit:
                    lines.insert(end, f"  {key}: {_format_threshold(value)}")
                    end += 1

        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.replace(str(tmp), str(path))
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
    return load_runtime_config(path)
