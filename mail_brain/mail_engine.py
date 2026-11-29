import os
import re
import html
import time
import email
import imaplib
import smtplib
import socket
import logging
import datetime
import threading
from email.header import decode_header
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any, Dict, List, Optional, Tuple

try:
    import pytz
except ImportError:
    pytz = None

logger = logging.getLogger(__name__)

# ==============================================================================
# 📧🛡️ UNIVERSAL END-TO-END NON-DESTRUCTIVE MAIL ENGINE (Mark 53.1 — 29 Nov 2026)
# Developed By: ARK PATEL STUDIO & AR PATEL STUDIO (Amit Patel — India)
#
# 🛡️ ZERO-DELETION UPGRADE:
# 1. Preserves 100% backward-compatible `check_unread_emails(limit: int = 3) -> str`
#    and `GMAIL_USER` / `GMAIL_APP_PASSWORD` environment variables.
# 2. Fixes destructive READ bug: opens folder with `readonly=True` AND fetches via
#    `BODY.PEEK[]` so checking unread emails NEVER marks them as Read!
# 3. Safe multi-part RFC 2047 UTF-8/Hindi/Emoji decoding for Subject & Sender +
#    clean plain-text body snippet extraction + attachment counter + IST timestamp.
# 4. Smart Priority/Security/Finance/Promo triage + 30s hot cache + guaranteed
#    socket timeout (`12s`) & `finally:` SSL logout/close.
# 5. Universal IMAP/SMTP provider support (Gmail, Outlook, Yahoo, Zoho, Custom) +
#    `check_unread_emails_universal()`, `search_emails()`, `send_email_smtp()`, `get_mail_engine_health()`.
# ==============================================================================

DEFAULT_IMAP_HOST = "imap.gmail.com"
DEFAULT_IMAP_PORT = 993
DEFAULT_SMTP_HOST = "smtp.gmail.com"
DEFAULT_SMTP_PORT = 465
MAIL_SOCKET_TIMEOUT_SEC = 12
UNREAD_CACHE_TTL_SEC = 30
MAX_SNIPPET_CHARS = 160

URGENT_SECURITY_KEYWORDS = (
    "security alert", "unusual sign-in", "new sign-in", "password reset", "otp",
    "verification code", "unauthorized", "suspicious", "blocked", "login attempt",
    "fraud", "2fa", "two-factor",
)
FINANCE_KEYWORDS = (
    "bank", "upi", "debited", "credited", "transaction", "invoice", "payment",
    "statement", "emi", "tax", "gst", "salary", "refund", "receipt", "order confirmed",
)
PROMO_KEYWORDS = (
    "unsubscribe", "sale", "discount", "% off", "offer ends", "newsletter",
    "promotional", "webinar", "limited time deal",
)


def _decode_mime_header_value(raw_value: Optional[str]) -> str:
    """Safely decodes multi-part RFC 2047 headers (UTF-8, Hindi, Emoji, unknown charsets)."""
    if not raw_value:
        return ""
    parts: List[str] = []
    try:
        for chunk, charset in decode_header(str(raw_value)):
            if isinstance(chunk, bytes):
                enc = (charset or "utf-8").strip()
                try:
                    parts.append(chunk.decode(enc, errors="replace"))
                except LookupError:
                    parts.append(chunk.decode("utf-8", errors="replace"))
            else:
                parts.append(str(chunk))
    except Exception:
        parts.append(str(raw_value))
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _format_sender(raw_from: Optional[str]) -> Tuple[str, str]:
    """Returns (clean_display_sender, email_address)."""
    decoded = _decode_mime_header_value(raw_from)
    name, addr = parseaddr(decoded)
    clean_name = name.strip(' "\'')
    clean_addr = addr.strip()
    if clean_name and clean_addr:
        return f"{clean_name} <{clean_addr}>", clean_addr
    return clean_addr or decoded or "Unknown Sender", clean_addr


