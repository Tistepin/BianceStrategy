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

设计约定（为什么都返回字符串而不抛异常）：
    · 推送是「尽力而为」的最后一步 —— 一条通道挂了不能连累其它通道，
      更不能让已经算完的信号在发消息这一步整个丢掉；
    · 所以每个通道把自己成功/失败都压成一句人能看懂的状态文本，
      由 send() 汇总成一个 list 返回，调用方打印出来即可。
"""

from __future__ import annotations

import smtplib                                   # 标准库，零第三方依赖
from email.header import Header                  # 中文主题必须用它编码
from email.mime.multipart import MIMEMultipart   # 纯文本 + HTML 两段式邮件
from email.mime.text import MIMEText
from email.utils import formataddr               # 生成 "显示名 <地址>" 格式
from pathlib import Path

import requests                                  # 只有 OneBot 通道用得到

from . import config as C


# ======================================================================
# 各通道实现
# ======================================================================
def _console(text: str) -> str:
    """打到标准输出。"""
    # 上下各一条分隔线，方便在刷屏的日志里一眼找到报告首尾
    print("\n" + "-" * 60)
    print(text)
    print("-" * 60)
    return "console: ok"


def _file(text: str, path: Path | None = None) -> str:
    """写入 out/ 下的文本文件。"""
    # path 为空就用固定文件名：每次覆盖同一份，好处是永远只有“最新一次”，
    # 不会越堆越多；dated 文件由调用方显式传 path 生成
    path = path or (C.OUT_DIR / "latest_qq.txt")
    # parents=True 连缺失的上级目录一起建；exist_ok=True 让“已经存在”
    # 不报错 —— 这样反复调用是幂等的，不会因为上一轮建过就失败
    path.parent.mkdir(parents=True, exist_ok=True)
    # 显式 utf-8：Windows 默认 GBK，中文/emoji 写进去会乱码或抛异常
    path.write_text(text, encoding="utf-8")
    return f"file: {path}"


def _onebot(text: str) -> str:
    """POST 到 OneBot v11 的 send_private_msg / send_group_msg。"""
    # 没填目标就先返回，不发请求 —— 这是最常见的情况（默认只走 console+file），
    # 不要因为没配 QQ 就往 3000 端口白连一次
    if not C.ONEBOT_TARGET:
        return "onebot: 跳过（未配置 BS_ONEBOT_TARGET）"

    # rstrip("/")：配置里写成 http://127.0.0.1:3000/ 也不会拼出 //send_xxx
    base = C.ONEBOT_BASE.rstrip("/")
    # 群聊 / 私聊是两套接口、两套参数名，这里一次定好，下面不再判断
    action = "send_group_msg" if C.ONEBOT_IS_GROUP else "send_private_msg"
    key = "group_id" if C.ONEBOT_IS_GROUP else "user_id"
    # OneBot v11 的 id 要求是数字类型（字符串部分实现会拒），
    # 但 isdigit() 只认纯数字，所以非数字的配置原样传过去，让对端报错更好定位
    payload = {key: int(C.ONEBOT_TARGET) if str(C.ONEBOT_TARGET).isdigit() else C.ONEBOT_TARGET,
               "message": text}
    # 没配 token 就发空 headers，别带一个 "Bearer " 空串过去
    headers = {"Authorization": f"Bearer {C.ONEBOT_TOKEN}"} if C.ONEBOT_TOKEN else {}

    try:
        # timeout=15：本地机器人正常是毫秒级；卡住就说明服务没起来，早点失败
        r = requests.post(f"{base}/{action}", json=payload, headers=headers, timeout=15)
        # 4xx/5xx 抛异常，统一由下面的 except 压成状态文本
        r.raise_for_status()
        data = r.json()
        # retcode 缺省按 0 处理：部分轻量实现不返回这个字段，不代表失败
        retcode = data.get("retcode", 0)
        # 两种失败表现都要认：显式 status=failed，或 retcode 非 0。
        # `not in (0, None)` 同时兼容“返回 0”和“字段为 null”两种实现
        if data.get("status") == "failed" or retcode not in (0, None):
            return f"onebot: 被拒绝 retcode={retcode} {data.get('message') or data.get('wording') or ''}"
        return f"onebot: ok ({action} -> {C.ONEBOT_TARGET})"
    except Exception as e:
        # 网络不通 / 超时 / 返回的不是 JSON，全在这里兜住：
        # 带上异常类型名，比只打一句“失败”好定位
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
    # 正则字符组里同时收 , ; ， ； 和任意空白（含换行）作分隔符；
    # 空串/None 用 `raw or ""` 兜住，否则 re.split 会抛 TypeError。
    # `if x.strip()` 再把连续分隔符产生的空片段滤掉
    return [x for x in re.split(r"[,;，；\s]+", raw or "") if x.strip()]


def _smtp(text: str, subject: str | None = None, html: str | None = None) -> str:
    """
    用 QQ 邮箱 SMTP_SSL 发信；没配凭据就跳过。收件人可多个。

    传了 html 就发「多部分邮件」：纯文本兜底 + HTML 正文。
    邮箱客户端能显示 HTML 时看表格，看不了就退回纯文本。
    """
    # 两个凭据缺一个就发不出去，直接跳过（默认配置就是没填 -> 不发信）
    if not (C.SMTP_USER and C.SMTP_AUTH):
        return "smtp: 跳过（未配置 BS_SMTP_USER / BS_SMTP_AUTH）"

    # SMTP_TO 留空 = 发给自己；填了就按填的来（可多个）
    to_list = _parse_recipients(C.SMTP_TO) or [C.SMTP_USER]
    subject = subject or "币安3日线信号"

    if html:
        # alternative 的语义：按“从简到繁”追加，客户端取它能显示的最后一段。
        # 所以纯文本必须在前、HTML 在后，否则纯文本模式会看到 HTML 源码
        msg = MIMEMultipart("alternative")
        msg.attach(MIMEText(text, "plain", "utf-8"))       # 兜底：老客户端/纯文本模式
        msg.attach(MIMEText(html, "html", "utf-8"))        # 主用：带表格的 HTML
    else:
        msg = MIMEText(text, "plain", "utf-8")

    # 头里的中文必须经 Header 编码，直接塞进 msg[...] 会变成乱码；
    # formataddr 负责拼成 `显示名 <邮箱>`，不写显示名时有些客户端会判成垃圾邮件
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = formataddr(("币安信号机器人", C.SMTP_USER))
    msg["To"] = ", ".join(to_list)

    try:
        # SMTP_SSL：QQ 邮箱 465 端口是隐式 TLS，连上就是加密的，不用 starttls。
        # with 保证无论成功失败都会发 QUIT 断开，避免连接泄漏
        with smtplib.SMTP_SSL(C.SMTP_HOST, C.SMTP_PORT, timeout=20) as s:
            # 授权码不是登录密码（16 位）；错在这里会抛 SMTPAuthenticationError
            s.login(C.SMTP_USER, C.SMTP_AUTH)
            # 第二个参数是收件人列表，信封上的地址以它为准（不是 To 头）
            s.sendmail(C.SMTP_USER, to_list, msg.as_string())
        return f"smtp: ok -> {', '.join(to_list)}"
    except Exception as e:
        # 认证失败 / 网络不通 / 被限流都在这里，返回文本而不是抛出
        return f"smtp: 失败 {type(e).__name__}: {e}"


# ======================================================================
# 调度
# ======================================================================
def send(text: str, channels: str | None = None, subject: str | None = None,
         html: str | None = None) -> list[str]:
    """按 'console+file' 这种写法逐个发，返回每个通道的结果。html 只给 smtp 用。"""
    # channels 为空用配置里的默认值，这样调用方可以完全不管推送配置
    channels = channels or C.NOTIFY_CHANNEL
    # 先把逗号统一成 +（允许 "console,file" 和 "console+file" 两种写法），
    # 再切分、去空格、转小写；空片段滤掉，兼容 "a++b" 这种手滑
    want = [c.strip().lower() for c in channels.replace(",", "+").split("+") if c.strip()]
    # all 是显式的全通道展开；不直接遍历固定列表，是为了让顺序固定可控
    if "all" in want:
        want = ["console", "file", "onebot", "smtp"]

    status = []
    for ch in want:
        # 只有 OneBot（真 QQ 消息）有单条字符上限，其它通道给全文
        body = text
        # 超长就截断：留 16 个字符给结尾那句提示，rstrip() 去掉截断处
        # 可能留下的半截空白。注意这里只改 body，不改 text，后面对
        # smtp/file 仍然用完整正文，互不影响
        if ch == "onebot" and len(body) > C.QQ_MAX_CHARS:
            body = body[: C.QQ_MAX_CHARS - 16].rstrip() + "\n……（已截断，看邮件或面板）"

        # 一个通道失败只影响它自己这一条 status，循环照常往下走
        if ch == "console":
            status.append(_console(body))
        elif ch == "file":
            status.append(_file(body))
        elif ch == "onebot":
            status.append(_onebot(body))
        elif ch == "smtp":
            status.append(_smtp(body, subject, html))
        else:
            # 拼错的通道名不静默吞掉，留一行痕迹方便发现配置写错
            status.append(f"{ch}: 未知通道，忽略")
    return status
