import os
import re
import json
import time
import calendar
import logging
import datetime
import threading
from typing import Any, Dict, List, Optional, Tuple

import pytz
import requests

logger = logging.getLogger(__name__)

# ==============================================================================
# 🧠🌍⚡ UNIVERSAL END-TO-END AUTO-UPDATING REMINDER ENGINE (Mark 53.1 — 29 Nov 2026)
# - Zero deprecated `google.generativeai` SDK (100% pure thread-safe `requests`)
# - Live `/models` auto-discovery (6h TTL + Failure Auto-Heal + Dead-Model Purge)
# - Multi-Provider Failover: Gemini -> Groq -> DeepSeek -> OpenAI -> OpenRouter
# - Full Time Matrix Support: SECOND, MINUTE, HOUR, DAY, WEEK, MONTH, YEAR + Repeat
# - Built-in Deterministic Hinglish/Hindi/English Fallback (0% Downtime Guarantee)
# ==============================================================================

VALID_REPEAT_UNITS = ("NONE", "SECOND", "MINUTE", "HOUR", "DAY", "WEEK", "MONTH", "YEAR")
UNIT_TO_RRULE_FREQ = {
    "SECOND": "SECONDLY",
    "MINUTE": "MINUTELY",
    "HOUR": "HOURLY",
    "DAY": "DAILY",
    "WEEK": "WEEKLY",
    "MONTH": "MONTHLY",
    "YEAR": "YEARLY",
}
RRULE_FREQ_TO_UNIT = {v: k for k, v in UNIT_TO_RRULE_FREQ.items()}

WEEKDAY_ALIASES = {
    "monday": "MO", "mon": "MO", "somwar": "MO", "somvaar": "MO", "सोमवार": "MO",
    "tuesday": "TU", "tue": "TU", "mangalwar": "TU", "mangalvaar": "TU", "मंगलवार": "TU",
    "wednesday": "WE", "wed": "WE", "budhwar": "WE", "budhvaar": "WE", "बुधवार": "WE",
    "thursday": "TH", "thu": "TH", "guruwar": "TH", "guruvaar": "TH", "veerwar": "TH", "गुरुवार": "TH",
    "friday": "FR", "fri": "FR", "shukrawar": "FR", "shukravaar": "FR", "शुक्रवार": "FR",
    "saturday": "SA", "sat": "SA", "shaniwar": "SA", "shanivaar": "SA", "शनिवार": "SA",
    "sunday": "SU", "sun": "SU", "raviwar": "SU", "ravivaar": "SU", "itwar": "SU", "रविवार": "SU",
}

MONTH_ALIASES = {
    "january": 1, "jan": 1, "janwari": 1, "जनवरी": 1,
    "february": 2, "feb": 2, "farwari": 2, "फरवरी": 2,
    "march": 3, "mar": 3, "मार्च": 3,
    "april": 4, "apr": 4, "अप्रैल": 4,
    "may": 5, "mai": 5, "मई": 5,
    "june": 6, "jun": 6, "जून": 6,
    "july": 7, "jul": 7, "जुलाई": 7,
    "august": 8, "aug": 8, "अगस्त": 8,
    "september": 9, "sep": 9, "sept": 9, "सितंबर": 9,
    "october": 10, "oct": 10, "अक्टूबर": 10,
    "november": 11, "nov": 11, "नवंबर": 11,
    "december": 12, "dec": 12, "दिसंबर": 12,
}