def _html_to_plain_text(raw_html: str) -> str:
    text = re.sub(r"(?is)<(script|style|head).*?>.*?</\1>", " ", raw_html)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _extract_snippet_and_attachments(msg: email.message.Message) -> Tuple[str, int]:
    """Extracts a clean plain-text preview snippet (redacting nothing harmful) and counts attachments."""
    plain_text = ""
    html_text = ""
    attachment_count = 0

    if msg.is_multipart():
        for part in msg.walk():
            c_type = (part.get_content_type() or "").lower()
            c_disp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in c_disp or part.get_filename():
                attachment_count += 1
                continue
            if c_type == "text/plain" and not plain_text:
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    try:
                        plain_text = payload.decode(charset, errors="replace")
                    except LookupError:
                        plain_text = payload.decode("utf-8", errors="replace")
            elif c_type == "text/html" and not html_text:
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    try:
                        html_text = payload.decode(charset, errors="replace")
                    except LookupError:
                        html_text = payload.decode("utf-8", errors="replace")
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                raw_body = payload.decode(charset, errors="replace")
            except LookupError:
                raw_body = payload.decode("utf-8", errors="replace")
            if (msg.get_content_type() or "").lower() == "text/html":
                html_text = raw_body
            else:
                plain_text = raw_body

    clean_body = re.sub(r"\s+", " ", plain_text).strip() if plain_text else _html_to_plain_text(html_text)
    if len(clean_body) > MAX_SNIPPET_CHARS:
        clean_body = clean_body[: MAX_SNIPPET_CHARS - 3].rstrip() + "..."
    return clean_body, attachment_count


def _format_mail_date_ist(raw_date: Optional[str]) -> str:
    if not raw_date:
        return ""
    try:
        dt = parsedate_to_datetime(raw_date)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        if pytz is not None:
            dt_ist = dt.astimezone(pytz.timezone("Asia/Kolkata"))
            return dt_ist.strftime("%d %b %I:%M %p IST")
        return dt.astimezone(datetime.timezone.utc).strftime("%d %b %H:%M UTC")
    except Exception:
        return ""


def _classify_email_priority(sender: str, subject: str, snippet: str) -> str:
    blob = f"{sender} {subject} {snippet}".lower()
    if any(k in blob for k in URGENT_SECURITY_KEYWORDS):
        return "SECURITY"
    if any(k in blob for k in FINANCE_KEYWORDS):
        return "FINANCE"
    if any(k in blob for k in PROMO_KEYWORDS):
        return "PROMO"
    return "NORMAL"


