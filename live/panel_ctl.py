# -*- coding: utf-8 -*-
"""
面板进程管理：查看 / 关闭本地面板服务。

为什么单独写一个模块：
    .bat 里解析 netstat 太脆（列宽、多行、引号都能坑），
    放到 Python 里既能测，也能在面板里复用。

用法：
    python -m live.panel_ctl status      # 看有没有在跑
    python -m live.panel_ctl stop        # 关掉（默认）
    python -m live.panel_ctl stop --port 8799
"""

import argparse
import subprocess
import sys

DEFAULT_PORT = 8765


# Windows 上 pythonw（无控制台）启动子进程时，系统会给子进程新开一个
# 控制台窗口 —— 面板每 30 秒轮询一次，就会看到窗口反复闪。加这个标志抑制。
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

def listeners(port: int) -> list[int]:
    """
    返回正在监听该端口的进程 PID 列表。

    解析 netstat -ano 的 LISTENING 行，形如：
        TCP    127.0.0.1:8765    0.0.0.0:0    LISTENING    16260
    """
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                             errors="ignore", timeout=15, creationflags=_NO_WINDOW).stdout
    except Exception:
        return []

    pids: list[int] = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        proto, local, _remote, state, pid = parts[0], parts[1], parts[2], parts[3], parts[4]
        if proto.upper() != "TCP" or state.upper() != "LISTENING":
            continue
        if not local.endswith(f":{port}"):
            continue
        try:
            pids.append(int(pid))
        except ValueError:
            continue
    return sorted(set(pids))


def is_running(port: int = DEFAULT_PORT) -> bool:
    """端口上是否已有服务在监听。"""
    return bool(listeners(port))


def stop(port: int = DEFAULT_PORT) -> int:
    """关掉监听该端口的进程，返回 0 表示已停止（或本来就没跑）。"""
    pids = listeners(port)
    if not pids:
        print(f"面板没在运行（{port} 端口没有监听进程）")
        return 0

    ok = True
    for pid in pids:
        print(f"关闭 PID {pid} ...", end=" ")
        r = subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True, text=True, errors="ignore", creationflags=_NO_WINDOW)
        if r.returncode == 0:
            print("成功")
        else:
            ok = False
            msg = (r.stderr or r.stdout or "").strip().splitlines()
            print("失败：" + (msg[0] if msg else f"退出码 {r.returncode}"))

    left = listeners(port)
    if left:
        # taskkill 成功到端口真正释放有个几十毫秒的延迟，等一下再判定
        import time
        for _ in range(20):
            time.sleep(0.15)
            left = listeners(port)
            if not left:
                break
    if left:
        print(f"⚠️ 端口 {port} 仍被占用：{left}")
        return 1
    print(f"面板已停止（{port} 端口已释放）")
    return 0 if ok else 1


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    ap = argparse.ArgumentParser(description="面板进程管理")
    ap.add_argument("action", nargs="?", default="stop", choices=["stop", "status"])
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = ap.parse_args(argv)

    if args.action == "status":
        pids = listeners(args.port)
        if pids:
            print(f"面板在运行：PID {', '.join(map(str, pids))}（端口 {args.port}）")
            return 0
        print(f"面板没在运行（端口 {args.port}）")
        return 1

    return stop(args.port)


if __name__ == "__main__":
    raise SystemExit(main())
