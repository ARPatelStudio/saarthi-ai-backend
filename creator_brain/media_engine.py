import os
import re
import time
import base64
import logging
import datetime
import threading
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import requests

try:
    import cloudinary
    import cloudinary.uploader
except ImportError:
    cloudinary = None

logger = logging.getLogger(__name__)

# ==============================================================================
# 🎨🚀 UNIVERSAL END-TO-END SELF-HEALING AI MEDIA ENGINE (Mark 53.1 — 29 Nov 2026)
# Developed By: ARK PATEL STUDIO & AR PATEL STUDIO (Amit Patel — India)
#
# 🛡️ ZERO-DELETION UPGRADE:
# 1. Preserves 100% backward-compatible `generate_image_hf(prompt: str) -> str`
#    for `main.py` tool calling & Cloudinary `saarthi_creator` folder uploads.
# 2. Replaces retired `api-inference.huggingface.co` (HTTP 410) with modern
#    HuggingFace Router (`router.huggingface.co/hf-inference/models/{model_id}`).
# 3. Auto-updates live `text-to-image` models (6h TTL + failure auto-heal) across
#    HuggingFace, Google Gemini/Imagen, OpenAI Images, + optional Zero-Key Fallback.
# 4. Multi-Key Pendulum Cycling, 402 Billing Session-Skip, 503 Cold-Start Smart Wait,
#    Binary Magic-Bytes Validation, and Resilient Cloudinary Retry Upload.
# ==============================================================================

DEFAULT_CLOUDINARY_FOLDER = "saarthi_creator"
MAX_PROMPT_LENGTH = 1000
HTTP_TIMEOUT_SEC = 45
MAX_COLD_START_WAIT_SEC = 12


def _detect_image_mime(raw_bytes: bytes) -> Optional[str]:
    """Validates actual binary image headers so JSON/HTML error payloads never upload as images."""
    if not raw_bytes or len(raw_bytes) < 12:
        return None
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return "image/webp"
    if raw_bytes.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return None


def _aspect_to_dimensions(aspect_ratio: str) -> Tuple[int, int, str]:
    """Maps aspect ratio string to (width, height, openai_size)."""
    ratio = (aspect_ratio or "1:1").strip()
    if ratio in ("16:9", "landscape", "wide"):
        return 1024, 576, "1536x1024"
    if ratio in ("9:16", "portrait", "vertical", "reel", "shorts"):
        return 576, 1024, "1024x1536"
    if ratio in ("4:3",):
        return 1024, 768, "1024x1024"
    return 1024, 1024, "1024x1024"


