import os
import hmac
import time
import logging
import json
import datetime
import pytz
import requests
import re
import base64
import io
import wave
import struct
import asyncio
import tempfile
import subprocess
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional, Tuple
from fastapi import (
    FastAPI, HTTPException, WebSocket, WebSocketDisconnect, Header, Depends, Request
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, JSONResponse
from pydantic import BaseModel, Field
from groq import AsyncGroq
from dotenv import load_dotenv
from duckduckgo_search import DDGS
from bson import ObjectId
import cloudinary
import cloudinary.uploader
import firebase_admin
from firebase_admin import credentials, messaging

try:
    from openai import AsyncOpenAI
except ImportError:
    AsyncOpenAI = None

# 🚀 BRAIN MODULES (100% Preserved)
from weather_brain.weather_engine import get_live_weather, analyze_weather_threats
from crypto_brain.crypto_engine import get_crypto_price
from news_brain.news_engine import get_latest_news
from stock_brain.stock_engine import get_stock_price
from devops_brain.devops_engine import check_server_health
from creator_brain.media_engine import generate_image_hf
from mail_brain.mail_engine import check_unread_emails
from iot_brain.iot_engine import trigger_iot_webhook
from publisher_brain.publisher_engine import check_app_status
from studio_brain.studio_engine import check_render_status
from sentinel_brain.sentinel_engine import run_security_scan
from research_brain.research_engine import deep_research

# 🧠 MONGO BRAIN & SCHEDULER (100% Preserved)
from mongo_brain.mongo_engine import init_mongo_engine
try:
    from reminder_scheduler import start_reminder_scheduler
except ImportError:
    try:
        from mongo_brain.reminder_scheduler import start_reminder_scheduler
    except ImportError:
        start_reminder_scheduler = None

# ⏰ REMINDER NLP PARSER (100% Preserved)
try:
    from reminder_parser import parse_and_save_reminder
except ImportError:
    try:
        from mongo_brain.reminder_parser import parse_and_save_reminder
    except ImportError:
        parse_and_save_reminder = None

# ==========================================
# 🪵 LOGS SETUP (Zero-Leak Production Hygiene)
# ==========================================
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

# Silence verbose HTTP client loggers so outbound URLs/headers never clutter or leak in Render logs
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("urllib3").setLevel(logging.WARNING)

load_dotenv()

START_TIME = time.time()
latest_remote_command = None


def _redact_secrets(text: str) -> str:
    """Masks accidental query keys or Bearer tokens before writing any log message."""
    cleaned = re.sub(r"([?&](?:key|api_key|token)=)[^&\s'\"]+", r"\1***", str(text or ""), flags=re.IGNORECASE)
    cleaned = re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]+", r"\1***", cleaned, flags=re.IGNORECASE)
    return cleaned


def _verify_saarthi_key(candidate: Optional[str]) -> bool:
    if not SAARTHI_API_KEY:
        return True
    if not candidate:
        return False
    return hmac.compare_digest(candidate.strip(), SAARTHI_API_KEY.strip())


# ==========================================
# 🔥 FIREBASE ADMIN SETUP
# ==========================================
try:
    if os.path.exists("firebase-credentials.json"):
        cred = credentials.Certificate("firebase-credentials.json")
        firebase_admin.initialize_app(cred)
        logger.info("🟢 Firebase Admin SDK Initialized!")
    else:
        logger.warning("⚠️ firebase-credentials.json not found!")
except Exception as e:
    logger.error(f"🔴 Firebase Admin Error: {_redact_secrets(str(e))}")

cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET")
)

N8N_WEBHOOK_URL = os.getenv("N8N_WEBHOOK_URL")
FCM_TARGET_TOKEN = os.getenv("FCM_TARGET_TOKEN")
NEON_DB_URL = os.getenv("NEON_DB_URL")
VECTOR_SERVER_URL = os.getenv("VECTOR_SERVER_URL")
WEATHER_API_KEY = os.getenv("WEATHER_API_KEY")
SAARTHI_API_KEY = os.getenv("SAARTHI_API_KEY")

RATE_LIMIT_WINDOW = 60
RATE_LIMIT_MAX_REQUESTS = 40
RATE_LIMIT_EXEMPT_PATHS = {"/", "/health"}
_request_log = defaultdict(deque)

LLM_CALL_TIMEOUT = 25
MAX_IMAGE_B64_CHARS = 6_000_000
MAX_VISION_IMAGES = 3


