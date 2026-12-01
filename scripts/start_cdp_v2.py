# -*- coding: utf-8 -*-
"""启动或复用隔离的 Chrome CDP 会话，保留 BOSS 登录态。

跨平台支持（2026-12-01）：
  Windows / macOS / Linux 均可运行，自动探测 Chrome 安装位置与用户数据目录。
  Windows 使用 PowerShell 查进程，macOS/Linux 使用 ps（不依赖额外依赖）。
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request

from cdp_utils import build_search_url

IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"

PORT = 9223
CDP_MARKER = "UserData-CDP"


def _find_chrome():
    """按平台探测 Chrome 可执行文件位置，兼容不同机器/用户名。"""
    if IS_WIN:
        candidates = [
            os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        ]
    elif IS_MAC:
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ]
    else:
        candidates = [
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/snap/bin/chromium",
            "/opt/google/chrome/chrome",
        ]

    for p in candidates:
        if p and os.path.isfile(p):
            return p

    # 兜底：从 PATH 里找
    for name in ("google-chrome", "google-chrome-stable", "chromium",
                 "chromium-browser", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    return candidates[0]


def _default_user_data():
    """隔离 profile 目录。Windows 路径与原版完全一致，避免已有登录态失效。"""
    if IS_WIN:
        return os.path.join(
            os.environ.get("LOCALAPPDATA", os.path.expanduser(r"~\AppData\Local")),
            "Google", "Chrome", "UserData-CDP",
        )
    if IS_MAC:
        return os.path.expanduser(
            "~/Library/Application Support/Google/Chrome/UserData-CDP"
        )
    return os.path.expanduser("~/.config/google-chrome/UserData-CDP")


CHROME = _find_chrome()
USER_DATA = _default_user_data()


def _load_search_params():
    """从 config.json 读起始搜索页的关键词与城市，缺失则回落默认值。"""
    cfg_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.json"
    )
    keyword, city = "数据开发", "101010100"
    try:
        with open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
        search = cfg.get("search") or {}
        keywords = search.get("keywords") or []
        if keywords:
            keyword = keywords[0]
        city = str(search.get("city_code") or city)
    except Exception:
        pass
    return keyword, city


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="启动或复用 自动投递 所需的 Chrome CDP")
    parser.add_argument(
        "--restart",
        action="store_true",
        help="仅在 9223 不可用且 CDP Chrome 残留时，重启该隔离实例；不会动普通 Chrome",
    )
    return parser.parse_args(argv)


def port_open(port, timeout=2):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(("127.0.0.1", port))
        return True
    except Exception:
        return False
    finally:
        sock.close()


def build_chrome_command(chrome=CHROME, user_data=USER_DATA, port=PORT, start_url=None):
    cmd = [
        chrome,
        f"--remote-debugging-port={port}",
        "--remote-allow-origins=*",
        f"--user-data-dir={user_data}",
        "--profile-directory=Default",
        "--no-first-run",
        "--no-default-browser-check",
        "--start-maximized",
        # 强制直连，忽略系统代理。
        # 原因：系统代理开着时 Chrome 会走代理节点出口，目标站点看到的是代理 IP ——
        # 这是风控的高权重特征。加此参数后无需每次手动关代理，隔离实例始终直连。
        "--no-proxy-server",
    ]
    if start_url:
        cmd.append(start_url)
    return cmd


def parse_pid_output(output):
    pids = []
    for line in (output or "").splitlines():
        value = line.strip()
        if value.isdigit():
            pids.append(int(value))
    return pids


def find_cdp_processes(run=subprocess.run):
    """查找本隔离实例的 Chrome 进程。

    Windows：PowerShell + CIM 查 CommandLine
    macOS/Linux：ps -axo pid,command 后按标记过滤
    """
    if IS_WIN:
        script = (
            "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
            f"Where-Object {{ $_.CommandLine -like '*{CDP_MARKER}*' }} | "
            "Select-Object -ExpandProperty ProcessId"
        )
        try:
            result = run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, text=True, encoding="utf-8", errors="ignore",
                timeout=20,
            )
        except Exception:
            return []
        return parse_pid_output(result.stdout)

    try:
        result = run(
            ["ps", "-axo", "pid=,command="],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
            timeout=20,
        )
    except Exception:
        return []

    pids = []
    for line in (result.stdout or "").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        pid_s, cmdline = parts
        if pid_s.isdigit() and CDP_MARKER in cmdline and "chrome" in cmdline.lower():
            pids.append(int(pid_s))
    return pids


def stop_processes(pids, run=subprocess.run):
    if not pids:
        return
    if IS_WIN:
        commands = [
            f"Stop-Process -Id {int(pid)} -Force -ErrorAction SilentlyContinue"
            for pid in pids
        ]
        run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", "; ".join(commands)],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
            timeout=20,
        )
        return
    for pid in pids:
        try:
            run(["kill", "-9", str(int(pid))], capture_output=True, timeout=10)
        except Exception:
            pass


def wait_for_port(port, attempts=30, interval=1.0):
    for index in range(attempts):
        if port_open(port):
            return index * interval
        time.sleep(interval)
    return None


def verify_cdp(port):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/json/version", timeout=5) as resp:
        version = json.loads(resp.read().decode())
    with opener.open(f"http://127.0.0.1:{port}/json", timeout=5) as resp:
        pages = json.loads(resp.read().decode())
    return version, pages


def main(argv=None):
    args = parse_args(argv)

    if port_open(PORT):
        print(f"[OK] CDP 已在 127.0.0.1:{PORT} 运行，直接复用；未结束任何 Chrome。", flush=True)
        return 0

    pids = find_cdp_processes()
    if pids:
        if not args.restart:
            joined = ", ".join(str(pid) for pid in pids)
            print(
                f"[FAIL] 检测到 CDP Chrome 残留进程({joined})，但 {PORT} 未开放。\n"
                "       先手动关闭该 CDP 窗口；确实需要自动重启时使用 --restart。",
                flush=True,
            )
            return 1
        print(f"[1/4] 仅重启 CDP Chrome 实例: {', '.join(str(pid) for pid in pids)}", flush=True)
        stop_processes(pids)
        time.sleep(3)

    keyword, city = _load_search_params()
    start_url = build_search_url(keyword, city)
    print(f"[2/4] 启动隔离 Chrome (CDP port {PORT})...", flush=True)
    print(f"      Chrome: {CHROME}", flush=True)
    print(f"      Profile: {USER_DATA}", flush=True)
    try:
        proc = subprocess.Popen(
            build_chrome_command(start_url=start_url),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        print(f"[FAIL] 启动 Chrome 失败：{exc}", flush=True)
        print(f"       请确认 Chrome 已安装，或手动设置 CHROME 路径。", flush=True)
        return 1
    print(f"      Chrome PID: {proc.pid}", flush=True)

    print("[3/4] 等待端口开放...", flush=True)
    elapsed = wait_for_port(PORT)
    if elapsed is None:
        print("[FAIL] 端口未开放", flush=True)
        return 1
    print(f"      端口 {PORT} 已开放 ({elapsed:.0f}s)", flush=True)

    print("[4/4] 验证 CDP 接口...", flush=True)
    try:
        version, pages = verify_cdp(PORT)
        print(f"      Browser: {version.get('Browser')}", flush=True)
        print(f"      页面数: {len(pages)}", flush=True)
    except Exception as exc:
        print(f"      接口异常: {exc}", flush=True)
        return 1

    platform_name = "Windows" if IS_WIN else ("macOS" if IS_MAC else "Linux")
    print(f"[OK] CDP 就绪（{platform_name}），可以运行投递脚本。", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
