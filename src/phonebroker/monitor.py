"""Phone health monitoring and Telegram alerts.

Monitors phone connection state and USB mode:
- Alert if phone is not in 'device' state for longer than 60s.
- Alert if usb_mode != 'ufp'.
- Alert upon recovery back to healthy state.
- Strictly avoids duplicate alerts during steady state.
- Never logs or exposes Telegram secrets.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

from phonebroker.config import load_config

logger = logging.getLogger("phonebroker.monitor")

ENV_FILE = Path("/etc/phonebroker/env")


def get_telegram_config() -> dict[str, str]:
    """Load Telegram credentials from environment or /etc/phonebroker/env.

    Keys:
        TELEGRAM_BOT_TOKEN
        TELEGRAM_CHAT_ID
        TELEGRAM_THREAD_ID (optional)
    """
    config: dict[str, str] = {}

    # 1. Read /etc/phonebroker/env if available
    if ENV_FILE.exists():
        try:
            with open(ENV_FILE, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "=" in line:
                        k, v = line.split("=", 1)
                        k = k.strip()
                        v = v.strip().strip("'\"")
                        if k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_THREAD_ID"):
                            config[k] = v
        except Exception as e:
            logger.warning("Could not read %s: %s", ENV_FILE, e)

    # 2. os.environ overrides
    for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_THREAD_ID"):
        val = os.environ.get(k)
        if val is not None:
            config[k] = val

    return config


def _sanitize(text: str, token: str | None) -> str:
    """Mask Telegram bot token from URLs or exception strings."""
    if token and token in text:
        text = text.replace(token, "[REDACTED]")
    return re.sub(r"/bot[^/]+/", "/bot[REDACTED]/", text)


def _send_telegram_http(url: str, payload: dict[str, object]) -> bool:
    """Synchronous HTTP POST to Telegram Bot API."""
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10.0) as resp:
        return resp.status == 200


async def send_telegram_notification(text: str) -> bool:
    """Send alert text to configured Telegram chat/channel without raising.

    Returns:
        True if sent successfully, False otherwise.
    """
    cfg = get_telegram_config()
    token = cfg.get("TELEGRAM_BOT_TOKEN")
    chat_id = cfg.get("TELEGRAM_CHAT_ID")
    thread_id = cfg.get("TELEGRAM_THREAD_ID")

    if not token or not chat_id:
        logger.warning("Telegram notification skipped: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not configured")
        return False

    url = f"{load_config().telegram.api_base_url}/bot{token}/sendMessage"
    payload: dict[str, object] = {
        "chat_id": chat_id,
        "text": text,
    }

    if thread_id and thread_id.strip():
        try:
            payload["message_thread_id"] = int(thread_id.strip())
        except ValueError:
            logger.warning("Invalid TELEGRAM_THREAD_ID format, omitting message_thread_id")

    try:
        ok = await asyncio.to_thread(_send_telegram_http, url, payload)
        if ok:
            logger.info("Telegram notification sent successfully")
            return True
        else:
            logger.error("Telegram notification returned non-200 status")
            return False
    except Exception as exc:
        sanitized_msg = _sanitize(str(exc), token)
        logger.error("Error sending Telegram notification: %s", sanitized_msg)
        return False


class PhoneMonitor:
    """Tracks phone availability and USB mode state transitions."""

    def __init__(self, offline_threshold_s: float = 60.0):
        self.offline_threshold_s = offline_threshold_s
        self.offline_start_time: float | None = None
        self.is_degraded: bool = False
        self.last_alert_type: str | None = None

    def update(self, phone_state: str, usb_mode: str | None, now: float) -> str | None:
        """Evaluate current state and return notification text on state transition.

        Args:
            phone_state: 'device', 'offline', etc.
            usb_mode: 'ufp', 'debug_acc', etc. (or None if offline)
            now: Current timestamp (e.g. time.monotonic())

        Returns:
            Alert/recovery message string on transition, or None if no transition.
        """
        # Condition 1: Phone is not in 'device' state
        if phone_state != "device":
            if self.offline_start_time is None:
                self.offline_start_time = now

            duration = now - self.offline_start_time
            if duration >= self.offline_threshold_s:
                if not self.is_degraded or self.last_alert_type != "offline":
                    self.is_degraded = True
                    self.last_alert_type = "offline"
                    return (
                        f"🚨 PhoneBroker Alert: Phone is offline for >{int(self.offline_threshold_s)}s "
                        f"(state: {phone_state})"
                    )
            return None

        # Phone is in 'device' state
        self.offline_start_time = None

        # Condition 2: usb_mode is not 'ufp'
        if usb_mode != "ufp":
            alert_type = f"usb_mode:{usb_mode}"
            if not self.is_degraded or self.last_alert_type != alert_type:
                self.is_degraded = True
                self.last_alert_type = alert_type
                return (
                    f"🚨 PhoneBroker Alert: Phone USB mode degraded "
                    f"(usb_mode: {usb_mode}, expected: ufp)"
                )
            return None

        # Condition 3: Healthy ('device' + 'ufp')
        if self.is_degraded:
            self.is_degraded = False
            self.last_alert_type = None
            return "✅ PhoneBroker: Phone connection restored (state: device, usb_mode: ufp)"

        return None
