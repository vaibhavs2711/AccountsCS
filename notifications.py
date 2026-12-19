"""
Cityscope Accounts — WhatsApp Notification Helper (Local WPPConnect Service)
Sends non-blocking background WhatsApp alerts and processes YES/NO leave replies.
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


def _digits_only(number: str) -> str:
    """Extract digits from a phone number or chat ID."""
    return ''.join(ch for ch in str(number or '') if ch.isdigit())


def _format_chat_id(number: str) -> str:
    """Normalize a phone number or group ID into WhatsApp chatId format."""
    cleaned = number.strip()
    if cleaned.endswith('@c.us') or cleaned.endswith('@g.us'):
        return cleaned
    return f"{_digits_only(cleaned)}@c.us"


def _send_wppconnect_message(chat_id: str, message: str) -> None:
    """Send a single WhatsApp message via the local WPPConnect service."""
    base_url = (config.WPPCONNECT_URL or '').rstrip('/')
    if not all([base_url, chat_id, message]):
        return

    url = f"{base_url}/send"
    payload = json.dumps({
        "to": chat_id,
        "message": message,
    }).encode('utf-8')

    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            'Content-Type': 'application/json',
            'X-WPP-Secret': config.WPPCONNECT_SECRET,
        },
        method='POST',
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status not in (200, 201):
                print(f"[WhatsApp] Unexpected status {resp.status} for {chat_id}")
    except urllib.error.HTTPError as e:
        print(f"[WhatsApp] HTTP error {e.code} sending to {chat_id}: {e.read().decode('utf-8', errors='ignore')}")
    except Exception as e:
        print(f"[WhatsApp] Failed to send message to {chat_id}: {e}")


def _broadcast_message(message: str) -> None:
    """Send a WhatsApp message to all configured notification numbers in background threads."""
    if not all([config.WPPCONNECT_URL, config.WHATSAPP_NOTIFY_NUMBERS]):
        return

    raw_numbers = [n.strip() for n in config.WHATSAPP_NOTIFY_NUMBERS.split(',') if n.strip()]
    for number in raw_numbers:
        chat_id = _format_chat_id(number)
        thread = threading.Thread(
            target=_send_wppconnect_message,
            args=(chat_id, message),
            daemon=True,
        )
        thread.start()


def notify_leave_applied(employee_name: str, leave_date_str: str, reason: str, status: str, applied_at: str, leave_id: int = None) -> None:
    """Send a WhatsApp notification to configured admin/D Mistry numbers when an employee applies for leave."""
    if not all([config.WPPCONNECT_URL, config.WHATSAPP_NOTIFY_NUMBERS]):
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


_REPLY_PATTERN = re.compile(
    r'^(yes|y|ok|okay|approve|approved|no|n|reject|rejected)(?:[\s,:#-]*(\d+))?[!.\s]*$',
    re.IGNORECASE,
)


def _authorized_digits() -> set:
    """Return set of authorized phone numbers (last 10 digits) from WHATSAPP_NOTIFY_NUMBERS."""
    if not config.WHATSAPP_NOTIFY_NUMBERS:
        return set()
    result = set()
    for n in config.WHATSAPP_NOTIFY_NUMBERS.split(','):
        d = _digits_only(n)
        if d:
            result.add(d[-10:] if len(d) >= 10 else d)
    return result


def _parse_reply_command(text: str):
    """Parse a WhatsApp reply into (action, leave_id_or_None). action is 'APPROVE' or 'REJECT'."""
    if not text:
        return None, None
    match = _REPLY_PATTERN.match(text.strip())
    if not match:
        return None, None
    word = match.group(1).lower()
    leave_id = int(match.group(2)) if match.group(2) else None
    action = 'APPROVE' if word in ('yes', 'y', 'ok', 'okay', 'approve', 'approved') else 'REJECT'
    return action, leave_id


def process_whatsapp_reply(sender_chat_id: str, text: str):
    """Validate sender & command, approve/reject leave, and return confirmation reply text or None."""
    sender_digits = _digits_only(str(sender_chat_id or '').split('@')[0])
    sender_key = sender_digits[-10:] if len(sender_digits) >= 10 else sender_digits
    if sender_key not in _authorized_digits():
        print(f"[WhatsApp Reply] Unauthorized sender ignored: {sender_chat_id}")
        return None

    action, leave_id = _parse_reply_command(text)
    if not action:
        return None

    leave = models.get_leave_request_by_id(leave_id) if leave_id else models.get_latest_pending_leave_request()
    if not leave:
        return "ℹ️ No pending leave requests found."

    if leave['status'] != 'PENDING':
        return f"ℹ️ Leave #{leave['id']} for *{leave['employee_name']}* is already *{leave['status']}*."

    date_fmt = leave['date_of_leave'].strftime('%A, %d %b %Y') if hasattr(leave['date_of_leave'], 'strftime') else str(leave['date_of_leave'])
    if action == 'APPROVE':
        models.approve_leave(leave['id'])
        return f"✅ Leave #{leave['id']} for *{leave['employee_name']}* ({date_fmt}) has been *APPROVED*."

    models.reject_leave(leave['id'])
    return f"❌ Leave #{leave['id']} for *{leave['employee_name']}* ({date_fmt}) has been *REJECTED*."