# ==============================================================================
# 🧠🌍⚡ UNIVERSAL SELF-HEALING AUTO-UPDATING LLM ORCHESTRATOR (Mark 53.2 — 29 Nov 2026)
# - Live `/models` auto-discovery for Text, Vision & STT (6h TTL + Failure Auto-Heal)
# - Verified Nov 29, 2026 Seeds: OpenAI GPT-6, Claude 5.5/Fable 5.2, Grok 4.7,
#   Mistral 4, DeepSeek Flash/V4-Pro, Groq GPT-OSS/Qwen3.8-27b, Gemini 3.8/3.6/3.5-lite
# - Official `x-goog-api-key` Header Auth for Gemini (zero URL key exposure)
# - Multi-Key Pendulum Cycling (`GROQ_API_KEYS`, `GEMINI_API_KEYS`, etc.)
# - Zero-Resurrection Dead-Model Purge + `:batch` Filter + 5-Min 503 Quarantine + 402 Guard
# - 8-Provider Dual-View Multi-Image Vision (Wide Scene + Focused E.D.I.T.H. Close-Up)
# ==============================================================================
class UniversalLLMOrchestrator:
    AUTO_SYNC_TTL_SEC = 6 * 60 * 60       # 6 hours background refresh
    HEAL_COOLDOWN_SEC = 60                # 60s anti-spam guard for failure-triggered live sync
    SHORT_RPM_COOLDOWN_SEC = 120          # 2 min cooldown on 429 burst
    DAILY_QUOTA_COOLDOWN_SEC = 25 * 60    # 25 min cooldown on RPD/auth errors
    BROKEN_MODEL_TTL_SEC = 60 * 60        # 1 hour quarantine for inaccessible models
    OVERLOADED_503_TTL_SEC = 5 * 60       # 5 min quarantine for 503 overloaded models

    # Retired / decommissioned models as of 29 Nov 2026 (must NEVER resurrect into live pools)
    DECOMMISSIONED_MODELS = {
        "meta-llama/llama-4-maverick-17b-128e-instruct",
        "meta-llama/llama-4-scout-17b-16e-instruct",
        "qwen/qwen3.6-27b",
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
        "gemma2-9b-it",
        "llama-3.2-11b-vision-preview",
        "llama-3.2-90b-vision-preview",
        "llama3-70b-8192",
        "llama3-8b-8192",
        "mixtral-8x7b-32768",
        "deepseek-v4-flash",
        "deepseek-chat",
        "deepseek-reasoner",
        "gemini-1.5-flash",
        "gemini-1.5-pro",
        "gemini-1.0-pro",
        "gemini-pro-vision",
        "claude-3-7-sonnet-latest",
        "claude-3-5-sonnet-latest",
        "claude-3-5-haiku-latest",
        "claude-3-opus-latest",
        "pixtral-large-latest",
        "pixtral-large-2411",
        "mistral-medium-latest",
    }

    NON_CHAT_KEYWORDS = (
        "embedding", "embed", "whisper", "tts", "audio", "speech", "transcribe",
        "orpheus", "canopylabs", "playai", "kokoro", "prompt-guard", "safeguard",
        "dall-e", "imagen", "veo", "flux", "stable-diffusion", "moderation",
        "guard", "rerank", "bge-", "aqa", "bison", "gecko", "text-bison",
        "davinci", "babbage", "curie", "ada", "realtime", "sora", "lyria",
        "allam-2-7b", ":batch"
    )

    PROVIDER_SPECS: List[Dict[str, Any]] = [
        {
            "id": "GROQ",
            "name": "Groq Cloud LPU",
            "env_keys": ("GROQ_API_KEYS", "GROQ_API_KEY"),
            "base_url": "https://api.groq.com/openai/v1",
            "discovery_url": "https://api.groq.com/openai/v1/models",
            "auth_type": "BEARER",
            "supports_tools": True,
            "default_text": [
                "openai/gpt-oss-120b",
                "openai/gpt-oss-20b",
                "qwen/qwen3.8-27b",
                "qwen/qwen3-32b",
                "groq/compound",
                "groq/compound-mini",
            ],
            "default_vision": [
                "qwen/qwen3.8-27b",
                "meta-models/muse-spark-open",
            ],
            "default_stt": [
                "whisper-large-v3-turbo",
                "whisper-large-v3",
            ],
        },
        {
            "id": "GEMINI",
            "name": "Google Gemini",
            "env_keys": ("GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY"),
            "base_url": "https://generativelanguage.googleapis.com/v1beta/models",
            "discovery_url": "https://generativelanguage.googleapis.com/v1beta/models",
            "auth_type": "GEMINI_HEADER",
            "supports_tools": False,
            "default_text": [
                "gemini-3.8-flash",
                "gemini-3.6-flash",
                "gemini-3.5-flash-lite",
                "gemini-2.5-flash-lite",
                "gemini-2.5-pro",
                "gemini-2.5-flash",
            ],
            "default_vision": [
                "gemini-3.8-flash",
                "gemini-3.6-flash",
                "gemini-3.5-flash-lite",
                "gemini-2.5-flash-lite",
                "gemini-2.5-pro",
                "gemini-2.5-flash",
            ],
            "default_stt": [],
        },
        {
            "id": "DEEPSEEK",
            "name": "DeepSeek AI",
            "env_keys": ("DEEPSEEK_API_KEYS", "DEEPSEEK_API_KEY"),
            "base_url": "https://api.deepseek.com/v1",
            "discovery_url": "https://api.deepseek.com/models",
            "auth_type": "BEARER",
            "supports_tools": True,
            "default_text": ["deepseek-flash", "deepseek-v4-pro"],
            "default_vision": ["deepseek-flash"],
            "default_stt": [],
        },
        {
            "id": "OPENROUTER",
            "name": "OpenRouter",
            "env_keys": ("OPENROUTER_API_KEYS", "OPENROUTER_API_KEY"),
            "base_url": "https://openrouter.ai/api/v1",
            "discovery_url": "https://openrouter.ai/api/v1/models",
            "auth_type": "BEARER",
            "supports_tools": True,
            "default_text": [
                "openrouter/auto",
                "google/gemini-3.6-flash",
                "google/gemini-2.5-flash",
                "deepseek/deepseek-flash",
                "anthropic/claude-sonnet-5-5",
                "openai/gpt-6.2-sol",
            ],
            "default_vision": [
                "google/gemini-3.6-flash",
                "google/gemini-2.5-flash",
                "openai/gpt-6.2-sol",
                "anthropic/claude-sonnet-5-5",
            ],
            "default_stt": [],
        },
        {
            "id": "OPENAI",
            "name": "OpenAI",
            "env_keys": ("OPENAI_API_KEYS", "OPENAI_API_KEY"),
            "base_url": "https://api.openai.com/v1",
            "discovery_url": "https://api.openai.com/v1/models",
            "auth_type": "BEARER",
            "supports_tools": True,
            "default_text": ["gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna", "gpt-6.2-astra", "o4-mini"],
            "default_vision": ["gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna", "gpt-6.2-astra"],
            "default_stt": ["whisper-1"],
        },
        {
            "id": "ANTHROPIC",
            "name": "Anthropic Claude",
            "env_keys": ("ANTHROPIC_API_KEYS", "ANTHROPIC_API_KEY"),
            "base_url": "https://api.anthropic.com/v1/messages",
            "discovery_url": "https://api.anthropic.com/v1/models",
            "auth_type": "ANTHROPIC_HEADER",
            "supports_tools": False,
            "default_text": [
                "claude-sonnet-5-5",
                "claude-haiku-5-5",
                "claude-opus-5-5",
                "claude-fable-5-2",
                "claude-sonnet-4-20250514",
            ],
            "default_vision": [
                "claude-sonnet-5-5",
                "claude-haiku-5-5",
                "claude-opus-5-5",
                "claude-fable-5-2",
            ],
            "default_stt": [],
        },
        {
            "id": "MISTRAL",
            "name": "Mistral AI",
            "env_keys": ("MISTRAL_API_KEYS", "MISTRAL_API_KEY"),
            "base_url": "https://api.mistral.ai/v1",
            "discovery_url": "https://api.mistral.ai/v1/models",
            "auth_type": "BEARER",
            "supports_tools": True,
            "default_text": [
                "mistral-large-latest",
                "mistral-small-latest",
                "mistral-large-4",
                "mistral-small-2603",
                "codestral-latest",
            ],
            "default_vision": [
                "mistral-large-latest",
                "mistral-small-latest",
                "mistral-large-4",
                "mistral-small-2603",
            ],
            "default_stt": [],
        },
        {
            "id": "XAI_GROK",
            "name": "xAI Grok",
            "env_keys": ("XAI_API_KEYS", "XAI_API_KEY"),
            "base_url": "https://api.x.ai/v1",
            "discovery_url": "https://api.x.ai/v1/models",
            "auth_type": "BEARER",
            "supports_tools": True,
            "default_text": ["grok-4.7", "grok-4.5"],
            "default_vision": ["grok-4.7", "grok-4.5"],
            "default_stt": [],
        },
        {
            "id": "CEREBRAS",
            "name": "Cerebras",
            "env_keys": ("CEREBRAS_API_KEYS", "CEREBRAS_API_KEY"),
            "base_url": "https://api.cerebras.ai/v1",
            "discovery_url": "https://api.cerebras.ai/v1/models",
            "auth_type": "BEARER",
            "supports_tools": True,
            "default_text": ["qwen-3-32b", "llama-3.3-70b"],
            "default_vision": [],
            "default_stt": [],
        },
        {
            "id": "SAMBANOVA",
            "name": "SambaNova",
            "env_keys": ("SAMBANOVA_API_KEYS", "SAMBANOVA_API_KEY"),
            "base_url": "https://api.sambanova.ai/v1",
            "discovery_url": "https://api.sambanova.ai/v1/models",
            "auth_type": "BEARER",
            "supports_tools": True,
            "default_text": ["DeepSeek-V3-0324", "DeepSeek-R1", "Qwen2.5-72B-Instruct"],
            "default_vision": [],
            "default_stt": [],
        },
        {
            "id": "NVIDIA_NIM",
            "name": "Nvidia NIM",
            "env_keys": ("NVIDIA_API_KEYS", "NVIDIA_API_KEY"),
            "base_url": "https://integrate.api.nvidia.com/v1",
            "discovery_url": "https://integrate.api.nvidia.com/v1/models",
            "auth_type": "BEARER",
            "supports_tools": True,
            "default_text": ["deepseek-ai/deepseek-r1", "meta/llama-3.3-70b-instruct"],
            "default_vision": [],
            "default_stt": [],
        },
        {
            "id": "TOGETHER",
            "name": "Together AI",
            "env_keys": ("TOGETHER_API_KEYS", "TOGETHER_API_KEY"),
            "base_url": "https://api.together.xyz/v1",
            "discovery_url": "https://api.together.xyz/v1/models",
            "auth_type": "BEARER",
            "supports_tools": True,
            "default_text": ["deepseek-ai/DeepSeek-R1", "Qwen/Qwen2.5-72B-Instruct-Turbo"],
            "default_vision": [],
            "default_stt": [],
        },
        {
            "id": "FIREWORKS",
            "name": "Fireworks AI",
            "env_keys": ("FIREWORKS_API_KEYS", "FIREWORKS_API_KEY"),
            "base_url": "https://api.fireworks.ai/inference/v1",
            "discovery_url": "https://api.fireworks.ai/inference/v1/models",
            "auth_type": "BEARER",
            "supports_tools": True,
            "default_text": ["accounts/fireworks/models/deepseek-r1", "accounts/fireworks/models/qwen2p5-72b-instruct"],
            "default_vision": [],
            "default_stt": [],
        },
        {
            "id": "PERPLEXITY",
            "name": "Perplexity",
            "env_keys": ("PERPLEXITY_API_KEYS", "PERPLEXITY_API_KEY"),
            "base_url": "https://api.perplexity.ai",
            "discovery_url": "",
            "auth_type": "BEARER",
            "supports_tools": False,
            "default_text": ["sonar-pro", "sonar"],
            "default_vision": [],
            "default_stt": [],
        },
    ]

    def __init__(self):
        self.specs_by_id: Dict[str, Dict[str, Any]] = {s["id"]: s for s in self.PROVIDER_SPECS}
        self.api_keys: Dict[str, List[str]] = {}
        self.key_index: Dict[str, int] = defaultdict(int)
        self.key_dir: Dict[str, int] = defaultdict(lambda: 1)
        self.key_cooldown_until: Dict[str, float] = {}
        self.billing_dead_keys: set = set()

        self.models_catalog: Dict[str, List[str]] = {}
        self.permanently_dead_models: set = set()
        self.temp_broken_until: Dict[str, float] = {}
        self.last_provider_sync: Dict[str, float] = {}
        self.last_heal_sync: Dict[str, float] = {}
        self.last_global_sync: float = 0.0
        self.sync_lock = asyncio.Lock()

        self.ollama_base_url = os.getenv("OLLAMA_BASE_URL", "").strip().rstrip("/")
        self.ollama_api_key = os.getenv("OLLAMA_API_KEY", "").strip()

        self._load_keys_and_seed_models()

    def _is_placeholder_key(self, key: str) -> bool:
        k = (key or "").strip()
        if len(k) < 8:
            return True
        u = k.upper()
        return u.startswith("PASTE_") or u.startswith("YOUR_") or "_HERE" in u

    def _load_keys_and_seed_models(self):
        for spec in self.PROVIDER_SPECS:
            pid = spec["id"]
            collected: List[str] = []
            for env_name in spec["env_keys"]:
                raw = os.getenv(env_name, "")
                if raw:
                    for part in raw.split(","):
                        clean = part.strip().strip('"').strip("'")
                        if clean and not self._is_placeholder_key(clean) and clean not in collected:
                            collected.append(clean)
            self.api_keys[pid] = collected
            self.models_catalog[f"{pid}_TEXT"] = list(spec["default_text"])
            if spec["default_vision"]:
                self.models_catalog[f"{pid}_VISION"] = list(spec["default_vision"])
            if spec["default_stt"]:
                self.models_catalog[f"{pid}_STT"] = list(spec["default_stt"])

        if self.ollama_base_url:
            self.models_catalog["OLLAMA_TEXT"] = ["llama3.3", "qwen2.5", "llama3.1"]

    def get_usable_keys(self, provider: str) -> List[str]:
        keys = self.api_keys.get(provider, [])
        return [k for k in keys if f"{provider}::{k}" not in self.billing_dead_keys]

    def _is_key_in_cooldown(self, provider: str, key: str) -> bool:
        ck = f"{provider}::{key}"
        until = self.key_cooldown_until.get(ck)
        if not until:
            return False
        if time.time() >= until:
            self.key_cooldown_until.pop(ck, None)
            return False
        return True

    def _step_pendulum(self, pos: int, direction: int, size: int) -> Tuple[int, int]:
        if size <= 1:
            return 0, 1
        next_pos = pos + direction
        next_dir = direction
        if next_pos >= size:
            next_pos = max(0, size - 2)
            next_dir = -1
        elif next_pos < 0:
            next_pos = min(size - 1, 1)
            next_dir = 1
        return next_pos, next_dir

    def get_current_key(self, provider: str) -> str:
        usable = self.get_usable_keys(provider)
        if not usable:
            return ""
        pos = self.key_index[provider] % len(usable)
        direction = self.key_dir[provider]
        for _ in range(len(usable) * 2):
            candidate = usable[pos]
            if not self._is_key_in_cooldown(provider, candidate):
                self.key_index[provider] = pos
                self.key_dir[provider] = direction
                return candidate
            pos, direction = self._step_pendulum(pos, direction, len(usable))
        soonest_idx = min(range(len(usable)), key=lambda idx: self.key_cooldown_until.get(f"{provider}::{usable[idx]}", 0.0))
        self.key_index[provider] = soonest_idx
        return usable[soonest_idx]

    def cycle_key_pendulum(self, provider: str) -> str:
        usable = self.get_usable_keys(provider)
        if not usable:
            return ""
        if len(usable) == 1:
            self.key_index[provider] = 0
            return usable[0]
        pos = self.key_index[provider] % len(usable)
        direction = self.key_dir[provider]
        chosen = pos
        for _ in range(len(usable) * 2):
            pos, direction = self._step_pendulum(pos, direction, len(usable))
            chosen = pos
            if not self._is_key_in_cooldown(provider, usable[pos]):
                break
        self.key_index[provider] = chosen
        self.key_dir[provider] = direction
        return usable[chosen]

    def mark_key_billing_dead(self, provider: str, key: str, detail: str = ""):
        if key:
            ck = f"{provider}::{key}"
            self.billing_dead_keys.add(ck)
            self.key_cooldown_until.pop(ck, None)
            logger.warning(f"💳🚫 [{provider} 402 SESSION-SKIP] Key (...{key[-4:]}) skipped for session: {_redact_secrets(detail)[:120]}")
        self.cycle_key_pendulum(provider)

    def mark_key_exhausted(self, provider: str, key: str, err_text: str = ""):
        if self.is_billing_error(0, err_text):
            self.mark_key_billing_dead(provider, key, err_text)
            return
        low = err_text.lower()
        is_daily = any(t in low for t in ("per day", "daily", "insufficient_quota", "invalid api key", "api_key_invalid"))
        cooldown = self.DAILY_QUOTA_COOLDOWN_SEC if is_daily else self.SHORT_RPM_COOLDOWN_SEC
        if key:
            self.key_cooldown_until[f"{provider}::{key}"] = time.time() + cooldown
        logger.warning(f"⏳ [{provider} COOLDOWN] Key (...{key[-4:] if key else 'NONE'}) cooled {cooldown // 60}m. Pendulum cycling...")
        self.cycle_key_pendulum(provider)

    @staticmethod
    def _extract_http_code(exc: Exception) -> int:
        code = getattr(exc, "status_code", None)
        if isinstance(code, int):
            return code
        resp = getattr(exc, "response", None)
        if resp is not None and isinstance(getattr(resp, "status_code", None), int):
            return resp.status_code
        m = re.search(r"Error code:\s*(\d{3})", str(exc))
        return int(m.group(1)) if m else 0

    @staticmethod
    def is_billing_error(code: int, text: str) -> bool:
        if code == 402:
            return True
        low = (text or "").lower()
        return any(k in low for k in (
            "payment required", "insufficient balance", "insufficient_balance",
            "credit balance is too low", "out of credits", "billing_not_active",
            "account_deactivated"
        ))

    @staticmethod
    def is_quota_or_auth_error(code: int, text: str) -> bool:
        if code in (401, 402, 403, 429):
            return True
        low = (text or "").lower()
        return any(k in low for k in (
            "resource_exhausted", "rate_limit", "quota", "insufficient_quota",
            "tokens per day", "requests per day", "api_key_invalid", "invalid api key"
        ))

    @staticmethod
    def is_model_unavailable_or_deprecated(code: int, text: str) -> bool:
        if code == 404:
            return True
        low = (text or "").lower()
        return any(k in low for k in (
            "decommissioned", "deprecated", "model_not_found", "does not exist",
            "not found for api version", "is not found for api"
        ))

    def is_model_specific_failure(self, code: int, text: str) -> bool:
        if self.is_model_unavailable_or_deprecated(code, text):
            return True
        low = (text or "").lower()
        has_model = "model" in low
        return any(k in low for k in (
            "limit: 0", "limit\": 0", "does not have access to model",
            "model is not supported", "unsupported model", "invalid model",
            "not available on your", "not available for your",
            "permission denied on model", "content must be a string"
        )) or (code == 400 and has_model) or (code == 403 and has_model and "api_key_invalid" not in low)

    @staticmethod
    def is_single_image_only_error(code: int, text: str) -> bool:
        if code != 400:
            return False
        low = (text or "").lower()
        return any(k in low for k in (
            "at most 1 image", "only 1 image", "single image",
            "maximum number of images", "too many images"
        ))

    def _is_model_dead(self, category: str, model_id: str) -> bool:
        low = model_id.strip().lower()
        return low in self.DECOMMISSIONED_MODELS or f"{category.lower()}::{low}" in self.permanently_dead_models

    def _is_model_temp_broken(self, category: str, model_id: str) -> bool:
        ck = f"{category}::{model_id}"
        until = self.temp_broken_until.get(ck)
        if not until:
            return False
        if time.time() >= until:
            self.temp_broken_until.pop(ck, None)
            return False
        return True

    def mark_model_overloaded_503(self, category: str, model_id: str):
        self.temp_broken_until[f"{category}::{model_id}"] = time.time() + self.OVERLOADED_503_TTL_SEC
        logger.warning(f"⏳ [503 OVERLOAD QUARANTINE] '{model_id}' in {category} skipped for 5 min.")

    def _evict_dead_model(self, category: str, model_id: str, permanent: bool):
        self.temp_broken_until[f"{category}::{model_id}"] = time.time() + self.BROKEN_MODEL_TTL_SEC
        if permanent:
            self.permanently_dead_models.add(f"{category.lower()}::{model_id.strip().lower()}")
            cur = self.models_catalog.get(category, [])
            self.models_catalog[category] = [m for m in cur if m.lower() != model_id.lower()]

    def get_healthy_models(self, category: str) -> List[str]:
        stored = self.models_catalog.get(category, [])
        return [m for m in stored if not self._is_model_dead(category, m) and not self._is_model_temp_broken(category, m)]

    # --------------------------------------------------------------------------
    # 🔄 LIVE `/models` DISCOVERY, GEN-2026 SCORING & SELF-HEALING AUTO-UPDATE
    # --------------------------------------------------------------------------
    @staticmethod
    def _score_gemini_model(model_id: str) -> int:
        low = model_id.lower()
        score = 0
        m = re.search(r"gemini-(\d+)(?:\.(\d+))?", low)
        if m:
            major = int(m.group(1))
            minor = int(m.group(2) or 0)
            score += (major * 1000) + (minor * 100)
        if "flash" in low and "lite" not in low:
            score += 80
        elif "pro" in low:
            score += 60
        elif "flash-lite" in low:
            score += 50
        if any(tag in low for tag in ("hydrogen", "alpha", "exp", "preview")):
            score -= 1500
        if "latest" in low:
            score += 10
        return score

    @staticmethod
    def _score_generic_model(model_id: str) -> int:
        low = model_id.lower()
        score = 0
        if "gpt-oss-120b" in low:
            score += 860
        elif "gpt-oss-20b" in low:
            score += 780
        elif "gpt-oss" in low:
            score += 740

        if "deepseek-flash" in low:
            score += 920
        elif "deepseek-v4-pro" in low:
            score += 890

        m = re.search(r"(?:gpt|llama|claude|grok|qwen|mistral|command|deepseek|o)[-\s_v]*(\d+)(?:[.p-](\d+))?", low)
        if m:
            major = min(int(m.group(1)), 20)
            minor = min(int(m.group(2) or 0), 9)
            score += (major * 200) + (minor * 25)

        if any(t in low for t in ("sol", "terra", "astra", "luna")):
            score += 85
        if any(t in low for t in ("fable", "sonnet", "opus", "pro", "large")):
            score += 70
        if any(t in low for t in ("120b", "70b", "72b", "405b")):
            score += 60
        if any(t in low for t in ("versatile", "latest", "instant", "chat", "r1")):
            score += 40
        if any(t in low for t in ("preview", "exp")):
            score -= 15
        return score

    def _is_multimodal_vision_model(self, provider_id: str, model_id: str, raw_obj: Optional[dict]) -> bool:
        low = model_id.lower()
        if low in self.DECOMMISSIONED_MODELS:
            return False
        if any(kw in low for kw in self.NON_CHAT_KEYWORDS):
            return False
        if "gpt-oss" in low:
            return False

        if raw_obj:
            meta_blob = json.dumps({
                "modalities": raw_obj.get("modalities"),
                "input_modalities": raw_obj.get("input_modalities"),
                "capabilities": raw_obj.get("capabilities"),
                "architecture": raw_obj.get("architecture"),
            }).lower()
            if "image" in meta_blob or '"vision": true' in meta_blob:
                return True

        if any(t in low for t in ("vision", "-vl", "vl-", "llava", "pixtral", "muse-spark")):
            return True

        if provider_id == "GROQ":
            return bool(re.search(r"qwen3\.(?:[89]|\d{2})|qwen[4-9]", low)) or "llama-5" in low or "llama-6" in low
        if provider_id == "OPENAI":
            return bool(re.search(r"gpt-[5-9]", low)) or any(t in low for t in ("gpt-4o", "gpt-4.1", "omni"))
        if provider_id == "ANTHROPIC":
            return bool(re.search(r"claude-(?:sonnet|opus|haiku|fable)-[4-9]", low))
        if provider_id == "XAI_GROK":
            return bool(re.search(r"grok-[4-9]", low))
        if provider_id == "MISTRAL":
            return bool(re.search(r"mistral-(?:large|small)-(?:[4-9]|26|latest)", low))
        if provider_id == "DEEPSEEK":
            return "deepseek-flash" in low or bool(re.search(r"deepseek-v[4-9]", low))
        if provider_id == "OPENROUTER":
            return (
                bool(re.search(r"gpt-[5-9]|grok-[4-9]|claude-(?:sonnet|opus|haiku|fable)-[4-9]", low))
                or any(t in low for t in ("gpt-4o", "gpt-4.1", "gemini-2.5", "gemini-3", "deepseek-flash"))
            )
        return False

    def _fetch_provider_models_blocking(self, spec: Dict[str, Any], api_key: str) -> Tuple[int, str]:
        url = spec["discovery_url"]
        auth_type = spec["auth_type"]
        headers: Dict[str, str] = {}
        if auth_type in ("GEMINI_HEADER", "GEMINI_QUERY"):
            headers = {"x-goog-api-key": api_key}
        elif auth_type == "ANTHROPIC_HEADER":
            headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
        elif api_key:
            headers = {"Authorization": f"Bearer {api_key}"}

        resp = requests.get(url, headers=headers, timeout=15)
        return resp.status_code, resp.text or ""

    async def sync_provider_models_live(self, provider_id: str, override_key: Optional[str] = None) -> Dict[str, int]:
        spec = self.specs_by_id.get(provider_id)
        if not spec or not spec.get("discovery_url"):
            return {}

        api_key = override_key or self.get_current_key(provider_id)
        if not api_key and provider_id != "OPENROUTER":
            return {}

        try:
            code, body = await asyncio.to_thread(self._fetch_provider_models_blocking, spec, api_key)
        except Exception as e:
            logger.warning(f"⚠️ Live model sync network error for {provider_id}: {_redact_secrets(str(e))}")
            return {}

        if code < 200 or code >= 300:
            if self.is_billing_error(code, body):
                self.mark_key_billing_dead(provider_id, api_key, body)
            elif self.is_quota_or_auth_error(code, body) and len(self.get_usable_keys(provider_id)) > 1:
                self.mark_key_exhausted(provider_id, api_key, body)
            logger.warning(f"⚠️ Model discovery skipped for {spec['name']} (HTTP {code})")
            return {}

        discovered_text: List[str] = []
        discovered_vision: List[str] = []
        discovered_stt: List[str] = []
        all_live_lower: set = set()

        try:
            parsed = json.loads(body)
        except Exception:
            return {}

        if provider_id == "GEMINI":
            models_arr = parsed.get("models", []) if isinstance(parsed, dict) else []
            candidates = []
            for obj in models_arr:
                if not isinstance(obj, dict):
                    continue
                raw_name = str(obj.get("name", "")).removeprefix("models/").strip()
                if not raw_name:
                    continue
                low = raw_name.lower()
                all_live_lower.add(low)
                if not low.startswith("gemini-") or low in self.DECOMMISSIONED_MODELS:
                    continue
                if any(kw in low for kw in self.NON_CHAT_KEYWORDS):
                    continue
                if any(skip in low for skip in ("-001", "exp-0", "tuning")):
                    continue
                if "generateContent" in (obj.get("supportedGenerationMethods") or []):
                    candidates.append(raw_name)
            ranked = sorted(dict.fromkeys(candidates), key=self._score_gemini_model, reverse=True)
            discovered_text = ranked[:20]
            discovered_vision = [m for m in ranked if "thinking" not in m.lower()][:15]
        elif provider_id == "OPENROUTER":
            arr = parsed.get("data", []) if isinstance(parsed, dict) else []
            free_models, premium_models, vision_models = [], [], []
            for obj in arr:
                if not isinstance(obj, dict):
                    continue
                mid = str(obj.get("id", "")).strip()
                if not mid:
                    continue
                low = mid.lower()
                all_live_lower.add(low)
                if low in self.DECOMMISSIONED_MODELS or any(kw in low for kw in self.NON_CHAT_KEYWORDS):
                    continue
                if self._is_multimodal_vision_model(provider_id, mid, obj):
                    vision_models.append(mid)
                if low.endswith(":free"):
                    free_models.append(mid)
                elif any(t in low for t in ("gemini", "claude", "gpt-", "deepseek", "grok")):
                    premium_models.append(mid)
            discovered_text = (
                ["openrouter/auto"]
                + sorted(dict.fromkeys(free_models), key=self._score_generic_model, reverse=True)[:8]
                + sorted(dict.fromkeys(premium_models), key=self._score_generic_model, reverse=True)[:8]
            )
            discovered_vision = sorted(dict.fromkeys(vision_models), key=self._score_generic_model, reverse=True)[:10]
        else:
            arr = parsed if isinstance(parsed, list) else (parsed.get("data") or parsed.get("models") or [])
            candidates = []
            raw_by_id: Dict[str, dict] = {}
            for obj in arr:
                if not isinstance(obj, dict):
                    continue
                mid = str(obj.get("id") or obj.get("name") or "").strip()
                if not mid:
                    continue
                low = mid.lower()
                all_live_lower.add(low)
                if obj.get("active") is False:
                    continue
                if low in self.DECOMMISSIONED_MODELS:
                    continue
                if "whisper" in low:
                    discovered_stt.append(mid)
                    continue
                if any(kw in low for kw in self.NON_CHAT_KEYWORDS):
                    continue
                if provider_id == "OPENAI" and not any(low.startswith(p) for p in ("gpt-", "o1", "o3", "o4", "o5", "o6")):
                    continue
                candidates.append(mid)
                raw_by_id[mid] = obj

            ranked = sorted(dict.fromkeys(candidates), key=self._score_generic_model, reverse=True)
            discovered_text = ranked[:25]
            discovered_vision = [m for m in ranked if self._is_multimodal_vision_model(provider_id, m, raw_by_id.get(m))][:15]
            if discovered_stt:
                discovered_stt = sorted(dict.fromkeys(discovered_stt), key=lambda x: (0 if "turbo" in x.lower() else 1, -len(x)))

        # ZERO-RESURRECTION UPDATE: Replace category strictly with live-verified models
        summary: Dict[str, int] = {}
        if discovered_text:
            cat = f"{provider_id}_TEXT"
            for m in discovered_text:
                self.permanently_dead_models.discard(f"{cat.lower()}::{m.lower()}")
            self.models_catalog[cat] = discovered_text
            summary["text"] = len(discovered_text)
            logger.info(f"🆕 [AUTO-UPDATE] {cat} ({len(discovered_text)} LIVE) -> Top: {discovered_text[:3]}")

        if discovered_vision:
            cat = f"{provider_id}_VISION"
            for m in discovered_vision:
                self.permanently_dead_models.discard(f"{cat.lower()}::{m.lower()}")
            self.models_catalog[cat] = discovered_vision
            summary["vision"] = len(discovered_vision)
            logger.info(f"👁️ [AUTO-UPDATE] {cat} ({len(discovered_vision)} LIVE) -> Top: {discovered_vision[:3]}")
        elif all_live_lower and spec.get("default_vision"):
            verified_defaults = [m for m in spec["default_vision"] if m.lower() in all_live_lower]
            if verified_defaults:
                self.models_catalog[f"{provider_id}_VISION"] = verified_defaults
                summary["vision"] = len(verified_defaults)

        if discovered_stt:
            cat = f"{provider_id}_STT"
            self.models_catalog[cat] = discovered_stt
            summary["stt"] = len(discovered_stt)
            logger.info(f"🎙️ [AUTO-UPDATE] {cat} ({len(discovered_stt)} LIVE) -> Top: {discovered_stt[:2]}")

        self.last_provider_sync[provider_id] = time.time()
        return summary

    async def sync_ollama_models_live(self) -> int:
        if not self.ollama_base_url or "192.168.X.X" in self.ollama_base_url:
            return 0
        tags_url = self.ollama_base_url.split("/v1")[0].rstrip("/") + "/api/tags"
        try:
            resp = await asyncio.to_thread(requests.get, tags_url, timeout=8)
            if resp.status_code != 200:
                return 0
            models = [str(m.get("name", "")).strip() for m in resp.json().get("models", []) if m.get("name")]
            if models:
                self.models_catalog["OLLAMA_TEXT"] = models[:15]
                logger.info(f"🦙 [AUTO-UPDATE] OLLAMA_TEXT ({len(models)} local): {models[:3]}")
                return len(models)
        except Exception:
            pass
        return 0

    async def sync_all_models_live(self, force: bool = False) -> Dict[str, Any]:
        now = time.time()
        if not force and (now - self.last_global_sync) < self.AUTO_SYNC_TTL_SEC:
            return {"skipped": True, "reason": "Catalog fresh"}

        async with self.sync_lock:
            now = time.time()
            if not force and (now - self.last_global_sync) < self.AUTO_SYNC_TTL_SEC:
                return {"skipped": True, "reason": "Catalog fresh"}

            summary: Dict[str, Any] = {}
            for spec in self.PROVIDER_SPECS:
                pid = spec["id"]
                if not spec.get("discovery_url"):
                    continue
                if not self.get_usable_keys(pid) and pid != "OPENROUTER":
                    continue
                res = await self.sync_provider_models_live(pid)
                if res:
                    summary[pid] = res

            ollama_count = await self.sync_ollama_models_live()
            if ollama_count:
                summary["OLLAMA"] = {"text": ollama_count}

            self.last_global_sync = time.time()
            logger.info(f"✅ [UNIVERSAL MODEL AUTO-UPDATER Mark 53.2] Synced {len(summary)} active providers: {summary}")
            return summary

    async def heal_broken_model(self, provider_id: str, category: str, model_id: str, api_key: str, code: int, err_text: str):
        permanent = self.is_model_unavailable_or_deprecated(code, err_text)
        self._evict_dead_model(category, model_id, permanent=permanent)
        now = time.time()
        if (now - self.last_heal_sync.get(provider_id, 0.0)) < self.HEAL_COOLDOWN_SEC:
            logger.warning(f"🩹 [AUTO-HEAL] Quarantined '{model_id}' in {category} (live sync ran recently).")
            return
        self.last_heal_sync[provider_id] = now
        logger.warning(f"🩹🔄 [AUTO-HEAL] Model '{model_id}' failed (HTTP {code}). Fetching live {provider_id} models...")
        await self.sync_provider_models_live(provider_id, override_key=api_key)

    # --------------------------------------------------------------------------
    # 🔌 CLIENT FACTORIES & PROVIDER CALLERS
    # --------------------------------------------------------------------------
    def _build_async_client(self, provider_id: str, api_key: str):
        if provider_id == "GROQ":
            return AsyncGroq(api_key=api_key)
        if AsyncOpenAI is None:
            return None
        if provider_id == "OLLAMA":
            base = self.ollama_base_url if self.ollama_base_url.endswith("/v1") else f"{self.ollama_base_url}/v1"
            return AsyncOpenAI(api_key=self.ollama_api_key or "ollama", base_url=base)
        spec = self.specs_by_id.get(provider_id)
        if not spec:
            return None
        extra_headers = {"HTTP-Referer": "https://arpatelstudio.com", "X-Title": "Saarthi AI"} if provider_id == "OPENROUTER" else None
        return AsyncOpenAI(api_key=api_key, base_url=spec["base_url"], default_headers=extra_headers)

    @staticmethod
    def _extract_gemini_text(body: str) -> str:
        parsed = json.loads(body)
        candidates = parsed.get("candidates") or []
        if not candidates or not isinstance(candidates[0], dict):
            return ""
        parts = (candidates[0].get("content") or {}).get("parts") or []
        if not parts or not isinstance(parts[0], dict):
            return ""
        return str(parts[0].get("text") or "").strip()

    @staticmethod
    def _extract_anthropic_text(body: str) -> str:
        parsed = json.loads(body)
        blocks = parsed.get("content") or []
        if not blocks or not isinstance(blocks[0], dict):
            return ""
        return str(blocks[0].get("text") or "").strip()

    def _call_gemini_rest_blocking(
        self,
        api_key: str,
        model_id: str,
        system_prompt: str,
        messages: List[dict],
        image_data_urls: Optional[List[str]] = None,
        max_tokens: int = 700,
        temperature: float = 0.7,
    ) -> Tuple[int, str]:
        # Official x-goog-api-key header auth (never exposes API key in URLs or tracebacks)
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent"
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }
        contents = []
        for msg in messages:
            role = msg.get("role", "user")
            if role == "system":
                continue
            gemini_role = "model" if role in ("assistant", "model") else "user"
            content = msg.get("content", "")
            text_val = content if isinstance(content, str) else ""
            if text_val.strip():
                contents.append({"role": gemini_role, "parts": [{"text": text_val}]})

        if image_data_urls:
            if not contents or contents[-1]["role"] != "user":
                contents.append({"role": "user", "parts": [{"text": "Analyze the live image carefully."}]})
            for data_url in image_data_urls[:MAX_VISION_IMAGES]:
                clean_b64 = data_url.split("base64,", 1)[-1]
                clean_b64 = re.sub(r"\s+", "", clean_b64)
                contents[-1]["parts"].append({
                    "inline_data": {"mime_type": "image/jpeg", "data": clean_b64}
                })

        payload: Dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens},
        }
        if system_prompt.strip():
            payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}

        resp = requests.post(url, headers=headers, json=payload, timeout=LLM_CALL_TIMEOUT)
        return resp.status_code, resp.text or ""

    def _call_anthropic_rest_blocking(
        self,
        api_key: str,
        model_id: str,
        system_prompt: str,
        messages: List[dict],
        image_data_urls: Optional[List[str]] = None,
        max_tokens: int = 700,
    ) -> Tuple[int, str]:
        url = "https://api.anthropic.com/v1/messages"
        anth_msgs: List[dict] = []
        for msg in messages:
            role = msg.get("role", "user")
            if role == "system":
                continue
            text_val = msg.get("content", "")
            if isinstance(text_val, str) and text_val.strip():
                anth_msgs.append({"role": "assistant" if role in ("assistant", "model") else "user", "content": text_val})

        if image_data_urls:
            last_text = "Analyze the live image carefully."
            if anth_msgs and anth_msgs[-1]["role"] == "user" and isinstance(anth_msgs[-1]["content"], str):
                last_text = anth_msgs.pop()["content"]
            blocks: List[dict] = []
            for data_url in image_data_urls[:MAX_VISION_IMAGES]:
                if data_url.startswith(("http://", "https://")):
                    blocks.append({
                        "type": "image",
                        "source": {"type": "url", "url": data_url},
                    })
                else:
                    clean_b64 = re.sub(r"\s+", "", data_url.split("base64,", 1)[-1])
                    if clean_b64:
                        blocks.append({
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": clean_b64,
                            },
                        })
            blocks.append({"type": "text", "text": last_text})
            anth_msgs.append({"role": "user", "content": blocks})

        payload = {
            "model": model_id,
            "max_tokens": max_tokens,
            "system": system_prompt,
            "messages": anth_msgs,
        }
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        resp = requests.post(url, headers=headers, json=payload, timeout=LLM_CALL_TIMEOUT)
        return resp.status_code, resp.text or ""

    # --------------------------------------------------------------------------
    # 🚀 UNIVERSAL CHAT COMPLETION (Auto-Failover Across All Active Providers)
    # --------------------------------------------------------------------------
    async def chat_completion_with_failover(
        self,
        messages: List[dict],
        tools: Optional[List[dict]] = None,
        max_tokens: int = 600,
        temperature: float = 0.7,
    ) -> Tuple[Optional[Any], Optional[str], Optional[Any], Optional[str]]:
        """
        Returns (response_message_or_text, used_model, async_client_or_None, provider_id).
        Automatically rotates keys (Pendulum), heals dead models via live `/models`, skips 402/503,
        and fails over across Groq -> DeepSeek -> OpenRouter -> OpenAI -> Gemini -> Anthropic -> Ollama.
        """
        provider_order = [
            "GROQ", "DEEPSEEK", "OPENROUTER", "OPENAI", "GEMINI", "ANTHROPIC",
            "MISTRAL", "XAI_GROK", "CEREBRAS", "SAMBANOVA", "NVIDIA_NIM",
            "TOGETHER", "FIREWORKS", "PERPLEXITY"
        ]
        if self.ollama_base_url and "192.168.X.X" not in self.ollama_base_url:
            provider_order.append("OLLAMA")

        system_prompt = "\n".join(m.get("content", "") for m in messages if m.get("role") == "system" and isinstance(m.get("content"), str))

        for provider_id in provider_order:
            if provider_id != "OLLAMA" and not self.get_usable_keys(provider_id):
                continue

            category = f"{provider_id}_TEXT"
            models = self.get_healthy_models(category)
            if not models:
                continue

            spec = self.specs_by_id.get(provider_id, {})
            supports_tools = bool(spec.get("supports_tools", False))

            # 1. Google Gemini REST Path
            if provider_id == "GEMINI":
                for model_name in models[:4]:
                    key_attempts = max(1, len(self.get_usable_keys("GEMINI")))
                    for _ in range(key_attempts):
                        key = self.get_current_key("GEMINI")
                        if not key:
                            break
                        try:
                            code, body = await asyncio.to_thread(
                                self._call_gemini_rest_blocking, key, model_name, system_prompt, messages, None, max_tokens, temperature
                            )
                            if 200 <= code < 300:
                                txt = self._extract_gemini_text(body)
                                if txt:
                                    return txt, model_name, None, "GEMINI"
                                break
                            if self.is_billing_error(code, body):
                                self.mark_key_billing_dead("GEMINI", key, body)
                                continue
                            if self.is_model_specific_failure(code, body):
                                await self.heal_broken_model("GEMINI", category, model_name, key, code, body)
                                break
                            if self.is_quota_or_auth_error(code, body):
                                self.mark_key_exhausted("GEMINI", key, body)
                                continue
                            if code == 503:
                                self.mark_model_overloaded_503(category, model_name)
                            break
                        except Exception as e:
                            logger.warning(f"Gemini Text error ({model_name}): {_redact_secrets(str(e))}")
                            break
                continue

            # 2. Anthropic Claude 5.5 REST Path
            if provider_id == "ANTHROPIC":
                for model_name in models[:4]:
                    key_attempts = max(1, len(self.get_usable_keys("ANTHROPIC")))
                    for _ in range(key_attempts):
                        key = self.get_current_key("ANTHROPIC")
                        if not key:
                            break
                        try:
                            code, body = await asyncio.to_thread(
                                self._call_anthropic_rest_blocking, key, model_name, system_prompt, messages, None, max_tokens
                            )
                            if 200 <= code < 300:
                                txt = self._extract_anthropic_text(body)
                                if txt:
                                    return txt, model_name, None, "ANTHROPIC"
                                break
                            if self.is_billing_error(code, body):
                                self.mark_key_billing_dead("ANTHROPIC", key, body)
                                continue
                            if self.is_model_specific_failure(code, body):
                                await self.heal_broken_model("ANTHROPIC", category, model_name, key, code, body)
                                break
                            if self.is_quota_or_auth_error(code, body):
                                self.mark_key_exhausted("ANTHROPIC", key, body)
                                continue
                            if code in (503, 529):
                                self.mark_model_overloaded_503(category, model_name)
                            break
                        except Exception as e:
                            logger.warning(f"Anthropic error ({model_name}): {_redact_secrets(str(e))}")
                            break
                continue

            # 3. OpenAI-Compatible Async SDK Path (Groq, DeepSeek, OpenRouter, OpenAI, Mistral, xAI, Cerebras, Ollama...)
            for model_name in models[:4]:
                key_attempts = 1 if provider_id == "OLLAMA" else max(1, len(self.get_usable_keys(provider_id)))
                for _ in range(key_attempts):
                    key = "ollama" if provider_id == "OLLAMA" else self.get_current_key(provider_id)
                    if not key:
                        break
                    async_client = self._build_async_client(provider_id, key)
                    if async_client is None:
                        break
                    try:
                        use_tools = tools if (tools and supports_tools and "reasoner" not in model_name.lower()) else None
                        kwargs: Dict[str, Any] = {
                            "model": model_name,
                            "messages": messages,
                            "max_tokens": max_tokens,
                            "temperature": temperature,
                        }
                        if use_tools:
                            kwargs["tools"] = use_tools
                            kwargs["tool_choice"] = "auto"

                        resp = await asyncio.wait_for(async_client.chat.completions.create(**kwargs), timeout=LLM_CALL_TIMEOUT)
                        return resp.choices[0].message, model_name, async_client, provider_id
                    except Exception as exc:
                        code = self._extract_http_code(exc)
                        err_text = _redact_secrets(str(exc))
                        logger.warning(f"⚠️ [{provider_id} TEXT] Model '{model_name}' failed (HTTP {code}): {err_text[:140]}")
                        if provider_id != "OLLAMA" and self.is_billing_error(code, err_text):
                            self.mark_key_billing_dead(provider_id, key, err_text)
                            continue
                        if self.is_model_specific_failure(code, err_text):
                            await self.heal_broken_model(provider_id, category, model_name, key, code, err_text)
                            break
                        if provider_id != "OLLAMA" and self.is_quota_or_auth_error(code, err_text):
                            self.mark_key_exhausted(provider_id, key, err_text)
                            continue
                        if code == 503:
                            self.mark_model_overloaded_503(category, model_name)
                        break

        return None, None, None, None

    # --------------------------------------------------------------------------
    # 👁️🎯 UNIVERSAL 8-PROVIDER DUAL-VIEW VISION COMPLETION (Mark 53.2)
    # --------------------------------------------------------------------------
    @staticmethod
    def _normalize_image_urls(image_urls: List[str]) -> List[str]:
        normalized = []
        for raw in image_urls[:MAX_VISION_IMAGES]:
            if not raw:
                continue
            clean = re.sub(r"\s+", "", raw).strip()
            if not clean:
                continue
            if clean.startswith(("data:image", "http://", "https://")):
                normalized.append(clean)
            else:
                normalized.append(f"data:image/jpeg;base64,{clean}")
        return normalized

    async def vision_completion_with_failover(
        self,
        user_prompt: str,
        system_prompt: str,
        image_data_urls: List[str],
        history: Optional[List[dict]] = None,
        max_tokens: int = 800,
        temperature: float = 0.7,
    ) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        """
        Executes Dual-View Multi-Image Vision (Wide Scene + Focused E.D.I.T.H. Target Close-Up)
        with live model self-healing across Groq -> Gemini -> OpenAI -> Anthropic -> DeepSeek -> xAI -> Mistral -> OpenRouter.
        Returns (reply_text, used_model, provider_id).
        """
        norm_urls = self._normalize_image_urls(image_data_urls)
        if not norm_urls:
            return None, None, None

        vision_providers = ["GROQ", "GEMINI", "OPENAI", "ANTHROPIC", "DEEPSEEK", "XAI_GROK", "MISTRAL", "OPENROUTER"]
        base_messages = [{"role": "system", "content": system_prompt}] + (history or [])

        for provider_id in vision_providers:
            if not self.get_usable_keys(provider_id):
                continue
            category = f"{provider_id}_VISION"
            models = self.get_healthy_models(category)
            if not models:
                continue

            # 1. Google Gemini Vision REST (Native Multi-Image Dual-View)
            if provider_id == "GEMINI":
                gemini_msgs = base_messages + [{"role": "user", "content": user_prompt}]
                for model_name in models[:4]:
                    key_attempts = max(1, len(self.get_usable_keys("GEMINI")))
                    for _ in range(key_attempts):
                        key = self.get_current_key("GEMINI")
                        if not key:
                            break
                        try:
                            code, body = await asyncio.to_thread(
                                self._call_gemini_rest_blocking,
                                key, model_name, system_prompt, gemini_msgs, norm_urls, max_tokens, temperature
                            )
                            if 200 <= code < 300:
                                txt = self._extract_gemini_text(body)
                                if txt:
                                    return txt, model_name, "GEMINI"
                                break
                            if self.is_billing_error(code, body):
                                self.mark_key_billing_dead("GEMINI", key, body)
                                continue
                            if self.is_model_specific_failure(code, body):
                                await self.heal_broken_model("GEMINI", category, model_name, key, code, body)
                                break
                            if self.is_quota_or_auth_error(code, body):
                                self.mark_key_exhausted("GEMINI", key, body)
                                continue
                            if code == 503:
                                self.mark_model_overloaded_503(category, model_name)
                            break
                        except Exception as e:
                            logger.warning(f"⚠️ [GEMINI VISION] ({model_name}) error: {_redact_secrets(str(e))}")
                            break
                continue

            # 2. Anthropic Claude 5.5 Native Vision REST (Multi-Image Dual-View)
            if provider_id == "ANTHROPIC":
                anth_msgs = base_messages + [{"role": "user", "content": user_prompt}]
                for model_name in models[:3]:
                    key_attempts = max(1, len(self.get_usable_keys("ANTHROPIC")))
                    for _ in range(key_attempts):
                        key = self.get_current_key("ANTHROPIC")
                        if not key:
                            break
                        try:
                            code, body = await asyncio.to_thread(
                                self._call_anthropic_rest_blocking,
                                key, model_name, system_prompt, anth_msgs, norm_urls, max_tokens
                            )
                            if 200 <= code < 300:
                                txt = self._extract_anthropic_text(body)
                                if txt:
                                    return txt, model_name, "ANTHROPIC"
                                break
                            if self.is_billing_error(code, body):
                                self.mark_key_billing_dead("ANTHROPIC", key, body)
                                continue
                            if self.is_model_specific_failure(code, body):
                                await self.heal_broken_model("ANTHROPIC", category, model_name, key, code, body)
                                break
                            if self.is_quota_or_auth_error(code, body):
                                self.mark_key_exhausted("ANTHROPIC", key, body)
                                continue
                            if code in (503, 529):
                                self.mark_model_overloaded_503(category, model_name)
                            break
                        except Exception as e:
                            logger.warning(f"⚠️ [ANTHROPIC VISION] ({model_name}) error: {_redact_secrets(str(e))}")
                            break
                continue

            # 3. OpenAI-Compatible Multi-Image Vision (Groq qwen3.8-27b, OpenAI GPT-6, DeepSeek Flash, Grok 4.7, Mistral 4, OpenRouter)
            for model_name in models[:3]:
                key_attempts = max(1, len(self.get_usable_keys(provider_id)))
                urls_to_send = list(norm_urls)
                for _ in range(key_attempts):
                    key = self.get_current_key(provider_id)
                    if not key:
                        break
                    async_client = self._build_async_client(provider_id, key)
                    if async_client is None:
                        break

                    content_blocks: List[dict] = [{"type": "text", "text": user_prompt}]
                    for img_url in urls_to_send:
                        content_blocks.append({"type": "image_url", "image_url": {"url": img_url}})
                    vision_messages = base_messages + [{"role": "user", "content": content_blocks}]

                    try:
                        resp = await asyncio.wait_for(
                            async_client.chat.completions.create(
                                model=model_name,
                                messages=vision_messages,
                                max_tokens=max_tokens,
                                temperature=temperature,
                            ),
                            timeout=LLM_CALL_TIMEOUT,
                        )
                        txt = (resp.choices[0].message.content or "").strip()
                        if txt:
                            return txt, model_name, provider_id
                        break
                    except Exception as exc:
                        code = self._extract_http_code(exc)
                        err_text = _redact_secrets(str(exc))
                        logger.warning(f"⚠️ [{provider_id} VISION] '{model_name}' failed (HTTP {code}): {err_text[:150]}")
                        # Single-image cap fallback -> retry once with the sharpest focused close-up crop
                        if len(urls_to_send) > 1 and self.is_single_image_only_error(code, err_text):
                            urls_to_send = [urls_to_send[-1]]
                            try:
                                single_blocks = [
                                    {"type": "text", "text": user_prompt},
                                    {"type": "image_url", "image_url": {"url": urls_to_send[0]}},
                                ]
                                resp2 = await asyncio.wait_for(
                                    async_client.chat.completions.create(
                                        model=model_name,
                                        messages=base_messages + [{"role": "user", "content": single_blocks}],
                                        max_tokens=max_tokens,
                                        temperature=temperature,
                                    ),
                                    timeout=LLM_CALL_TIMEOUT,
                                )
                                txt2 = (resp2.choices[0].message.content or "").strip()
                                if txt2:
                                    return txt2, model_name, provider_id
                            except Exception:
                                pass
                            break

                        if self.is_billing_error(code, err_text):
                            self.mark_key_billing_dead(provider_id, key, err_text)
                            continue
                        if self.is_model_specific_failure(code, err_text):
                            await self.heal_broken_model(provider_id, category, model_name, key, code, err_text)
                            break
                        if self.is_quota_or_auth_error(code, err_text):
                            self.mark_key_exhausted(provider_id, key, err_text)
                            continue
                        if code == 503:
                            self.mark_model_overloaded_503(category, model_name)
                        break

        return None, None, None

    # --------------------------------------------------------------------------
    # 🎙️ UNIVERSAL AUTO-UPDATING STT ENGINE (Groq Whisper Turbo / v3 -> OpenAI Whisper)
    # --------------------------------------------------------------------------
    async def transcribe_audio_with_failover(self, wav_bytes: bytes) -> str:
        for provider_id in ("GROQ", "OPENAI"):
            if not self.get_usable_keys(provider_id):
                continue
            category = f"{provider_id}_STT"
            stt_models = self.get_healthy_models(category) or self.specs_by_id[provider_id]["default_stt"]
            for model_name in stt_models[:2]:
                key_attempts = max(1, len(self.get_usable_keys(provider_id)))
                for _ in range(key_attempts):
                    key = self.get_current_key(provider_id)
                    if not key:
                        break
                    async_client = self._build_async_client(provider_id, key)
                    if async_client is None:
                        break
                    try:
                        transcription = await asyncio.wait_for(
                            async_client.audio.transcriptions.create(
                                file=("audio.wav", wav_bytes, "audio/wav"),
                                model=model_name,
                                response_format="json",
                            ),
                            timeout=LLM_CALL_TIMEOUT,
                        )
                        return (getattr(transcription, "text", "") or "").strip()
                    except Exception as exc:
                        code = self._extract_http_code(exc)
                        err_text = _redact_secrets(str(exc))
                        logger.warning(f"⚠️ [{provider_id} STT] '{model_name}' failed (HTTP {code}): {err_text[:120]}")
                        if self.is_billing_error(code, err_text):
                            self.mark_key_billing_dead(provider_id, key, err_text)
                            continue
                        if self.is_model_specific_failure(code, err_text):
                            await self.heal_broken_model(provider_id, category, model_name, key, code, err_text)
                            break
                        if self.is_quota_or_auth_error(code, err_text):
                            self.mark_key_exhausted(provider_id, key, err_text)
                            continue
                        break
        return ""

    def get_catalog_telemetry(self) -> Dict[str, Any]:
        active_providers = {
            spec["id"]: {
                "usable_keys": len(self.get_usable_keys(spec["id"])),
                "text_models": self.get_healthy_models(f"{spec['id']}_TEXT")[:5],
                "vision_models": self.get_healthy_models(f"{spec['id']}_VISION")[:5],
                "stt_models": self.get_healthy_models(f"{spec['id']}_STT")[:3],
            }
            for spec in self.PROVIDER_SPECS
            if self.get_usable_keys(spec["id"])
        }
        return {
            "version": "Mark 53.2 Universal Auto-Updater (29 Nov 2026)",
            "last_global_sync_epoch": self.last_global_sync,
            "permanently_dead_models_count": len(self.permanently_dead_models),
            "active_providers": active_providers,
        }


