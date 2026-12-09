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

返回码约定（给 .bat / 计划任务判断用）：
    status：在运行 → 0，没运行 → 1
    stop  ：端口已释放且 taskkill 全部成功 → 0；端口仍被占 / 有 PID 杀失败 → 1
"""

import argparse
import subprocess
import sys

# 面板默认端口。注意 web.py 里 argparse 的 --port 默认值也是 8765，
# 两处必须一致，否则这里 stop 的端口和面板真正监听的端口对不上。
DEFAULT_PORT = 8765


# Windows 上 pythonw（无控制台）启动子进程时，系统会给子进程新开一个
# 控制台窗口 —— 面板每 30 秒轮询一次，就会看到窗口反复闪。加这个标志抑制。
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

def listeners(port: int) -> list[int]:
    """
    返回正在监听该端口的进程 PID 列表。

    解析 netstat -ano 的 LISTENING 行，形如：
        TCP    127.0.0.1:8765    0.0.0.0:0    LISTENING    16260

    用系统自带的 netstat：一个“看端口”的小功能不值得再引入 psutil 这类依赖，
    netstat 在任何 Windows 上都有，pythonw（无控制台）下也能调。
    """
    # 查不到就当“没有服务在跑”：这是管理工具，不该因为一次查询失败就抛栈。
    # timeout=15 防止命令被安全软件拦住时把整个 UI 卡死；
    # errors="ignore" 是因为中文系统的 netstat 输出可能是 GBK，按 UTF-8 硬解会炸，
    # 丢掉解不出的字节比抛 UnicodeDecodeError 好，因为我们要的只有 ASCII 的端口和 PID。
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                             errors="ignore", timeout=15, creationflags=_NO_WINDOW).stdout
    except Exception:
        return []

    # 逐行解析。netstat 用空格把列对齐，split() 不传参数会按任意连续空白切分，
    # 所以列宽变了、用了 Tab 都不影响，比按固定列位置切稳得多。
    pids: list[int] = []
    for line in out.splitlines():
        parts = line.split()
        # 少于 5 列的一律跳过：表头（"协议 本地地址 ..."）、空行、被截断的行都在这。
        if len(parts) < 5:
            continue
        # 列顺序固定：协议、本地地址、外部地址、状态、PID。
        # 第 3 列（外部地址）不用，命名成 _remote 表示“故意忽略”。
        proto, local, _remote, state, pid = parts[0], parts[1], parts[2], parts[3], parts[4]
        # 只要 TCP 且处于 LISTENING：UDP 行没有状态列（只有 4 列，上面的 < 5 就滤掉了），
        # TIME_WAIT / ESTABLISHED 属于“连接状态”，不代表有服务在监听。
        if proto.upper() != "TCP" or state.upper() != "LISTENING":
            continue
        # 本地地址的写法有三种：127.0.0.1:8765、0.0.0.0:8765、[::]:8765。
        # 用 endswith(":端口") 一次覆盖，直接 == 比较会全漏掉。
        # 注意是带冒号的，避免 8765 和 18765 这种后缀误匹配。
        if not local.endswith(f":{port}"):
            continue
        # PID 列正常一定是整数；真遇到非数字（本地化输出、异常行）就跳过这一行，
        # 不要让一行坏数据把整个检测废掉。
        try:
            pids.append(int(pid))
        except ValueError:
            continue
    # 同一个端口 IPv4/IPv6 可能各有一行监听记录，PID 会重复出现，去重后再排序，
    # 输出顺序才是稳定的：同一状态反复查，结果一模一样。
    return sorted(set(pids))


def is_running(port: int = DEFAULT_PORT) -> bool:
    """端口上是否已有服务在监听。"""
    # 只关心“有没有”，不关心是哪个 PID；空列表转成 False，非空转成 True。
    return bool(listeners(port))


def stop(port: int = DEFAULT_PORT) -> int:
    """
    关掉监听该端口的进程，返回 0 表示已停止（或本来就没跑）。

    幂等：没在跑时直接返回 0 而不是报错，所以 .bat 里可以无条件先 stop 再 start，
    重复执行也不会失败。
    """
    # 先查一遍再动手。没有进程就是“已经是目标状态”，直接成功返回。
    pids = listeners(port)
    if not pids:
        print(f"面板没在运行（{port} 端口没有监听进程）")
        return 0

    # ok 单独记 taskkill 本身成没成功；端口是否真的释放由后面的 left 判断，
    # 两件事分开记，避免“杀成功了但端口还在”被当成成功。
    ok = True
    for pid in pids:
        # end=" " 不换行，让“关闭 PID x ...”和后面的“成功/失败”打在同一行。
        print(f"关闭 PID {pid} ...", end=" ")
        # /F 是强制结束：面板是 pythonw 无窗口进程，加 /F 才不会弹“是否终止”的对话框。
        # 用列表传参而不是拼字符串，路径/参数里有空格也不会被拆错。
        r = subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True, text=True, errors="ignore", creationflags=_NO_WINDOW)
        if r.returncode == 0:
            print("成功")
        else:
            # 常见失败原因：权限不够（进程属于别的用户/管理员起的）、或进程刚好自己退了。
            ok = False
            # taskkill 会把原因写在 stdout 或 stderr，哪边有就用哪边；
            # 两边都空（被重定向吞了）就只报退出码，不要因为拿不到原因就崩。
            msg = (r.stderr or r.stdout or "").strip().splitlines()
            print("失败：" + (msg[0] if msg else f"退出码 {r.returncode}"))

    # taskkill 返回成功 ≠ 端口立刻释放：进程退出、句柄回收还要几十毫秒。
    # 所以再查一次，不直接用返回码下结论。
    left = listeners(port)
    if left:
        # taskkill 成功到端口真正释放有个几十毫秒的延迟，等一下再判定
        import time
        # 最多轮询 20 次、每次 0.15 秒 ≈ 3 秒。range 的边界是“次数”不是“秒数”，
        # 累加的是 sleep 时长。break 一定要放在重新查询之后 ——
        # 判定依据永远是“端口真的没了”，而不是“等够时间了”。
        for _ in range(20):
            time.sleep(0.15)
            left = listeners(port)
            if not left:
                break
    if left:
        # 等满 3 秒还有进程在监听：可能是别的程序占了这个端口，或者权限不够杀不掉。
        # 这种情况必须返回 1，让调用方知道“没达到目标状态”。
        print(f"⚠️ 端口 {port} 仍被占用：{left}")
        return 1
    print(f"面板已停止（{port} 端口已释放）")
    # 端口已释放但中间有某个 PID 杀失败（比如它自己退了）：以端口状态为准算成功，
    # 但仍把失败反映到退出码，方便脚本发现异常。
    return 0 if ok else 1


def main(argv=None) -> int:
    # Windows 控制台默认 GBK，打印 ✅/⚠️ 这类字符会 UnicodeEncodeError。
    # 改成 UTF-8；pythonw 下 sys.stdout 可能是 None，reconfigure 会抛异常，
    # 这里直接忽略 —— 输出编码修不好也不该让命令本身失败。
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    ap = argparse.ArgumentParser(description="面板进程管理")
    # nargs="?" + default="stop"：不给 action 时默认执行 stop（最常用）。
    # choices 把取值限死，写错拼写会立刻报用法错误，而不是“没匹配到、静默什么都不做”。
    ap.add_argument("action", nargs="?", default="stop", choices=["stop", "status"])
    # type=int 交给 argparse 做校验（传 "abc" 会直接报错）；不传就用默认端口。
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = ap.parse_args(argv)

    if args.action == "status":
        pids = listeners(args.port)
        if pids:
            # map(str, pids)：join 只接受字符串，PID 是 int，必须先转。
            print(f"面板在运行：PID {', '.join(map(str, pids))}（端口 {args.port}）")
            return 0
        # 注意与 stop 相反：status 查不到进程算“异常”，返回 1，
        # 这样 .bat / 计划任务里可以直接 if errorlevel 判断要不要启动。
        print(f"面板没在运行（端口 {args.port}）")
        return 1

    return stop(args.port)


if __name__ == "__main__":
    # 把 main 的返回码交给系统（0/1），批处理才能用 errorlevel 判断成败。
    raise SystemExit(main())
