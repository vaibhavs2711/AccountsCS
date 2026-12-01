"""
Cityscope Accounts — WhatsApp Notification Helper (Green-API)
Sends non-blocking background WhatsApp alerts when employees apply for leave.
"""

import json
import threading
import time as time_mod
import urllib.request
import urllib.error
from datetime import datetime, time as dt_time
from pathlib import Path
import config
import models


def _format_chat_id(number: str) -> str:
    """Normalize a phone number or group ID into Green-API chatId format."""
    cleaned = number.strip()
    if cleaned.endswith('@c.us') or cleaned.endswith('@g.us'):
        return cleaned
    digits = ''.join(ch for ch in cleaned if ch.isdigit())
    return f"{digits}@c.us"


def _send_green_api_message(chat_id: str, message: str) -> None:
    """Send a single WhatsApp message via Green-API (runs in background thread)."""
    api_url = config.GREEN_API_URL.rstrip('/')
    id_instance = config.GREEN_API_ID_INSTANCE
    api_token = config.GREEN_API_TOKEN

    if not all([api_url, id_instance, api_token, chat_id]):
        return

    url = f"{api_url}/waInstance{id_instance}/sendMessage/{api_token}"
    payload = json.dumps({
        "chatId": chat_id,
        "message": message,
    }).encode('utf-8')

    req = urllib.request.Request(
        url,
        data=payload,
        headers={'Content-Type': 'application/json'},
        method='POST',
    )

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status not in (200, 201):
                print(f"[WhatsApp] Unexpected status {resp.status} for {chat_id}")
    except urllib.error.HTTPError as e:
        print(f"[WhatsApp] HTTP error {e.code} sending to {chat_id}: {e.read().decode('utf-8', errors='ignore')}")
    except Exception as e:
        print(f"[WhatsApp] Failed to send message to {chat_id}: {e}")


def _broadcast_message(message: str) -> None:
    """Send a WhatsApp message to all configured notification numbers in background threads."""
    if not all([config.GREEN_API_URL, config.GREEN_API_ID_INSTANCE, config.GREEN_API_TOKEN, config.WHATSAPP_NOTIFY_NUMBERS]):
        return

    raw_numbers = [n.strip() for n in config.WHATSAPP_NOTIFY_NUMBERS.split(',') if n.strip()]
    for number in raw_numbers:
        chat_id = _format_chat_id(number)
        thread = threading.Thread(
            target=_send_green_api_message,
            args=(chat_id, message),
            daemon=True,
        )
        thread.start()


def notify_leave_applied(employee_name: str, leave_date_str: str, reason: str, status: str, applied_at: str) -> None:
    """Send a WhatsApp notification to configured admin/D Mistry numbers when an employee applies for leave."""
    if not all([config.GREEN_API_URL, config.GREEN_API_ID_INSTANCE, config.GREEN_API_TOKEN, config.WHATSAPP_NOTIFY_NUMBERS]):
        return

    status_map = {
        "APPROVED": "✅ Approved",
        "PENDING": "⏳ Pending Admin Approval",
        "REJECTED": "❌ Rejected (Late Request)",
    }
    status_label = status_map.get(status, status)
    reason_text = reason if reason else "Not specified"

    message = (
        "📋 *New Leave Application — CityScope*\n\n"
        f"👤 *Employee:* {employee_name}\n"
        f"📅 *Leave Date:* {leave_date_str}\n"
        f"📝 *Reason:* {reason_text}\n"
        f"⚡ *Status:* {status_label}\n"
        f"🕒 *Applied At:* {applied_at}"
    )

    _broadcast_message(message)


def notify_daily_leaves(target_date_str: str, leaves: list) -> None:
    """Send a morning WhatsApp summary listing all employees on approved leave today."""
    if not leaves:
        return

    lines = [
        "☀️ *Today's Leave Summary — CityScope*",
        f"📅 *Date:* {target_date_str}",
        "",
        f"Employees on leave today ({len(leaves)}):",
    ]
    for idx, lr in enumerate(leaves, start=1):
        emp_name = lr.get('employee_name', 'Unknown')
        reason = (lr.get('reason') or '').strip() or 'Not specified'
        lines.append(f"{idx}. *{emp_name}* — {reason}")

    _broadcast_message("\n".join(lines))


_STATE_FILE = Path(__file__).resolve().parent / '.last_daily_leave_notify.txt'


def _parse_notify_time() -> dt_time:
    """Parse DAILY_LEAVE_NOTIFY_TIME (HH:MM) with 09:30 fallback."""
    raw = (config.DAILY_LEAVE_NOTIFY_TIME or '09:30').strip()
    try:
        hour, minute = raw.split(':', 1)
        return dt_time(int(hour), int(minute))
    except Exception:
        return dt_time(9, 30)


def _daily_leave_loop() -> None:
    """Background loop that sends the daily leave summary once per day after the configured time."""
    target_time = _parse_notify_time()
    while True:
        try:
            now = datetime.now()
            today_iso = now.strftime('%Y-%m-%d')
            if now.time() >= target_time:
                last_sent = _STATE_FILE.read_text(encoding='utf-8').strip() if _STATE_FILE.is_file() else ''
                if last_sent != today_iso:
                    leaves = models.get_approved_leaves_for_date(today_iso)
                    _STATE_FILE.write_text(today_iso, encoding='utf-8')
                    if leaves:
                        today_fmt = now.strftime('%A, %d %b %Y')
                        notify_daily_leaves(today_fmt, leaves)
        except Exception as e:
            print(f"[WhatsApp Daily Leave] Scheduler error: {e}")
        time_mod.sleep(60)


def start_daily_leave_scheduler() -> None:
    """Start the daemon thread for daily leave-day WhatsApp reminders."""
    thread = threading.Thread(target=_daily_leave_loop, daemon=True)
    thread.start()