orchestrator = UniversalLLMOrchestrator()

# Backward-compatible client aliases preserved for any external imports
api_key = os.getenv("GROQ_API_KEY")
client = AsyncGroq(api_key=api_key) if api_key else None
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
deepseek_client = AsyncOpenAI(api_key=DEEPSEEK_API_KEY, base_url="https://api.deepseek.com/v1") if (AsyncOpenAI and DEEPSEEK_API_KEY) else None
openrouter_client = AsyncOpenAI(api_key=OPENROUTER_API_KEY, base_url="https://openrouter.ai/api/v1") if (AsyncOpenAI and OPENROUTER_API_KEY) else None


# ==========================================
# 💾 MONGO BRAIN & SCHEDULER SETUP (Mark 23.2 — 100% Preserved)
# ==========================================
mongo_client, location_col, memory_col, pc_col, deep_mem_col, pc_status_col, reminders_col = init_mongo_engine()

if reminders_col is not None and start_reminder_scheduler is not None:
    try:
        start_reminder_scheduler(reminders_col)
        logger.info("⏰ Render Background Reminder Scheduler Injected & Started!")
    except Exception as e:
        logger.error(f"🔴 Failed to start reminder scheduler: {_redact_secrets(str(e))}")


async def cleanup_rate_limiter():
    while True:
        await asyncio.sleep(300)
        try:
            now = time.time()
            dead_ips = [ip for ip, dq in list(_request_log.items()) if not dq or now - dq[-1] > RATE_LIMIT_WINDOW * 2]
            for ip in dead_ips:
                _request_log.pop(ip, None)
        except Exception:
            pass


