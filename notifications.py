"""
Cityscope Accounts — WhatsApp Notification Helper (Green-API)
Sends non-blocking background WhatsApp alerts when employees apply for leave.
"""

import json
import re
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


def notify_leave_applied(employee_name: str, leave_date_str: str, reason: str, status: str, applied_at: str, leave_id: int = None) -> None:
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

    id_line = f"🆔 *Request ID:* #{leave_id}\n" if leave_id else ""
    reply_hint = ""
    if status == "PENDING":
        id_example = f" {leave_id}" if leave_id else ""
        reply_hint = (
            "\n\n👉 Reply *YES* to Approve or *NO* to Reject"
            f"\n_(Or reply *YES{id_example}* / *NO{id_example}* for this specific request)_"
        )

    message = (
        "📋 *New Leave Application — CityScope*\n"
        f"{id_line}\n"
        f"👤 *Employee:* {employee_name}\n"
        f"📅 *Leave Date:* {leave_date_str}\n"
        f"📝 *Reason:* {reason_text}\n"
        f"⚡ *Status:* {status_label}\n"
        f"🕒 *Applied At:* {applied_at}"
        f"{reply_hint}"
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


_REPLY_PATTERN = re.compile(r'^(yes|y|approve|approved|no|n|reject|rejected)(?:\s+#?(\d+))?$', re.IGNORECASE)


def _authorized_chat_ids() -> set:
    """Return set of authorized Green-API chatIds from WHATSAPP_NOTIFY_NUMBERS."""
    if not config.WHATSAPP_NOTIFY_NUMBERS:
        return set()
    return {_format_chat_id(n) for n in config.WHATSAPP_NOTIFY_NUMBERS.split(',') if n.strip()}


def _parse_reply_command(text: str):
    """Parse a WhatsApp reply into (action, leave_id_or_None). action is 'APPROVE' or 'REJECT'."""
    if not text:
        return None, None
    match = _REPLY_PATTERN.match(text.strip())
    if not match:
        return None, None
    word = match.group(1).lower()
    leave_id = int(match.group(2)) if match.group(2) else None
    action = 'APPROVE' if word in ('yes', 'y', 'approve', 'approved') else 'REJECT'
    return action, leave_id


def _extract_reply_text(body: dict) -> str:
    """Extract text content from Green-API incoming text or quoted reply message."""
    msg_data = body.get('messageData') or {}
    msg_type = msg_data.get('typeMessage')
    if msg_type == 'textMessage':
        return (msg_data.get('textMessageData') or {}).get('textMessage', '')
    if msg_type == 'extendedTextMessage':
        return (msg_data.get('extendedTextMessageData') or {}).get('text', '')
    return ''


def _handle_incoming_whatsapp(body: dict) -> None:
    """Process an incoming WhatsApp message from Green-API and approve/reject leave if authorized."""
    if body.get('typeWebhook') != 'incomingMessageReceived':
        return

    sender_chat_id = (body.get('senderData') or {}).get('chatId', '')
    if sender_chat_id not in _authorized_chat_ids():
        return

    text = _extract_reply_text(body)
    action, leave_id = _parse_reply_command(text)
    if not action:
        return

    leave = models.get_leave_request_by_id(leave_id) if leave_id else models.get_latest_pending_leave_request()
    if not leave:
        _send_green_api_message(sender_chat_id, "ℹ️ No pending leave requests found.")
        return

    if leave['status'] != 'PENDING':
        _send_green_api_message(
            sender_chat_id,
            f"ℹ️ Leave #{leave['id']} for *{leave['employee_name']}* is already *{leave['status']}*."
        )
        return

    date_fmt = leave['date_of_leave'].strftime('%A, %d %b %Y') if hasattr(leave['date_of_leave'], 'strftime') else str(leave['date_of_leave'])
    if action == 'APPROVE':
        models.approve_leave(leave['id'])
        reply_msg = f"✅ Leave #{leave['id']} for *{leave['employee_name']}* ({date_fmt}) has been *APPROVED*."
    else:
        models.reject_leave(leave['id'])
        reply_msg = f"❌ Leave #{leave['id']} for *{leave['employee_name']}* ({date_fmt}) has been *REJECTED*."

    _send_green_api_message(sender_chat_id, reply_msg)


def _whatsapp_reply_loop() -> None:
    """Poll Green-API receiveNotification endpoint for YES/NO replies from Admin or D Mistry."""
    while True:
        api_url = config.GREEN_API_URL.rstrip('/')
        id_instance = config.GREEN_API_ID_INSTANCE
        api_token = config.GREEN_API_TOKEN

        if not all([api_url, id_instance, api_token, config.WHATSAPP_NOTIFY_NUMBERS]):
            time_mod.sleep(30)
            continue

        receive_url = f"{api_url}/waInstance{id_instance}/receiveNotification/{api_token}?receiveTimeout=5"
        try:
            with urllib.request.urlopen(receive_url, timeout=15) as resp:
                raw = resp.read().decode('utf-8')
            data = json.loads(raw) if raw else None
            if not data:
                time_mod.sleep(3)
                continue

            receipt_id = data.get('receiptId')
            body = data.get('body') or {}
            try:
                _handle_incoming_whatsapp(body)
            finally:
                if receipt_id is not None:
                    del_url = f"{api_url}/waInstance{id_instance}/deleteNotification/{api_token}/{receipt_id}"
                    del_req = urllib.request.Request(del_url, method='DELETE')
                    try:
                        with urllib.request.urlopen(del_req, timeout=10):
                            pass
                    except Exception as del_err:
                        print(f"[WhatsApp Reply] Failed to delete notification {receipt_id}: {del_err}")
        except Exception as e:
            print(f"[WhatsApp Reply] Listener error: {e}")
            time_mod.sleep(10)


def start_whatsapp_reply_listener() -> None:
    """Start the daemon thread that listens for YES/NO WhatsApp replies."""
    thread = threading.Thread(target=_whatsapp_reply_loop, daemon=True)
    thread.start()
