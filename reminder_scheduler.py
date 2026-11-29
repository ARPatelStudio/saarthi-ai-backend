import os
import time
import calendar
import logging
import threading
import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytz
import requests

try:
    from dateutil.rrule import rrulestr
except ImportError:
    rrulestr = None

try:
    import firebase_admin
    from firebase_admin import messaging
except ImportError:
    firebase_admin = None
    messaging = None

logger = logging.getLogger(__name__)

# ==============================================================================
# ⏰🚀 UNIVERSAL AUTONOMOUS TIME-MATRIX REMINDER SCHEDULER (Mark 53.1 — 29 Nov 2026)
# Developed By: ARK PATEL STUDIO & AR PATEL STUDIO (Amit Patel — India)
#
# 🛡️ ZERO-DELETION UPGRADE (100% Backward-Compatible with main.py & reminder_parser.py):
# 1. Full 7-Unit Granular Repeat Engine: SECOND, MINUTE, HOUR, DAY, WEEK (BYDAY),
#    MONTH (month-end safe), and YEAR (leap-year safe) + exact `repeatCount`/`COUNT` limits.
# 2. Fixes `rrulestr` Naive-vs-Aware crash & preserves exact original local clock anchor.
# 3. Adaptive High-Precision Polling (`0.5s` to `10s`) instead of rigid 60s lag.
# 4. Real Multi-Channel Alarm Dispatch: Firebase FCM High-Priority Wakeup Push +
#    n8n / Telegram Webhook + optional WebSocket/local callback.
# 5. Crash-Proof Atomic Claim (`PENDING` -> `PROCESSING`) + Stale-Lock Recovery + Retry Guard.
# ==============================================================================

RRULE_FREQ_TO_UNIT = {
    "SECONDLY": "SECOND",
    "MINUTELY": "MINUTE",
    "HOURLY": "HOUR",
    "DAILY": "DAY",
    "WEEKLY": "WEEK",
    "MONTHLY": "MONTH",
    "YEARLY": "YEAR",
}

WEEKDAY_CODE_TO_INT = {
    "MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6,
}

MAX_DISPATCH_RETRIES = 3
RETRY_BACKOFF_SEC = 30
STALE_PROCESSING_TIMEOUT_SEC = 120
DEFAULT_POLL_MAX_SEC = float(os.getenv("REMINDER_POLL_INTERVAL_SEC", "10"))
MIN_POLL_SEC = 0.5

_scheduler_lock = threading.Lock()
_scheduler_thread: Optional[threading.Thread] = None
_scheduler_stop_event = threading.Event()
_scheduler_metrics: Dict[str, Any] = {
    "running": False,
    "startedAtUtc": None,
    "lastTickUtc": None,
    "totalTriggered": 0,
    "totalRescheduled": 0,
    "totalCompleted": 0,
    "totalErrors": 0,
}


# ==============================================================================
# 📅 TIMEZONE, CALENDAR & RFC 5545 RRULE HELPERS
# ==============================================================================
def _ensure_utc(dt: Any) -> Optional[datetime.datetime]:
    """Safely normalizes datetime / ISO string (naive PyMongo UTC or aware) into aware UTC datetime."""
    if dt is None:
        return None
    if isinstance(dt, str):
        try:
            dt = datetime.datetime.fromisoformat(dt.replace("Z", "+00:00"))
        except Exception:
            return None
    if not isinstance(dt, datetime.datetime):
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def _safe_tz(timezone_str: Optional[str]):
    try:
        return pytz.timezone(timezone_str or "Asia/Kolkata")
    except Exception:
        return pytz.timezone("Asia/Kolkata")


def _safe_localize(tz, naive_dt: datetime.datetime) -> datetime.datetime:
    """Safely localizes naive local wall-clock time without DST Ambiguous/NonExistent crashes."""
    try:
        return tz.localize(naive_dt, is_dst=None)
    except pytz.AmbiguousTimeError:
        return tz.localize(naive_dt, is_dst=False)
    except pytz.NonExistentTimeError:
        shifted = naive_dt + datetime.timedelta(hours=1)
        return tz.localize(shifted, is_dst=True)
    except Exception:
        return tz.localize(naive_dt)