class UniversalSyncReminderLLM:
    """Thread-safe, self-healing, live auto-updating LLM router for synchronous reminder parsing."""

    AUTO_SYNC_TTL_SEC = 6 * 60 * 60
    HEAL_COOLDOWN_SEC = 60
    SHORT_RPM_COOLDOWN_SEC = 120
    DAILY_QUOTA_COOLDOWN_SEC = 25 * 60
    BROKEN_MODEL_TTL_SEC = 60 * 60
    OVERLOADED_503_TTL_SEC = 5 * 60
    HTTP_TIMEOUT_SEC = 18

    DECOMMISSIONED_MODELS = {
        "gemini-2.0-flash",
        "gemini-2.0-flash-lite",
        "gemini-1.5-flash",
        "gemini-1.5-pro",
        "gemini-1.0-pro",
        "meta-llama/llama-4-maverick-17b-128e-instruct",
        "meta-llama/llama-4-scout-17b-16e-instruct",
        "qwen/qwen3.6-27b",
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
        "gemma2-9b-it",
        "deepseek-chat",
        "deepseek-reasoner",
        "deepseek-v4-flash",
        "claude-3-7-sonnet-latest",
        "claude-3-5-haiku-latest",
        "pixtral-large-latest",
    }

    NON_CHAT_KEYWORDS = (
        "embedding", "embed", "whisper", "tts", "audio", "speech", "transcribe",
        "orpheus", "canopylabs", "playai", "kokoro", "prompt-guard", "safeguard",
        "dall-e", "imagen", "veo", "flux", "stable-diffusion", "moderation",
        "guard", "rerank", "bge-", "aqa", "bison", "gecko", "realtime", "sora",
        "lyria", "allam-2-7b"
    )

    PROVIDERS: List[Dict[str, Any]] = [
        {
            "id": "GEMINI",
            "env_keys": ("GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY"),
            "chat_url": "https://generativelanguage.googleapis.com/v1beta/models",
            "discovery_url": "https://generativelanguage.googleapis.com/v1beta/models",
            "auth_type": "GEMINI_QUERY",
            "default_models": [
                "gemini-3.8-flash",
                "gemini-3.6-flash",
                "gemini-3.5-flash-lite",
                "gemini-2.5-flash-lite",
                "gemini-2.5-flash",
                "gemini-2.5-pro",
            ],
        },
        {
            "id": "GROQ",
            "env_keys": ("GROQ_API_KEYS", "GROQ_API_KEY"),
            "chat_url": "https://api.groq.com/openai/v1/chat/completions",
            "discovery_url": "https://api.groq.com/openai/v1/models",
            "auth_type": "BEARER",
            "default_models": [
                "openai/gpt-oss-120b",
                "openai/gpt-oss-20b",
                "qwen/qwen3.8-27b",
                "qwen/qwen3-32b",
            ],
        },
        {
            "id": "DEEPSEEK",
            "env_keys": ("DEEPSEEK_API_KEYS", "DEEPSEEK_API_KEY"),
            "chat_url": "https://api.deepseek.com/chat/completions",
            "discovery_url": "https://api.deepseek.com/models",
            "auth_type": "BEARER",
            "default_models": ["deepseek-flash", "deepseek-v4-pro"],
        },
        {
            "id": "OPENAI",
            "env_keys": ("OPENAI_API_KEYS", "OPENAI_API_KEY"),
            "chat_url": "https://api.openai.com/v1/chat/completions",
            "discovery_url": "https://api.openai.com/v1/models",
            "auth_type": "BEARER",
            "default_models": ["gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna", "o4-mini"],
        },
        {
            "id": "OPENROUTER",
            "env_keys": ("OPENROUTER_API_KEYS", "OPENROUTER_API_KEY"),
            "chat_url": "https://openrouter.ai/api/v1/chat/completions",
            "discovery_url": "https://openrouter.ai/api/v1/models",
            "auth_type": "BEARER",
            "default_models": [
                "openrouter/auto",
                "google/gemini-3.6-flash",
                "google/gemini-2.5-flash",
                "deepseek/deepseek-flash",
            ],
        },
    ]

    def __init__(self):
        self._lock = threading.Lock()
        self.specs_by_id = {p["id"]: p for p in self.PROVIDERS}
        self.api_keys: Dict[str, List[str]] = {}
        self.key_index: Dict[str, int] = {}
        self.key_dir: Dict[str, int] = {}
        self.key_cooldown_until: Dict[str, float] = {}
        self.billing_dead_keys: set = set()
        self.models_catalog: Dict[str, List[str]] = {}
        self.permanently_dead_models: set = set()
        self.temp_broken_until: Dict[str, float] = {}
        self.last_sync_at: Dict[str, float] = {}
        self.last_heal_at: Dict[str, float] = {}
        self._load_env_keys_and_seeds()

    @staticmethod
    def _is_placeholder(key: str) -> bool:
        k = (key or "").strip()
        if len(k) < 8:
            return True
        u = k.upper()
        return u.startswith("PASTE_") or u.startswith("YOUR_") or "_HERE" in u

    def _load_env_keys_and_seeds(self):
        for spec in self.PROVIDERS:
            pid = spec["id"]
            keys: List[str] = []
            for env_name in spec["env_keys"]:
                raw = os.getenv(env_name, "")
                if raw:
                    for part in raw.split(","):
                        clean = part.strip().strip('"').strip("'")
                        if clean and not self._is_placeholder(clean) and clean not in keys:
                            keys.append(clean)
            self.api_keys[pid] = keys
            self.key_index[pid] = 0
            self.key_dir[pid] = 1
            self.models_catalog[pid] = list(spec["default_models"])

    def _get_usable_keys(self, pid: str) -> List[str]:
        return [k for k in self.api_keys.get(pid, []) if f"{pid}::{k}" not in self.billing_dead_keys]

    def _step_pendulum(self, pos: int, direction: int, size: int) -> Tuple[int, int]:
        if size <= 1:
            return 0, 1
        nxt = pos + direction
        ndir = direction
        if nxt >= size:
            nxt, ndir = max(0, size - 2), -1
        elif nxt < 0:
            nxt, ndir = min(size - 1, 1), 1
        return nxt, ndir

    def _get_current_key(self, pid: str) -> str:
        with self._lock:
            usable = self._get_usable_keys(pid)
            if not usable:
                return ""
            now = time.time()
            pos = self.key_index.get(pid, 0) % len(usable)
            direction = self.key_dir.get(pid, 1)
            for _ in range(len(usable) * 2):
                cand = usable[pos]
                until = self.key_cooldown_until.get(f"{pid}::{cand}", 0.0)
                if now >= until:
                    self.key_cooldown_until.pop(f"{pid}::{cand}", None)
                    self.key_index[pid] = pos
                    self.key_dir[pid] = direction
                    return cand
                pos, direction = self._step_pendulum(pos, direction, len(usable))
            soonest = min(range(len(usable)), key=lambda i: self.key_cooldown_until.get(f"{pid}::{usable[i]}", 0.0))
            self.key_index[pid] = soonest
            return usable[soonest]

    def _cycle_key(self, pid: str):
        with self._lock:
            usable = self._get_usable_keys(pid)
            if len(usable) <= 1:
                self.key_index[pid] = 0
                return
            pos = self.key_index.get(pid, 0) % len(usable)
            direction = self.key_dir.get(pid, 1)
            pos, direction = self._step_pendulum(pos, direction, len(usable))
            self.key_index[pid] = pos
            self.key_dir[pid] = direction

    @staticmethod
    def _is_billing_error(code: int, text: str) -> bool:
        if code == 402:
            return True
        low = (text or "").lower()
        return any(k in low for k in (
            "payment required", "insufficient balance", "credit balance is too low",
            "out of credits", "billing_not_active", "account_deactivated"
        ))

    @staticmethod
    def _is_quota_or_auth(code: int, text: str) -> bool:
        if code in (401, 402, 403, 429):
            return True
        low = (text or "").lower()
        return any(k in low for k in ("resource_exhausted", "rate_limit", "quota", "api_key_invalid", "invalid api key"))

    @staticmethod
    def _is_model_deprecated_or_404(code: int, text: str) -> bool:
        if code == 404:
            return True
        low = (text or "").lower()
        return any(k in low for k in ("decommissioned", "deprecated", "model_not_found", "does not exist", "not found for api"))

    def _is_model_failure(self, code: int, text: str) -> bool:
        if self._is_model_deprecated_or_404(code, text):
            return True
        low = (text or "").lower()
        return ("model" in low and code in (400, 403)) or any(k in low for k in (
            "unsupported model", "invalid model", "model is not supported", "limit: 0"
        ))

    @staticmethod
    def _score_gemini(model_id: str) -> int:
        low = model_id.lower()
        score = 0
        m = re.search(r"gemini-(\d+)(?:\.(\d+))?", low)
        if m:
            score += int(m.group(1)) * 1000 + int(m.group(2) or 0) * 100
        if "flash" in low and "lite" not in low:
            score += 80
        elif "flash-lite" in low:
            score += 65
        elif "pro" in low:
            score += 55
        if any(t in low for t in ("hydrogen", "alpha", "exp", "preview")):
            score -= 1500
        return score

    @staticmethod
    def _score_generic(model_id: str) -> int:
        low = model_id.lower()
        score = 0
        if "gpt-oss-120b" in low:
            score += 860
        elif "gpt-oss-20b" in low:
            score += 780
        if "deepseek-flash" in low:
            score += 920
        elif "deepseek-v4-pro" in low:
            score += 890
        m = re.search(r"(?:gpt|llama|qwen|deepseek|o)[-\s_v]*(\d+)(?:[.p-](\d+))?", low)
        if m:
            score += min(int(m.group(1)), 20) * 200 + min(int(m.group(2) or 0), 9) * 25
        if any(t in low for t in ("sol", "terra", "astra", "luna")):
            score += 85
        if any(t in low for t in ("preview", "exp")):
            score -= 15
        return score

    def _sync_provider_if_stale(self, pid: str, force: bool = False, override_key: Optional[str] = None):
        spec = self.specs_by_id.get(pid)
        if not spec or not spec.get("discovery_url"):
            return
        now = time.time()
        with self._lock:
            last = self.last_sync_at.get(pid, 0.0)
            if not force and (now - last) < self.AUTO_SYNC_TTL_SEC:
                return
            self.last_sync_at[pid] = now

        key = override_key or self._get_current_key(pid)
        if not key and pid != "OPENROUTER":
            return

        try:
            url = spec["discovery_url"]
            headers: Dict[str, str] = {}
            if spec["auth_type"] == "GEMINI_QUERY":
                url = f"{url}?key={key}"
            elif key:
                headers = {"Authorization": f"Bearer {key}"}

            resp = requests.get(url, headers=headers, timeout=12)
            if resp.status_code < 200 or resp.status_code >= 300:
                return
            parsed = resp.json()
        except Exception as e:
            logger.debug(f"Reminder live model sync skipped for {pid}: {e}")
            return

        discovered: List[str] = []
        if pid == "GEMINI":
            for obj in parsed.get("models", []):
                name = str(obj.get("name", "")).removeprefix("models/").strip()
                low = name.lower()
                if not low.startswith("gemini-") or low in self.DECOMMISSIONED_MODELS:
                    continue
                if any(kw in low for kw in self.NON_CHAT_KEYWORDS):
                    continue
                if any(skip in low for skip in ("-001", "exp-0", "tuning")):
                    continue
                if "generateContent" in (obj.get("supportedGenerationMethods") or []):
                    discovered.append(name)
            discovered = sorted(dict.fromkeys(discovered), key=self._score_gemini, reverse=True)[:15]
        elif pid == "OPENROUTER":
            free_m, prem_m = [], []
            for obj in parsed.get("data", []):
                mid = str(obj.get("id", "")).strip()
                low = mid.lower()
                if not mid or low in self.DECOMMISSIONED_MODELS or any(kw in low for kw in self.NON_CHAT_KEYWORDS):
                    continue
                if low.endswith(":free"):
                    free_m.append(mid)
                elif any(t in low for t in ("gemini", "gpt-", "deepseek", "claude")):
                    prem_m.append(mid)
            discovered = (
                ["openrouter/auto"]
                + sorted(dict.fromkeys(free_m), key=self._score_generic, reverse=True)[:6]
                + sorted(dict.fromkeys(prem_m), key=self._score_generic, reverse=True)[:6]
            )
        else:
            arr = parsed if isinstance(parsed, list) else (parsed.get("data") or parsed.get("models") or [])
            for obj in arr:
                if not isinstance(obj, dict) or obj.get("active") is False:
                    continue
                mid = str(obj.get("id") or obj.get("name") or "").strip()
                low = mid.lower()
                if not mid or low in self.DECOMMISSIONED_MODELS or any(kw in low for kw in self.NON_CHAT_KEYWORDS):
                    continue
                if pid == "OPENAI" and not any(low.startswith(p) for p in ("gpt-", "o1", "o3", "o4", "o5", "o6")):
                    continue
                discovered.append(mid)
            discovered = sorted(dict.fromkeys(discovered), key=self._score_generic, reverse=True)[:15]

        if discovered:
            with self._lock:
                for m in discovered:
                    self.permanently_dead_models.discard(f"{pid}::{m.lower()}")
                self.models_catalog[pid] = discovered
            logger.info(f"🔄 [REMINDER AUTO-SYNC] {pid} updated ({len(discovered)} live) -> Top: {discovered[:3]}")

    def _get_healthy_models(self, pid: str) -> List[str]:
        now = time.time()
        with self._lock:
            models = list(self.models_catalog.get(pid, []))
            healthy = []
            for m in models:
                low = m.lower()
                if low in self.DECOMMISSIONED_MODELS or f"{pid}::{low}" in self.permanently_dead_models:
                    continue
                until = self.temp_broken_until.get(f"{pid}::{m}", 0.0)
                if until and now < until:
                    continue
                if until:
                    self.temp_broken_until.pop(f"{pid}::{m}", None)
                healthy.append(m)
            return healthy

    def _heal_model(self, pid: str, model_id: str, key: str, code: int, err_text: str):
        permanent = self._is_model_deprecated_or_404(code, err_text)
        now = time.time()
        should_sync = False
        with self._lock:
            self.temp_broken_until[f"{pid}::{model_id}"] = now + self.BROKEN_MODEL_TTL_SEC
            if permanent:
                self.permanently_dead_models.add(f"{pid}::{model_id.lower()}")
                self.models_catalog[pid] = [m for m in self.models_catalog.get(pid, []) if m.lower() != model_id.lower()]
            if (now - self.last_heal_at.get(pid, 0.0)) >= self.HEAL_COOLDOWN_SEC:
                self.last_heal_at[pid] = now
                should_sync = True
        if should_sync:
            logger.warning(f"🩹 [REMINDER AUTO-HEAL] '{model_id}' failed ({code}) on {pid}. Syncing live models...")
            self._sync_provider_if_stale(pid, force=True, override_key=key)

    def generate_json_text(self, system_prompt: str, user_prompt: str) -> Tuple[Optional[str], str]:
        """Tries all configured providers with auto-updated models & Pendulum key cycling."""
        for spec in self.PROVIDERS:
            pid = spec["id"]
            if not self._get_usable_keys(pid):
                continue

            self._sync_provider_if_stale(pid, force=False)
            models = self._get_healthy_models(pid)
            if not models:
                continue

            for model_id in models[:3]:
                attempts = max(1, len(self._get_usable_keys(pid)))
                for _ in range(attempts):
                    key = self._get_current_key(pid)
                    if not key:
                        break
                    try:
                        if spec["auth_type"] == "GEMINI_QUERY":
                            url = f"{spec['chat_url']}/{model_id}:generateContent?key={key}"
                            payload = {
                                "systemInstruction": {"parts": [{"text": system_prompt}]},
                                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                                "generationConfig": {
                                    "temperature": 0.1,
                                    "maxOutputTokens": 450,
                                    "responseMimeType": "application/json",
                                },
                            }
                            resp = requests.post(url, json=payload, timeout=self.HTTP_TIMEOUT_SEC)
                            if 200 <= resp.status_code < 300:
                                parsed = resp.json()
                                cands = parsed.get("candidates") or []
                                parts = (cands[0].get("content") or {}).get("parts") if cands else []
                                txt = str((parts or [{}])[0].get("text") or "").strip()
                                if txt:
                                    return txt, f"LLM_{pid}/{model_id}"
                                break
                            code, body = resp.status_code, resp.text or ""
                        else:
                            headers = {
                                "Authorization": f"Bearer {key}",
                                "Content-Type": "application/json",
                            }
                            if pid == "OPENROUTER":
                                headers["HTTP-Referer"] = "https://arpatelstudio.com"
                                headers["X-Title"] = "Saarthi AI"
                            payload = {
                                "model": model_id,
                                "messages": [
                                    {"role": "system", "content": system_prompt},
                                    {"role": "user", "content": user_prompt},
                                ],
                                "temperature": 0.1,
                                "max_tokens": 450,
                            }
                            resp = requests.post(spec["chat_url"], headers=headers, json=payload, timeout=self.HTTP_TIMEOUT_SEC)
                            if 200 <= resp.status_code < 300:
                                parsed = resp.json()
                                choices = parsed.get("choices") or []
                                txt = str((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
                                if txt:
                                    return txt, f"LLM_{pid}/{model_id}"
                                break
                            code, body = resp.status_code, resp.text or ""

                        if self._is_billing_error(code, body):
                            with self._lock:
                                self.billing_dead_keys.add(f"{pid}::{key}")
                            self._cycle_key(pid)
                            continue
                        if self._is_model_failure(code, body):
                            self._heal_model(pid, model_id, key, code, body)
                            break
                        if self._is_quota_or_auth(code, body):
                            is_daily = any(t in body.lower() for t in ("per day", "daily", "invalid api key", "api_key_invalid"))
                            with self._lock:
                                self.key_cooldown_until[f"{pid}::{key}"] = time.time() + (
                                    self.DAILY_QUOTA_COOLDOWN_SEC if is_daily else self.SHORT_RPM_COOLDOWN_SEC
                                )
                            self._cycle_key(pid)
                            continue
                        if code == 503:
                            with self._lock:
                                self.temp_broken_until[f"{pid}::{model_id}"] = time.time() + self.OVERLOADED_503_TTL_SEC
                        break
                    except Exception as exc:
                        logger.warning(f"⚠️ [REMINDER LLM] {pid}/{model_id} error: {exc}")
                        break

        return None, "NONE"


reminder_llm = UniversalSyncReminderLLM()


# ==============================================================================
# 📅 SAFE CALENDAR MATH (SECONDS, MINUTES, HOURS, DAYS, WEEKS, MONTHS, YEARS)
# ==============================================================================
def _add_months(dt: datetime.datetime, months: int) -> datetime.datetime:
    """Safely adds `months` without day-overflow crashes (e.g. Jan 31 + 1m -> Feb 28/29)."""
    total_months = (dt.year * 12 + (dt.month - 1)) + months
    target_year, zero_month = divmod(total_months, 12)
    target_month = zero_month + 1
    max_day = calendar.monthrange(target_year, target_month)[1]
    return dt.replace(year=target_year, month=target_month, day=min(dt.day, max_day))


def _add_years(dt: datetime.datetime, years: int) -> datetime.datetime:
    """Safely adds `years` handling leap-day Feb 29 -> Feb 28 cleanly."""
    target_year = dt.year + years
    max_day = calendar.monthrange(target_year, dt.month)[1]
    return dt.replace(year=target_year, day=min(dt.day, max_day))


def _advance_local_by_unit(dt_local: datetime.datetime, unit: str, interval: int, tz) -> datetime.datetime:
    """Advances a timezone-aware local datetime by SECOND/MINUTE/HOUR/DAY/WEEK/MONTH/YEAR safely."""
    step = max(1, int(interval or 1))
    u = (unit or "NONE").upper()
    if u == "SECOND":
        return dt_local + datetime.timedelta(seconds=step)
    if u == "MINUTE":
        return dt_local + datetime.timedelta(minutes=step)
    if u == "HOUR":
        return dt_local + datetime.timedelta(hours=step)
    if u == "DAY":
        return dt_local + datetime.timedelta(days=step)
    if u == "WEEK":
        return dt_local + datetime.timedelta(weeks=step)
    if u == "MONTH":
        naive = _add_months(dt_local.replace(tzinfo=None), step)
        return tz.localize(naive)
    if u == "YEAR":
        naive = _add_years(dt_local.replace(tzinfo=None), step)
        return tz.localize(naive)
    return dt_local


def build_rrule(
    repeat_unit: str,
    repeat_interval: int = 1,
    repeat_days: Optional[List[str]] = None,
    by_month_day: Optional[int] = None,
    by_month: Optional[int] = None,
    repeat_count: Optional[int] = None,
) -> Optional[str]:
    """Builds a clean RFC 5545 RRULE supporting SECONDLY, MINUTELY, HOURLY, DAILY, WEEKLY, MONTHLY, YEARLY."""
    unit = (repeat_unit or "NONE").upper()
    freq = UNIT_TO_RRULE_FREQ.get(unit)
    if not freq:
        return None

    parts = [f"FREQ={freq}"]
    interval = max(1, int(repeat_interval or 1))
    if interval > 1:
        parts.append(f"INTERVAL={interval}")
    if unit == "WEEK" and repeat_days:
        valid_days = [d.upper() for d in repeat_days if d.upper() in ("MO", "TU", "WE", "TH", "FR", "SA", "SU")]
        if valid_days:
            parts.append(f"BYDAY={','.join(dict.fromkeys(valid_days))}")
    if unit in ("MONTH", "YEAR") and by_month_day and 1 <= int(by_month_day) <= 31:
        parts.append(f"BYMONTHDAY={int(by_month_day)}")
    if unit == "YEAR" and by_month and 1 <= int(by_month) <= 12:
        parts.append(f"BYMONTH={int(by_month)}")
    if repeat_count and int(repeat_count) > 0:
        parts.append(f"COUNT={int(repeat_count)}")
    return ";".join(parts)


def parse_rrule_metadata(rrule: Optional[str]) -> Tuple[str, int, List[str], Optional[int]]:
    """Extracts (repeat_unit, repeat_interval, repeat_days, repeat_count) from an RFC 5545 RRULE string."""
    if not rrule or not isinstance(rrule, str):
        return "NONE", 1, [], None
    unit, interval, days, count = "NONE", 1, [], None
    for token in rrule.upper().replace("RRULE:", "").split(";"):
        if "=" not in token:
            continue
        k, v = token.split("=", 1)
        k, v = k.strip(), v.strip()
        if k == "FREQ" and v in RRULE_FREQ_TO_UNIT:
            unit = RRULE_FREQ_TO_UNIT[v]
        elif k == "INTERVAL" and v.isdigit():
            interval = max(1, int(v))
        elif k == "BYDAY":
            days = [d.strip() for d in v.split(",") if d.strip() in ("MO", "TU", "WE", "TH", "FR", "SA", "SU")]
        elif k == "COUNT" and v.isdigit():
            count = int(v)
    return unit, interval, days, count


def compute_next_occurrence(reminder_doc: Dict[str, Any], reference_utc: Optional[datetime.datetime] = None) -> Optional[datetime.datetime]:
    """
    Computes the next UTC trigger datetime for a recurring reminder (SECOND, MINUTE, HOUR, DAY, WEEK, MONTH, YEAR).
    Can be imported directly by `reminder_scheduler.py` for zero-drift recurring triggers.
    """
    if not reminder_doc.get("isRecurring"):
        return None
    tz_name = reminder_doc.get("timezone") or "Asia/Kolkata"
    try:
        tz = pytz.timezone(tz_name)
    except Exception:
        tz = pytz.timezone("Asia/Kolkata")

    unit = str(reminder_doc.get("repeatUnit") or "NONE").upper()
    interval = int(reminder_doc.get("repeatInterval") or 1)
    if unit == "NONE" and reminder_doc.get("rrule"):
        unit, interval, _, _ = parse_rrule_metadata(reminder_doc.get("rrule"))
    if unit == "NONE":
        return None

    base = reminder_doc.get("scheduledAt")
    if isinstance(base, str):
        base = datetime.datetime.fromisoformat(base.replace("Z", "+00:00"))
    if not isinstance(base, datetime.datetime):
        base = datetime.datetime.now(datetime.timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=datetime.timezone.utc)

    ref = reference_utc or datetime.datetime.now(datetime.timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=datetime.timezone.utc)

    current_local = base.astimezone(tz)
    ref_local = ref.astimezone(tz)

    next_local = _advance_local_by_unit(current_local, unit, interval, tz)
    guard = 0
    while next_local <= ref_local and guard < 1000:
        next_local = _advance_local_by_unit(next_local, unit, interval, tz)
        guard += 1

    return next_local.astimezone(datetime.timezone.utc)


def _extract_json_object(raw_text: str) -> Optional[dict]:
    if not raw_text:
        return None
    cleaned = raw_text.replace("```json", "").replace("```", "").strip()
    decoder = json.JSONDecoder()
    idx, length = 0, len(cleaned)
    while idx < length:
        start = cleaned.find("{", idx)
        if start == -1:
            return None
        try:
            obj, _ = decoder.raw_decode(cleaned, start)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            idx = start + 1
    return None


# ==============================================================================
# 🛡️ DETERMINISTIC OFFLINE HINGLISH / HINDI / ENGLISH FALLBACK PARSER
# Supports: Seconds, Minutes, Hours, Days, Weeks, Months, Years & Repeat
# ==============================================================================
def _clean_task_title(command: str) -> str:
    text = command.strip()
    strip_patterns = [
        r"\b(?:jarvis|saarthi|sarthi|hey|ok|please|kripya|mujhe|muze|mera|meri|mere|ek)\b",
        r"\b(?:reminder|remind\s+me|yaad\s+dila(?:na|do|dena)?|alarm|set\s+(?:a\s+)?reminder|laga\s*do|lagao|bata\s*dena|batana)\b",
        r"\b(?:har|every|each|repeat|bar\s*bar|daily|roz|rozana|weekly|monthly|yearly|annually|hourly)\b",
        r"\b\d+\s*(?:sec(?:ond)?s?|सेकंड|min(?:ute)?s?|मिनट|hr?s?|hours?|ghant[ae]|घंट[ेा]|days?|din|दिन|weeks?|haft[ae]|months?|mahin[ae]|years?|saal|साल)\s*(?:baad|bad|mein|me|ke\s+baad|later|from\s+now)?\b",
        r"\b(?:aaj|kal|parso|today|tomorrow|subah|shaam|sham|raat|dopahar|morning|evening|night|afternoon)\b",
        r"\b(?:at\s+)?\d{1,2}(?::\d{2})?\s*(?:am|pm|baje|बजे)\b",
        r"\b(?:ki|ko|ke|ka|on|in|after|for|to|par|pe)\b\s*$",
    ]
    cleaned = text
    for pat in strip_patterns:
        cleaned = re.sub(pat, " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.-:;")
    return cleaned if len(cleaned) >= 2 else text[:100]


def _deterministic_parse_reminder(command: str, tz) -> Dict[str, Any]:
    now_local = datetime.datetime.now(tz)
    low = command.lower().strip()

    # 1. Detect Repeat Intent (Hinglish / Hindi / English)
    is_recurring = bool(re.search(
        r"\b(every|each|repeat|recurring|daily|weekly|monthly|yearly|annually|hourly|minutely|secondly|har\s+roz|rozana|roz|har\s+\d*\s*(?:sec|second|min|minute|hr|hour|ghant|day|din|week|haft|month|mahin|year|saal|somwar|mangalwar|budhwar|guruwar|shukrawar|shaniwar|raviwar|mon|tue|wed|thu|fri|sat|sun)|प्रतिदिन|हर\s+)\b",
        low,
    ))

    # 2. Extract Granular Offsets (Seconds, Minutes, Hours, Days, Weeks, Months, Years)
    offsets = {"seconds": 0, "minutes": 0, "hours": 0, "days": 0, "weeks": 0, "months": 0, "years": 0}
    unit_patterns = [
        ("seconds", r"(\d+)\s*(?:sec(?:ond)?s?|सेकंड)\b"),
        ("minutes", r"(\d+)\s*(?:min(?:ute)?s?|मिनट)\b"),
        ("hours", r"(\d+)\s*(?:hrs?|hours?|ghant[ae]|घंट[ेा])\b"),
        ("days", r"(\d+)\s*(?:days?|din|दिन)\b"),
        ("weeks", r"(\d+)\s*(?:weeks?|haft[ae]|हफ्त[ेा])\b"),
        ("months", r"(\d+)\s*(?:months?|mahin[ae]|महीन[ेा])\b"),
        ("years", r"(\d+)\s*(?:years?|saal|साल)\b"),
    ]
    matched_units: List[Tuple[str, int]] = []
    for field, pat in unit_patterns:
        m = re.search(pat, low)
        if m:
            val = max(1, int(m.group(1)))
            offsets[field] = val
            matched_units.append((field, val))

    # Special Hinglish shortcuts
    if "aadha ghanta" in low or "half hour" in low or "half an hour" in low:
        offsets["minutes"] += 30
        matched_units.append(("minutes", 30))
    elif "dedh ghanta" in low:
        offsets["minutes"] += 90
        matched_units.append(("minutes", 90))

    target_local = now_local
    has_relative_offset = any(v > 0 for v in offsets.values())

    if has_relative_offset:
        if offsets["years"]:
            target_local = tz.localize(_add_years(target_local.replace(tzinfo=None), offsets["years"]))
        if offsets["months"]:
            target_local = tz.localize(_add_months(target_local.replace(tzinfo=None), offsets["months"]))
        target_local = target_local + datetime.timedelta(
            weeks=offsets["weeks"],
            days=offsets["days"],
            hours=offsets["hours"],
            minutes=offsets["minutes"],
            seconds=offsets["seconds"],
        )

    # 3. Relative Day Words (tomorrow / kal / parso)
    if re.search(r"\b(parso|day after tomorrow)\b", low):
        target_local = target_local + datetime.timedelta(days=2)
    elif re.search(r"\b(kal|tomorrow)\b", low) and offsets["days"] == 0:
        target_local = target_local + datetime.timedelta(days=1)

    # 4. Explicit Month + Day (e.g. "5 tarikh", "1 June", "June 1")
    explicit_day = None
    explicit_month = None
    m_tarikh = re.search(r"\b(\d{1,2})\s*(?:tarikh|tareekh|th|st|nd|rd)\b", low)
    if m_tarikh:
        d = int(m_tarikh.group(1))
        if 1 <= d <= 31:
            explicit_day = d
    for m_name, m_num in MONTH_ALIASES.items():
        if re.search(rf"\b{re.escape(m_name)}\b", low):
            explicit_month = m_num
            m_dm = re.search(rf"\b(\d{{1,2}})\s+{re.escape(m_name)}\b|\b{re.escape(m_name)}\s+(\d{{1,2}})\b", low)
            if m_dm:
                d_val = int(m_dm.group(1) or m_dm.group(2))
                if 1 <= d_val <= 31:
                    explicit_day = d_val
            break

    if explicit_month or explicit_day:
        y = target_local.year
        mo = explicit_month or target_local.month
        max_d = calendar.monthrange(y, mo)[1]
        dy = min(explicit_day or target_local.day, max_d)
        naive_dt = target_local.replace(tzinfo=None, year=y, month=mo, day=dy)
        target_local = tz.localize(naive_dt)
        if target_local <= now_local and not has_relative_offset:
            if explicit_month:
                target_local = tz.localize(_add_years(target_local.replace(tzinfo=None), 1))
            else:
                target_local = tz.localize(_add_months(target_local.replace(tzinfo=None), 1))

    # 5. Clock Time Extraction ("7:30 pm", "subah 7 baje", "shaam 6 baje", "raat 10 baje")
    clock_match = re.search(r"\b(\d{1,2})(?::(\d{2}))?(?::(\d{2}))?\s*(am|pm|baje|बजे)\b", low)
    if clock_match:
        hr = int(clock_match.group(1))
        mn = int(clock_match.group(2) or 0)
        sc = int(clock_match.group(3) or 0)
        ampm = (clock_match.group(4) or "").lower()
        if ampm == "pm" and hr < 12:
            hr += 12
        elif ampm == "am" and hr == 12:
            hr = 0
        elif ampm in ("baje", "बजे"):
            if any(w in low for w in ("shaam", "sham", "evening", "raat", "night", "dopahar", "afternoon")) and hr < 12:
                hr += 12
            elif hr < 7 and not any(w in low for w in ("subah", "morning")):
                hr += 12
        hr = min(max(hr, 0), 23)
        mn = min(max(mn, 0), 59)
        sc = min(max(sc, 0), 59)
        target_local = tz.localize(target_local.replace(tzinfo=None, hour=hr, minute=mn, second=sc, microsecond=0))
        if target_local <= now_local and not has_relative_offset and not explicit_month and not explicit_day:
            target_local = target_local + datetime.timedelta(days=1)

    # 6. Determine Repeat Unit, Interval, Weekdays & Count
    repeat_unit = "NONE"
    repeat_interval = 1
    repeat_days = [code for alias, code in WEEKDAY_ALIASES.items() if re.search(rf"\b{re.escape(alias)}\b", low)]
    repeat_days = list(dict.fromkeys(repeat_days))
    if "weekdays" in low:
        repeat_days = ["MO", "TU", "WE", "TH", "FR"]
    elif "weekend" in low:
        repeat_days = ["SA", "SU"]

    count_match = re.search(r"\b(\d+)\s*(?:times|baar|bar|बार)\b", low)
    repeat_count = int(count_match.group(1)) if count_match else None

    if is_recurring:
        field_to_unit = {
            "seconds": "SECOND", "minutes": "MINUTE", "hours": "HOUR",
            "days": "DAY", "weeks": "WEEK", "months": "MONTH", "years": "YEAR",
        }
        if matched_units:
            primary_field, primary_val = matched_units[0]
            repeat_unit = field_to_unit[primary_field]
            repeat_interval = primary_val
        elif repeat_days or any(w in low for w in ("weekly", "haft", "every week")):
            repeat_unit = "WEEK"
        elif any(w in low for w in ("secondly", "every second", "har second", "har sec")):
            repeat_unit = "SECOND"
        elif any(w in low for w in ("minutely", "every minute", "har minute", "har min")):
            repeat_unit = "MINUTE"
        elif any(w in low for w in ("hourly", "every hour", "har ghante", "har ghanta")):
            repeat_unit = "HOUR"
        elif any(w in low for w in ("yearly", "annually", "every year", "har saal")) or explicit_month:
            repeat_unit = "YEAR"
        elif any(w in low for w in ("monthly", "every month", "har mahine", "har mahina")) or explicit_day:
            repeat_unit = "MONTH"
        else:
            repeat_unit = "DAY"

    # Default fallback if no time expression was detected at all -> +10 minutes
    if target_local <= now_local and not has_relative_offset:
        if is_recurring and repeat_unit != "NONE":
            target_local = _advance_local_by_unit(now_local, repeat_unit, repeat_interval, tz)
        else:
            target_local = now_local + datetime.timedelta(minutes=10)

    rrule = build_rrule(
        repeat_unit=repeat_unit,
        repeat_interval=repeat_interval,
        repeat_days=repeat_days,
        by_month_day=explicit_day,
        by_month=explicit_month,
        repeat_count=repeat_count,
    ) if is_recurring else None

    priority = 4 if any(w in low for w in ("urgent", "zaroori", "jaruri", "important", "medicine", "dawai", "bill", "emi", "meeting")) else 3

    return {
        "title": _clean_task_title(command),
        "isRecurring": bool(is_recurring and repeat_unit != "NONE"),
        "repeatUnit": repeat_unit if is_recurring else "NONE",
        "repeatInterval": repeat_interval if is_recurring else 1,
        "repeatDays": repeat_days,
        "repeatCount": repeat_count,
        "rrule": rrule,
        "scheduledAt": target_local.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z"),
        "offsetApplied": offsets,
        "priority": priority,
    }


# ==============================================================================
# ⏰ MAIN ENTRY POINT (100% BACKWARD-COMPATIBLE WITH main.py)
# ==============================================================================
def parse_and_save_reminder(command: str, user_id: str, reminders_col, timezone: str = "Asia/Kolkata"):
    """
    Universal End-to-End Reminder Parser (Mark 53.1):
    Parses natural Hindi/Hinglish/English commands with Second, Minute, Hour, Day, Week, Month, Year & Repeat rules
    using the Universal Auto-Updating Multi-Provider LLM Engine + Deterministic Offline Fallback, and saves to MongoDB.
    """
    if not command or not command.strip():
        return None

    try:
        tz = pytz.timezone(timezone)
    except Exception:
        timezone = "Asia/Kolkata"
        tz = pytz.timezone(timezone)

    now_local_dt = datetime.datetime.now(tz)
    now_local_str = now_local_dt.strftime("%Y-%m-%d %H:%M:%S %Z (%A)")
    now_utc_dt = datetime.datetime.now(datetime.timezone.utc)

    system_prompt = (
        "You are Saarthi AI's Precision Time-Matrix Reminder Parser (ARK PATEL STUDIO, India). "
        "Convert natural Hindi, Hinglish, or English reminder commands into strict JSON supporting "
        "SECOND, MINUTE, HOUR, DAY, WEEK, MONTH, YEAR schedules and recurring repeat rules. "
        "Output ONLY valid JSON with zero Markdown and zero commentary."
    )

    user_prompt = f"""Current Local Time in {timezone}: {now_local_str}
Current UTC Time: {now_utc_dt.strftime('%Y-%m-%dT%H:%M:%SZ')}
User Reminder Command: "{command.strip()}"

Return ONLY a valid JSON object matching this exact schema:
{{
  "title": "Clean concise task name in Hindi/Hinglish/English (e.g., 'Bill pay karna', 'Paani peena')",
  "isRecurring": true or false,
  "repeatUnit": "NONE" or "SECOND" or "MINUTE" or "HOUR" or "DAY" or "WEEK" or "MONTH" or "YEAR",
  "repeatInterval": integer >= 1 (e.g., 30 for every 30 seconds, 2 for every 2 hours, 1 for daily/monthly/yearly),
  "repeatDays": [] or list of RFC5545 weekday codes ["MO","TU","WE","TH","FR","SA","SU"] when weekly,
  "repeatCount": null or positive integer if user asked for fixed repetitions,
  "rrule": "Standard RFC 5545 string if recurring (e.g., 'FREQ=SECONDLY;INTERVAL=30', 'FREQ=MINUTELY;INTERVAL=15', 'FREQ=HOURLY;INTERVAL=2', 'FREQ=DAILY', 'FREQ=WEEKLY;BYDAY=MO,FR', 'FREQ=MONTHLY;BYMONTHDAY=5', 'FREQ=YEARLY;BYMONTH=6;BYMONTHDAY=1'), else null",
  "scheduledAt": "ISO-8601 UTC string for the FIRST occurrence (e.g., '2026-11-29T15:00:00Z')",
  "priority": 1 to 5
}}"""

    data: Optional[Dict[str, Any]] = None
    parser_engine = "DETERMINISTIC_FALLBACK"

    # 1. Primary: Universal Auto-Updating Multi-Provider LLM Engine
    try:
        raw_text, used_engine = reminder_llm.generate_json_text(system_prompt, user_prompt)
        parsed = _extract_json_object(raw_text or "")
        if parsed and parsed.get("scheduledAt"):
            data = parsed
            parser_engine = used_engine
    except Exception as e:
        logger.warning(f"⚠️ Universal LLM reminder parsing fallback triggered: {e}")

    # 2. Zero-Downtime Fallback: Deterministic Granular Parser (Second/Minute/Hour/Day/Week/Month/Year + Repeat)
    deterministic_data = _deterministic_parse_reminder(command, tz)
    if data is None:
        data = deterministic_data
        parser_engine = "DETERMINISTIC_FALLBACK"

    try:
        # Parse & validate scheduledAt UTC timestamp
        raw_iso = str(data.get("scheduledAt") or "").strip()
        try:
            scheduled_utc = datetime.datetime.fromisoformat(raw_iso.replace("Z", "+00:00"))
            if scheduled_utc.tzinfo is None:
                scheduled_utc = scheduled_utc.replace(tzinfo=datetime.timezone.utc)
            else:
                scheduled_utc = scheduled_utc.astimezone(datetime.timezone.utc)
        except Exception:
            scheduled_utc = datetime.datetime.fromisoformat(deterministic_data["scheduledAt"].replace("Z", "+00:00"))

        # Normalize recurring metadata & guarantee valid RFC 5545 RRULE across all 7 units
        is_recurring = bool(data.get("isRecurring", False))
        rrule_raw = data.get("rrule")
        rrule_str = str(rrule_raw).strip() if rrule_raw else None

        repeat_unit = str(data.get("repeatUnit") or "NONE").upper().strip()
        if repeat_unit not in VALID_REPEAT_UNITS:
            repeat_unit = "NONE"

        try:
            repeat_interval = max(1, int(data.get("repeatInterval") or 1))
        except Exception:
            repeat_interval = 1

        raw_days = data.get("repeatDays") if isinstance(data.get("repeatDays"), list) else []
        repeat_days = [str(d).upper().strip() for d in raw_days if str(d).upper().strip() in ("MO", "TU", "WE", "TH", "FR", "SA", "SU")]

        repeat_count = data.get("repeatCount")
        try:
            repeat_count = int(repeat_count) if repeat_count is not None and int(repeat_count) > 0 else None
        except Exception:
            repeat_count = None

        # Cross-sync repeatUnit/repeatInterval <-> rrule so they never mismatch
        if is_recurring:
            if repeat_unit == "NONE" and rrule_str:
                ru, ri, rd, rc = parse_rrule_metadata(rrule_str)
                repeat_unit = ru
                repeat_interval = ri
                if not repeat_days:
                    repeat_days = rd
                if repeat_count is None:
                    repeat_count = rc
            if repeat_unit == "NONE" and deterministic_data.get("repeatUnit") != "NONE":
                repeat_unit = deterministic_data["repeatUnit"]
                repeat_interval = deterministic_data["repeatInterval"]
                repeat_days = repeat_days or deterministic_data.get("repeatDays", [])

            sched_local = scheduled_utc.astimezone(tz)
            if not rrule_str and repeat_unit != "NONE":
                rrule_str = build_rrule(
                    repeat_unit=repeat_unit,
                    repeat_interval=repeat_interval,
                    repeat_days=repeat_days,
                    by_month_day=sched_local.day if repeat_unit in ("MONTH", "YEAR") else None,
                    by_month=sched_local.month if repeat_unit == "YEAR" else None,
                    repeat_count=repeat_count,
                )
            if repeat_unit == "NONE":
                is_recurring = False
                rrule_str = None
        else:
            repeat_unit = "NONE"
            repeat_interval = 1
            repeat_days = []
            repeat_count = None
            rrule_str = None

        # Guard against accidentally scheduling in the past (allow 3s network jitter for short second reminders)
        if scheduled_utc < (now_utc_dt - datetime.timedelta(seconds=3)):
            if is_recurring and repeat_unit != "NONE":
                advanced = compute_next_occurrence(
                    {
                        "isRecurring": True,
                        "timezone": timezone,
                        "repeatUnit": repeat_unit,
                        "repeatInterval": repeat_interval,
                        "rrule": rrule_str,
                        "scheduledAt": scheduled_utc,
                    },
                    reference_utc=now_utc_dt,
                )
                if advanced:
                    scheduled_utc = advanced
            else:
                scheduled_utc = datetime.datetime.fromisoformat(deterministic_data["scheduledAt"].replace("Z", "+00:00"))

        try:
            priority = min(5, max(1, int(data.get("priority") or 3)))
        except Exception:
            priority = 3

        title = str(data.get("title") or "").strip() or deterministic_data["title"]
        scheduled_local_iso = scheduled_utc.astimezone(tz).isoformat()

        # MongoDB Document (100% backward-compatible fields + Full Time Matrix Repeat Schema)
        reminder_doc = {
            "userId": user_id,
            "title": title,
            "isRecurring": is_recurring,
            "rrule": rrule_str,
            "repeatUnit": repeat_unit,
            "repeatInterval": repeat_interval,
            "repeatDays": repeat_days,
            "repeatCount": repeat_count,
            "priority": priority,
            "timezone": timezone,
            "scheduledAt": scheduled_utc,
            "scheduledAtLocal": scheduled_local_iso,
            "offsetApplied": deterministic_data.get("offsetApplied", {}),
            "rawCommand": command.strip(),
            "parserEngine": parser_engine,
            "status": "PENDING",
            "retryCount": 0,
            "createdAt": now_utc_dt,
            "updatedAt": now_utc_dt,
        }

        if reminders_col is not None:
            reminders_col.insert_one(reminder_doc)
        logger.info(
            f"✅ Reminder Saved [{parser_engine}]: '{reminder_doc['title']}' | "
            f"At={scheduled_local_iso} | Recurring={is_recurring} ({repeat_unit} x{repeat_interval} | {rrule_str})"
        )
        return reminder_doc

    except Exception as e:
        logger.error(f"🔴 Reminder Save / Normalization Error: {e}")
        return None