async def background_model_auto_sync_loop():
    """Periodically auto-updates all LLM Text, Vision & STT models across every configured provider."""
    try:
        await orchestrator.sync_all_models_live(force=True)
    except Exception as e:
        logger.warning(f"Initial live model sync warning: {_redact_secrets(str(e))}")

    while True:
        await asyncio.sleep(orchestrator.AUTO_SYNC_TTL_SEC)
        try:
            await orchestrator.sync_all_models_live(force=True)
        except Exception as e:
            logger.warning(f"Scheduled live model sync warning: {_redact_secrets(str(e))}")


# Modern FastAPI 2025–2026 Lifespan Handler (replaces deprecated @app.on_event)
@asynccontextmanager
async def lifespan(_app: FastAPI):
    logger.info("🚀 Saarthi Omni-Brain Architecture (Mark 53.2 Universal Auto-Updater • 29 Nov 2026) booting up...")
    rate_task = asyncio.create_task(cleanup_rate_limiter())
    sync_task = asyncio.create_task(background_model_auto_sync_loop())
    try:
        yield
    finally:
        rate_task.cancel()
        sync_task.cancel()
        if mongo_client:
            try:
                mongo_client.close()
            except Exception:
                pass


app = FastAPI(title="Saarthi AGI Core", version="53.2.0", lifespan=lifespan)

