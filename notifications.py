"""
Cityscope Accounts — WhatsApp Notification Helper (Green-API)
Sends non-blocking background WhatsApp alerts when employees apply for leave.
"""

import json
import threading
import urllib.request
import urllib.error
import config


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


def notify_leave_applied(employee_name: str, leave_date_str: str, reason: str, status: str, applied_at: str) -> None:
    """Send a WhatsApp notification to configured admin/D Mistry numbers when an employee applies for leave."""
    if not all([config.GREEN_API_URL, config.GREEN_API_ID_INSTANCE, config.GREEN_API_TOKEN, config.WHATSAPP_NOTIFY_NUMBERS]):
        return

    status_label = "✅ Auto-Approved" if status == "APPROVED" else "❌ Rejected (Late Request)"
    reason_text = reason if reason else "Not specified"

    message = (
        "📋 *New Leave Application — CityScope*\n\n"
        f"👤 *Employee:* {employee_name}\n"
        f"📅 *Leave Date:* {leave_date_str}\n"
        f"📝 *Reason:* {reason_text}\n"
        f"⚡ *Status:* {status_label}\n"
        f"🕒 *Applied At:* {applied_at}"
    )

    raw_numbers = [n.strip() for n in config.WHATSAPP_NOTIFY_NUMBERS.split(',') if n.strip()]
    for number in raw_numbers:
        chat_id = _format_chat_id(number)
        thread = threading.Thread(
            target=_send_green_api_message,
            args=(chat_id, message),
            daemon=True,
        )
        thread.start()
