from __future__ import annotations

import asyncio
import html as html_lib
import platform
import smtplib
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from pathlib import Path
from typing import Optional

import httpx

from .models import BJTU_SELECT_URL, NotificationSettings


def _escape_applescript(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


async def _send_macos_popup(title: str, subtitle: str, body: str, sound_name: str) -> bool:
    if platform.system() != "Darwin":
        return False
    script = (
        f'display notification "{_escape_applescript(body)}" '
        f'with title "{_escape_applescript(title)}" '
        f'subtitle "{_escape_applescript(subtitle)}" '
        f'sound name "{_escape_applescript(sound_name)}"'
    )
    proc = await asyncio.create_subprocess_exec(
        "osascript",
        "-e",
        script,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    await proc.wait()
    return proc.returncode == 0


async def _play_macos_sound(sound_name: str = "Glass", repeats: int = 2) -> bool:
    if platform.system() != "Darwin":
        return False
    sound_path = Path(f"/System/Library/Sounds/{sound_name}.aiff")
    if not sound_path.exists():
        sound_path = Path("/System/Library/Sounds/Glass.aiff")
    if not sound_path.exists():
        return False

    for i in range(repeats):
        proc = await asyncio.create_subprocess_exec(
            "afplay",
            str(sound_path),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await proc.wait()
        if i + 1 < repeats:
            await asyncio.sleep(0.25)
    return True


async def _open_browser_url(url: str) -> bool:
    if platform.system() != "Darwin":
        return False
    proc = await asyncio.create_subprocess_exec(
        "open",
        url,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    await proc.wait()
    return proc.returncode == 0


async def activate_chrome_macos() -> bool:
    if platform.system() != "Darwin":
        return False
    proc = await asyncio.create_subprocess_exec(
        "osascript",
        "-e",
        'tell application "Google Chrome" to activate',
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    await proc.wait()
    return proc.returncode == 0


async def _send_bark(
    bark_url: str, title: str, body: str, click_url: str, call: bool
) -> bool:
    raw = bark_url.strip().rstrip("/")
    if not raw:
        return False
    endpoint = raw if raw.startswith("http") else f"https://api.day.app/{raw}"
    # Bark JSON API posts to https://api.day.app/push or directly to /{device_key}
    payload = {
        "title": title,
        "body": body,
        "group": "BJTU选课监控",
        "level": "timeSensitive",
        "sound": "alarm",
        "url": click_url,
    }
    if call:
        payload["call"] = "1"
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(endpoint, json=payload)
        return 200 <= resp.status_code < 300


async def _send_serverchan(key: str, title: str, desp: str) -> bool:
    k = key.strip()
    if not k:
        return False
    url = f"https://sctapi.ftqq.com/{k}.send"
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(url, data={"title": title, "desp": desp})
        return 200 <= resp.status_code < 300


async def _send_webhook(
    webhook_url: str,
    webhook_type: str,
    title: str,
    body: str,
    click_url: str,
) -> bool:
    url = webhook_url.strip()
    if not url:
        return False

    detected = webhook_type
    if detected == "auto":
        lower = url.lower()
        if "feishu.cn" in lower or "larksuite.com" in lower:
            detected = "feishu"
        elif "dingtalk.com" in lower:
            detected = "dingtalk"
        elif "weixin.qq.com" in lower:
            detected = "wecom"
        else:
            detected = "custom"

    full_text = f"{title}\n{body}\n选课直达: {click_url}"

    if detected == "feishu":
        payload = {"msg_type": "text", "content": {"text": full_text}}
    elif detected == "dingtalk":
        payload = {
            "msgtype": "markdown",
            "markdown": {
                "title": title,
                "text": f"### {title}\n\n{body}\n\n[点击前往教务系统]({click_url})",
            },
        }
    elif detected == "wecom":
        payload = {
            "msgtype": "markdown",
            "markdown": {
                "content": f"**{title}**\n> {body}\n[点击前往教务系统]({click_url})"
            },
        }
    else:
        payload = {
            "title": title,
            "body": body,
            "url": click_url,
            "source": "bjtu-course-monitor",
        }

    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(url, json=payload)
        return 200 <= resp.status_code < 300


def _build_email_message(
    sender: str,
    recipients: list[str],
    title: str,
    subtitle: str,
    body: str,
    remains_url: str,
) -> MIMEMultipart:
    msg = MIMEMultipart("alternative")
    msg["From"] = formataddr((str(Header("BJTU 选课战役监控", "utf-8")), sender))
    msg["To"] = ", ".join(recipients)
    msg["Subject"] = Header(title, "utf-8")
    msg["X-Priority"] = "1"
    msg["Importance"] = "High"

    plain_text = (
        f"{title}\n"
        f"{subtitle}\n"
        f"{body}\n\n"
        f"课程余量页: {remains_url}\n"
        f"网上选课页: {BJTU_SELECT_URL}\n"
    )

    safe_title = html_lib.escape(title)
    safe_sub = html_lib.escape(subtitle)
    safe_body = html_lib.escape(body)
    safe_rem_url = html_lib.escape(remains_url)
    safe_sel_url = html_lib.escape(BJTU_SELECT_URL)

    html_body = f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:20px;background:#0b0f17;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;color:#e6edf7;">
  <div style="max-width:560px;margin:0 auto;background:#121826;border:1px solid #10b981;border-radius:12px;overflow:hidden;">
    <div style="background:linear-gradient(90deg,#059669,#10b981);padding:16px 20px;color:#052e1c;font-weight:700;font-size:18px;">
      {safe_title}
    </div>
    <div style="padding:20px;">
      <div style="font-size:16px;font-weight:700;color:#34d399;margin-bottom:10px;">
        {safe_sub}
      </div>
      <div style="font-size:14px;color:#cbd5e1;line-height:1.6;margin-bottom:20px;">
        {safe_body}
      </div>
      <div style="display:flex;gap:12px;flex-wrap:wrap;">
        <a href="{safe_sel_url}" style="display:inline-block;padding:11px 18px;background:#10b981;color:#052e1c;text-decoration:none;border-radius:8px;font-weight:700;font-size:14px;">
          🚀 直达 BJTU 网上选课
        </a>
        <a href="{safe_rem_url}" style="display:inline-block;padding:11px 18px;background:#1e293b;color:#93c5fd;text-decoration:none;border-radius:8px;font-weight:600;font-size:14px;border:1px solid #334155;">
          查看该课程余量页
        </a>
      </div>
    </div>
    <div style="padding:10px 20px;background:#0f1420;color:#64748b;font-size:12px;">
      由 BJTU 选课战役本地监控台第一时间自动发送
    </div>
  </div>
</body>
</html>"""

    msg.attach(MIMEText(plain_text, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))
    return msg


def _send_email_sync(
    cfg: NotificationSettings,
    title: str,
    subtitle: str,
    body: str,
    remains_url: str,
) -> None:
    host = cfg.smtp_host.strip()
    sender = cfg.smtp_user.strip()
    if sender and "@" not in sender and "qq.com" in host.lower():
        sender = f"{sender}@qq.com"
    password = cfg.smtp_password.strip()
    raw_to = cfg.email_to.strip() or sender
    recipients = [addr.strip() for addr in raw_to.replace(";", ",").split(",") if addr.strip()]

    if not host or not sender or not password or not recipients:
        raise ValueError("请完整填写 SMTP 服务器、发件邮箱和授权码。")

    msg = _build_email_message(sender, recipients, title, subtitle, body, remains_url)

    if cfg.smtp_use_ssl:
        with smtplib.SMTP_SSL(host, cfg.smtp_port, timeout=15) as server:
            server.login(sender, password)
            server.sendmail(sender, recipients, msg.as_string())
    else:
        with smtplib.SMTP(host, cfg.smtp_port, timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(sender, password)
            server.sendmail(sender, recipients, msg.as_string())


async def send_email_notification(
    cfg: NotificationSettings,
    title: str,
    subtitle: str,
    body: str,
    remains_url: str,
) -> bool:
    await asyncio.to_thread(_send_email_sync, cfg, title, subtitle, body, remains_url)
    return True


class NotificationDispatcher:
    async def dispatch(
        self,
        cfg: NotificationSettings,
        title: str,
        subtitle: str,
        body: str,
        remains_url: str,
        allow_auto_open: bool = True,
        open_url_override: str = "",
    ) -> list[str]:
        target_url = (
            open_url_override
            if open_url_override
            else (BJTU_SELECT_URL if cfg.auto_open_target == "select" else remains_url)
        )

        tasks: list[tuple[str, asyncio.Future | asyncio.Task]] = []

        if cfg.macos_popup:
            tasks.append(
                (
                    "macOS弹窗",
                    asyncio.create_task(
                        _send_macos_popup(title, subtitle, body, cfg.macos_sound_name)
                    ),
                )
            )
        if cfg.macos_sound:
            tasks.append(
                (
                    "警报提示音",
                    asyncio.create_task(_play_macos_sound(cfg.macos_sound_name, repeats=2)),
                )
            )
        if allow_auto_open and cfg.auto_open_browser and target_url:
            tasks.append(
                ("自动打开浏览器", asyncio.create_task(_open_browser_url(target_url)))
            )
        if cfg.bark_url.strip():
            tasks.append(
                (
                    "Bark手机推送",
                    asyncio.create_task(
                        _send_bark(cfg.bark_url, title, f"{subtitle} | {body}", target_url, cfg.bark_call)
                    ),
                )
            )
        if cfg.serverchan_key.strip():
            tasks.append(
                (
                    "Server酱微信推送",
                    asyncio.create_task(
                        _send_serverchan(
                            cfg.serverchan_key,
                            title,
                            f"**{subtitle}**\n\n{body}\n\n[直达选课页面]({target_url})",
                        )
                    ),
                )
            )
        if cfg.webhook_url.strip():
            tasks.append(
                (
                    "Webhook推送",
                    asyncio.create_task(
                        _send_webhook(
                            cfg.webhook_url,
                            cfg.webhook_type,
                            title,
                            f"{subtitle}\n{body}",
                            target_url,
                        )
                    ),
                )
            )
        if cfg.email_enabled and cfg.smtp_user.strip() and cfg.smtp_password.strip():
            tasks.append(
                (
                    "邮件通知",
                    asyncio.create_task(
                        send_email_notification(
                            cfg,
                            title,
                            subtitle,
                            body,
                            remains_url or target_url,
                        )
                    ),
                )
            )

        sent: list[str] = []
        if not tasks:
            return sent

        results = await asyncio.gather(*(t for _, t in tasks), return_exceptions=True)
        for (channel_name, _), res in zip(tasks, results):
            if res is True:
                sent.append(channel_name)
        return sent
