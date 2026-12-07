# -*- coding: utf-8 -*-
"""
推送层。v1 默认"控制台 + 落盘"，QQ 通道代码已写好，填上凭据就通。

支持的通道（用 BS_NOTIFY 环境变量或 --notify 选择，+ 号可叠加）：
    console   打到标准输出
    file      写 out/qq_YYYY-MM-DD.txt 并打印路径
    onebot    推给 NapCat / LLOneBot 这类 OneBot v11 机器人（真·QQ 消息）
    smtp      发到 QQ 邮箱（零依赖，但要 16 位授权码）

接 OneBot 时只需要三样东西：
    BS_ONEBOT_BASE=http://127.0.0.1:3000
    BS_ONEBOT_TARGET=你的QQ号        （群聊再加 BS_ONEBOT_IS_GROUP=1 并填群号）
    BS_ONEBOT_TOKEN=（如果 NapCat 配了 token）
"""

from __future__ import annotations

import smtplib
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from pathlib import Path

import requests

from . import config as C


# ======================================================================
# 各通道实现
# ======================================================================
def _console(text: str) -> str:
    """打到标准输出。"""
    print("\n" + "-" * 60)
    print(text)
    print("-" * 60)
    return "console: ok"


def _file(text: str, path: Path | None = None) -> str:
    """写入 out/ 下的文本文件。"""
    path = path or (C.OUT_DIR / "latest_qq.txt")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return f"file: {path}"


def _onebot(text: str) -> str:
    """POST 到 OneBot v11 的 send_private_msg / send_group_msg。"""
    if not C.ONEBOT_TARGET:
        return "onebot: 跳过（未配置 BS_ONEBOT_TARGET）"

    base = C.ONEBOT_BASE.rstrip("/")
    action = "send_group_msg" if C.ONEBOT_IS_GROUP else "send_private_msg"
    key = "group_id" if C.ONEBOT_IS_GROUP else "user_id"
    payload = {key: int(C.ONEBOT_TARGET) if str(C.ONEBOT_TARGET).isdigit() else C.ONEBOT_TARGET,
               "message": text}
    headers = {"Authorization": f"Bearer {C.ONEBOT_TOKEN}"} if C.ONEBOT_TOKEN else {}

    try:
        r = requests.post(f"{base}/{action}", json=payload, headers=headers, timeout=15)
        r.raise_for_status()
        data = r.json()
        retcode = data.get("retcode", 0)
        if data.get("status") == "failed" or retcode not in (0, None):
            return f"onebot: 被拒绝 retcode={retcode} {data.get('message') or data.get('wording') or ''}"
        return f"onebot: ok ({action} -> {C.ONEBOT_TARGET})"
    except Exception as e:
        return f"onebot: 失败 {type(e).__name__}: {e}"


def _parse_recipients(raw: str) -> list[str]:
    """
    把收件人字符串拆成列表。

    支持中英文逗号、分号、空白分隔，例如：
        "a@qq.com, b@qq.com"
        "a@qq.com；b@qq.com"
        "a@qq.com b@qq.com"
    """
    import re
    return [x for x in re.split(r"[,;，；\s]+", raw or "") if x.strip()]


def _smtp(text: str, subject: str | None = None, html: str | None = None) -> str:
    """
    用 QQ 邮箱 SMTP_SSL 发信；没配凭据就跳过。收件人可多个。

    传了 html 就发「多部分邮件」：纯文本兜底 + HTML 正文。
    邮箱客户端能显示 HTML 时看表格，看不了就退回纯文本。
    """
    if not (C.SMTP_USER and C.SMTP_AUTH):
        return "smtp: 跳过（未配置 BS_SMTP_USER / BS_SMTP_AUTH）"

    # SMTP_TO 留空 = 发给自己；填了就按填的来（可多个）
    to_list = _parse_recipients(C.SMTP_TO) or [C.SMTP_USER]
    subject = subject or "币安3日线信号"

    if html:
        msg = MIMEMultipart("alternative")
        msg.attach(MIMEText(text, "plain", "utf-8"))       # 兜底：老客户端/纯文本模式
        msg.attach(MIMEText(html, "html", "utf-8"))        # 主用：带表格的 HTML
    else:
        msg = MIMEText(text, "plain", "utf-8")

    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = formataddr(("币安信号机器人", C.SMTP_USER))
    msg["To"] = ", ".join(to_list)

    try:
        with smtplib.SMTP_SSL(C.SMTP_HOST, C.SMTP_PORT, timeout=20) as s:
            s.login(C.SMTP_USER, C.SMTP_AUTH)
            s.sendmail(C.SMTP_USER, to_list, msg.as_string())
        return f"smtp: ok -> {', '.join(to_list)}"
    except Exception as e:
        return f"smtp: 失败 {type(e).__name__}: {e}"


# ======================================================================
# 调度
# ======================================================================
def send(text: str, channels: str | None = None, subject: str | None = None,
         html: str | None = None) -> list[str]:
    """按 'console+file' 这种写法逐个发，返回每个通道的结果。html 只给 smtp 用。"""
    channels = channels or C.NOTIFY_CHANNEL
    want = [c.strip().lower() for c in channels.replace(",", "+").split("+") if c.strip()]
    if "all" in want:
        want = ["console", "file", "onebot", "smtp"]

    # 超长保护：QQ 单条消息有上限，宁可截断也别被服务端拒绝
    if len(text) > C.QQ_MAX_CHARS:
        text = text[: C.QQ_MAX_CHARS - 16].rstrip() + "\n……（已截断）"

    status = []
    for ch in want:
        if ch == "console":
            status.append(_console(text))
        elif ch == "file":
            status.append(_file(text))
        elif ch == "onebot":
            status.append(_onebot(text))
        elif ch == "smtp":
            status.append(_smtp(text, subject, html))
        else:
            status.append(f"{ch}: 未知通道，忽略")
    return status