def _add_months_naive(dt: datetime.datetime, months: int) -> datetime.datetime:
    total = (dt.year * 12 + (dt.month - 1)) + months
    year, zero_m = divmod(total, 12)
    month = zero_m + 1
    max_day = calendar.monthrange(year, month)[1]
    return dt.replace(year=year, month=month, day=min(dt.day, max_day))


def _add_years_naive(dt: datetime.datetime, years: int) -> datetime.datetime:
    year = dt.year + years
    max_day = calendar.monthrange(year, dt.month)[1]
    return dt.replace(year=year, day=min(dt.day, max_day))


def _parse_rrule_parts(rrule_str: Optional[str]) -> Tuple[str, int, List[str], Optional[int], Optional[int], Optional[int]]:
    """Extracts (unit, interval, byday_list, bymonthday, bymonth, count) from an RFC 5545 RRULE string."""
    if not rrule_str or not isinstance(rrule_str, str):
        return "NONE", 1, [], None, None, None
    unit, interval, days = "NONE", 1, []
    by_month_day, by_month, count = None, None, None
    for token in rrule_str.upper().replace("RRULE:", "").split(";"):
        if "=" not in token:
            continue
        k, v = token.split("=", 1)
        k, v = k.strip(), v.strip()
        if k == "FREQ" and v in RRULE_FREQ_TO_UNIT:
            unit = RRULE_FREQ_TO_UNIT[v]
        elif k == "INTERVAL" and v.isdigit():
            interval = max(1, int(v))
        elif k == "BYDAY":
            days = [d.strip() for d in v.split(",") if d.strip() in WEEKDAY_CODE_TO_INT]
        elif k == "BYMONTHDAY" and v.isdigit():
            d_val = int(v)
            if 1 <= d_val <= 31:
                by_month_day = d_val
        elif k == "BYMONTH" and v.isdigit():
            m_val = int(v)
            if 1 <= m_val <= 12:
                by_month = m_val
        elif k == "COUNT" and v.isdigit():
            count = int(v)
    return unit, interval, days, by_month_day, by_month, count


def _strip_count_from_rrule(rrule_str: str) -> str:
    tokens = [
        t for t in rrule_str.replace("RRULE:", "").replace("rrule:", "").split(";")
        if t.strip() and not t.strip().upper().startswith("COUNT=")
    ]
    return ";".join(tokens)