class UniversalMailOrchestrator:
    """Thread-safe, non-destructive IMAP reader & SMTP sender with 30s hot caching."""

    def __init__(self):
        self._lock = threading.Lock()
        self._unread_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._metrics: Dict[str, Any] = {
            "total_checks": 0,
            "cache_hits": 0,
            "emails_sent": 0,
            "last_check_utc": None,
            "last_error": None,
        }

    @staticmethod
    def _resolve_credentials() -> Tuple[str, str, str, int, str, int]:
        user = (os.getenv("GMAIL_USER") or os.getenv("MAIL_USER") or os.getenv("EMAIL_USER") or "").strip()
        password = (
            os.getenv("GMAIL_APP_PASSWORD")
            or os.getenv("MAIL_APP_PASSWORD")
            or os.getenv("EMAIL_APP_PASSWORD")
            or ""
        ).strip()
        imap_host = (os.getenv("IMAP_HOST") or DEFAULT_IMAP_HOST).strip()
        try:
            imap_port = int(os.getenv("IMAP_PORT", str(DEFAULT_IMAP_PORT)))
        except Exception:
            imap_port = DEFAULT_IMAP_PORT

        smtp_host = (os.getenv("SMTP_HOST") or DEFAULT_SMTP_HOST).strip()
        try:
            smtp_port = int(os.getenv("SMTP_PORT", str(DEFAULT_SMTP_PORT)))
        except Exception:
            smtp_port = DEFAULT_SMTP_PORT
        return user, password, imap_host, imap_port, smtp_host, smtp_port

    def _open_imap(self, user: str, password: str, host: str, port: int, folder: str) -> imaplib.IMAP4_SSL:
        mail = imaplib.IMAP4_SSL(host, port, timeout=MAIL_SOCKET_TIMEOUT_SEC)
        mail.login(user, password)
        # readonly=True guarantees IMAP server NEVER marks unread emails as \Seen
        status, _ = mail.select(folder, readonly=True)
        if status != "OK":
            try:
                mail.logout()
            except Exception:
                pass
            raise RuntimeError(f"Unable to open IMAP folder '{folder}'")
        return mail

    @staticmethod
    def _safe_close_imap(mail: Optional[imaplib.IMAP4_SSL]):
        if mail is None:
            return
        try:
            mail.close()
        except Exception:
            pass
        try:
            mail.logout()
        except Exception:
            pass

    def _fetch_message_entries(
        self,
        mail: imaplib.IMAP4_SSL,
        msg_ids: List[bytes],
        include_snippet: bool = True,
    ) -> List[Dict[str, Any]]:
        entries: List[Dict[str, Any]] = []
        # BODY.PEEK[] ensures unread flags remain 100% untouched even if folder wasn't readonly
        fetch_spec = "(BODY.PEEK[])" if include_snippet else "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])"

        for num in reversed(msg_ids):
            try:
                status, msg_data = mail.fetch(num, fetch_spec)
                if status != "OK" or not msg_data:
                    continue
                for response_part in msg_data:
                    if not isinstance(response_part, tuple) or len(response_part) < 2:
                        continue
                    raw_bytes = response_part[1]
                    if not isinstance(raw_bytes, (bytes, bytearray)):
                        continue
                    msg = email.message_from_bytes(raw_bytes)
                    sender_display, sender_email = _format_sender(msg.get("From"))
                    subject = _decode_mime_header_value(msg.get("Subject")) or "(No Subject)"
                    date_str = _format_mail_date_ist(msg.get("Date"))
                    snippet, attachments = _extract_snippet_and_attachments(msg) if include_snippet else ("", 0)
                    category = _classify_email_priority(sender_display, subject, snippet)

                    entries.append({
                        "imap_id": num.decode("ascii", errors="ignore") if isinstance(num, bytes) else str(num),
                        "from": sender_display,
                        "from_email": sender_email,
                        "subject": subject,
                        "date": date_str,
                        "snippet": snippet,
                        "attachments": attachments,
                        "category": category,
                    })
                    break
            except Exception as item_err:
                logger.warning(f"⚠️ Skipped malformed email ID {num}: {item_err}")
        return entries

    # --------------------------------------------------------------------------
    # 📥 UNREAD EMAILS CHECKER (NON-DESTRUCTIVE + SMART TRIAGE + CACHED)
    # --------------------------------------------------------------------------
    def check_unread(
        self,
        limit: int = 3,
        folder: str = "INBOX",
        include_snippet: bool = True,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        safe_limit = min(max(int(limit or 3), 1), 25)
        user, password, imap_host, imap_port, _, _ = self._resolve_credentials()

        if not user or not password:
            return {
                "success": False,
                "error": "Credentials missing",
                "total_unread": 0,
                "emails": [],
                "speech": "Boss, GMAIL_USER ya GMAIL_APP_PASSWORD environment variables missing hain.",
            }

        cache_key = f"{folder}::{safe_limit}::{include_snippet}"
        now = time.time()
        with self._lock:
            self._metrics["total_checks"] += 1
            cached = self._unread_cache.get(cache_key)
            if not force_refresh and cached and (now - cached[0]) < UNREAD_CACHE_TTL_SEC:
                self._metrics["cache_hits"] += 1
                res_copy = dict(cached[1])
                res_copy["cached"] = True
                return res_copy

        mail: Optional[imaplib.IMAP4_SSL] = None
        try:
            mail = self._open_imap(user, password, imap_host, imap_port, folder)
            status, messages = mail.search(None, "UNSEEN")
            if status != "OK":
                return {
                    "success": False,
                    "error": "IMAP search failed",
                    "total_unread": 0,
                    "emails": [],
                    "speech": "Boss, inbox read nahi kar pa raha hoon.",
                }

            mail_ids = messages[0].split() if messages and messages[0] else []
            total_unread = len(mail_ids)
            now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

            if not mail_ids:
                empty_res = {
                    "success": True,
                    "folder": folder,
                    "total_unread": 0,
                    "returned_count": 0,
                    "emails": [],
                    "cached": False,
                    "checked_at_utc": now_iso,
                    "speech": "Boss, inbox mein koi naya unread mail nahi hai.",
                }
                with self._lock:
                    self._unread_cache[cache_key] = (now, empty_res)
                    self._metrics["last_check_utc"] = now_iso
                    self._metrics["last_error"] = None
                return empty_res

            recent_ids = mail_ids[-safe_limit:]
            entries = self._fetch_message_entries(mail, recent_ids, include_snippet=include_snippet)

            lines = [f"Boss, {total_unread} unread mails hain. Latest {len(entries)} mails:"]
            for idx, item in enumerate(entries, 1):
                tag = f"[{item['category']}] " if item["category"] != "NORMAL" else ""
                att_note = f" | 📎{item['attachments']}" if item["attachments"] > 0 else ""
                date_note = f" ({item['date']})" if item["date"] else ""
                snip_note = f"\n   Preview: {item['snippet']}" if item["snippet"] else ""
                lines.append(
                    f"{idx}. {tag}From: {item['from']} | Subject: {item['subject']}{date_note}{att_note}{snip_note}"
                )

            result = {
                "success": True,
                "folder": folder,
                "total_unread": total_unread,
                "returned_count": len(entries),
                "emails": entries,
                "cached": False,
                "checked_at_utc": now_iso,
                "speech": "\n".join(lines),
            }
            with self._lock:
                self._unread_cache[cache_key] = (now, result)
                self._metrics["last_check_utc"] = now_iso
                self._metrics["last_error"] = None
            return result

        except imaplib.IMAP4.error as auth_err:
            logger.error(f"🔴 Mail Auth/IMAP Error: {auth_err}")
            with self._lock:
                self._metrics["last_error"] = str(auth_err)
            return {
                "success": False,
                "error": str(auth_err),
                "total_unread": 0,
                "emails": [],
                "speech": "Boss, mail login/check karne mein error aaya. App password aur IMAP access verify kar lijiye.",
            }
        except (socket.timeout, TimeoutError) as t_err:
            logger.error(f"🔴 Mail Timeout Error: {t_err}")
            with self._lock:
                self._metrics["last_error"] = "IMAP Timeout"
            return {
                "success": False,
                "error": "IMAP Timeout",
                "total_unread": 0,
                "emails": [],
                "speech": "Boss, mail server response slow hai (timeout). Thodi der baad dubara check karein.",
            }
        except Exception as e:
            logger.error(f"🔴 Mail Engine Error: {e}")
            with self._lock:
                self._metrics["last_error"] = str(e)
            return {
                "success": False,
                "error": str(e),
                "total_unread": 0,
                "emails": [],
                "speech": "Boss, mail check karne mein error aaya. App password verify kar lijiye.",
            }
        finally:
            self._safe_close_imap(mail)

    # --------------------------------------------------------------------------
    # 🔍 SMART IMAP SEARCH (BY SENDER / KEYWORD / UNREAD ONLY)
    # --------------------------------------------------------------------------
    def search_emails(
        self,
        query: str,
        limit: int = 5,
        unread_only: bool = False,
        folder: str = "INBOX",
    ) -> Dict[str, Any]:
        clean_q = re.sub(r'["\r\n]+', " ", (query or "").strip())
        if not clean_q:
            return self.check_unread(limit=limit, folder=folder)

        safe_limit = min(max(int(limit or 5), 1), 20)
        user, password, imap_host, imap_port, _, _ = self._resolve_credentials()
        if not user or not password:
            return {
                "success": False,
                "error": "Credentials missing",
                "emails": [],
                "speech": "Boss, GMAIL_USER ya GMAIL_APP_PASSWORD environment variables missing hain.",
            }

        mail: Optional[imaplib.IMAP4_SSL] = None
        try:
            mail = self._open_imap(user, password, imap_host, imap_port, folder)
            criteria = f'(UNSEEN TEXT "{clean_q}")' if unread_only else f'(TEXT "{clean_q}")'
            status, messages = mail.search("UTF-8", criteria.encode("utf-8"))
            if status != "OK":
                # Fallback to ASCII search if server rejects UTF-8 charset argument
                ascii_q = clean_q.encode("ascii", errors="ignore").decode("ascii").strip() or "a"
                criteria_fb = f'(UNSEEN TEXT "{ascii_q}")' if unread_only else f'(TEXT "{ascii_q}")'
                status, messages = mail.search(None, criteria_fb)

            mail_ids = messages[0].split() if status == "OK" and messages and messages[0] else []
            if not mail_ids:
                return {
                    "success": True,
                    "query": clean_q,
                    "total_matches": 0,
                    "emails": [],
                    "speech": f"Boss, '{clean_q}' se related koi email nahi mila.",
                }

            entries = self._fetch_message_entries(mail, mail_ids[-safe_limit:], include_snippet=True)
            lines = [f"Boss, '{clean_q}' ke {len(mail_ids)} matching mails mile (latest {len(entries)}):"]
            for idx, item in enumerate(entries, 1):
                lines.append(f"{idx}. From: {item['from']} | Subject: {item['subject']} ({item['date']})")
            return {
                "success": True,
                "query": clean_q,
                "total_matches": len(mail_ids),
                "emails": entries,
                "speech": "\n".join(lines),
            }
        except Exception as e:
            logger.error(f"🔴 Mail Search Error: {e}")
            return {"success": False, "query": clean_q, "error": str(e), "emails": [], "speech": "Boss, email search mein glitch aa gaya."}
        finally:
            self._safe_close_imap(mail)

    # --------------------------------------------------------------------------
    # 📤 PRODUCTION SMTP EMAIL SENDER (SSL 465 + STARTTLS 587)
    # --------------------------------------------------------------------------
    def send_email(self, to_email: str, subject: str, body: str) -> Dict[str, Any]:
        recipient = (to_email or "").strip()
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", recipient):
            return {"success": False, "error": "Invalid recipient email", "speech": "Boss, recipient email address valid nahi lag raha."}

        user, password, _, _, smtp_host, smtp_port = self._resolve_credentials()
        if not user or not password:
            return {"success": False, "error": "Credentials missing", "speech": "Boss, GMAIL_USER ya GMAIL_APP_PASSWORD set nahi hain."}

        msg = EmailMessage()
        msg["From"] = user
        msg["To"] = recipient
        msg["Subject"] = (subject or "Message from Saarthi AI").strip()
        msg.set_content((body or "").strip())

        try:
            if smtp_port == 465:
                with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=MAIL_SOCKET_TIMEOUT_SEC) as server:
                    server.login(user, password)
                    server.send_message(msg)
            else:
                with smtplib.SMTP(smtp_host, smtp_port, timeout=MAIL_SOCKET_TIMEOUT_SEC) as server:
                    server.ehlo()
                    server.starttls()
                    server.ehlo()
                    server.login(user, password)
                    server.send_message(msg)

            with self._lock:
                self._metrics["emails_sent"] += 1
            logger.info(f"📤✅ [SMTP OK] Email sent to {recipient} | Subject='{msg['Subject']}'")
            return {
                "success": True,
                "to": recipient,
                "subject": msg["Subject"],
                "sent_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "speech": f"Boss, email '{recipient}' ko successfully bhej diya gaya hai.",
            }
        except Exception as e:
            logger.error(f"🔴 SMTP Send Error: {e}")
            return {"success": False, "error": str(e), "speech": "Boss, email send karne mein error aa gaya. Credentials check kar lijiye."}

    def get_health(self) -> Dict[str, Any]:
        user, password, imap_host, imap_port, smtp_host, smtp_port = self._resolve_credentials()
        with self._lock:
            return {
                "engine": "UniversalMailOrchestrator Mark 53.1",
                "credentials_configured": bool(user and password),
                "imap_target": f"{imap_host}:{imap_port}",
                "smtp_target": f"{smtp_host}:{smtp_port}",
                "non_destructive_peek": True,
                "metrics": dict(self._metrics),
            }


