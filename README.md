# 智慧工地安全指挥中心

本地运行的施工安全 AI 检测与大屏演示项目：YOLOv5 三模型（PPE 安全防护 / FireSmoke 烟火 / Equipment 施工设备）+ 目标跟踪去重 + 告警闭环 SQLite + Web 大屏（三维沙盘、监控、摄像头接入、告警中心、模型管理）。所有推理与数据均保存在本机，不上传云端。

## 摄像头临时关闭

监控页每个机位右上角提供“关闭摄像头 / 开启摄像头”开关：关闭时仅暂停该机位推理并释放本机摄像头（浏览器机位会断开推流），大屏服务与其他机位继续运行；重新开启后恢复画面。该状态仅保存在 `demo/infer_out/camera_control.json`，不修改 `runtime.yaml`，使用 python src/run_app.py 启动时本机摄像头默认关闭，在 AI 监控选择机位后点击开启。远程机位重新开放后需要浏览器重新接入。

## 目录结构

```
configs/runtime.yaml       统一运行配置（阈值、围栏、端口、告警库、保留天数等）
src/run_app.py             一键启动（大屏服务 + 推理）
src/infer.py               推理入口：配置加载、摄像头/视频/图片源、主流程
src/dashboard_server.py    FastAPI 服务与大屏数据汇总
src/runtime_config.py      配置加载、校验、阈值热写
src/detectors/             YOLOv5 检测器封装（PPE / FireSmoke / Equipment）
src/features/
  alert_rules.py           告警类型判定唯一规则来源
  vision.py                围栏判定、状态分类、画框、告警证据图
  publishing.py            原子写入、state.json/latest.jpg 限频发布
  tracking.py              多目标跟踪与冷却去重
  alert_store.py           SQLite 告警与闭环存储、TTL 清理
  evidence.py              告警证据图保存
  monitoring.py            当前帧类别统计
src/compat.py              YOLOv5 v7.0 / 新版本 PyTorch、NumPy 兼容层
dashboard/                 大屏前端（index.html + ES Module 组件、vendor 依赖、演示素材）
tests/                     pytest 单元测试
vendor/yolov5/             YOLOv5 v7.0 源码（已随项目提供）
```

## 环境安装

建议 Python 3.10+（当前在 Python 3.14 下验证；推荐 64 位 Windows + Python 3.10~3.12）。

```powershell
python -m pip install -r requirements.txt
# 运行测试还需要：
python -m pip install -r requirements-dev.txt
```

不使用 GPU 时安装 CPU 版 PyTorch 即可（`device: cpu`）。若需 GPU，把 `configs/runtime.yaml` 的 `device` 改为 `0`。
若 `pip install torch` 下载过慢，可先安装 CPU 版 PyTorch（示例，按 Python 版本自动匹配）：

```powershell
python -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
python -m pip install -r requirements.txt
```

## 移植到其他电脑

1. 复制或打包整个项目目录，确保包含 `src/`、`configs/`、`dashboard/`、`vendor/yolov5/`、`weights/`（三个 `best.pt` 权重合计约 95 MB）以及本 README/requirements；`runs/`、`.idea/`、`.pytest_cache/`、`demo/infer_out/` 属于运行产物，可不复制。
2. 在新电脑安装 Python 3.10+，进入项目目录：
   ```powershell
   python -m pip install -r requirements.txt
   python src/run_app.py
   ```
3. 浏览器会自动打开 `http://127.0.0.1:8765/`；默认 `cam1` 使用本机摄像头 `source: "0"`，新电脑没有摄像头或打不开时，把 `configs/runtime.yaml` 的 `cam1.source` 改为本地视频路径（例如 `dashboard/assets/training/0011.mp4`），或先运行 `python src/run_app.py --source demo/sample_images`。
4. 若使用 `git` 传输，注意 `.gitignore` 默认忽略 `runs/`、`demo/infer_out/`；模型权重已放在 `weights/` 目录，请确保一起拷贝。

## 模型权重

项目目录已自带运行所需权重（复制整个项目时 `weights/` 会一并带走）；若只拷贝了源码，请将权重放到以下路径（或在 `configs/runtime.yaml` 的 `detectors` 中改为自己的路径）：

| 模型 | 路径 | SHA-256（当前验证权重） |
| --- | --- | --- |
| PPE 安全防护（3 类：Hardhat / NO-Hardhat / Person） | `weights/helmet/best.pt` | `61DB6DDDE6DEE02B7697D26D53DC8AC1B7A0533C6A6702E039FB95F364291E17` |
| FireSmoke 烟火（3 类：fire / smoke / distractor，YOLOv5m v2） | `weights/fire_smoke/best.pt` | `—` |
| Equipment 设备检测（9 类：推土机 / 自卸卡车 / 挖掘机 / 轮式装载机 / 平地机 / 小型车辆 / 人员 / 货车 / 混凝土搅拌车） | `weights/equipment/best.pt` | `—` |