def _advance_by_unit_fallback(
    anchor_local_naive: datetime.datetime,
    ref_local_naive: datetime.datetime,
    unit: str,
    interval: int,
    repeat_days: List[str],
    by_month_day: Optional[int],
    by_month: Optional[int],
) -> Optional[datetime.datetime]:
    """
    Zero-dependency O(1)/bounded next-occurrence calculator for SECOND, MINUTE, HOUR, DAY, WEEK, MONTH, YEAR.
    Handles container sleep catch-ups instantly without long loops.
    """
    step = max(1, int(interval or 1))
    u = (unit or "NONE").upper()
    if u == "NONE":
        return None

    # Fast O(1) catch-up for fixed-duration units (SECOND, MINUTE, HOUR, DAY)
    fixed_seconds = {
        "SECOND": step,
        "MINUTE": step * 60,
        "HOUR": step * 3600,
        "DAY": step * 86400,
    }.get(u)

    if fixed_seconds is not None:
        if anchor_local_naive > ref_local_naive:
            return anchor_local_naive
        elapsed_sec = (ref_local_naive - anchor_local_naive).total_seconds()
        jumps = int(elapsed_sec // fixed_seconds) + 1
        return anchor_local_naive + datetime.timedelta(seconds=jumps * fixed_seconds)

    if u == "WEEK":
        if repeat_days:
            target_weekdays = sorted({WEEKDAY_CODE_TO_INT[d] for d in repeat_days if d in WEEKDAY_CODE_TO_INT})
            if target_weekdays:
                # Search up to 8*step days forward preserving original wall-clock hour:min:sec
                base_time = anchor_local_naive.time()
                start_date = ref_local_naive.date()
                for offset in range(0, 8 * step + 7):
                    cand_date = start_date + datetime.timedelta(days=offset)
                    if cand_date.weekday() in target_weekdays:
                        cand_dt = datetime.datetime.combine(cand_date, base_time)
                        if cand_dt > ref_local_naive:
                            return cand_dt
        step_sec = step * 7 * 86400
        if anchor_local_naive > ref_local_naive:
            return anchor_local_naive
        jumps = int((ref_local_naive - anchor_local_naive).total_seconds() // step_sec) + 1
        return anchor_local_naive + datetime.timedelta(seconds=jumps * step_sec)

    if u == "MONTH":
        cand = anchor_local_naive
        if by_month_day:
            max_d = calendar.monthrange(cand.year, cand.month)[1]
            cand = cand.replace(day=min(by_month_day, max_d))
        if cand <= ref_local_naive:
            months_diff = (ref_local_naive.year - cand.year) * 12 + (ref_local_naive.month - cand.month)
            jumps = max(1, (months_diff // step)) if months_diff > 0 else 1
            cand = _add_months_naive(cand, jumps * step)
            if by_month_day:
                max_d = calendar.monthrange(cand.year, cand.month)[1]
                cand = cand.replace(day=min(by_month_day, max_d))
            guard = 0
            while cand <= ref_local_naive and guard < 24:
                cand = _add_months_naive(cand, step)
                if by_month_day:
                    max_d = calendar.monthrange(cand.year, cand.month)[1]
                    cand = cand.replace(day=min(by_month_day, max_d))
                guard += 1
        return cand

    if u == "YEAR":
        cand = anchor_local_naive
        if by_month:
            max_d = calendar.monthrange(cand.year, by_month)[1]
            target_d = min(by_month_day or cand.day, max_d)
            cand = cand.replace(month=by_month, day=target_d)
        elif by_month_day:
            max_d = calendar.monthrange(cand.year, cand.month)[1]
            cand = cand.replace(day=min(by_month_day, max_d))

        if cand <= ref_local_naive:
            years_diff = ref_local_naive.year - cand.year
            jumps = max(1, years_diff // step) if years_diff > 0 else 1
            cand = _add_years_naive(cand, jumps * step)
            guard = 0
            while cand <= ref_local_naive and guard < 10:
                cand = _add_years_naive(cand, step)
                guard += 1
        return cand

    return None


def calculate_next_occurrence(
    rrule_str: Optional[str],
    timezone_str: str = "Asia/Kolkata",
    base_utc: Optional[datetime.datetime] = None,
    repeat_unit: str = "NONE",
    repeat_interval: int = 1,
    repeat_days: Optional[List[str]] = None,
    reference_utc: Optional[datetime.datetime] = None,
) -> Optional[datetime.datetime]:
    """
    Calculates the absolute next UTC occurrence strictly after `reference_utc` (default: now),
    preserving local wall-clock time across SECOND, MINUTE, HOUR, DAY, WEEK, MONTH, and YEAR rules.
    100% backward-compatible with legacy `calculate_next_occurrence(rrule_str, timezone_str)` calls.
    """
    tz = _safe_tz(timezone_str)
    ref_utc = _ensure_utc(reference_utc) or datetime.datetime.now(datetime.timezone.utc)
    anchor_utc = _ensure_utc(base_utc) or ref_utc

    ref_local_naive = ref_utc.astimezone(tz).replace(tzinfo=None)
    anchor_local_naive = anchor_utc.astimezone(tz).replace(tzinfo=None)

    parsed_unit, parsed_interval, parsed_days, by_month_day, by_month, _ = _parse_rrule_parts(rrule_str)
    eff_unit = (repeat_unit or "NONE").upper()
    if eff_unit == "NONE":
        eff_unit = parsed_unit
    eff_interval = max(1, int(repeat_interval or parsed_interval or 1))
    eff_days = list(repeat_days) if repeat_days else parsed_days

    # 1. Fast O(1) path for SECOND / MINUTE / HOUR (avoids slow dateutil iteration on long server sleep)
    if eff_unit in ("SECOND", "MINUTE", "HOUR"):
        next_naive = _advance_by_unit_fallback(
            anchor_local_naive, ref_local_naive, eff_unit, eff_interval, eff_days, by_month_day, by_month
        )
        if next_naive is not None:
            return _safe_localize(tz, next_naive).astimezone(datetime.timezone.utc)

    # 2. Primary RFC 5545 `dateutil.rrule` path (with matching naive local dtstart & ref -> zero TypeError)
    if rrule_str and rrulestr is not None:
        try:
            sanitized = _strip_count_from_rrule(rrule_str)
            if sanitized:
                rule = rrulestr(sanitized, dtstart=anchor_local_naive)
                next_naive = rule.after(ref_local_naive, inc=False)
                if next_naive is not None:
                    if next_naive.tzinfo is not None:
                        return next_naive.astimezone(datetime.timezone.utc)
                    return _safe_localize(tz, next_naive).astimezone(datetime.timezone.utc)
        except Exception as e:
            logger.warning(f"⚠️ rrulestr fallback for '{rrule_str}': {e}")

    # 3. Deterministic Zero-Dependency Fallback for all 7 units (SECOND -> YEAR)
    if eff_unit != "NONE":
        try:
            next_naive = _advance_by_unit_fallback(
                anchor_local_naive, ref_local_naive, eff_unit, eff_interval, eff_days, by_month_day, by_month
            )
            if next_naive is not None:
                return _safe_localize(tz, next_naive).astimezone(datetime.timezone.utc)
        except Exception as e:
            logger.error(f"🔴 Fallback next-occurrence calculation failed: {e}")

    return None


def compute_next_occurrence_for_reminder(
    reminder: Dict[str, Any],
    reference_utc: Optional[datetime.datetime] = None,
) -> Optional[datetime.datetime]:
    """Calculates next UTC trigger for a MongoDB reminder doc, enforcing `repeatCount` / `COUNT` cleanly."""
    if not reminder.get("isRecurring"):
        return None

    rrule_str = reminder.get("rrule")
    _, _, _, _, _, rrule_count = _parse_rrule_parts(rrule_str)

    repeat_count = reminder.get("repeatCount")
    if repeat_count is None:
        repeat_count = rrule_count
    try:
        repeat_count = int(repeat_count) if repeat_count is not None and int(repeat_count) > 0 else None
    except Exception:
        repeat_count = None

    # Check if this firing reached the configured repetition limit
    triggered_so_far = int(reminder.get("triggerCount") or 0) + 1
    if repeat_count is not None and triggered_so_far >= repeat_count:
        return None

    repeat_end = _ensure_utc(reminder.get("repeatEndAt"))
    ref_utc = _ensure_utc(reference_utc) or datetime.datetime.now(datetime.timezone.utc)

    next_utc = calculate_next_occurrence(
        rrule_str=rrule_str,
        timezone_str=reminder.get("timezone", "Asia/Kolkata"),
        base_utc=reminder.get("scheduledAt"),
        repeat_unit=str(reminder.get("repeatUnit") or "NONE"),
        repeat_interval=int(reminder.get("repeatInterval") or 1),
        repeat_days=reminder.get("repeatDays") if isinstance(reminder.get("repeatDays"), list) else None,
        reference_utc=ref_utc,
    )

    if next_utc and repeat_end and next_utc > repeat_end:
        return None
    return next_utc


# ==============================================================================
# 🔔 MULTI-CHANNEL ALARM DISPATCHER (FCM PUSH + n8n WEBHOOK + OPTIONAL CALLBACK)
# ==============================================================================
def _dispatch_reminder_alarm(
    reminder: Dict[str, Any],
    on_trigger_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """
    Sends high-priority wakeup notifications so Android & Telegram fire the reminder immediately.
    Never raises unhandled exceptions; returns channel delivery status dict.
    """
    title = str(reminder.get("title") or "Saarthi Reminder")
    reminder_id = str(reminder.get("_id", ""))
    priority = int(reminder.get("priority") or 3)
    repeat_unit = str(reminder.get("repeatUnit") or "NONE")
    repeat_interval = int(reminder.get("repeatInterval") or 1)
    is_recurring = bool(reminder.get("isRecurring", False))
    tz = _safe_tz(reminder.get("timezone", "Asia/Kolkata"))
    now_local_str = datetime.datetime.now(tz).strftime("%Y-%m-%d %I:%M:%S %p %Z")

    delivery = {"fcm": "SKIPPED", "n8n": "SKIPPED", "callback": "SKIPPED", "had_transient_error": False}

    # 1. Firebase Cloud Messaging (High-Priority Wakeup Push to Android)
    fcm_token = str(reminder.get("fcmToken") or os.getenv("FCM_TARGET_TOKEN") or "").strip()
    if fcm_token and firebase_admin is not None and messaging is not None and getattr(firebase_admin, "_apps", None):
        try:
            msg = messaging.Message(
                data={
                    "command": title,
                    "type": "REMINDER_WAKEUP",
                    "action": "SYNC_REMINDERS",
                    "reminder_id": reminder_id,
                    "title": title,
                    "priority": str(priority),
                    "is_recurring": "true" if is_recurring else "false",
                    "repeat_unit": repeat_unit,
                    "repeat_interval": str(repeat_interval),
                    "rrule": str(reminder.get("rrule") or ""),
                    "triggered_at_local": now_local_str,
                },
                notification=messaging.Notification(
                    title="⏰ Saarthi Reminder",
                    body=title,
                ),
                android=messaging.AndroidConfig(
                    priority="high",
                    ttl=datetime.timedelta(minutes=5),
                ),
                token=fcm_token,
            )
            msg_id = messaging.send(msg)
            delivery["fcm"] = f"SENT:{msg_id}"
            logger.info(f"📲 FCM Reminder Wakeup sent for '{title}' (ID: {msg_id})")
        except Exception as e:
            delivery["fcm"] = f"ERROR:{e}"
            delivery["had_transient_error"] = True
            logger.warning(f"⚠️ FCM Reminder Push failed for '{title}': {e}")

    # 2. Render n8n Cloud Automation / Telegram Webhook Dispatch (if configured)
    n8n_url = (os.getenv("N8N_WEBHOOK_URL") or "").strip()
    if n8n_url:
        try:
            resp = requests.post(
                n8n_url,
                json={
                    "workflow": "REMINDER_ALARM",
                    "event": "REMINDER_DUE",
                    "data": {
                        "reminder_id": reminder_id,
                        "user_id": reminder.get("userId", "boss_1"),
                        "title": title,
                        "priority": priority,
                        "is_recurring": is_recurring,
                        "repeat_unit": repeat_unit,
                        "repeat_interval": repeat_interval,
                        "rrule": reminder.get("rrule"),
                        "triggered_at_local": now_local_str,
                    },
                    "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                },
                timeout=8,
            )
            if 200 <= resp.status_code < 300:
                delivery["n8n"] = f"SENT:{resp.status_code}"
            else:
                delivery["n8n"] = f"HTTP_{resp.status_code}"
        except Exception as e:
            delivery["n8n"] = f"ERROR:{e}"
            logger.warning(f"⚠️ n8n Reminder Webhook error for '{title}': {e}")

    # 3. Optional In-Process Callback (e.g., WebSocket broadcast hook)
    if on_trigger_callback is not None:
        try:
            on_trigger_callback(reminder)
            delivery["callback"] = "OK"
        except Exception as e:
            delivery["callback"] = f"ERROR:{e}"
            logger.warning(f"⚠️ Reminder callback error for '{title}': {e}")

    return delivery


# ==============================================================================
# 🔄 AUTONOMOUS ADAPTIVE SCHEDULER ENGINE
# ==============================================================================
def _compute_adaptive_sleep_seconds(reminders_col, now_utc: datetime.datetime, max_sleep: float) -> float:
    """Computes smart sleep duration so SECOND/MINUTE reminders fire on time without busy-looping."""
    try:
        next_doc = reminders_col.find_one(
            {"status": "PENDING"},
            projection={"scheduledAt": 1},
            sort=[("scheduledAt", 1)],
        )
        if not next_doc or not next_doc.get("scheduledAt"):
            return max_sleep
        next_utc = _ensure_utc(next_doc["scheduledAt"])
        if next_utc is None:
            return max_sleep
        delta = (next_utc - now_utc).total_seconds()
        if delta <= MIN_POLL_SEC:
            return MIN_POLL_SEC
        return min(max(delta, MIN_POLL_SEC), max_sleep)
    except Exception:
        return max_sleep


def get_scheduler_status() -> Dict[str, Any]:
    """Returns live telemetry for health checks & diagnostics."""
    return dict(_scheduler_metrics)


def stop_reminder_scheduler():
    """Signals the background scheduler thread to exit gracefully."""
    _scheduler_stop_event.set()
    _scheduler_metrics["running"] = False


def start_reminder_scheduler(
    reminders_col,
    on_trigger_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    poll_max_seconds: float = DEFAULT_POLL_MAX_SEC,
):
    """
    Starts the idempotent background daemon thread that checks MongoDB for due reminders
    with adaptive precision (`0.5s` to `poll_max_seconds`), atomic lock claims, FCM/n8n wakeup,
    and full SECOND/MINUTE/HOUR/DAY/WEEK/MONTH/YEAR recurring rescheduling.
    """
    global _scheduler_thread

    if reminders_col is None:
        logger.warning("⚠️ Reminder Scheduler skipped: reminders_col is None.")
        return None

    with _scheduler_lock:
        if _scheduler_thread is not None and _scheduler_thread.is_alive():
            logger.info("ℹ️ Reminder Scheduler already running — skipping duplicate thread start.")
            return _scheduler_thread
        _scheduler_stop_event.clear()

    max_sleep = max(1.0, float(poll_max_seconds or DEFAULT_POLL_MAX_SEC))

    def scheduler_loop():
        _scheduler_metrics["running"] = True
        _scheduler_metrics["startedAtUtc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        logger.info(f"🟢 Python Autonomous Time-Matrix Scheduler Loop Started (Mark 53.1 • Adaptive Poll <= {max_sleep}s)!")

        # Wait briefly before first run to let FastAPI & Firebase initialize fully
        if _scheduler_stop_event.wait(3.0):
            _scheduler_metrics["running"] = False
            return

        while not _scheduler_stop_event.is_set():
            try:
                now_utc = datetime.datetime.now(datetime.timezone.utc)
                _scheduler_metrics["lastTickUtc"] = now_utc.isoformat()

                # 0. Recover any stale PROCESSING locks left over from a sudden server crash/redeploy
                stale_cutoff = now_utc - datetime.timedelta(seconds=STALE_PROCESSING_TIMEOUT_SEC)
                try:
                    reminders_col.update_many(
                        {"status": "PROCESSING", "processingStartedAt": {"$lte": stale_cutoff}},
                        {"$set": {"status": "PENDING", "updatedAt": now_utc}},
                    )
                except Exception:
                    pass

                # 1. Atomically claim and process due reminders (prevents double-trigger across workers)
                processed_this_tick = 0
                while processed_this_tick < 50 and not _scheduler_stop_event.is_set():
                    claimed = reminders_col.find_one_and_update(
                        {"status": "PENDING", "scheduledAt": {"$lte": now_utc}},
                        {"$set": {"status": "PROCESSING", "processingStartedAt": now_utc}},
                        sort=[("scheduledAt", 1)],
                    )
                    if not claimed:
                        break

                    processed_this_tick += 1
                    task_id = claimed["_id"]
                    title = claimed.get("title", "Unknown Task")
                    logger.info(
                        f"🚨 ALARM TRIGGER: '{title}' | Unit={claimed.get('repeatUnit', 'NONE')} "
                        f"x{claimed.get('repeatInterval', 1)} | Priority={claimed.get('priority', 3)}"
                    )

                    # 2. Fire multi-channel wakeup notifications (FCM + n8n + optional callback)
                    delivery = _dispatch_reminder_alarm(claimed, on_trigger_callback=on_trigger_callback)
                    _scheduler_metrics["totalTriggered"] += 1

                    new_trigger_count = int(claimed.get("triggerCount") or 0) + 1
                    current_retries = int(claimed.get("retryCount") or 0)
                    tz = _safe_tz(claimed.get("timezone", "Asia/Kolkata"))

                    update_payload: Dict[str, Any] = {
                        "lastTriggeredAt": now_utc,
                        "lastDelivery": {k: v for k, v in delivery.items() if k != "had_transient_error"},
                        "updatedAt": now_utc,
                    }

                    # Retry transient push error for one-time alarms (up to MAX_DISPATCH_RETRIES) before closing
                    if delivery.get("had_transient_error") and not claimed.get("isRecurring") and current_retries < MAX_DISPATCH_RETRIES:
                        retry_at = now_utc + datetime.timedelta(seconds=RETRY_BACKOFF_SEC * (current_retries + 1))
                        update_payload["status"] = "PENDING"
                        update_payload["scheduledAt"] = retry_at
                        update_payload["scheduledAtLocal"] = retry_at.astimezone(tz).isoformat()
                        update_payload["retryCount"] = current_retries + 1
                        logger.warning(f"🔁 Retry #{current_retries + 1} queued for '{title}' at {retry_at.isoformat()}")
                    else:
                        update_payload["triggerCount"] = new_trigger_count
                        update_payload["retryCount"] = 0

                        # 3. Calculate next occurrence for recurring tasks (SECOND -> YEAR)
                        if claimed.get("isRecurring") and (claimed.get("rrule") or claimed.get("repeatUnit", "NONE") != "NONE"):
                            next_date_utc = compute_next_occurrence_for_reminder(claimed, reference_utc=now_utc)
                            if next_date_utc is not None:
                                update_payload["scheduledAt"] = next_date_utc
                                update_payload["scheduledAtLocal"] = next_date_utc.astimezone(tz).isoformat()
                                update_payload["status"] = "PENDING"
                                _scheduler_metrics["totalRescheduled"] += 1
                                logger.info(
                                    f"🔄 Rescheduled '{title}' ({claimed.get('repeatUnit', 'RRULE')} x{claimed.get('repeatInterval', 1)}) "
                                    f"-> {update_payload['scheduledAtLocal']}"
                                )
                            else:
                                update_payload["status"] = "COMPLETED"
                                update_payload["completedAt"] = now_utc
                                _scheduler_metrics["totalCompleted"] += 1
                                logger.info(f"✅ Recurring reminder '{title}' finished all occurrences ({new_trigger_count}).")
                        else:
                            update_payload["status"] = "COMPLETED"
                            update_payload["completedAt"] = now_utc
                            _scheduler_metrics["totalCompleted"] += 1

                    # 4. Atomic MongoDB Update & release PROCESSING lock
                    reminders_col.update_one(
                        {"_id": task_id},
                        {
                            "$set": update_payload,
                            "$unset": {"processingStartedAt": ""},
                        },
                    )

            except Exception as e:
                _scheduler_metrics["totalErrors"] += 1
                logger.error(f"🔴 Scheduler Loop Error: {e}")

            sleep_sec = _compute_adaptive_sleep_seconds(
                reminders_col, datetime.datetime.now(datetime.timezone.utc), max_sleep
            )
            _scheduler_stop_event.wait(sleep_sec)

        _scheduler_metrics["running"] = False
        logger.info("🛑 Python Autonomous Reminder Scheduler stopped cleanly.")

    thread = threading.Thread(target=scheduler_loop, name="SaarthiReminderScheduler", daemon=True)
    with _scheduler_lock:
        _scheduler_thread = thread
    thread.start()
    return thread
