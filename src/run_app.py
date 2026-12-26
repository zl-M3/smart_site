# -*- coding: utf-8 -*-
"""PyCharm 一键运行智慧工地：同时启动大屏与双模型推理。"""

# 1. 导包
import argparse
import threading
import socket
import uvicorn
import time
import webbrowser

from dashboard_server import app
from features.camera_control import initialize_controls
from runtime_config import load_runtime_config
from infer import main as run_inference


# 2. 参数
def parse_args():
    parser = argparse.ArgumentParser(description="智慧工地一键运行")
    parser.add_argument("--source", default=None,
                        help="摄像头编号或本地图片、视频路径；不传时使用配置中的多机位")
    parser.add_argument("--port", type=int, default=None, help="本机大屏端口（覆盖配置）")
    parser.add_argument("--headless", action="store_true", help="只使用浏览器显示")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--exit-after-inference", action="store_true", help="推理完成后退出")
    return parser.parse_args()


# 3. 一键启动
def main():
    args = parse_args()
    # 先绑定服务端口，再启动推理，避免端口冲突时继续打开摄像头。
    cfg = load_runtime_config()
    port = args.port if args.port is not None else cfg["dashboard_port"]
    host = cfg.get("dashboard_host", "127.0.0.1")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server_socket:
        server_socket.bind((host, port))
        if args.source is None:
            initialize_controls(cfg)
        server_socket.listen(128)
        server = uvicorn.Server(uvicorn.Config(
            app, host=host, port=port,
            ssl_certfile=cfg.get("ssl_certfile"), ssl_keyfile=cfg.get("ssl_keyfile"),
        ))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [server_socket]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("大屏 HTTP 服务启动失败")
                time.sleep(0.05)
            scheme = "https" if cfg.get("ssl_certfile") else "http"
            display_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
            url = f"{scheme}://{display_host}:{server_socket.getsockname()[1]}/"
            print(f"[启动] 大屏地址：{url}", flush=True)
            if host in ("0.0.0.0", "::"):
                print("[启动] 已监听局域网；其他电脑访问需用本机局域网 IP，远程开启摄像头需配置 HTTPS 证书",
                      flush=True)
            if not args.no_browser:
                webbrowser.open(url)
            infer_args = []
            if args.source is not None:
                infer_args += ["--source", args.source]
            if args.headless:
                infer_args.append("--headless")
            run_inference(infer_args, controls_ready=True)
            source_is_camera = bool(args.source and args.source.isdigit())
            if not args.exit_after_inference and not source_is_camera:
                print("[完成] 大屏继续运行，按 Ctrl+C 或 PyCharm 停止按钮退出。", flush=True)
                while thread.is_alive():
                    time.sleep(0.5)
        except KeyboardInterrupt:
            print("[停止] 正在关闭大屏")
        finally:
            server.should_exit = True
            thread.join(timeout=5)


if __name__ == "__main__":
    main()