也可通过命令行 `--ppe-weights` / `--fire-weights` / `--equipment-weights` 覆盖权重路径。权重需为 YOLOv5 v7.0 训练产物；PPE 权重必须包含 `Person` 类别，否则启动时会直接报错（fail-fast）。烟火模型的 `distractor` 干扰类会被自动过滤，不显示也不产生告警；设备模型的 `person` 类别由安全帽模型负责，为避免重复框在标注结果中忽略。

> 模型管理的图片测试上传至本机服务，由服务端使用当前 PyTorch 权重推理，不再使用浏览器侧 ONNX 推理。

## 启动

```powershell
# 一键启动：大屏 + 多机位推理（默认 1 路本机摄像头 + 2 路浏览器远程接入）
python src/run_app.py

# 指定视频/图片/目录作为输入源（单路模式；推理完成后大屏保持运行）
python src/run_app.py --source demo/sample_images

# 单路摄像头 0
python src/run_app.py --source 0

# 只跑推理（无界面；不传 --source 时使用配置中的多机位）
python src/infer.py --source demo/sample_images --headless
python src/infer.py --headless

# 只启动大屏服务
python src/dashboard_server.py --port 8765
```

- 单张图片/目录推理会输出 `output_dir/<文件名>_det.jpg` 与 `detections.json`；视频/摄像头实时输出 `latest.jpg`、`state.json`、`models.json`，告警写入 `runs/alerts/events.sqlite3` 与 `runs/alerts/evidence/`。
- 多机位模式每个机位输出到 `output_dir/cameras/<id>/state.json` 与 `latest.jpg`，大屏“AI 监控”可切换对应机位查看实时画面；告警记录通过 `source` 字段区分机位。
- 其他人通过浏览器接入摄像头时，页面“摄像头接入”（`#connect`）会把画面按机位帧率推给大屏；推理在服务器完成，画面不经过第三方服务。
- 大屏地址：`http://127.0.0.1:8765/`（默认端口见 `configs/runtime.yaml`）。
- 旧版大屏入口为 `/dashboard/legacy.html`；主页面和旧版均不再启用模拟模式。

## 多机位（纯 CPU 最多 3 路）

默认配置为“1 路本机摄像头 + 2 路浏览器远程接入”：

```yaml
max_cameras: 3          # 纯 CPU 硬性上限，不允许超过 3
camera_fps: 2           # 每路目标推理帧率（默认 2，可单机位覆盖）
cameras:
  - id: cam1
    name: 1号位·本机入口
    code: P1
    type: local                                  # local：本机摄像头/RTSP/本地视频
    source: "0"                                  # 也可填 RTSP 地址或本地视频路径
    enabled: true
    loop: true
  - id: cam2
    name: 2号位·远程接入
    code: P2
    type: browser                                # browser：其他电脑打开大屏后开启摄像头
    enabled: true
  - id: cam3
    name: 3号位·远程接入
    code: P3
    type: browser
    enabled: true
```

- 启用的机位数量超过 `max_cameras`（或超过 3 路）时启动直接报错；运行中热改配置超限会保留原配置并打印错误。
- 三路共用同一份模型权重和推理调度，每路独立采集最新帧、独立跟踪/围栏/告警冷却；推理跟不上时自动丢弃旧帧。
- 本地视频模拟按配置帧率节流读取，避免后台解码空转占满 CPU；RTSP/摄像头按流实际帧率采集，由调度端按 `camera_fps` 限频。
- 传 `--source` 启动时仍走单路模式，兼容原有用法。
- 想先用本地视频测试三路，可把 `type` 改为 `local` 并把 `source` 指向 `dashboard/assets/training/*.mp4`（`loop: true` 循环播放）。

## 其他人用自己电脑的摄像头接入

1. 大屏服务默认监听 `dashboard_host: 0.0.0.0`，确保本机防火墙放行 `dashboard_port`（默认 8765）。
2. 其他电脑通过浏览器打开 `http(s)://<本机局域网IP>:8765/#connect`，填写设备名称（如配置了 `remote_access_code` 还需接入码），点击“开启摄像头并接入”。
3. 前两台接入的电脑会占用 `cam2 / cam3` 两个远程名额，服务器按 `camera_fps` 接收 JPEG 帧并走同一套 AI 推理、围栏告警和大屏展示；第三个连接会提示已满，点击“停止接入”或关闭页面自动释放名额。
4. 接入后大屏“AI 监控”的 2号位/3号位显示“实时”，告警弹窗和监控切换都按对应机位联动。