mail_orchestrator = UniversalMailOrchestrator()


# ==============================================================================
# 🎯 PUBLIC API (100% BACKWARD-COMPATIBLE WITH `main.py`)
# ==============================================================================
def check_unread_emails(limit: int = 3) -> str:
    """
    Reads latest unread emails safely via IMAP (`readonly=True` + `BODY.PEEK[]`)
    without marking them as Read, with clean UTF-8/Hindi decoding, priority tags, and body snippets.
    """
    try:
        res = mail_orchestrator.check_unread(limit=limit, include_snippet=True)
        return str(res.get("speech") or "Boss, mail check karne mein error aaya. App password verify kar lijiye.")
    except Exception as e:
        logger.error(f"🔴 Mail Engine Error: {e}")
        return "Boss, mail check karne mein error aaya. App password verify kar lijiye."


def check_unread_emails_universal(
    limit: int = 5,
    folder: str = "INBOX",
    include_snippet: bool = True,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """Structured JSON unread emails API for FastAPI routes, Android HUD, and n8n inbox digests."""
    return mail_orchestrator.check_unread(
        limit=limit,
        folder=folder,
        include_snippet=include_snippet,
        force_refresh=force_refresh,
    )


def search_emails(query: str, limit: int = 5, unread_only: bool = False) -> Dict[str, Any]:
    """Searches IMAP inbox safely without changing unread flags."""
    return mail_orchestrator.search_emails(query=query, limit=limit, unread_only=unread_only)


def send_email_smtp(to_email: str, subject: str, body: str) -> Dict[str, Any]:
    """Sends an email via SSL/STARTTLS SMTP using configured app credentials."""
    return mail_orchestrator.send_email(to_email=to_email, subject=subject, body=body)


def get_mail_engine_health() -> Dict[str, Any]:
    """Returns live mail engine configuration readiness and execution metrics."""
    return mail_orchestrator.get_health()