ALLOWED_ORIGINS_ENV = os.getenv("ALLOWED_ORIGINS", "*")
if ALLOWED_ORIGINS_ENV.strip() == "*":
    origins = ["*"]
    allow_creds = False
else:
    origins = [o.strip() for o in ALLOWED_ORIGINS_ENV.split(",")]
    allow_creds = True

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=allow_creds,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def rate_limiter(request: Request, call_next):
    # Exempt liveness/health probes so Render 5s health checks never trigger HTTP 429 restarts
    if request.url.path in RATE_LIMIT_EXEMPT_PATHS:
        return await call_next(request)

    forwarded_for = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    client_ip = forwarded_for or (request.client.host if request.client else "unknown")
    now = time.time()
    dq = _request_log[client_ip]
    while dq and now - dq[0] > RATE_LIMIT_WINDOW:
        dq.popleft()
    if len(dq) >= RATE_LIMIT_MAX_REQUESTS:
        return JSONResponse(status_code=429, content={"error": "Rate limit exceeded."})
    dq.append(now)
    return await call_next(request)


async def verify_api_key(x_api_key: str = Header(default=None)):
    if not _verify_saarthi_key(x_api_key):
        raise HTTPException(status_code=401, detail="Invalid API key")
    return True


# 📦 PYDANTIC MODELS (100% Preserved + PrivateChatReq)
class ChatRequest(BaseModel):
    message: str = Field(...)
    android_memory: str = Field(default="")
    history: List[dict] = Field(default_factory=list)


class PrivateChatReq(BaseModel):
    system: str = Field(default="")
    user: str = Field(...)


class LocationTrackRequest(BaseModel):
    latitude: float
    longitude: float


class MemoryRequest(BaseModel):
    key: str
    value: str


class PCCommandReq(BaseModel):
    target: str
    command: str
    status: str = "pending"


class DeepMemorySaveReq(BaseModel):
    mem_type: str
    content: str
    location: str
    date: str
    time: str
    custom_name: str = "New Memory"


class DeepMemoryActionReq(BaseModel):
    mem_id: str
    action: str
    new_name: str = ""


class PCStatusReq(BaseModel):
    battery: int
    ram: int
    is_locked: bool


class ChatResponse(BaseModel):
    reply: str
    action: str = "NONE"
    action_data1: str = ""
    action_data2: str = ""
    action_data3: str = ""
    history: List[dict] = Field(default_factory=list)


class SynthesizeReq(BaseModel):
    text: str
    voice: str = Field(default="papa_vocals")


class RemoteCommandPayload(BaseModel):
    target_user: str
    command: str
    type: str
    sender: str


class ReminderCreateReq(BaseModel):
    command: str
    user_id: str = "boss_1"
    timezone: str = "Asia/Kolkata"


class ReminderSyncReq(BaseModel):
    user_id: str = "boss_1"


class WhatsAppIncomingReq(BaseModel):
    sender_name: str
    message: str


@app.api_route("/", methods=["GET", "HEAD"])
async def root():
    return {"status": "🟢 Saarthi Omni-Core Mark 53.2 (Universal Auto-Updating AGI • 29 Nov 2026) Online!"}


@app.api_route("/health", methods=["GET", "HEAD"])
async def health_check():
    mongo_ok = False
    if mongo_client:
        try:
            await asyncio.to_thread(mongo_client.admin.command, "ping")
            mongo_ok = True
        except Exception:
            pass
    return {
        "status": "ok",
        "uptime_sec": int(time.time() - START_TIME),
        "mongo_connected": mongo_ok,
        "vector_server_linked": bool(VECTOR_SERVER_URL),
        "llm_auto_updater": orchestrator.get_catalog_telemetry(),
    }


@app.get("/api/llm/models", dependencies=[Depends(verify_api_key)])
async def get_live_llm_models():
    return orchestrator.get_catalog_telemetry()


@app.post("/api/llm/sync", dependencies=[Depends(verify_api_key)])
async def force_sync_live_llm_models():
    summary = await orchestrator.sync_all_models_live(force=True)
    return {"success": True, "synced": summary, "catalog": orchestrator.get_catalog_telemetry()}


class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def send_json(self, message: dict, websocket: WebSocket):
        try:
            await websocket.send_json(message)
        except Exception:
            pass

    async def broadcast(self, message: str):
        for connection in list(self.active_connections):
            try:
                await connection.send_text(message)
            except Exception:
                pass


manager = ConnectionManager()

