"""Tests for phone health monitoring, USB mode, and Telegram state transition alerts.

Requirements:
- Track phone state and usb_mode transitions:
    * device -> offline (>60s) triggers degraded alert
    * offline -> device triggers recovery alert
    * ufp -> debug_acc triggers degraded alert
- No repeated alerts while remaining in the same degraded state.
- Telegram notification with bot token, chat_id, and optional thread_id.
- HTTP errors in Telegram send do not raise/crash the caller.
- GET /health includes usb_mode and degraded flag with reason.
"""

from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from phonebroker.adb import parse_usb_mode
from phonebroker.health import get_health
from phonebroker.monitor import (
    PhoneMonitor,
    send_telegram_notification,
)


def test_transition_device_to_offline():
    """device -> offline for >60s triggers degraded alert once without repeats."""
    monitor = PhoneMonitor(offline_threshold_s=60.0)

    # Initially healthy
    alert = monitor.update(phone_state="device", usb_mode="ufp", now=1000.0)
    assert alert is None
    assert not monitor.is_degraded

    # Disconnects at t=1000.0
    alert = monitor.update(phone_state="offline", usb_mode=None, now=1000.0)
    assert alert is None
    assert not monitor.is_degraded

    # At t=1030.0 (<60s): no alert yet
    alert = monitor.update(phone_state="offline", usb_mode=None, now=1030.0)
    assert alert is None
    assert not monitor.is_degraded

    # At t=1061.0 (>60s): degraded alert triggered
    alert = monitor.update(phone_state="offline", usb_mode=None, now=1061.0)
    assert alert is not None
    assert "offline" in alert.lower()
    assert monitor.is_degraded

    # At t=1100.0 (still offline): no repeat alert
    alert = monitor.update(phone_state="offline", usb_mode=None, now=1100.0)
    assert alert is None
    assert monitor.is_degraded


def test_transition_offline_to_device():
    """offline -> device triggers recovery alert once."""
    monitor = PhoneMonitor(offline_threshold_s=60.0)

    # Start in degraded offline state
    monitor.update(phone_state="offline", usb_mode=None, now=1000.0)
    alert = monitor.update(phone_state="offline", usb_mode=None, now=1065.0)
    assert alert is not None
    assert monitor.is_degraded

    # Recovery: becomes device with ufp
    recovery_alert = monitor.update(phone_state="device", usb_mode="ufp", now=1100.0)
    assert recovery_alert is not None
    assert "restored" in recovery_alert.lower() or "recovered" in recovery_alert.lower()
    assert not monitor.is_degraded

    # Following healthy checks: no repeat alert
    alert = monitor.update(phone_state="device", usb_mode="ufp", now=1110.0)
    assert alert is None
    assert not monitor.is_degraded


def test_transition_ufp_to_debug_acc():
    """ufp -> debug_acc triggers degraded alert immediately without repeats."""
    monitor = PhoneMonitor(offline_threshold_s=60.0)

    # Healthy state
    alert = monitor.update(phone_state="device", usb_mode="ufp", now=1000.0)
    assert alert is None
    assert not monitor.is_degraded

    # Non-ufp mode (debug_acc) detected while phone is in device state
    alert = monitor.update(phone_state="device", usb_mode="debug_acc", now=1002.0)
    assert alert is not None
    assert "debug_acc" in alert
    assert monitor.is_degraded

    # Still debug_acc: no repeat alert
    alert = monitor.update(phone_state="device", usb_mode="debug_acc", now=1010.0)
    assert alert is None
    assert monitor.is_degraded

    # Recovers back to ufp
    recovery = monitor.update(phone_state="device", usb_mode="ufp", now=1020.0)
    assert recovery is not None
    assert not monitor.is_degraded


