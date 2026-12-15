# -*- coding: utf-8 -*-
"""
Clash 出口 IP / 币安连通性检查。

为什么需要：Clash 的订阅里有很多节点，按 F 测速只测"连不连得上"，
但币安是**按出口 IP 限流**的 —— 节点能通不代表币安能通（可能 418 封禁）。
这个工具把「出口 IP」和「币安 HTTP 状态」一起测给你看。

用法：
    python -m live.netcheck                 # 当前生效的节点：出口 IP + 币安状态
    python -m live.netcheck --all           # 遍历主选择组所有节点：切→测→恢复
    python -m live.netcheck --filter 香港    # 只测名字里带「香港」的节点
    python -m live.netcheck --group GLOBAL  # 指定要遍历的节点组（默认自动选）

怎么找到 Clash 的控制口：
    Clash for Windows 的配置在 ~/.config/clash/config.yaml，
    里面 external-controller / secret 两行就是 API 地址和令牌。

注意：--all 会**切换你的当前节点**，跑完会恢复原节点（中途 Ctrl+C 也会恢复）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from urllib.parse import quote

import requests

from . import config as C

# ---- 找出口 IP 的服务：按顺序试，谁先 200 用谁（有的节点连不上某些站）----
IP_SERVICES = [
    "https://ifconfig.me/ip",
    "https://www.cloudflare.com/cdn-cgi/trace",
    "https://api.ipify.org",
]
BINANCE_TIME = "https://fapi.binance.com/fapi/v1/time"
CLASH_CONFIG = Path.home() / ".config" / "clash" / "config.yaml"
# 这些类型的"节点"其实是策略组，不是真实出口，遍历时要排除
GROUP_TYPES = {"Selector", "URLTest", "Fallback", "LoadBalance", "Relay"}


def _proxies():
    """项目走的那条代理（与 config.PROXY 一致）。"""
    p = C.PROXY
    return {"http": p, "https": p} if p else None


def read_clash_api() -> tuple[str, str]:
    """
    从 Clash for Windows 的 config.yaml 读 external-controller 和 secret。

    没装 PyYAML 也能读：这两项都在顶层，用逐行 split(":") 就够。
    读不到就返回 ("", "") —— 只测当前 IP，不列节点。
    """
    api, secret = "", ""
    try:
        txt = CLASH_CONFIG.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return "", ""
    for line in txt.splitlines():
        s = line.strip()
        if s.startswith("external-controller:"):
            api = s.split(":", 1)[1].strip()
        elif s.startswith("secret:"):
            secret = s.split(":", 1)[1].strip().strip('"').strip("'")
    if api and not api.startswith("http"):
        api = "http://" + api
    return api, secret


class Clash:
    """Clash REST API 的最小封装。"""

    def __init__(self, base: str, secret: str):
        self.base = base.rstrip("/")
        self.h = {"Authorization": f"Bearer {secret}"} if secret else {}

    def get(self, path: str, timeout: float = 5):
        r = requests.get(self.base + path, headers=self.h, timeout=timeout)
        r.raise_for_status()
        return r.json()

    def put(self, path: str, body: dict, timeout: float = 5):
        r = requests.put(self.base + path, headers=self.h, json=body, timeout=timeout)
        r.raise_for_status()
        return r

    def proxies(self) -> dict:
        return self.get("/proxies").get("proxies", {})

    def mode(self) -> str:
        return (self.get("/configs").get("mode") or "").lower()

    def switch(self, group: str, node: str):
        # 组名里常有 emoji / 中文 / 空格，必须 URL 编码后再拼进 path
        self.put("/proxies/" + quote(group, safe=""), {"name": node})


def _exit_ip(timeout: float = 6) -> str | None:
    """通过代理请求 IP 回显站，拿到当前出口 IP；都失败返回 None。"""
    px = _proxies()
    for url in IP_SERVICES:
        try:
            r = requests.get(url, proxies=px, timeout=timeout)
            if r.status_code != 200:
                continue
            txt = r.text.strip()
            # cloudflare trace 是多行的 key=value，IP 在 ip= 那行
            if "cdn-cgi/trace" in url:
                for line in txt.splitlines():
                    if line.startswith("ip="):
                        return line[3:].strip()
            else:
                return txt.split()[0] if txt else None
        except Exception:
            continue
    return None


def _test_binance(timeout: float = 6) -> dict:
    """经代理请求币安 /fapi/v1/time，区分 200 / 418 封禁 / 其它。"""
    try:
        r = requests.get(BINANCE_TIME, proxies=_proxies(), timeout=timeout)
    except Exception as e:
        return {"ok": False, "status": None, "label": f"网络失败({type(e).__name__})"}

    if r.status_code == 200:
        return {"ok": True, "status": 200, "label": "可达"}
    if r.status_code == 418:
        # 418 的响应体带 banned until 毫秒时间戳
        try:
            msg = r.json().get("msg", "")
            import re
            m = re.search(r"banned until (\d+)", msg)
            if m:
                ts = int(m.group(1)) / 1000
                t = time.strftime("%m-%d %H:%M", time.localtime(ts))
                return {"ok": False, "status": 418, "label": f"418 封禁至 {t}"}
        except Exception:
            pass
        return {"ok": False, "status": 418, "label": "418 被限流"}
    return {"ok": False, "status": r.status_code, "label": f"HTTP {r.status_code}"}


def _group_and_nodes(proxy_json: dict, group: str | None) -> tuple[str, list[str], list[str]]:
    """
    选要遍历的节点组，返回 (组名, 节点列表, 跳过项)。

    默认：mode=global 用 GLOBAL；否则挑「叶子节点最多的 Selector 组」。
    """
    if group and group in proxy_json:
        g = group
    elif proxy_json.get("GLOBAL"):
        g = "GLOBAL"
    else:
        cands = [k for k, v in proxy_json.items()
                 if v.get("type") == "Selector" and k != "GLOBAL"]
        g = max(cands, key=lambda k: len(proxy_json[k].get("all", []))) if cands else ""
    if not g:
        return "", [], []
    members = proxy_json.get(g, {}).get("all", [])
    nodes, skipped = [], []
    for m in members:
        t = proxy_json.get(m, {}).get("type", "")
        # DIRECT / REJECT 不是"节点"，也没法测出口 IP，一起跳过
        if t in GROUP_TYPES or m.upper() in ("DIRECT", "REJECT"):
            skipped.append(m)
        else:
            nodes.append(m)
    return g, nodes, skipped


def check_current(verbose: bool = True) -> dict:
    """测当前节点：出口 IP + 币安状态。"""
    ip = _exit_ip()
    b = _test_binance()
    if verbose:
        print(f"  出口 IP : {ip or '❌ 拿不到（节点可能没通，或 IP 查询站被拦）'}")
        print(f"  币安    : {('✅ ' if b['ok'] else '❌ ') + b['label']}")
    return {"ip": ip, **b}


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    ap = argparse.ArgumentParser(prog="python -m live.netcheck", description="Clash 出口 IP / 币安连通性检查")
    ap.add_argument("--all", action="store_true", help="遍历节点组全部节点（会切换节点，跑完恢复）")
    ap.add_argument("--group", default=None, help="要遍历的 Clash 节点组名（默认自动选）")
    ap.add_argument("--filter", default=None, help="只测节点名里包含这段文字的节点")
    ap.add_argument("--timeout", type=float, default=6.0, help="单个请求超时秒数（默认 6）")
    args = ap.parse_args(argv)

    api, secret = read_clash_api()
    ch = Clash(api, secret) if api else None

    print("=" * 70)
    print(f"  Clash 出口 / 币安连通性   {time.strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 70)
    if ch:
        try:
            mode = ch.mode()
            print(f"  控制口: {api}   mode={mode}")
            pj = ch.proxies()
            print(f"  GLOBAL 当前: {pj.get('GLOBAL', {}).get('now', '-')}")
        except Exception as e:
            print(f"  ⚠️ Clash API 连不上（{e}）→ 只测当前出口")
            ch = None
    else:
        print(f"  ⚠️ 没找到 Clash 控制口（{CLASH_CONFIG} 没 extern-controller）→ 只测当前出口")

    if not args.all:
        print("\n【当前出口】")
        check_current()
        return 0

    if not ch:
        print("  --all 需要 Clash 控制口，当前不可用")
        return 1

    pj = ch.proxies()
    g, nodes, skipped = _group_and_nodes(pj, args.group)
    if not nodes:
        print("  ❌ 该组里没有可切换的节点")
        return 1
    if args.filter:
        nodes = [n for n in nodes if args.filter.lower() in n.lower()]
        if not nodes:
            print("  ❌ filter 没匹配到任何节点")
            return 1

    original = pj.get(g, {}).get("now")
    print(f"\n  节点组: {g}   节点 {len(nodes)} 个（跳过 {len(skipped)} 个策略组）")
    print(f"  当前节点: {original}  —— 测完会恢复")

    rows = []
    try:
        for i, node in enumerate(nodes, 1):
            try:
                ch.switch(g, node)
            except Exception as e:
                rows.append((node, "-", f"切换失败 {type(e).__name__}"))
                print(f"  [{i:>2}/{len(nodes)}] {node[:30]:<30} 切换失败")
                continue
            time.sleep(0.35)                      # 给 core 一点时间切流量
            ip = _exit_ip(args.timeout)
            if not ip:
                rows.append((node, "-", "节点不通"))
                print(f"  [{i:>2}/{len(nodes)}] {node[:30]:<30} ❌ 节点不通")
                continue
            b = _test_binance(args.timeout)
            rows.append((node, ip, b["label"]))
            print(f"  [{i:>2}/{len(nodes)}] {node[:30]:<30} {ip:<16} {('✅ ' if b['ok'] else '❌ ') + b['label']}")
    finally:
        # 不管成功、出错还是 Ctrl+C，都把用户的节点切回去
        if original:
            try:
                ch.switch(g, original)
                time.sleep(0.3)
                print(f"\n  已恢复原节点: {original}")
            except Exception as e:
                print(f"\n  ⚠️ 恢复原节点失败: {e}")

    ok = [r for r in rows if r[2] == "可达"]
    print("\n" + "=" * 70)
    print(f"  ✅ 币安可达 {len(ok)} 个 / 共 {len(rows)} 个")
    if ok:
        print("  可用节点：")
        for n, ip, _ in ok:
            print(f"    {n:<32} {ip}")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
