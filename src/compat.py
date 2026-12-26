# -*- coding: utf-8 -*-
"""兼容层：让 YOLOv5 v7.0 在当前 Python/PyTorch/NumPy 环境下稳定运行。

职责边界：
1. 只做运行环境兼容与搜索路径准备，不修改 vendor/yolov5 源码；
2. PyTorch 2.6+ 默认 weights_only=True 会拒绝 v7.0 权重，仅在加载本地信任权重期间临时放开；
3. NumPy 2.x 移除了 np.int / np.float / np.bool 等别名，补齐常用别名；
4. 不修改进程当前工作目录，路径统一使用绝对路径；仅通过 sys.path 引入 vendor。
"""

# 1. 导包
import os
import sys
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import torch

# 2. 路径常量
PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEIGHTS_DIR = PROJECT_ROOT / "weights"
RUNS_DIR = PROJECT_ROOT / "runs"
CONFIGS_DIR = PROJECT_ROOT / "configs"


def resolve_vendor_root():
    """跨平台定位 vendor/yolov5：环境变量优先，其次项目内 vendor 目录。"""
    candidates = []
    env = os.environ.get("YOLO_VENDOR_ROOT", "").strip()
    if env:
        candidates.append(Path(env))
    candidates.append(PROJECT_ROOT / "vendor" / "yolov5")
    for candidate in candidates:
        if (candidate / "train.py").is_file():
            return candidate.resolve()
    raise FileNotFoundError(
        "未找到 YOLOv5 v7.0 vendor 目录，请设置环境变量 YOLO_VENDOR_ROOT 或放置 vendor/yolov5"
    )


VENDOR_ROOT = resolve_vendor_root()


def numpy_trapezoid(y, x=None, dx=1.0, axis=-1):
    """自包含梯形积分实现，兼容 NumPy 1.x 与 2.x 的 trapz/trapezoid。"""
    y_arr = np.asarray(y)
    step = dx if x is None else np.diff(np.asarray(x), axis=axis)
    left = np.take(y_arr, range(y_arr.shape[axis] - 1), axis=axis)
    right = np.take(y_arr, range(1, y_arr.shape[axis]), axis=axis)
    return np.sum((left + right) * step / 2.0, axis=axis)


def patch_numpy_aliases():
    """补齐 NumPy 2.x 移除的旧别名，避免 v7.0 训练脚本报 AttributeError。"""
    if not hasattr(np, "trapezoid"):
        np.trapezoid = getattr(np, "trapz", numpy_trapezoid)
    if not hasattr(np, "trapz"):
        np.trapz = getattr(np, "trapezoid", numpy_trapezoid)
    for name, value in (("int", int), ("float", float), ("bool", bool)):
        if not hasattr(np, name):
            setattr(np, name, value)


def patch_pillow_font():
    """补齐 Pillow 10+ 移除的 FreeTypeFont.getsize，避免官方可视化线程报错。"""
    from PIL import ImageFont
    if hasattr(ImageFont.FreeTypeFont, "getsize"):
        return
    ImageFont.FreeTypeFont.getsize = lambda self, text: self.getbbox(text)[2:]


def patch_pkg_resources():
    """补齐 setuptools 81+ 移除的 pkg_resources，避免 v7.0 导入失败。"""
    if "pkg_resources" in sys.modules:
        return
    try:
        import pkg_resources  # noqa: F401
        return
    except ImportError:
        pass
    import types

    try:
        from packaging.version import Version
    except ImportError:
        class Version:
            """无 packaging 时的极简版本比较实现。"""

            def __init__(self, text):
                self.text = str(text)

            def __ge__(self, other):
                return self.text >= other.text

            def __eq__(self, other):
                return self.text == other.text

    class VersionConflict(Exception):
        """依赖版本冲突占位异常。"""

    class DistributionNotFound(Exception):
        """依赖缺失占位异常。"""

    class Requirement:
        """requirements.txt 行解析结果。"""

        def __init__(self, name, specifier=""):
            self.name = name
            self.specifier = specifier

    def parse_requirements(lines):
        """解析 requirements.txt 的每一行并忽略注释与空行。"""
        result = []
        for line in lines:
            text = str(line).strip()
            if not text or text.startswith("#"):
                continue
            name = text.split(";")[0]
            for sep in ("==", ">=", "<=", "~=", "!=", ">", "<"):
                name = name.split(sep)[0]
            result.append(Requirement(name.strip(), ""))
        return result

    module = types.ModuleType("pkg_resources")
    module.parse_version = Version
    module.parse_requirements = parse_requirements
    module.require = lambda requirement: None
    module.VersionConflict = VersionConflict
    module.DistributionNotFound = DistributionNotFound
    sys.modules["pkg_resources"] = module


@contextmanager
def trusted_torch_load():
    """仅在加载本地可信权重期间，放开 weights_only 并兼容 Linux 保存的 PosixPath。

    不修改全局 torch.load 的长期行为，退出上下文后立即恢复，避免影响进程内其它加载逻辑。
    """
    import pathlib

    original_load = torch.load
    had_posix = hasattr(pathlib, "PosixPath")
    original_posix = getattr(pathlib, "PosixPath", None)
    # 跨平台权重里可能 pickle 了 pathlib.PosixPath，Windows 下需临时映射到 WindowsPath
    if os.name == "nt":
        pathlib.PosixPath = pathlib.WindowsPath

    def safe_local_load(*args, **kwargs):
        # 仅当未显式指定 weights_only 时补 False，保持调用方显式意图
        kwargs.setdefault("weights_only", False)
        return original_load(*args, **kwargs)

    torch.load = safe_local_load
    try:
        yield
    finally:
        torch.load = original_load
        if os.name == "nt":
            if had_posix:
                pathlib.PosixPath = original_posix
            else:
                delattr(pathlib, "PosixPath")


def patch_offline_env():
    """关闭云端离线训练中的联网安装与 wandb 交互登录，避免阻塞。"""
    os.environ["YOLOv5_AUTOINSTALL"] = "False"
    os.environ["WANDB_DISABLED"] = "1"
    os.environ.setdefault("WANDB_MODE", "disabled")
    if "wandb" not in sys.modules:
        sys.modules["wandb"] = None


def setup_vendor_env():
    """准备 vendor 搜索路径与运行环境补丁，返回 vendor 根目录。"""
    if not VENDOR_ROOT.is_dir():
        raise FileNotFoundError(f"未找到 YOLOv5 v7.0 vendor 目录: {VENDOR_ROOT}")
    if not (VENDOR_ROOT / "train.py").is_file():
        raise FileNotFoundError(f"vendor 目录缺少 train.py: {VENDOR_ROOT}")
    patch_numpy_aliases()
    patch_pillow_font()
    patch_pkg_resources()
    patch_offline_env()
    vendor_str = str(VENDOR_ROOT)
    if vendor_str not in sys.path:
        sys.path.insert(0, vendor_str)
    return VENDOR_ROOT