@pytest.mark.asyncio
async def test_send_telegram_notification_success():
    """Test Telegram notification payload with chat_id and message text."""
    with patch("phonebroker.monitor._send_telegram_http", return_value=True) as mock_send:
        env_mock = {
            "TELEGRAM_BOT_TOKEN": "secret_token",
            "TELEGRAM_CHAT_ID": "-100123456789",
            "TELEGRAM_THREAD_ID": "",
        }
        with patch("phonebroker.monitor.get_telegram_config", return_value=env_mock):
            success = await send_telegram_notification("Test Alert Message")
            assert success is True

            mock_send.assert_called_once()
            call_url = mock_send.call_args[0][0]
            call_json = mock_send.call_args[0][1]
            assert "secret_token" in call_url
            assert call_json["chat_id"] == "-100123456789"
            assert call_json["text"] == "Test Alert Message"
            assert "message_thread_id" not in call_json


@pytest.mark.asyncio
async def test_send_telegram_notification_with_thread_id():
    """Test message_thread_id is included when TELEGRAM_THREAD_ID is specified."""
    with patch("phonebroker.monitor._send_telegram_http", return_value=True) as mock_send:
        env_mock = {
            "TELEGRAM_BOT_TOKEN": "secret_token",
            "TELEGRAM_CHAT_ID": "-100123456789",
            "TELEGRAM_THREAD_ID": "42",
        }
        with patch("phonebroker.monitor.get_telegram_config", return_value=env_mock):
            success = await send_telegram_notification("Test Topic Message")
            assert success is True

            call_json = mock_send.call_args[0][1]
            assert call_json["message_thread_id"] == 42


@pytest.mark.asyncio
async def test_send_telegram_notification_error_does_not_raise():
    """Test that Telegram HTTP failure logs and returns False instead of raising."""
    with patch("phonebroker.monitor._send_telegram_http", side_effect=Exception("Connection timed out")):
        env_mock = {
            "TELEGRAM_BOT_TOKEN": "secret_token",
            "TELEGRAM_CHAT_ID": "-100123456789",
        }
        with patch("phonebroker.monitor.get_telegram_config", return_value=env_mock):
            # Must not raise
            success = await send_telegram_notification("Test Failing Message")
            assert success is False


def test_parse_usb_mode():
    """Test dumpsys usb parsing for port_manager status current_mode."""
    sample_ufp = """
USB Port List:
  /sys/class/typec/port0:
    port:
      id: 1
    status:
      connected: true
      current_mode: ufp
      current_power_role: sink
      current_data_role: device
"""
    assert parse_usb_mode(sample_ufp) == "ufp"

    sample_ufp_equals = """
  port_manager={
    usb_ports={
      port={
        id=port0
      }
      status={
        connected=true
        current_mode=ufp
        power_role=sink
      }
    }
  }
"""
    assert parse_usb_mode(sample_ufp_equals) == "ufp"

    sample_debug = """
USB Port List:
  /sys/class/typec/port0:
    status:
      connected: true
      current_mode: debug_acc
"""
    assert parse_usb_mode(sample_debug) == "debug_acc"
    assert parse_usb_mode("random output without mode") is None


def test_health_with_usb_mode_and_degraded():
    """GET /health includes usb_mode and degraded flag with reason."""
    with patch("phonebroker.health.adb.get_phone_state", return_value="device"), \
         patch("phonebroker.health.adb.get_usb_mode", return_value="ufp"):
        h = get_health()
        assert h["usb_mode"] == "ufp"
        assert h["degraded"] is False

    with patch("phonebroker.health.adb.get_phone_state", return_value="device"), \
         patch("phonebroker.health.adb.get_usb_mode", return_value="debug_acc"):
        h = get_health()
        assert h["usb_mode"] == "debug_acc"
        assert h["degraded"] is True
        assert "debug_acc" in h["degraded_reason"]

    with patch("phonebroker.health.adb.get_phone_state", return_value="offline"), \
         patch("phonebroker.health.adb.get_usb_mode", return_value=None):
        h = get_health()
        assert h["usb_mode"] is None
        assert h["degraded"] is True