> **HTTPS 是浏览器调用摄像头的前提**：除 `localhost` 外，Chrome/Edge 在 `http://局域网IP` 下会禁止 `getUserMedia`，页面会提示需要 HTTPS。推荐用 `mkcert` 生成并信任局域网证书，在 `configs/runtime.yaml` 配置证书路径后重启：
>
> ```yaml
> ssl_certfile: certs/local.pem
> ssl_keyfile: certs/local-key.pem
> ```
>
> 每台接入电脑需信任该证书（或用 `mkcert -install` 安装本地 CA）。启用后大屏与 WebSocket 自动切换为 `https://` 和 `wss://`。
>
> `remote_access_code` 建议在局域网演示时设置一个简单口令，用于校验浏览器接入请求（`/ws/camera/<id>?token=...`）。

## 模型验证集评估

模型管理页每张模型卡片提供“图片测试”（上传图片到本机服务端，由服务端当前 PyTorch 权重推理并返回检测框与耗时，不在浏览器内做本地推理）和“验证集评估”：

1. 点击“验证集评估”，选择包含验证集图片与同名 `.txt` 标签的文件夹，或直接上传 ZIP 压缩包；
2. 标签为 YOLO 检测格式：每行 `class cx cy w h`（归一化坐标），类别需与模型类别一致；
3. 点击“开始评估”后，服务端使用当前模型权重 (`weights/*/best.pt`) 在后台线程完成评估；
4. 输出 `mAP@0.5`、`mAP@0.5:0.95`、整体与各类别 Precision / Recall、标注数 / 预测数，以及平均单张预处理 / 推理 / 后处理耗时（ms）和 FPS。
5. 支持评估 `ppe`（0 Hardhat / 1 NO-Hardhat / 2 Person）、`fire_smoke`（0 fire / 1 smoke / 2 distractor）、`equipment`（0 bull_dozer / 1 dump_truck / 2 excavator / 3 front_end_loader / 4 grader / 5 light_vehicle / 6 person / 7 truck / 8 concrete_mixer）三个模型。

限制：单次最多 300 张图片、总大小 300 MB；同一时间只允许一个评估任务。mAP 采用标准评估设置（`conf=0.001`、`iou=0.6`），速度不含模型加载与首帧预热耗时；没有标签的图片按无可标注图片参与统计，全部无标签时仅返回速度。

## 配置说明（`configs/runtime.yaml`）

- `conf.ppe / conf.fire / conf.smoke / conf.equipment`：各模型独立置信度阈值，可在模型管理页修改并写回 YAML，推理进程会自动热更新。
- `iou`、`imgsz`、`fire_interval`（烟火每 N 帧推理一次，默认 2）、`alert_cooldown_s`（默认 60 秒：同一目标首次告警后 60 秒内画面持续标红提示但后端只计一次）、`save_alert_snapshots`：修改后运行中的推理自动热更新（命令行显式参数仍优先）。人员越界（`ZONE_OUT`）功能已取消，仅保留历史记录展示。
- `device`、`detectors`（启用开关与权重路径）、`cameras`（机位增删）修改后需重启推理进程。
- `alert_retention_days`：告警记录与证据图保留天数（默认 30，`0` 表示永久保留），大屏服务启动时及每 6 小时清理一次。

## 测试

```powershell
python -m pytest -q
```

测试覆盖：告警规则、配置校验与阈值写回、告警存储与清理、目标跟踪与冷却、围栏/分类/证据图等纯函数、摄像头最新帧读取、发布节流、大屏接口与缓存头。

## 识别范围与性能实测

PPE 只显示安全帽、未戴帽和人员。历史反光衣告警保留。批量图片独立检测，视频的烟火确认使用两次实际推理结果。

人机接近提示以人员框底边中点到最近设备框底边线段的像素距离为依据，小于等于半个人员框高度时标红并进入告警中心，同一目标沿用告警冷却。仅用于画面初筛。透视、遮挡及设备姿态会造成误报和漏报，无法推断米数或判定现场是否安全。

本机 CPU，V4 安全帽单模型，139 张远景留出集，使用 features.model_eval.evaluate_dataset，速度含预处理、推理、后处理，不含视频解码、网页和其他模型。

| 输入 | mAP50 | mAP50-95 | 未戴帽 AP50 | FPS |
|---|---:|---:|---:|---:|
| 320 | 89.12% | 62.35% | 91.58% | 16.26 |
| 480 | 91.93% | 68.00% | 94.26% | 11.66 |
| 640 | 92.12% | 68.56% | 94.19% | 7.07 |