class UniversalMediaOrchestrator:
    """Thread-safe, self-healing, multi-provider AI image generation orchestrator."""

    AUTO_SYNC_TTL_SEC = 6 * 60 * 60
    HEAL_COOLDOWN_SEC = 60
    SHORT_RPM_COOLDOWN_SEC = 120
    DAILY_QUOTA_COOLDOWN_SEC = 25 * 60
    BROKEN_MODEL_TTL_SEC = 60 * 60
    OVERLOADED_503_TTL_SEC = 5 * 60

    PROVIDERS: List[Dict[str, Any]] = [
        {
            "id": "HUGGINGFACE",
            "name": "HuggingFace Inference Router",
            "env_keys": ("HF_TOKENS", "HF_TOKEN", "HUGGINGFACE_API_KEYS", "HUGGINGFACE_API_KEY"),
            "discovery_url": "https://huggingface.co/api/models?pipeline_tag=text-to-image&inference=warm&sort=downloads&direction=-1&limit=15",
            "default_models": [
                "black-forest-labs/FLUX.1-schnell",
                "black-forest-labs/FLUX.1-dev",
                "stabilityai/stable-diffusion-3.5-large",
                "stabilityai/stable-diffusion-xl-base-1.0",
            ],
        },
        {
            "id": "GEMINI",
            "name": "Google Imagen / Gemini Image",
            "env_keys": ("GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY"),
            "discovery_url": "https://generativelanguage.googleapis.com/v1beta/models",
            "default_models": [
                "imagen-3.0-generate-002",
                "imagen-3.0-fast-generate-001",
            ],
        },
        {
            "id": "OPENAI",
            "name": "OpenAI Images",
            "env_keys": ("OPENAI_API_KEYS", "OPENAI_API_KEY"),
            "discovery_url": "https://api.openai.com/v1/models",
            "default_models": [
                "gpt-image-1",
                "dall-e-3",
            ],
        },
    ]

    DECOMMISSIONED_IMAGE_MODELS = {
        "CompVis/stable-diffusion-v1-4",
        "runwayml/stable-diffusion-v1-5",
        "dall-e-2",
    }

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
        self._load_keys_and_seeds()

    @staticmethod
    def _is_placeholder_key(key: str) -> bool:
        k = (key or "").strip()
        if len(k) < 8:
            return True
        u = k.upper()
        return u.startswith("PASTE_") or u.startswith("YOUR_") or "_HERE" in u

    def _load_keys_and_seeds(self):
        for spec in self.PROVIDERS:
            pid = spec["id"]
            keys: List[str] = []
            for env_name in spec["env_keys"]:
                raw = os.getenv(env_name, "")
                if raw:
                    for part in raw.split(","):
                        clean = part.strip().strip('"').strip("'")
                        if clean and not self._is_placeholder_key(clean) and clean not in keys:
                            keys.append(clean)
            self.api_keys[pid] = keys
            self.key_index[pid] = 0
            self.key_dir[pid] = 1
            self.models_catalog[pid] = list(spec["default_models"])

    def refresh_env_keys(self):
        """Re-reads environment keys cleanly if secrets were rotated at runtime."""
        with self._lock:
            for spec in self.PROVIDERS:
                pid = spec["id"]
                existing = list(self.api_keys.get(pid, []))
                for env_name in spec["env_keys"]:
                    raw = os.getenv(env_name, "")
                    if raw:
                        for part in raw.split(","):
                            clean = part.strip().strip('"').strip("'")
                            if clean and not self._is_placeholder_key(clean) and clean not in existing:
                                existing.append(clean)
                self.api_keys[pid] = existing

    def _get_usable_keys(self, pid: str) -> List[str]:
        return [k for k in self.api_keys.get(pid, []) if f"{pid}::{k}" not in self.billing_dead_keys]

    @staticmethod
    def _step_pendulum(pos: int, direction: int, size: int) -> Tuple[int, int]:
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
            "out of credits", "exceeded your monthly included credits", "billing_not_active"
        ))

    @staticmethod
    def _is_quota_or_auth(code: int, text: str) -> bool:
        if code in (401, 402, 403, 429):
            return True
        low = (text or "").lower()
        return any(k in low for k in ("rate_limit", "quota", "resource_exhausted", "invalid token", "api_key_invalid"))

    @staticmethod
    def _is_model_dead_error(code: int, text: str) -> bool:
        if code in (404, 410):
            return True
        low = (text or "").lower()
        return any(k in low for k in (
            "decommissioned", "deprecated", "model_not_found", "does not exist",
            "not found", "no longer supported", "is not supported"
        ))

    # --------------------------------------------------------------------------
    # 🔄 LIVE IMAGE MODEL AUTO-DISCOVERY & SELF-HEALING
    # --------------------------------------------------------------------------
    @staticmethod
    def _score_hf_image_model(model_id: str) -> int:
        low = model_id.lower()
        score = 0
        if "flux.2" in low or "flux-2" in low:
            score += 1200
        elif "flux.1-schnell" in low:
            score += 1050
        elif "flux.1-dev" in low or "flux.1" in low:
            score += 980
        elif "stable-diffusion-3.5" in low or "sd3.5" in low:
            score += 900
        elif "stable-diffusion-xl" in low or "sdxl" in low:
            score += 820
        if "lora" in low or "controlnet" in low or "inpaint" in low or "gguf" in low or "upscal" in low:
            score -= 1000
        return score

    @staticmethod
    def _score_imagen_model(model_id: str) -> int:
        low = model_id.lower()
        score = 0
        m = re.search(r"imagen-(\d+)(?:\.(\d+))?", low)
        if m:
            score += int(m.group(1)) * 1000 + int(m.group(2) or 0) * 100
        if "fast" in low:
            score += 50
        if "ultra" in low:
            score += 30
        if "exp" in low or "alpha" in low:
            score -= 200
        return score

    def sync_provider_models_live(self, pid: str, force: bool = False, override_key: Optional[str] = None) -> List[str]:
        spec = self.specs_by_id.get(pid)
        if not spec or not spec.get("discovery_url"):
            return self._get_healthy_models(pid)

        now = time.time()
        with self._lock:
            if not force and (now - self.last_sync_at.get(pid, 0.0)) < self.AUTO_SYNC_TTL_SEC:
                return list(self.models_catalog.get(pid, []))
            self.last_sync_at[pid] = now

        key = override_key or self._get_current_key(pid)
        if not key and pid != "HUGGINGFACE":
            return self._get_healthy_models(pid)

        try:
            url = spec["discovery_url"]
            headers: Dict[str, str] = {}
            if pid == "GEMINI":
                url = f"{url}?key={key}"
            elif key:
                headers = {"Authorization": f"Bearer {key}"}

            resp = requests.get(url, headers=headers, timeout=12)
            if resp.status_code < 200 or resp.status_code >= 300:
                return self._get_healthy_models(pid)
            parsed = resp.json()
        except Exception as e:
            logger.debug(f"Media model live sync skipped for {pid}: {e}")
            return self._get_healthy_models(pid)

        discovered: List[str] = []
        if pid == "HUGGINGFACE" and isinstance(parsed, list):
            for obj in parsed:
                if not isinstance(obj, dict):
                    continue
                mid = str(obj.get("id") or obj.get("modelId") or "").strip()
                low = mid.lower()
                if not mid or low in self.DECOMMISSIONED_IMAGE_MODELS:
                    continue
                if any(skip in low for skip in ("lora", "controlnet", "gguf", "inpaint", "refiner", "vae", "adapter")):
                    continue
                discovered.append(mid)
            discovered = sorted(dict.fromkeys(discovered), key=self._score_hf_image_model, reverse=True)[:10]
        elif pid == "GEMINI" and isinstance(parsed, dict):
            for obj in parsed.get("models", []):
                if not isinstance(obj, dict):
                    continue
                name = str(obj.get("name", "")).removeprefix("models/").strip()
                low = name.lower()
                if not low.startswith("imagen-"):
                    continue
                methods = obj.get("supportedGenerationMethods") or []
                if "predict" in methods or "generateImages" in methods:
                    discovered.append(name)
            discovered = sorted(dict.fromkeys(discovered), key=self._score_imagen_model, reverse=True)[:6]
        elif pid == "OPENAI" and isinstance(parsed, dict):
            for obj in parsed.get("data", []):
                mid = str(obj.get("id", "")).strip()
                low = mid.lower()
                if mid and low not in self.DECOMMISSIONED_IMAGE_MODELS and ("gpt-image" in low or "dall-e-3" in low):
                    discovered.append(mid)
            discovered = sorted(dict.fromkeys(discovered), key=lambda x: (0 if "gpt-image" in x.lower() else 1, x), reverse=False)[:5]

        if discovered:
            with self._lock:
                for m in discovered:
                    self.permanently_dead_models.discard(f"{pid}::{m.lower()}")
                self.models_catalog[pid] = discovered
            logger.info(f"🎨🔄 [MEDIA AUTO-UPDATE] {pid} updated ({len(discovered)} LIVE models) -> Top: {discovered[:3]}")
            return discovered

        return self._get_healthy_models(pid)

    def force_sync_all_models(self) -> Dict[str, List[str]]:
        self.refresh_env_keys()
        result: Dict[str, List[str]] = {}
        for spec in self.PROVIDERS:
            pid = spec["id"]
            if self._get_usable_keys(pid) or pid == "HUGGINGFACE":
                result[pid] = self.sync_provider_models_live(pid, force=True)
        return result

    def _get_healthy_models(self, pid: str) -> List[str]:
        now = time.time()
        with self._lock:
            stored = list(self.models_catalog.get(pid, []))
            healthy = []
            for m in stored:
                low = m.lower()
                if low in self.DECOMMISSIONED_IMAGE_MODELS or f"{pid}::{low}" in self.permanently_dead_models:
                    continue
                until = self.temp_broken_until.get(f"{pid}::{m}", 0.0)
                if until and now < until:
                    continue
                if until:
                    self.temp_broken_until.pop(f"{pid}::{m}", None)
                healthy.append(m)
            return healthy

    def _heal_model(self, pid: str, model_id: str, key: str, code: int, err_text: str):
        permanent = self._is_model_dead_error(code, err_text)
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
            logger.warning(f"🩹 [MEDIA AUTO-HEAL] '{model_id}' failed (HTTP {code}) on {pid}. Syncing live models...")
            self.sync_provider_models_live(pid, force=True, override_key=key)

    # --------------------------------------------------------------------------
    # 🖼️ PROVIDER IMAGE GENERATORS (RETURNS RAW BYTES + MIME + METADATA)
    # --------------------------------------------------------------------------
    def _try_huggingface(self, prompt: str, negative_prompt: str, width: int, height: int) -> Optional[Dict[str, Any]]:
        if not self._get_usable_keys("HUGGINGFACE"):
            return None
        self.sync_provider_models_live("HUGGINGFACE", force=False)
        models = self._get_healthy_models("HUGGINGFACE")
        if not models:
            return None

        for model_id in models[:3]:
            attempts = max(1, len(self._get_usable_keys("HUGGINGFACE")))
            for _ in range(attempts):
                key = self._get_current_key("HUGGINGFACE")
                if not key:
                    break
                # Modern HuggingFace Inference Router (fixes HTTP 410 on legacy api-inference.huggingface.co)
                url = f"https://router.huggingface.co/hf-inference/models/{model_id}"
                headers = {
                    "Authorization": f"Bearer {key}",
                    "Accept": "image/png, image/jpeg, image/webp, */*",
                }
                params: Dict[str, Any] = {"width": width, "height": height}
                if negative_prompt:
                    params["negative_prompt"] = negative_prompt
                payload: Dict[str, Any] = {"inputs": prompt, "parameters": params}

                try:
                    resp = requests.post(url, headers=headers, json=payload, timeout=HTTP_TIMEOUT_SEC)

                    # Smart 503 cold-start warmup wait (capped to avoid blocking Render worker)
                    if resp.status_code == 503:
                        try:
                            est = float(resp.json().get("estimated_time", 0))
                        except Exception:
                            est = 0.0
                        if 0 < est <= MAX_COLD_START_WAIT_SEC:
                            logger.info(f"⏳ [HF WARMUP] '{model_id}' loading ({est:.1f}s), waiting...")
                            time.sleep(min(est + 1.0, MAX_COLD_START_WAIT_SEC))
                            resp = requests.post(url, headers=headers, json=payload, timeout=HTTP_TIMEOUT_SEC)

                    if resp.status_code == 200:
                        mime = _detect_image_mime(resp.content)
                        if mime:
                            return {
                                "bytes": resp.content,
                                "mime": mime,
                                "provider": "HUGGINGFACE",
                                "model": model_id,
                            }
                        # Retry once without custom parameters in case model rejects width/height params
                        resp_simple = requests.post(url, headers=headers, json={"inputs": prompt}, timeout=HTTP_TIMEOUT_SEC)
                        if resp_simple.status_code == 200:
                            mime2 = _detect_image_mime(resp_simple.content)
                            if mime2:
                                return {
                                    "bytes": resp_simple.content,
                                    "mime": mime2,
                                    "provider": "HUGGINGFACE",
                                    "model": model_id,
                                }
                        break

                    err_body = (resp.text or "")[:300]
                    logger.warning(f"⚠️ [HF IMAGE] '{model_id}' HTTP {resp.status_code}: {err_body[:140]}")
                    if self._is_billing_error(resp.status_code, err_body):
                        with self._lock:
                            self.billing_dead_keys.add(f"HUGGINGFACE::{key}")
                        self._cycle_key("HUGGINGFACE")
                        continue
                    if self._is_model_dead_error(resp.status_code, err_body):
                        self._heal_model("HUGGINGFACE", model_id, key, resp.status_code, err_body)
                        break
                    if self._is_quota_or_auth(resp.status_code, err_body):
                        with self._lock:
                            self.key_cooldown_until[f"HUGGINGFACE::{key}"] = time.time() + self.SHORT_RPM_COOLDOWN_SEC
                        self._cycle_key("HUGGINGFACE")
                        continue
                    if resp.status_code == 503:
                        with self._lock:
                            self.temp_broken_until[f"HUGGINGFACE::{model_id}"] = time.time() + self.OVERLOADED_503_TTL_SEC
                    break
                except Exception as exc:
                    logger.warning(f"⚠️ [HF IMAGE] '{model_id}' network error: {exc}")
                    break
        return None

    def _try_gemini_imagen(self, prompt: str, aspect_ratio: str) -> Optional[Dict[str, Any]]:
        if not self._get_usable_keys("GEMINI"):
            return None
        self.sync_provider_models_live("GEMINI", force=False)
        models = self._get_healthy_models("GEMINI")
        if not models:
            return None

        clean_aspect = aspect_ratio if aspect_ratio in ("1:1", "16:9", "9:16", "4:3", "3:4") else "1:1"
        for model_id in models[:2]:
            attempts = max(1, len(self._get_usable_keys("GEMINI")))
            for _ in range(attempts):
                key = self._get_current_key("GEMINI")
                if not key:
                    break
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:predict?key={key}"
                payload = {
                    "instances": [{"prompt": prompt}],
                    "parameters": {"sampleCount": 1, "aspectRatio": clean_aspect},
                }
                try:
                    resp = requests.post(url, json=payload, timeout=HTTP_TIMEOUT_SEC)
                    if 200 <= resp.status_code < 300:
                        preds = resp.json().get("predictions") or []
                        b64_data = preds[0].get("bytesBase64Encoded") if preds and isinstance(preds[0], dict) else None
                        if b64_data:
                            raw_bytes = base64.b64decode(b64_data)
                            mime = _detect_image_mime(raw_bytes) or "image/png"
                            return {
                                "bytes": raw_bytes,
                                "mime": mime,
                                "provider": "GEMINI",
                                "model": model_id,
                            }
                        break

                    err_body = (resp.text or "")[:300]
                    logger.warning(f"⚠️ [GEMINI IMAGEN] '{model_id}' HTTP {resp.status_code}: {err_body[:140]}")
                    if self._is_billing_error(resp.status_code, err_body):
                        with self._lock:
                            self.billing_dead_keys.add(f"GEMINI::{key}")
                        self._cycle_key("GEMINI")
                        continue
                    if self._is_model_dead_error(resp.status_code, err_body):
                        self._heal_model("GEMINI", model_id, key, resp.status_code, err_body)
                        break
                    if self._is_quota_or_auth(resp.status_code, err_body):
                        with self._lock:
                            self.key_cooldown_until[f"GEMINI::{key}"] = time.time() + self.SHORT_RPM_COOLDOWN_SEC
                        self._cycle_key("GEMINI")
                        continue
                    break
                except Exception as exc:
                    logger.warning(f"⚠️ [GEMINI IMAGEN] '{model_id}' error: {exc}")
                    break
        return None

    def _try_openai_images(self, prompt: str, openai_size: str) -> Optional[Dict[str, Any]]:
        if not self._get_usable_keys("OPENAI"):
            return None
        self.sync_provider_models_live("OPENAI", force=False)
        models = self._get_healthy_models("OPENAI")
        if not models:
            return None

        for model_id in models[:2]:
            attempts = max(1, len(self._get_usable_keys("OPENAI")))
            for _ in range(attempts):
                key = self._get_current_key("OPENAI")
                if not key:
                    break
                headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
                payload: Dict[str, Any] = {
                    "model": model_id,
                    "prompt": prompt,
                    "n": 1,
                    "size": openai_size if "gpt-image" in model_id.lower() else "1024x1024",
                }
                if "dall-e" in model_id.lower():
                    payload["response_format"] = "b64_json"

                try:
                    resp = requests.post("https://api.openai.com/v1/images/generations", headers=headers, json=payload, timeout=HTTP_TIMEOUT_SEC)
                    if 200 <= resp.status_code < 300:
                        data_arr = resp.json().get("data") or []
                        first = data_arr[0] if data_arr and isinstance(data_arr[0], dict) else {}
                        if first.get("b64_json"):
                            raw_bytes = base64.b64decode(first["b64_json"])
                            mime = _detect_image_mime(raw_bytes) or "image/png"
                            return {"bytes": raw_bytes, "mime": mime, "provider": "OPENAI", "model": model_id}
                        if first.get("url"):
                            img_resp = requests.get(first["url"], timeout=25)
                            mime = _detect_image_mime(img_resp.content)
                            if img_resp.status_code == 200 and mime:
                                return {"bytes": img_resp.content, "mime": mime, "provider": "OPENAI", "model": model_id}
                        break

                    err_body = (resp.text or "")[:300]
                    logger.warning(f"⚠️ [OPENAI IMAGE] '{model_id}' HTTP {resp.status_code}: {err_body[:140]}")
                    if self._is_billing_error(resp.status_code, err_body):
                        with self._lock:
                            self.billing_dead_keys.add(f"OPENAI::{key}")
                        self._cycle_key("OPENAI")
                        continue
                    if self._is_model_dead_error(resp.status_code, err_body):
                        self._heal_model("OPENAI", model_id, key, resp.status_code, err_body)
                        break
                    if self._is_quota_or_auth(resp.status_code, err_body):
                        with self._lock:
                            self.key_cooldown_until[f"OPENAI::{key}"] = time.time() + self.SHORT_RPM_COOLDOWN_SEC
                        self._cycle_key("OPENAI")
                        continue
                    break
                except Exception as exc:
                    logger.warning(f"⚠️ [OPENAI IMAGE] '{model_id}' error: {exc}")
                    break
        return None

    def _try_free_pollinations_fallback(self, prompt: str, width: int, height: int) -> Optional[Dict[str, Any]]:
        """Zero-key resilient fallback when every paid/HF provider is missing or rate-limited."""
        allow_free = os.getenv("ALLOW_FREE_IMAGE_FALLBACK", "true").strip().lower() not in ("0", "false", "no", "off")
        if not allow_free:
            return None
        try:
            encoded_prompt = urllib.parse.quote(prompt[:400], safe="")
            seed = int(time.time()) % 100000
            url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?width={width}&height={height}&nologo=true&seed={seed}"
            resp = requests.get(url, timeout=35)
            if resp.status_code == 200:
                mime = _detect_image_mime(resp.content)
                if mime:
                    return {
                        "bytes": resp.content,
                        "mime": mime,
                        "provider": "POLLINATIONS_FREE",
                        "model": "flux-free",
                        "direct_url": url,
                    }
        except Exception as exc:
            logger.warning(f"⚠️ [POLLINATIONS FALLBACK] error: {exc}")
        return None

    # --------------------------------------------------------------------------
    # ☁️ RESILIENT CLOUDINARY UPLOADER (AUTO-CONFIG + RETRY + MIME-SAFE)
    # --------------------------------------------------------------------------
    @staticmethod
    def _ensure_cloudinary_configured() -> bool:
        if cloudinary is None:
            return False
        cloud_name = (os.getenv("CLOUDINARY_CLOUD_NAME") or "").strip()
        api_key = (os.getenv("CLOUDINARY_API_KEY") or "").strip()
        api_secret = (os.getenv("CLOUDINARY_API_SECRET") or "").strip()
        if not (cloud_name and api_key and api_secret):
            return False
        try:
            cloudinary.config(cloud_name=cloud_name, api_key=api_key, api_secret=api_secret)
            return True
        except Exception:
            return False

    def _upload_to_cloudinary(
        self,
        raw_bytes: bytes,
        mime: str,
        folder: str = DEFAULT_CLOUDINARY_FOLDER,
        provider: str = "AI",
        model: str = "unknown",
    ) -> Optional[str]:
        if not self._ensure_cloudinary_configured():
            logger.warning("⚠️ Cloudinary credentials missing — skipping cloud upload.")
            return None

        b64_img = base64.b64encode(raw_bytes).decode("utf-8")
        data_uri = f"data:{mime};base64,{b64_img}"
        safe_tag = re.sub(r"[^a-zA-Z0-9_-]+", "_", f"{provider}_{model}")[:48]

        for attempt in range(1, 3):
            try:
                upload_result = cloudinary.uploader.upload(
                    data_uri,
                    folder=folder,
                    resource_type="image",
                    tags=["saarthi_ai", safe_tag],
                )
                secure_url = upload_result.get("secure_url")
                if secure_url:
                    return str(secure_url)
            except Exception as exc:
                logger.warning(f"⚠️ Cloudinary upload attempt {attempt}/2 failed: {exc}")
                if attempt < 2:
                    time.sleep(1.0)
        return None

    # --------------------------------------------------------------------------
    # 🚀 UNIVERSAL GENERATION PIPELINE
    # --------------------------------------------------------------------------
    def generate(
        self,
        prompt: str,
        aspect_ratio: str = "1:1",
        negative_prompt: str = "",
        folder: str = DEFAULT_CLOUDINARY_FOLDER,
        save_to_cloudinary: bool = True,
    ) -> Dict[str, Any]:
        clean_prompt = re.sub(r"\s+", " ", (prompt or "").strip())[:MAX_PROMPT_LENGTH]
        if not clean_prompt:
            return {
                "success": False,
                "error": "Prompt khali hai boss.",
                "message": "Boss, image generate karne ke liye koi clear description (prompt) bataiye.",
            }

        self.refresh_env_keys()
        width, height, openai_size = _aspect_to_dimensions(aspect_ratio)

        t0 = time.perf_counter()
        result: Optional[Dict[str, Any]] = None

        # Multi-Provider Priority Cascade: HuggingFace Router -> Gemini Imagen -> OpenAI Images -> Free Fallback
        result = self._try_huggingface(clean_prompt, negative_prompt.strip(), width, height)
        if result is None:
            result = self._try_gemini_imagen(clean_prompt, aspect_ratio)
        if result is None:
            result = self._try_openai_images(clean_prompt, openai_size)
        if result is None:
            result = self._try_free_pollinations_fallback(clean_prompt, width, height)

        if result is None:
            has_any_key = any(bool(self._get_usable_keys(p["id"])) for p in self.PROVIDERS)
            msg = (
                "Boss, saare AI image models abhi busy ya unavailable hain. Thodi der baad dubara try karein."
                if has_any_key
                else "Boss, Hugging Face token (HF_TOKEN) ya koi bhi AI Image API key set nahi hai."
            )
            return {"success": False, "error": "All image providers failed", "message": msg}

        raw_bytes = result["bytes"]
        mime = result["mime"]
        provider = result["provider"]
        model = result["model"]
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        image_url: Optional[str] = None
        if save_to_cloudinary:
            image_url = self._upload_to_cloudinary(raw_bytes, mime, folder=folder, provider=provider, model=model)

        if not image_url and result.get("direct_url"):
            image_url = result["direct_url"]

        if not image_url:
            # Return safe base64 summary if Cloudinary isn't configured so caller still receives the image
            b64_out = base64.b64encode(raw_bytes).decode("utf-8")
            logger.info(f"🎨 Image generated via {provider}/{model} ({latency_ms}ms) without Cloudinary.")
            return {
                "success": True,
                "url": "",
                "data_uri": f"data:{mime};base64,{b64_out}",
                "provider": provider,
                "model": model,
                "mime": mime,
                "bytes_size": len(raw_bytes),
                "latency_ms": latency_ms,
                "generated_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "message": f"Boss, image {provider} ({model}) se generate ho gayi hai, par Cloudinary credentials set nahi hain isliye cloud URL nahi ban paaya.",
            }

        logger.info(f"✅🎨 Image Generated & Uploaded [{provider}/{model}] ({latency_ms}ms): {image_url}")
        return {
            "success": True,
            "url": image_url,
            "provider": provider,
            "model": model,
            "mime": mime,
            "bytes_size": len(raw_bytes),
            "latency_ms": latency_ms,
            "generated_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "message": f"Boss, image generate ho gayi hai! ({provider} • {model}) URL: {image_url}",
        }

    def get_health(self) -> Dict[str, Any]:
        self.refresh_env_keys()
        return {
            "engine": "UniversalMediaOrchestrator Mark 53.1",
            "cloudinary_ready": self._ensure_cloudinary_configured(),
            "providers": {
                spec["id"]: {
                    "usable_keys": len(self._get_usable_keys(spec["id"])),
                    "healthy_models": self._get_healthy_models(spec["id"])[:4],
                }
                for spec in self.PROVIDERS
            },
            "free_fallback_enabled": os.getenv("ALLOW_FREE_IMAGE_FALLBACK", "true").strip().lower() not in ("0", "false", "no", "off"),
        }