# 20 Universal AGI Tools (100% Preserved)
saarthi_tools = [
    {"type": "function", "function": {"name": "save_vision_to_memory", "description": "Saves current visual frame.", "parameters": {"type": "object", "properties": {"context_tag": {"type": "string"}}, "required": ["context_tag"]}}},
    {"type": "function", "function": {"name": "perform_web_search", "description": "Search internet.", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "get_live_weather", "description": "Fetch weather.", "parameters": {"type": "object", "properties": {"location": {"type": "string"}}, "required": ["location"]}}},
    {"type": "function", "function": {"name": "query_location_history", "description": "Find previous locations.", "parameters": {"type": "object", "properties": {"date_query": {"type": "string"}}, "required": ["date_query"]}}},
    {"type": "function", "function": {"name": "search_deep_memory", "description": "Search permanent memory.", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "read_current_screen", "description": "Read Android screen.", "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "execute_universal_command", "description": "Android device control.", "parameters": {"type": "object", "properties": {"category": {"type": "string", "enum": ["APP", "SETTING", "MEDIA", "COMMUNICATE", "SYSTEM", "VISION"]}, "target_name": {"type": "string"}, "action_value": {"type": "string"}}, "required": ["category", "target_name"]}}},
    {"type": "function", "function": {"name": "trigger_cloud_automation", "description": "Trigger n8n workflow.", "parameters": {"type": "object", "properties": {"workflow_name": {"type": "string"}, "payload_json": {"type": "string"}}, "required": ["workflow_name", "payload_json"]}}},
    {"type": "function", "function": {"name": "manage_finance_database", "description": "Manage Neon DB budgets.", "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["GET_BUDGET_STATUS", "SET_BUDGET", "MODIFY_BUDGET"]}, "amount": {"type": "number"}}, "required": ["action"]}}},
    {"type": "function", "function": {"name": "get_crypto_price", "description": "Get crypto price.", "parameters": {"type": "object", "properties": {"coin_name": {"type": "string"}, "currency": {"type": "string"}}, "required": ["coin_name"]}}},
    {"type": "function", "function": {"name": "get_latest_news", "description": "Get news.", "parameters": {"type": "object", "properties": {"topic": {"type": "string"}}, "required": ["topic"]}}},
    {"type": "function", "function": {"name": "get_stock_price", "description": "Get Indian stock price.", "parameters": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]}}},
    {"type": "function", "function": {"name": "check_server_health", "description": "Check cloud servers.", "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "generate_image_hf", "description": "Generate AI image.", "parameters": {"type": "object", "properties": {"prompt": {"type": "string"}}, "required": ["prompt"]}}},
    {"type": "function", "function": {"name": "check_unread_emails", "description": "Check Gmail.", "parameters": {"type": "object", "properties": {"limit": {"type": "integer"}}}}},
    {"type": "function", "function": {"name": "trigger_iot_webhook", "description": "Trigger IoT device.", "parameters": {"type": "object", "properties": {"device_name": {"type": "string"}, "action": {"type": "string"}}, "required": ["device_name", "action"]}}},
    {"type": "function", "function": {"name": "check_app_status", "description": "Check Uptodown/KDP status.", "parameters": {"type": "object", "properties": {"app_name": {"type": "string"}, "platform": {"type": "string", "enum": ["uptodown", "kdp"]}}, "required": ["app_name"]}}},
    {"type": "function", "function": {"name": "check_render_status", "description": "Check AI render status.", "parameters": {"type": "object", "properties": {"project_name": {"type": "string"}}, "required": ["project_name"]}}},
    {"type": "function", "function": {"name": "run_security_scan", "description": "Run Sentinel scan.", "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "deep_research", "description": "Perform deep web research.", "parameters": {"type": "object", "properties": {"topic": {"type": "string"}}, "required": ["topic"]}}}
]


def extract_json_object(raw_text: str):
    if not raw_text:
        return None
    decoder = json.JSONDecoder()
    idx, length = 0, len(raw_text)
    while idx < length:
        start = raw_text.find("{", idx)
        if start == -1:
            return None
        try:
            return decoder.raw_decode(raw_text, start)[0]
        except json.JSONDecodeError:
            idx = start + 1
    return None


def build_apology_json(reply_text: str, thought: str = "Internal fallback triggered", emotion: str = "apologetic") -> str:
    return json.dumps({"inner_monologue": thought, "emotion": emotion, "reply": reply_text})


def trigger_n8n_webhook(workflow_name: str, payload_str: str):
    if not N8N_WEBHOOK_URL:
        return "Boss, n8n Webhook URL is missing."
    try:
        payload = json.loads(payload_str) if "{" in payload_str else {"raw_text": payload_str}
        res = requests.post(
            N8N_WEBHOOK_URL,
            json={"workflow": workflow_name, "data": payload, "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()},
            timeout=10,
        )
        return f"Cloud automation '{workflow_name}' triggered!" if res.status_code == 200 else f"n8n failed with status {res.status_code}."
    except Exception:
        return "Server down."


def execute_finance_db_action(action: str, amount: float = 0.0):
    raw_url = os.getenv("NEON_DB_URL", "").strip().strip('"').strip("'")
    if not raw_url or not raw_url.startswith("postgres"):
        return "Boss, Neon DB link error."
    conn = None
    try:
        import psycopg2
        from psycopg2.extras import RealDictCursor
        conn = psycopg2.connect(raw_url)
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        if action == "GET_BUDGET_STATUS":
            cursor.execute("SELECT amount FROM jarvis_budgets WHERE user_id = 1 AND category_id = (SELECT id FROM jarvis_expense_categories WHERE name = 'Overall' LIMIT 1) AND period_month = EXTRACT(MONTH FROM CURRENT_DATE)::INT AND period_year = EXTRACT(YEAR FROM CURRENT_DATE)::INT;")
            res_limit = cursor.fetchone()
            budget_limit = float(res_limit["amount"]) if res_limit else 0.0
            cursor.execute("SELECT SUM(amount) as total_spent FROM jarvis_expenses WHERE user_id = 1 AND is_deleted = FALSE AND date_trunc('month', transaction_date) = date_trunc('month', CURRENT_DATE);")
            res_spent = cursor.fetchone()
            total_spent = float(res_spent["total_spent"]) if res_spent and res_spent["total_spent"] else 0.0
            return f"Boss, budget limit is {budget_limit}. Total spent is {total_spent}. Remaining is {budget_limit - total_spent}."
        elif action == "SET_BUDGET":
            cursor.execute("INSERT INTO jarvis_budgets (user_id, category_id, amount, period_month, period_year) VALUES (1, (SELECT id FROM jarvis_expense_categories WHERE name = 'Overall' LIMIT 1), %s, EXTRACT(MONTH FROM CURRENT_DATE)::INT, EXTRACT(YEAR FROM CURRENT_DATE)::INT) ON CONFLICT (user_id, category_id, period_month, period_year) DO UPDATE SET amount = EXCLUDED.amount, updated_at = NOW();", (amount,))
            conn.commit()
            return f"Boss, monthly budget set to {amount}."
        elif action == "MODIFY_BUDGET":
            cursor.execute("INSERT INTO jarvis_budgets (user_id, category_id, amount, period_month, period_year) VALUES (1, (SELECT id FROM jarvis_expense_categories WHERE name = 'Overall' LIMIT 1), %s, EXTRACT(MONTH FROM CURRENT_DATE)::INT, EXTRACT(YEAR FROM CURRENT_DATE)::INT) ON CONFLICT (user_id, category_id, period_month, period_year) DO UPDATE SET amount = jarvis_budgets.amount + EXCLUDED.amount, updated_at = NOW() RETURNING amount;", (amount,))
            new_budget = cursor.fetchone()["amount"]
            conn.commit()
            return f"Boss, budget modified by {amount}. New limit is {new_budget}."
        return "Unknown finance action."
    except ImportError:
        return "psycopg2 missing."
    except Exception as e:
        return f"Neon DB error: {_redact_secrets(str(e))}"
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def perform_web_search(query: str):
    try:
        results = DDGS().text(query, max_results=2)
        return f"Live Web Data for '{query}':\n" + "\n".join([f"- {r['title']}: {r['body']}" for r in results]) if results else "Kuch nahi mila."
    except Exception:
        return "Search engine issue."


def query_location_history(date_query: str):
    try:
        if location_col is None:
            return "Database unavailable."
        target_date = datetime.datetime.now(pytz.timezone("Asia/Kolkata")).strftime("%Y-%m-%d") if date_query.lower() in ["today", "aaj"] else date_query
        records = list(location_col.find({"date": {"$regex": re.escape(target_date)}}).sort("_id", -1).limit(10))
        if not records:
            return f"No history for {target_date}."
        return "Location history:\n" + "\n".join([f"- At {r['time']}, near {r['city']}. Weather: {r['weather']}." for r in records])
    except Exception:
        return "Database issue."


async def generate_jarvis_response(
    user_msg: str,
    android_memory: str = "",
    image_base64: Optional[str] = None,
    history: Optional[list] = None,
    focused_image_base64: Optional[str] = None,
    vision_context: Optional[dict] = None,
) -> dict:
    if history is None:
        history = []
    if image_base64 and len(image_base64) > MAX_IMAGE_B64_CHARS:
        return {"type": "ai_response", "reply": "Boss, image bhaari hai.", "action": "NONE", "user_text": user_msg, "history": history}

    v_ctx = vision_context or {}
    speaker_name = str(v_ctx.get("speaker") or "Boss").strip()
    edith_hud_ready = bool(v_ctx.get("edith_hud_ready", False))
    camera_lens = str(v_ctx.get("camera_lens") or "BACK")
    target_locked = bool(v_ctx.get("target_locked", False))
    target_label = str(v_ctx.get("target_label") or "")
    visual_memory = str(v_ctx.get("visual_memory") or "")
    is_low_light = bool(v_ctx.get("is_low_light", False))

    if image_base64:
        dual_view_note = (
            f"DUAL-VIEW ACTIVE: Image 1 is the wide live view ({camera_lens} camera). "
            f"Image 2 is the high-res close-up of the locked object ('{target_label}'). Prioritize Image 2 for fine details/text."
            if focused_image_base64
            else f"Live camera frame from {camera_lens} camera."
        )
        hud_tag_rule = (
            " Start your reply value with [TARGET: 2-4 word object name] so the AR HUD updates live."
            if edith_hud_ready
            else ""
        )
        mem_block = f"\nVisual Episodic Memory:\n{visual_memory}" if visual_memory else ""
        system_content = (
            f"You are Saarthi (J.A.R.V.I.S. / E.D.I.T.H.), an ultra-intelligent multimodal AGI developed by Amit Patel (ARK PATEL STUDIO, India). "
            f"Address user naturally as '{speaker_name}'. Lighting: {'Low Light' if is_low_light else 'Clear'}. Target Locked: {target_locked}.\n"
            f"{dual_view_note}\n"
            "ZERO-PARROT RULE: Never start with robotic filler like 'Image mein dikh raha hai'. Answer the user's real intent directly in crisp, insightful conversational Hinglish (2-4 sentences, no Markdown symbols)."
            f"{hud_tag_rule}\n"
            'OUTPUT STRICTLY AS JSON: {"inner_monologue": "...", "emotion": "...", "reply": "..."}\n'
            f"Extra Context: {android_memory}{mem_block}"
        )
    else:
        system_content = (
            f"You are Saarthi (aka Jarvis), an ultra-intelligent AGI entity developed by Amit Patel (ARK PATEL STUDIO, India). "
            f"Speak naturally in crisp conversational Hinglish. Address user as '{speaker_name}'. Never use Markdown formatting symbols.\n"
            'OUTPUT STRICTLY AS JSON: {"inner_monologue": "...", "emotion": "...", "reply": "..."}\n'
            f"Extra Context: {android_memory}"
        )

    system_prompt = {"role": "system", "content": system_content}
    messages = [system_prompt] + history
    action_type, action_data1, action_data2, action_data3 = "NONE", "", "", ""

    try:
        if image_base64:
            image_list = [image_base64]
            if focused_image_base64 and len(focused_image_base64) <= MAX_IMAGE_B64_CHARS:
                image_list.append(focused_image_base64)

            raw_reply, used_v_model, used_v_provider = await orchestrator.vision_completion_with_failover(
                user_prompt=user_msg,
                system_prompt=system_content,
                image_data_urls=image_list,
                history=history,
                max_tokens=800,
                temperature=0.7,
            )
            if not raw_reply:
                raw_reply = build_apology_json("Sorry boss, abhi vision system down hai, dubara try karo.")
            else:
                logger.info(f"👁️ [VISION OK] {used_v_provider}/{used_v_model} (Images={len(image_list)})")
            if raw_reply and any(k in user_msg.lower() for k in ["save", "yaad"]):
                action_type, action_data1 = "SAVE_VISION", "Requested vision save"
        else:
            messages.append({"role": "user", "content": user_msg})
            response_obj, used_model, client_used, used_provider = await orchestrator.chat_completion_with_failover(
                messages=messages,
                tools=saarthi_tools,
                max_tokens=600,
                temperature=0.7,
            )

            if response_obj is None:
                raise RuntimeError("All active LLM providers failed!")

            logger.info(f"🧠 [LLM OK] {used_provider}/{used_model}")

            if isinstance(response_obj, str):
                raw_reply = response_obj
            elif getattr(response_obj, "tool_calls", None):
                messages.append({
                    "role": "assistant",
                    "content": response_obj.content or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                        }
                        for tc in response_obj.tool_calls
                    ],
                })
                for tool_call in response_obj.tool_calls:
                    func_name = tool_call.function.name
                    try:
                        args = json.loads(tool_call.function.arguments) if tool_call.function.arguments else {}
                    except Exception:
                        args = {}
                    tool_result = "Action processed."

                    if func_name == "save_vision_to_memory":
                        action_type, action_data1 = "SAVE_VISION", args.get("context_tag", "Vision Memory")
                    elif func_name == "perform_web_search":
                        tool_result = await asyncio.to_thread(perform_web_search, args.get("query", ""))
                    elif func_name == "get_live_weather":
                        tool_result = await asyncio.to_thread(get_live_weather, args.get("location", ""), WEATHER_API_KEY)
                    elif func_name == "get_crypto_price":
                        tool_result = await asyncio.to_thread(get_crypto_price, args.get("coin_name", "bitcoin"), args.get("currency", "inr"))
                    elif func_name == "get_latest_news":
                        tool_result = await asyncio.to_thread(get_latest_news, args.get("topic", "world"))
                    elif func_name == "get_stock_price":
                        tool_result = await asyncio.to_thread(get_stock_price, args.get("symbol", "RELIANCE.NS"))
                    elif func_name == "check_server_health":
                        tool_result = await asyncio.to_thread(check_server_health)
                    elif func_name == "generate_image_hf":
                        tool_result = await asyncio.to_thread(generate_image_hf, args.get("prompt", ""))
                    elif func_name == "check_unread_emails":
                        tool_result = await asyncio.to_thread(check_unread_emails, args.get("limit", 3))
                    elif func_name == "trigger_iot_webhook":
                        tool_result = await asyncio.to_thread(trigger_iot_webhook, args.get("device_name", ""), args.get("action", ""))
                    elif func_name == "check_app_status":
                        tool_result = await asyncio.to_thread(check_app_status, args.get("app_name", ""), args.get("platform", "uptodown"))
                    elif func_name == "check_render_status":
                        tool_result = await asyncio.to_thread(check_render_status, args.get("project_name", ""))
                    elif func_name == "run_security_scan":
                        tool_result = await asyncio.to_thread(run_security_scan)
                    elif func_name == "deep_research":
                        tool_result = await asyncio.to_thread(deep_research, args.get("topic", ""))
                    elif func_name == "query_location_history":
                        tool_result = await asyncio.to_thread(query_location_history, args.get("date_query", ""))
                    elif func_name == "search_deep_memory":
                        tool_result = await asyncio.to_thread(search_deep_memory, args.get("query", ""))
                    elif func_name == "read_current_screen":
                        action_type, tool_result = "READ_SCREEN", "Trigger sent."
                    elif func_name == "execute_universal_command":
                        action_type = f"UNIVERSAL_{args.get('category', 'SYSTEM')}"
                        action_data1 = args.get("target_name", "")
                        action_data2 = args.get("action_value", "")
                    elif func_name == "trigger_cloud_automation":
                        tool_result = await asyncio.to_thread(trigger_n8n_webhook, args.get("workflow_name", ""), args.get("payload_json", "{}"))
                    elif func_name == "manage_finance_database":
                        tool_result = await asyncio.to_thread(execute_finance_db_action, args.get("action", "GET_BUDGET_STATUS"), float(args.get("amount", 0.0)))

                    messages.append({"role": "tool", "tool_call_id": tool_call.id, "name": func_name, "content": str(tool_result)})

                try:
                    final_response = await asyncio.wait_for(
                        client_used.chat.completions.create(model=used_model, messages=messages, max_tokens=600, temperature=0.7),
                        timeout=LLM_CALL_TIMEOUT,
                    )
                    raw_reply = final_response.choices[0].message.content
                except Exception:
                    fallback_obj, _, _, _ = await orchestrator.chat_completion_with_failover(
                        messages=messages, tools=None, max_tokens=600, temperature=0.7
                    )
                    raw_reply = (
                        fallback_obj if isinstance(fallback_obj, str)
                        else (getattr(fallback_obj, "content", None) or build_apology_json("Glitch aaya boss."))
                    )
            else:
                raw_reply = response_obj.content

        final_reply = raw_reply or "Glitch aaya boss."
        try:
            agi_data = extract_json_object(final_reply)
            if isinstance(agi_data, dict) and agi_data.get("reply"):
                final_reply = str(agi_data.get("reply"))
        except Exception:
            pass

        history = history + [{"role": "user", "content": user_msg}, {"role": "assistant", "content": final_reply}]
        return {
            "type": "ai_response",
            "reply": final_reply,
            "user_text": user_msg,
            "action": action_type,
            "action_data1": action_data1,
            "action_data2": action_data2,
            "action_data3": action_data3,
            "history": history[-12:],
        }
    except Exception as e:
        logger.error(f"🔴 generate_jarvis_response error: {_redact_secrets(str(e))}")
        return {
            "type": "ai_response",
            "reply": "Glitch aaya boss.",
            "user_text": user_msg,
            "action": "NONE",
            "action_data1": "",
            "action_data2": "",
            "action_data3": "",
            "history": history,
        }


# =======================================================
# 📸 MICROSERVICE: DEEP MEMORY & VISION (HTTP CALL TO RENDER 2)
# =======================================================
async def save_vision_memory(image_b64: str, user_text: str, response_data: dict):
    if deep_mem_col is None:
        return
    try:
        upload_result = await asyncio.to_thread(cloudinary.uploader.upload, f"data:image/jpeg;base64,{image_b64}", folder="saarthi_vision")
        image_url = upload_result.get("secure_url")
        live_time = datetime.datetime.now(pytz.timezone("Asia/Kolkata"))
        mem_content = f"Tag: '{response_data.get('action_data1', '')}' | User: '{user_text}' | Jarvis: '{response_data.get('reply', '')}'"

        doc_res = await asyncio.to_thread(deep_mem_col.insert_one, {
            "type": "visual",
            "content": mem_content,
            "url": image_url,
            "custom_name": "Requested Vision Memory",
            "location": "Live Context",
            "date": live_time.strftime("%Y-%m-%d"),
            "time": live_time.strftime("%I:%M %p"),
            "timestamp": datetime.datetime.now(datetime.timezone.utc),
            "is_pinned": False,
        })
        if VECTOR_SERVER_URL:
            try:
                await asyncio.to_thread(
                    requests.post,
                    f"{VECTOR_SERVER_URL}/upsert",
                    json={"id": str(doc_res.inserted_id), "text": mem_content, "metadata": {"content": mem_content, "url": image_url, "type": "visual"}},
                    headers={"x-api-key": SAARTHI_API_KEY} if SAARTHI_API_KEY else {},
                    timeout=10,
                )
            except Exception as ve_err:
                logger.error(f"🔴 Vector Brain Error: {_redact_secrets(str(ve_err))}")
    except Exception as e:
        logger.error(f"Save Vision Error: {_redact_secrets(str(e))}")


@app.post("/api/deep_memory/save", dependencies=[Depends(verify_api_key)])
async def save_deep_memory(req: DeepMemorySaveReq):
    if deep_mem_col is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    try:
        doc_res = await asyncio.to_thread(deep_mem_col.insert_one, {
            "type": req.mem_type,
            "content": req.content,
            "custom_name": req.custom_name,
            "location": req.location,
            "date": req.date,
            "time": req.time,
            "timestamp": datetime.datetime.now(datetime.timezone.utc),
            "is_pinned": False,
        })
        if VECTOR_SERVER_URL:
            try:
                await asyncio.to_thread(
                    requests.post,
                    f"{VECTOR_SERVER_URL}/upsert",
                    json={"id": str(doc_res.inserted_id), "text": req.content, "metadata": {"content": req.content, "type": req.mem_type}},
                    headers={"x-api-key": SAARTHI_API_KEY} if SAARTHI_API_KEY else {},
                    timeout=10,
                )
            except Exception:
                pass
        return {"success": True, "message": "Saved to DB + Vector Index"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/deep_memory/action", dependencies=[Depends(verify_api_key)])
async def action_deep_memory(req: DeepMemoryActionReq):
    if deep_mem_col is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    try:
        obj_id = ObjectId(req.mem_id)
        if req.action == "delete":
            await asyncio.to_thread(deep_mem_col.delete_one, {"_id": obj_id})
            if VECTOR_SERVER_URL:
                await asyncio.to_thread(
                    requests.post,
                    f"{VECTOR_SERVER_URL}/delete",
                    json={"id": req.mem_id},
                    headers={"x-api-key": SAARTHI_API_KEY} if SAARTHI_API_KEY else {},
                    timeout=10,
                )
        elif req.action == "pin":
            doc = await asyncio.to_thread(deep_mem_col.find_one, {"_id": obj_id})
            if doc:
                await asyncio.to_thread(deep_mem_col.update_one, {"_id": obj_id}, {"$set": {"is_pinned": not doc.get("is_pinned", False)}})
        elif req.action == "rename":
            await asyncio.to_thread(deep_mem_col.update_one, {"_id": obj_id}, {"$set": {"custom_name": req.new_name}})
        return {"success": True}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def search_deep_memory(query: str):
    try:
        results_str = []
        if VECTOR_SERVER_URL:
            try:
                res = requests.post(
                    f"{VECTOR_SERVER_URL}/search",
                    json={"query": query, "top_k": 3},
                    headers={"x-api-key": SAARTHI_API_KEY} if SAARTHI_API_KEY else {},
                    timeout=10,
                )
                if res.status_code == 200:
                    for match in res.json().get("matches", []):
                        if match.get("score", 0) > 0.4:
                            results_str.append(f"- [SEMANTIC MATCH] {match.get('metadata', {}).get('content', '')}")
            except Exception:
                pass
        if deep_mem_col is not None:
            regex_query = "|".join([re.escape(w) for w in query.split() if w.strip()]) or re.escape(query)
            records = list(deep_mem_col.find({"content": {"$regex": regex_query, "$options": "i"}}).sort("timestamp", -1).limit(4))
            for r in records:
                results_str.append(f"- [{r.get('type', 'TEXT').upper()}] {r.get('date', '')}. Detail: {r.get('content', '')}")
        if not results_str:
            return "Deep memory mein kuch nahi mila boss."
        return "Deep Memory Results:\n" + "\n".join(list(set(results_str)))
    except Exception:
        return "Memory error boss."


@app.get("/api/deep_memory/get_all", dependencies=[Depends(verify_api_key)])
async def get_all_deep_memory(skip: int = 0, limit: int = 50):
    if deep_mem_col is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    try:
        records = await asyncio.to_thread(lambda: list(deep_mem_col.find().sort("timestamp", -1).skip(skip).limit(min(max(limit, 1), 200))))
        for r in records:
            r["_id"] = str(r["_id"])
        total = await asyncio.to_thread(deep_mem_col.count_documents, {})
        return {"memories": records, "total": total, "skip": skip, "limit": limit}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# =======================================================
# ⏰ SMART REMINDER ENGINE ENDPOINTS
# =======================================================
@app.post("/api/reminder/create", dependencies=[Depends(verify_api_key)])
async def create_reminder(req: ReminderCreateReq):
    if reminders_col is None:
        raise HTTPException(status_code=503, detail="Reminders DB unavailable")
    if parse_and_save_reminder is None:
        raise HTTPException(status_code=500, detail="reminder_parser module missing")

    try:
        result = await asyncio.to_thread(parse_and_save_reminder, req.command, req.user_id, reminders_col, req.timezone)
        if result:
            result["_id"] = str(result["_id"])
            if "scheduledAt" in result:
                result["scheduledAt"] = result["scheduledAt"].isoformat()
            if "createdAt" in result:
                result["createdAt"] = result["createdAt"].isoformat()
            return {"success": True, "reminder": result}
        return {"success": False, "message": "Failed to parse command into a reminder."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/reminder/sync", dependencies=[Depends(verify_api_key)])
async def sync_reminders(req: ReminderSyncReq):
    if reminders_col is None:
        raise HTTPException(status_code=503, detail="Reminders DB unavailable")

    try:
        now_utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        records = await asyncio.to_thread(
            lambda: list(reminders_col.find({
                "userId": req.user_id,
                "status": "PENDING",
                "scheduledAt": {"$gte": now_utc},
            }).sort("scheduledAt", 1))
        )
        for r in records:
            r["_id"] = str(r["_id"])
            if "scheduledAt" in r:
                r["scheduledAt"] = r["scheduledAt"].isoformat()
            if "createdAt" in r:
                r["createdAt"] = r["createdAt"].isoformat()
            if r.get("lastTriggeredAt"):
                r["lastTriggeredAt"] = r["lastTriggeredAt"].isoformat()
        return {"success": True, "reminders": records}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# =======================================================
# 🎙️👁️ LIVE MULTIMODAL VAD, STT & E.D.I.T.H. DUAL-VIEW WEBSOCKET
# =======================================================
def get_max_amplitude(pcm_bytes: bytes) -> int:
    count = len(pcm_bytes) // 2
    if count == 0:
        return 0
    samples = struct.unpack(f"<{count}h", pcm_bytes[:count * 2])
    return max(abs(s) for s in samples)


async def process_voice_buffer(
    audio_bytes: bytes,
    image_b64: Optional[str],
    focused_image_b64: Optional[str],
    vision_context: dict,
    websocket: WebSocket,
    session_history: list,
    abort_state: dict,
) -> list:
    wav_io = io.BytesIO()
    with wave.open(wav_io, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes(audio_bytes)
    wav_io.seek(0)

    my_epoch = abort_state["epoch"]
    try:
        user_text = await orchestrator.transcribe_audio_with_failover(wav_io.read())
        if not user_text:
            return session_history
        logger.info(f"🗣️ User Said (Live): {user_text}")

        # Notify Android LiveAudioEngine immediately so Voice Biometrics, Captions & Local Commands run at 0ms
        await manager.send_json({"type": "transcription_update", "text": user_text}, websocket)
        await asyncio.sleep(0.08)

        if abort_state["epoch"] != my_epoch:
            logger.info("⚡ Generation aborted cleanly (handled locally on Android).")
            return session_history

        response_data = await generate_jarvis_response(
            user_msg=user_text,
            image_base64=image_b64,
            focused_image_base64=focused_image_b64,
            vision_context=vision_context,
            history=session_history,
        )

        if abort_state["epoch"] != my_epoch:
            logger.info("⚡ Suppressed late AI response after Android abort_generation.")
            return session_history

        session_history = response_data.pop("history", session_history)
        await manager.send_json(response_data, websocket)
        if response_data.get("action") == "SAVE_VISION" and image_b64:
            await save_vision_memory(image_b64, user_text, response_data)
    except Exception as e:
        logger.error(f"🔴 STT / Live Pipeline Error: {_redact_secrets(str(e))}")
    return session_history


@app.websocket("/ws/live_chat")
async def live_chat_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    audio_buffer = bytearray()
    is_speaking = False
    last_voice_time = time.time()
    latest_received_image: Optional[str] = None
    latest_focused_image: Optional[str] = None
    session_history: list = []
    authenticated = SAARTHI_API_KEY is None
    abort_state = {"epoch": 0}
    vision_context: Dict[str, Any] = {
        "speaker": "Boss",
        "edith_hud_ready": False,
        "camera_lens": "BACK",
        "is_low_light": False,
        "target_locked": False,
        "target_label": "",
        "visual_memory": "",
    }

    try:
        while True:
            raw_data = await websocket.receive_text()
            try:
                payload = json.loads(raw_data)
            except Exception:
                continue

            msg_type = payload.get("type")
            if msg_type == "heartbeat":
                await manager.send_json({"type": "heartbeat_ack", "status": "alive"}, websocket)
                continue

            if msg_type == "init":
                token = str(payload.get("token") or "")
                if _verify_saarthi_key(token):
                    authenticated = True
                else:
                    await websocket.close(code=1008)
                    return
                if payload.get("speaker"):
                    vision_context["speaker"] = str(payload.get("speaker"))
                if payload.get("camera_lens"):
                    vision_context["camera_lens"] = str(payload.get("camera_lens"))
                if "edith_hud_ready" in payload:
                    vision_context["edith_hud_ready"] = bool(payload.get("edith_hud_ready"))
                await manager.send_json({"type": "system", "reply": "Connection established.", "action": "NONE"}, websocket)
                continue

            if not authenticated:
                continue

            if msg_type == "abort_generation":
                abort_state["epoch"] += 1
                audio_buffer.clear()
                is_speaking = False
                continue

            if msg_type == "audio_stream":
                b64_audio = payload.get("data")
                b64_image = payload.get("image_data")
                b64_focused = payload.get("focused_image_data")

                if b64_image and len(b64_image) <= MAX_IMAGE_B64_CHARS:
                    latest_received_image = b64_image
                if b64_focused and len(b64_focused) <= MAX_IMAGE_B64_CHARS:
                    latest_focused_image = b64_focused
                if payload.get("camera_lens"):
                    vision_context["camera_lens"] = str(payload.get("camera_lens"))
                if "is_low_light" in payload:
                    vision_context["is_low_light"] = bool(payload.get("is_low_light"))
                if "target_locked" in payload:
                    vision_context["target_locked"] = bool(payload.get("target_locked"))
                if payload.get("target_label"):
                    vision_context["target_label"] = str(payload.get("target_label"))

                if b64_audio:
                    try:
                        pcm_bytes = base64.b64decode(b64_audio)
                    except Exception:
                        continue
                    amplitude = get_max_amplitude(pcm_bytes)
                    audio_buffer.extend(pcm_bytes)
                    if amplitude > 1500:
                        is_speaking, last_voice_time = True, time.time()
                    if not is_speaking and len(audio_buffer) > 32000:
                        audio_buffer.clear()

                    if ((is_speaking and (time.time() - last_voice_time > 1.5)) or len(audio_buffer) > 16000 * 2 * 20) and len(audio_buffer) > 16000:
                        is_speaking = False
                        buffer_copy = bytes(audio_buffer)
                        audio_buffer.clear()
                        session_history = await process_voice_buffer(
                            buffer_copy,
                            latest_received_image,
                            latest_focused_image,
                            dict(vision_context),
                            websocket,
                            session_history,
                            abort_state,
                        )
                        latest_received_image = None
                        latest_focused_image = None

            elif msg_type == "text_command":
                user_text = payload.get("data")
                b64_image = payload.get("image_data")
                b64_focused = payload.get("focused_image_data")
                if payload.get("camera_lens"):
                    vision_context["camera_lens"] = str(payload.get("camera_lens"))
                if "is_low_light" in payload:
                    vision_context["is_low_light"] = bool(payload.get("is_low_light"))
                if "target_locked" in payload:
                    vision_context["target_locked"] = bool(payload.get("target_locked"))
                if payload.get("target_label"):
                    vision_context["target_label"] = str(payload.get("target_label"))
                if payload.get("visual_memory"):
                    vision_context["visual_memory"] = str(payload.get("visual_memory"))

                if user_text:
                    response_data = await generate_jarvis_response(
                        user_msg=user_text,
                        image_base64=b64_image,
                        focused_image_base64=b64_focused,
                        vision_context=dict(vision_context),
                        history=session_history,
                    )
                    session_history = response_data.pop("history", session_history)
                    await manager.send_json(response_data, websocket)
                    if response_data.get("action") == "SAVE_VISION" and b64_image:
                        await save_vision_memory(b64_image, user_text, response_data)
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception:
        manager.disconnect(websocket)


@app.post("/synthesize")
async def synthesize_speech(req: SynthesizeReq):
    try:
        text, voice_key = req.text.strip(), req.voice
        model_path = os.path.abspath(f"{voice_key}.onnx")
        if model_path.startswith(os.path.abspath(os.getcwd())) and os.path.isfile(model_path):
            tmp_file = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
            out_path = tmp_file.name
            tmp_file.close()
            try:
                await asyncio.to_thread(
                    subprocess.run,
                    ["piper", "--model", model_path, "--output_file", out_path],
                    input=text.encode("utf-8"),
                    timeout=30,
                    check=True,
                )
                with open(out_path, "rb") as f:
                    audio_bytes = f.read()
                return Response(content=audio_bytes, media_type="audio/wav")
            finally:
                if os.path.exists(out_path):
                    os.remove(out_path)
        else:
            from gtts import gTTS

            def run_gtts():
                tts, fp = gTTS(text=text, lang="hi"), io.BytesIO()
                tts.write_to_fp(fp)
                fp.seek(0)
                return fp.read()

            return Response(content=await asyncio.to_thread(run_gtts), media_type="audio/mpeg")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/chat", response_model=ChatResponse)
async def chat_with_saarthi(request: ChatRequest):
    res = await generate_jarvis_response(request.message, request.android_memory, history=request.history)
    return ChatResponse(
        reply=res["reply"],
        action=res["action"],
        action_data1=res.get("action_data1", ""),
        action_data2=res.get("action_data2", ""),
        action_data3=res.get("action_data3", ""),
        history=res.get("history", []),
    )


@app.post("/api/private_chat")
async def private_chat_endpoint(req: PrivateChatReq):
    """Serves Android LLMOrchestratorEngine.callPrivateLLM() with universal auto-updating failover."""
    msgs = []
    if req.system.strip():
        msgs.append({"role": "system", "content": req.system.strip()})
    msgs.append({"role": "user", "content": req.user.strip()})
    resp_obj, _, _, _ = await orchestrator.chat_completion_with_failover(messages=msgs, tools=None, max_tokens=600, temperature=0.7)
    if resp_obj is None:
        return {"reply": "error: all providers busy"}
    reply_txt = resp_obj if isinstance(resp_obj, str) else (getattr(resp_obj, "content", "") or "")
    return {"reply": reply_txt.strip() or "error: empty reply"}


# =======================================================
# 💾 SYSTEM ENDPOINTS (100% Preserved)
# =======================================================
@app.get("/api/check_update")
async def check_update():
    return {
        "latest_version_code": int(os.getenv("APP_VERSION_CODE", "3")),
        "version_name": os.getenv("APP_VERSION_NAME", "Jarvis Mark 3.1"),
        "changelog": "Universal Auto-Updating LLM Core Mark 53.2 (29 Nov 2026) & E.D.I.T.H. Dual-View Vision",
        "download_url": os.getenv("APP_DOWNLOAD_URL", ""),
    }


@app.post("/api/pc_status", dependencies=[Depends(verify_api_key)])
async def update_pc_status(req: PCStatusReq):
    if pc_status_col is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    await asyncio.to_thread(
        pc_status_col.update_one,
        {"device": "primary_pc"},
        {"$set": {"battery": req.battery, "ram": req.ram, "is_locked": req.is_locked, "timestamp": datetime.datetime.now(datetime.timezone.utc)}},
        upsert=True,
    )
    return {"success": True}


@app.get("/api/pc_status", dependencies=[Depends(verify_api_key)])
async def get_pc_status():
    if pc_status_col is None:
        return {"battery": 12, "ram": 95, "is_locked": False}
    status = await asyncio.to_thread(pc_status_col.find_one, {"device": "primary_pc"}, {"_id": 0})
    if status:
        status["timestamp"] = str(status["timestamp"])
        return status
    return {"battery": 12, "ram": 95, "is_locked": False}


@app.post("/api/save_memory", dependencies=[Depends(verify_api_key)])
async def save_memory(req: MemoryRequest):
    if memory_col is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    await asyncio.to_thread(memory_col.update_one, {"key": req.key}, {"$set": {"value": req.value}}, upsert=True)
    return {"status": "Memory Saved Boss!"}


@app.get("/api/get_memory", dependencies=[Depends(verify_api_key)])
async def get_memory():
    if memory_col is None:
        return {"memory": ""}
    records = await asyncio.to_thread(lambda: list(memory_col.find({}, {"_id": 0})))
    return {"memory": "\n".join([f"- {item['key']}: {item['value']}" for item in records])}


@app.post("/api/pc_command", dependencies=[Depends(verify_api_key)])
async def pc_command(req: PCCommandReq):
    if pc_col is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    await asyncio.to_thread(pc_col.insert_one, {
        "target": req.target,
        "command": req.command,
        "status": req.status,
        "timestamp": datetime.datetime.now(datetime.timezone.utc),
    })
    return {"success": True}


@app.post("/api/track_location")
async def track_location(req: LocationTrackRequest):
    try:
        ist_timezone = pytz.timezone("Asia/Kolkata")
        live_time = datetime.datetime.now(ist_timezone)
        alerts_detected = []

        city_name, weather_desc, weather_alerts = await asyncio.to_thread(analyze_weather_threats, req.latitude, req.longitude, WEATHER_API_KEY)
        alerts_detected.extend(weather_alerts)

        try:
            yesterday_str = (live_time - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
            usgs_url = (
                f"https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson"
                f"&latitude={req.latitude}&longitude={req.longitude}&maxradiuskm=100&minmagnitude=4.5&starttime={yesterday_str}"
            )
            usgs_res = await asyncio.to_thread(lambda: requests.get(usgs_url, timeout=8).json())
            features = usgs_res.get("features", [])
            if features:
                latest_quake = features[0]["properties"]
                alerts_detected.append(
                    f"Aapke 100km ke daayre mein ({latest_quake.get('place')}) {latest_quake.get('mag')} magnitude ka bhukamp detect hua hai"
                )
        except Exception:
            pass

        if location_col is not None:
            def db_ops():
                location_col.insert_one({
                    "date": live_time.strftime("%Y-%m-%d"),
                    "time": live_time.strftime("%I:%M %p"),
                    "latitude": req.latitude,
                    "longitude": req.longitude,
                    "city": city_name,
                    "weather": weather_desc,
                    "threat_level": len(alerts_detected),
                })
                if location_col.count_documents({}) > 10000:
                    oldest = list(location_col.find().sort("_id", 1).limit(1))
                    if oldest:
                        location_col.delete_one({"_id": oldest[0]["_id"]})

            await asyncio.to_thread(db_ops)

        if alerts_detected:
            return {"alert": f"Boss alert! Aapki live location ({city_name}) par: {' aur '.join(alerts_detected)}.", "status": "DANGER"}
        return {"status": "Safe. Route is clear."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/remote_command")
async def handle_remote_command(payload: RemoteCommandPayload, x_api_key: str = Header(None)):
    global latest_remote_command
    if not _verify_saarthi_key(x_api_key):
        raise HTTPException(status_code=401, detail="Unauthorized Boss")
    latest_remote_command = {"command": payload.command, "type": payload.type, "sender": payload.sender}
    alert_msg = {"type": "ai_response", "reply": payload.command, "action": payload.type, "action_data1": "", "action_data2": ""}
    response_logs = []
    try:
        await manager.broadcast(json.dumps(alert_msg))
        response_logs.append("WebSocket Broadcast: Success")
        if FCM_TARGET_TOKEN:
            try:
                msg_id = messaging.send(
                    messaging.Message(
                        data={"command": payload.command, "type": payload.type, "sender": payload.sender},
                        token=FCM_TARGET_TOKEN,
                    )
                )
                response_logs.append(f"FCM Push: Success (ID: {msg_id})")
            except Exception as fcm_err:
                response_logs.append(f"FCM Push Failed: {fcm_err}")
        return {"status": "success", "message": "Alert queued", "details": response_logs}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/get_remote_command")
async def fetch_remote_command(x_api_key: str = Header(None)):
    global latest_remote_command
    if not _verify_saarthi_key(x_api_key):
        raise HTTPException(status_code=401, detail="Unauthorized")
    if latest_remote_command:
        cmd = latest_remote_command
        latest_remote_command = None
        return {"has_command": True, "data": cmd}
    return {"has_command": False}


@app.post("/api/whatsapp_reply")
async def whatsapp_auto_reply(req: WhatsAppIncomingReq, x_api_key: str = Header(None)):
    if not _verify_saarthi_key(x_api_key):
        raise HTTPException(status_code=401, detail="Unauthorized")
    try:
        msg = req.message.strip().lower()
        if msg in ["hmm", "ok", "k", "acha", "thik", "ha", "haan", "👍", "🙏"] or len(msg) < 2:
            return {"reply": "IGNORE"}
        sys_prompt = (
            f"You are Jarvis. Boss is busy. Contact '{req.sender_name}' sent: '{req.message}'. "
            "Reply shortly in Hinglish on behalf of Boss. If spam/promo, output exactly: IGNORE"
        )
        resp_obj, _, _, _ = await orchestrator.chat_completion_with_failover(
            messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": req.message}],
            tools=None,
            max_tokens=100,
            temperature=0.6,
        )
        if resp_obj is None:
            return {"reply": "IGNORE"}
        ai_reply = (resp_obj if isinstance(resp_obj, str) else (getattr(resp_obj, "content", "") or "")).strip()
        return {"reply": "IGNORE"} if "IGNORE" in ai_reply.upper() or not ai_reply else {"reply": ai_reply}
    except Exception:
        return {"reply": "IGNORE"}


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(f"💀 Unhandled Exception: {_redact_secrets(str(exc))}")
    return JSONResponse(status_code=500, content={"error": "Internal server error boss."})


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 10000))
    uvicorn.run(app, host="0.0.0.0", port=port)