media_orchestrator = UniversalMediaOrchestrator()


# ==============================================================================
# 🎯 PUBLIC UNIVERSAL API + 100% BACKWARD-COMPATIBLE `generate_image_hf`
# ==============================================================================
def generate_image_universal(
    prompt: str,
    aspect_ratio: str = "1:1",
    negative_prompt: str = "",
    folder: str = DEFAULT_CLOUDINARY_FOLDER,
    save_to_cloudinary: bool = True,
) -> Dict[str, Any]:
    """Structured universal image generator for Render APIs, n8n workflows, and Creator Brain."""
    try:
        return media_orchestrator.generate(
            prompt=prompt,
            aspect_ratio=aspect_ratio,
            negative_prompt=negative_prompt,
            folder=folder,
            save_to_cloudinary=save_to_cloudinary,
        )
    except Exception as e:
        logger.error(f"🔴 Universal Image Gen Error: {e}")
        return {
            "success": False,
            "error": str(e),
            "message": "Boss, AI media pipeline mein error aa gaya.",
        }


def generate_image_hf(prompt: str) -> str:
    """
    Generates AI image via Universal Self-Healing Multi-Provider Pipeline
    (HuggingFace Router -> Gemini Imagen -> OpenAI Images -> Free Fallback) and uploads to Cloudinary.
    100% backward-compatible with `main.py` tool execution.
    """
    try:
        res = media_orchestrator.generate(prompt=prompt, folder=DEFAULT_CLOUDINARY_FOLDER, save_to_cloudinary=True)
        return str(res.get("message") or "Boss, AI media pipeline mein error aa gaya.")
    except Exception as e:
        logger.error(f"🔴 Image Gen Error: {e}")
        return "Boss, AI media pipeline mein error aa gaya."


def force_sync_image_models() -> Dict[str, List[str]]:
    """Triggers immediate live model discovery across HuggingFace, Gemini Imagen, and OpenAI."""
    return media_orchestrator.force_sync_all_models()


def get_media_engine_health() -> Dict[str, Any]:
    """Returns live diagnostics of configured keys, active image models, and Cloudinary readiness."""
    return media_orchestrator.get_health()
