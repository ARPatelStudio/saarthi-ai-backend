import os
import re
import hmac
import json
import time
import hashlib
import logging
import datetime
import threading
import urllib.parse
from collections import deque
from typing import Any, Dict, List, Optional, Tuple

import requests

try:
    import firebase_admin
    from firebase_admin import messaging
except ImportError:
    firebase_admin = None
    messaging = None

logger = logging.getLogger(__name__)

# ==============================================================================
# 🏠⚡ UNIVERSAL END-TO-END SELF-HEALING IoT ENGINE (Mark 53.1 — 29 Nov 2026)
# Developed By: ARK PATEL STUDIO & AR PATEL STUDIO (Amit Patel — India)
#
# 🛡️ ZERO-DELETION UPGRADE:
# 1. Preserves 100% backward-compatible `trigger_iot_webhook(device_name, action) -> str`
#    for `main.py` tool execution.
# 2. Smart Hinglish/Hindi/English Device + Action + Value Normalizer.
# 3. 7-Tier Autonomous Multi-Transport Dispatch Chain with 2-attempt transient retry:
#    Device Registry (`IOT_DEVICES_JSON`) -> Home Assistant REST API ->
#    Dedicated IoT Webhook (`IOT_WEBHOOK_URL` + HMAC-SHA256) -> n8n Bridge ->
#    MacroDroid Cloud Webhook -> IFTTT Maker -> Firebase FCM Android Wi-Fi Relay.
# 4. Honest zero-fake status reporting + 50-event command audit ring buffer + telemetry.
# ==============================================================================

HTTP_TIMEOUT_SEC = 10
MAX_AUDIT_HISTORY = 50

DEVICE_ALIASES: Dict[str, Tuple[str, str]] = {
    # alias -> (canonical_slug, home_assistant_domain)
    "light": ("light", "light"), "lights": ("light", "light"), "bulb": ("light", "light"),
    "batti": ("light", "light"), "lamp": ("light", "light"), "tubelight": ("light", "light"),
    "led": ("light", "light"), "लाइट": ("light", "light"), "बल्ब": ("light", "light"),
    "fan": ("fan", "fan"), "pankha": ("fan", "fan"), "ceiling fan": ("fan", "fan"), "पंखा": ("fan", "fan"),
    "ac": ("ac", "climate"), "air conditioner": ("ac", "climate"), "cooler": ("cooler", "fan"),
    "tv": ("tv", "media_player"), "television": ("tv", "media_player"), "smart tv": ("tv", "media_player"),
    "geyser": ("geyser", "switch"), "heater": ("heater", "switch"), "water heater": ("geyser", "switch"),
    "plug": ("smart_plug", "switch"), "socket": ("smart_plug", "switch"), "switch": ("switch", "switch"),
    "charger": ("charger", "switch"), "router": ("router", "switch"), "wifi": ("router", "switch"),
    "curtain": ("curtain", "cover"), "curtains": ("curtain", "cover"), "parda": ("curtain", "cover"),
    "blinds": ("curtain", "cover"), "gate": ("gate", "cover"), "garage": ("garage", "cover"),
    "lock": ("door_lock", "lock"), "door": ("door_lock", "lock"), "darwaza": ("door_lock", "lock"),
    "speaker": ("speaker", "media_player"), "music": ("speaker", "media_player"),
    "camera": ("camera", "camera"), "cctv": ("camera", "camera"),
    "pc": ("pc", "switch"), "computer": ("pc", "switch"), "laptop": ("pc", "switch"),
}

ACTION_ALIASES: Dict[str, str] = {
    "on": "ON", "turn on": "ON", "switch on": "ON", "start": "ON", "enable": "ON",
    "chalu": "ON", "chalu karo": "ON", "on karo": "ON", "jala do": "ON", "jalao": "ON",
    "open": "ON", "kholo": "ON", "khol do": "ON", "चालू": "ON",
    "off": "OFF", "turn off": "OFF", "switch off": "OFF", "stop": "OFF", "disable": "OFF",
    "band": "OFF", "band karo": "OFF", "off karo": "OFF", "bujha do": "OFF",
    "close": "OFF", "shut": "OFF", "बंद": "OFF",
    "toggle": "TOGGLE", "flip": "TOGGLE", "badlo": "TOGGLE",
    "lock": "LOCK", "tala lagao": "LOCK",
    "unlock": "UNLOCK", "tala kholo": "UNLOCK",
    "up": "INCREASE", "increase": "INCREASE", "high": "INCREASE", "bright": "INCREASE",
    "badhao": "INCREASE", "tez": "INCREASE", "tez karo": "INCREASE",
    "down": "DECREASE", "decrease": "DECREASE", "low": "DECREASE", "dim": "DECREASE",
    "kam": "DECREASE", "kam karo": "DECREASE", "dheema": "DECREASE",
    "mute": "MUTE", "unmute": "UNMUTE", "pause": "PAUSE", "play": "PLAY",
    "status": "STATUS", "check": "STATUS",
}


def _slugify(text: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")
    return clean or "device"


def _normalize_device_and_action(device_name: str, action: str) -> Dict[str, Any]:
    raw_dev = re.sub(r"\s+", " ", (device_name or "").strip())
    raw_act = re.sub(r"\s+", " ", (action or "").strip())
    dev_low = raw_dev.lower()
    act_low = raw_act.lower()

    # Extract optional numeric value (e.g., "set 24", "50%", "speed 3")
    num_match = re.search(r"(-?\d+(?:\.\d+)?)", act_low)
    numeric_value = float(num_match.group(1)) if num_match else None

    canonical_action = ACTION_ALIASES.get(act_low)
    if not canonical_action:
        for phrase, mapped in sorted(ACTION_ALIASES.items(), key=lambda kv: -len(kv[0])):
            if re.search(rf"\b{re.escape(phrase)}\b", act_low):
                canonical_action = mapped
                break
    if not canonical_action:
        canonical_action = "SET_VALUE" if numeric_value is not None else (raw_act.upper() or "TOGGLE")

    # Detect Home Assistant domain & clean device slug
    ha_domain = "switch"
    matched_base = None
    for alias, (slug, domain) in sorted(DEVICE_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if alias == dev_low or re.search(rf"\b{re.escape(alias)}\b", dev_low):
            ha_domain = domain
            matched_base = slug
            break

    device_slug = _slugify(raw_dev)
    if dev_low in DEVICE_ALIASES and matched_base:
        device_slug = matched_base

    return {
        "raw_device": raw_dev,
        "device_slug": device_slug,
        "ha_domain": ha_domain,
        "raw_action": raw_act,
        "canonical_action": canonical_action,
        "numeric_value": numeric_value,
    }


def _build_hmac_signature(payload_bytes: bytes, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()


def _parse_device_registry() -> Dict[str, Dict[str, Any]]:
    """
    Loads optional `IOT_DEVICES_JSON` env variable mapping device slugs to custom configs:
    Example:
    {
      "bedroom_fan": {"url": "https://my-tunnel.example/fan", "method": "POST", "ha_entity_id": "fan.bedroom"},
      "ac": {"ha_entity_id": "climate.living_room_ac"}
    }
    """
    raw = (os.getenv("IOT_DEVICES_JSON") or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            normalized: Dict[str, Dict[str, Any]] = {}
            for k, v in parsed.items():
                if isinstance(v, str):
                    normalized[_slugify(k)] = {"url": v.strip()}
                elif isinstance(v, dict):
                    normalized[_slugify(k)] = v
            return normalized
    except Exception as e:
        logger.warning(f"⚠️ Invalid IOT_DEVICES_JSON format: {e}")
    return {}


class UniversalIoTOrchestrator:
    """Thread-safe, multi-transport smart-home & local-network IoT command dispatcher."""

    def __init__(self):
        self._lock = threading.Lock()
        self._audit_log: deque = deque(maxlen=MAX_AUDIT_HISTORY)
        self._metrics: Dict[str, Any] = {
            "total_commands": 0,
            "successful_commands": 0,
            "failed_commands": 0,
            "transport_hits": {},
            "last_command_utc": None,
        }

    def _http_dispatch_with_retry(
        self,
        method: str,
        url: str,
        json_payload: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        timeout_sec: float = HTTP_TIMEOUT_SEC,
        sign_secret: str = "",
    ) -> Tuple[bool, int, str]:
        req_headers = {"User-Agent": "SaarthiIoTOrchestrator/53.1", "Accept": "application/json, text/plain, */*"}
        if headers:
            req_headers.update(headers)

        body_bytes = b""
        if json_payload is not None and method.upper() in ("POST", "PUT", "PATCH"):
            req_headers.setdefault("Content-Type", "application/json")
            body_bytes = json.dumps(json_payload, separators=(",", ":")).encode("utf-8")
            if sign_secret:
                req_headers["X-Saarthi-Signature"] = f"sha256={_build_hmac_signature(body_bytes, sign_secret)}"

        last_code = 0
        last_err = ""
        for attempt in range(1, 3):
            try:
                if method.upper() == "GET":
                    resp = requests.get(url, headers=req_headers, timeout=timeout_sec)
                else:
                    resp = requests.request(
                        method.upper(),
                        url,
                        data=body_bytes if body_bytes else None,
                        headers=req_headers,
                        timeout=timeout_sec,
                    )
                last_code = resp.status_code
                if 200 <= resp.status_code < 300:
                    return True, resp.status_code, (resp.text or "")[:180]
                last_err = f"HTTP {resp.status_code}: {(resp.text or '')[:120]}"
                if resp.status_code in (502, 503, 504) and attempt < 2:
                    time.sleep(1.0)
                    continue
                return False, resp.status_code, last_err
            except requests.Timeout:
                last_err = f"Timeout ({timeout_sec}s)"
                if attempt < 2:
                    time.sleep(0.6)
                    continue
            except Exception as exc:
                last_err = str(exc)[:140]
                break
        return False, last_code, last_err

    # --------------------------------------------------------------------------
    # 🔌 7-TIER TRANSPORT DISPATCHERS
    # --------------------------------------------------------------------------
    def _try_direct_device_webhook(
        self,
        device_cfg: Dict[str, Any],
        envelope: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        url = (device_cfg.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            return None
        method = str(device_cfg.get("method") or "POST").upper()
        custom_headers = device_cfg.get("headers") if isinstance(device_cfg.get("headers"), dict) else {}
        secret = (device_cfg.get("secret") or os.getenv("IOT_WEBHOOK_SECRET") or "").strip()

        ok, code, detail = self._http_dispatch_with_retry(
            method=method,
            url=url,
            json_payload=envelope if method != "GET" else None,
            headers=custom_headers,
            sign_secret=secret,
        )
        return {"transport": "DIRECT_DEVICE_WEBHOOK", "success": ok, "http_code": code, "detail": detail}

    def _try_home_assistant(
        self,
        norm: Dict[str, Any],
        device_cfg: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        ha_url = (os.getenv("HOME_ASSISTANT_URL") or "").strip().rstrip("/")
        ha_token = (os.getenv("HOME_ASSISTANT_TOKEN") or "").strip()
        if not (ha_url and ha_token):
            return None

        entity_id = (device_cfg.get("ha_entity_id") or "").strip()
        domain = entity_id.split(".", 1)[0] if "." in entity_id else norm["ha_domain"]
        if not entity_id:
            entity_id = f"{domain}.{norm['device_slug']}"

        act = norm["canonical_action"]
        num_val = norm["numeric_value"]
        service_data: Dict[str, Any] = {"entity_id": entity_id}

        if domain == "cover":
            service = "open_cover" if act == "ON" else ("close_cover" if act == "OFF" else "toggle")
        elif domain == "lock":
            service = "lock" if act in ("LOCK", "ON") else "unlock"
        elif domain == "climate" and act == "SET_VALUE" and num_val is not None:
            service = "set_temperature"
            service_data["temperature"] = num_val
        elif domain == "light" and act == "SET_VALUE" and num_val is not None:
            service = "turn_on"
            service_data["brightness_pct"] = max(1, min(100, int(num_val)))
        elif act == "ON":
            service = "turn_on"
        elif act == "OFF":
            service = "turn_off"
        else:
            service = "toggle"

        url = f"{ha_url}/api/services/{domain}/{service}"
        headers = {"Authorization": f"Bearer {ha_token}"}
        ok, code, detail = self._http_dispatch_with_retry("POST", url, json_payload=service_data, headers=headers)
        return {
            "transport": "HOME_ASSISTANT",
            "success": ok,
            "http_code": code,
            "detail": f"{domain}.{service} -> {entity_id} ({detail})" if ok else detail,
        }

    def _try_dedicated_iot_webhook(self, envelope: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        iot_url = (os.getenv("IOT_WEBHOOK_URL") or "").strip()
        if not iot_url.startswith(("http://", "https://")):
            return None
        headers: Dict[str, str] = {}
        iot_token = (os.getenv("IOT_WEBHOOK_TOKEN") or os.getenv("SAARTHI_API_KEY") or "").strip()
        if iot_token:
            headers["Authorization"] = f"Bearer {iot_token}"
            headers["x-api-key"] = iot_token
        secret = (os.getenv("IOT_WEBHOOK_SECRET") or "").strip()

        ok, code, detail = self._http_dispatch_with_retry("POST", iot_url, json_payload=envelope, headers=headers, sign_secret=secret)
        return {"transport": "IOT_WEBHOOK", "success": ok, "http_code": code, "detail": detail}

    def _try_n8n_bridge(self, envelope: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        n8n_url = (os.getenv("N8N_IOT_WEBHOOK_URL") or os.getenv("N8N_WEBHOOK_URL") or "").strip()
        if not n8n_url.startswith(("http://", "https://")):
            return None
        payload = {
            "workflow": "IOT_CONTROL",
            "event": "IOT_COMMAND",
            "data": envelope,
            "timestamp": envelope["timestamp_utc"],
        }
        secret = (os.getenv("IOT_WEBHOOK_SECRET") or "").strip()
        ok, code, detail = self._http_dispatch_with_retry("POST", n8n_url, json_payload=payload, sign_secret=secret)
        return {"transport": "N8N_BRIDGE", "success": ok, "http_code": code, "detail": detail}

    def _try_macrodroid_webhook(self, norm: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        base = (os.getenv("MACRODROID_WEBHOOK_BASE_URL") or "").strip().rstrip("/")
        if not base.startswith(("http://", "https://")):
            return None
        identifier = (os.getenv("MACRODROID_IOT_IDENTIFIER") or "saarthi_iot").strip().lstrip("/")
        params = urllib.parse.urlencode({
            "device": norm["device_slug"],
            "raw_device": norm["raw_device"],
            "action": norm["canonical_action"],
            "value": "" if norm["numeric_value"] is None else str(norm["numeric_value"]),
        })
        url = f"{base}/{identifier}?{params}"
        ok, code, detail = self._http_dispatch_with_retry("GET", url)
        return {"transport": "MACRODROID", "success": ok, "http_code": code, "detail": detail}

    def _try_ifttt_webhook(self, norm: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        ifttt_key = (os.getenv("IFTTT_WEBHOOK_KEY") or "").strip()
        if not ifttt_key:
            return None
        event_name = (os.getenv("IFTTT_IOT_EVENT") or f"saarthi_{norm['device_slug']}_{norm['canonical_action'].lower()}").strip()
        url = f"https://maker.ifttt.com/trigger/{urllib.parse.quote(event_name, safe='')}/with/key/{urllib.parse.quote(ifttt_key, safe='')}"
        payload = {
            "value1": norm["raw_device"],
            "value2": norm["canonical_action"],
            "value3": "" if norm["numeric_value"] is None else str(norm["numeric_value"]),
        }
        ok, code, detail = self._http_dispatch_with_retry("POST", url, json_payload=payload)
        return {"transport": "IFTTT", "success": ok, "http_code": code, "detail": detail}

    def _try_fcm_android_relay(self, norm: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        fcm_token = (os.getenv("FCM_TARGET_TOKEN") or "").strip()
        if not (fcm_token and firebase_admin is not None and messaging is not None and getattr(firebase_admin, "_apps", None)):
            return None
        try:
            msg = messaging.Message(
                data={
                    "type": "IOT_COMMAND",
                    "command": f"{norm['raw_device']}:{norm['canonical_action']}",
                    "device_name": norm["raw_device"],
                    "device_slug": norm["device_slug"],
                    "action": norm["canonical_action"],
                    "value": "" if norm["numeric_value"] is None else str(norm["numeric_value"]),
                },
                android=messaging.AndroidConfig(priority="high", ttl=datetime.timedelta(minutes=2)),
                token=fcm_token,
            )
            msg_id = messaging.send(msg)
            return {"transport": "FCM_ANDROID_RELAY", "success": True, "http_code": 200, "detail": f"FCM:{msg_id}"}
        except Exception as exc:
            return {"transport": "FCM_ANDROID_RELAY", "success": False, "http_code": 0, "detail": str(exc)[:140]}

    # --------------------------------------------------------------------------
    # 🚀 MAIN EXECUTION PIPELINE
    # --------------------------------------------------------------------------
    def dispatch(
        self,
        device_name: str,
        action: str,
        extra_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if not (device_name or "").strip() or not (action or "").strip():
            return {
                "success": False,
                "error": "Missing device_name or action",
                "message": "Boss, IoT command ke liye device ka naam aur action (ON/OFF/value) dono bataiye.",
            }

        norm = _normalize_device_and_action(device_name, action)
        registry = _parse_device_registry()
        device_cfg = registry.get(norm["device_slug"], {})
        now_utc = datetime.datetime.now(datetime.timezone.utc).isoformat()

        envelope: Dict[str, Any] = {
            "source": "SaarthiOmniCore",
            "device_name": norm["raw_device"],
            "device_slug": norm["device_slug"],
            "ha_domain": norm["ha_domain"],
            "action": norm["canonical_action"],
            "raw_action": norm["raw_action"],
            "value": norm["numeric_value"],
            "extra": extra_params or {},
            "timestamp_utc": now_utc,
        }

        attempts: List[Dict[str, Any]] = []
        winner: Optional[Dict[str, Any]] = None

        dispatch_steps = [
            lambda: self._try_direct_device_webhook(device_cfg, envelope),
            lambda: self._try_home_assistant(norm, device_cfg),
            lambda: self._try_dedicated_iot_webhook(envelope),
            lambda: self._try_n8n_bridge(envelope),
            lambda: self._try_macrodroid_webhook(norm),
            lambda: self._try_ifttt_webhook(norm),
            lambda: self._try_fcm_android_relay(norm),
        ]

        for step in dispatch_steps:
            res = step()
            if res is None:
                continue
            attempts.append(res)
            if res.get("success"):
                winner = res
                break

        with self._lock:
            self._metrics["total_commands"] += 1
            self._metrics["last_command_utc"] = now_utc
            if winner:
                self._metrics["successful_commands"] += 1
                t_name = winner["transport"]
                self._metrics["transport_hits"][t_name] = self._metrics["transport_hits"].get(t_name, 0) + 1
            else:
                self._metrics["failed_commands"] += 1

            self._audit_log.append({
                "timestamp_utc": now_utc,
                "device": norm["raw_device"],
                "slug": norm["device_slug"],
                "action": norm["canonical_action"],
                "success": bool(winner),
                "transport": winner["transport"] if winner else "NONE",
            })

        if winner:
            transport = winner["transport"]
            logger.info(f"🏠✅ [IoT OK via {transport}] '{norm['raw_device']}' -> {norm['canonical_action']}")
            return {
                "success": True,
                "device": norm["raw_device"],
                "device_slug": norm["device_slug"],
                "action": norm["canonical_action"],
                "value": norm["numeric_value"],
                "transport": transport,
                "attempts": attempts,
                "timestamp_utc": now_utc,
                "message": f"Boss, Maine '{norm['raw_device']}' par '{norm['canonical_action']}' command bhej di hai ({transport} triggered).",
            }

        if not attempts:
            logger.warning("⚠️ IoT command skipped: no IoT transport configured in environment variables.")
            return {
                "success": False,
                "device": norm["raw_device"],
                "action": norm["canonical_action"],
                "error": "No IoT transport configured",
                "attempts": [],
                "message": (
                    f"Boss, '{norm['raw_device']}' par '{norm['canonical_action']}' bhejne ke liye abhi koi IoT bridge "
                    "(HOME_ASSISTANT_URL, IOT_WEBHOOK_URL, N8N_WEBHOOK_URL, MACRODROID_WEBHOOK_BASE_URL, ya FCM_TARGET_TOKEN) configured nahi hai."
                ),
            }

        last_reason = attempts[-1].get("detail") or "Transport unreachable"
        logger.error(f"🔴 [IoT FAILED] '{norm['raw_device']}' -> {norm['canonical_action']} | Attempts={attempts}")
        return {
            "success": False,
            "device": norm["raw_device"],
            "action": norm["canonical_action"],
            "error": last_reason,
            "attempts": attempts,
            "message": f"Boss, '{norm['raw_device']}' tak '{norm['canonical_action']}' command pahunchane mein network error aaya ({last_reason}).",
        }

    def list_devices(self) -> Dict[str, Any]:
        reg = _parse_device_registry()
        return {
            "custom_registered_devices": list(reg.keys()),
            "built_in_aliases_count": len(DEVICE_ALIASES),
        }

    def get_health(self) -> Dict[str, Any]:
        configured_transports: List[str] = []
        if _parse_device_registry():
            configured_transports.append("DIRECT_DEVICE_WEBHOOK")
        if (os.getenv("HOME_ASSISTANT_URL") or "").strip() and (os.getenv("HOME_ASSISTANT_TOKEN") or "").strip():
            configured_transports.append("HOME_ASSISTANT")
        if (os.getenv("IOT_WEBHOOK_URL") or "").strip():
            configured_transports.append("IOT_WEBHOOK")
        if (os.getenv("N8N_IOT_WEBHOOK_URL") or os.getenv("N8N_WEBHOOK_URL") or "").strip():
            configured_transports.append("N8N_BRIDGE")
        if (os.getenv("MACRODROID_WEBHOOK_BASE_URL") or "").strip():
            configured_transports.append("MACRODROID")
        if (os.getenv("IFTTT_WEBHOOK_KEY") or "").strip():
            configured_transports.append("IFTTT")
        if (os.getenv("FCM_TARGET_TOKEN") or "").strip():
            configured_transports.append("FCM_ANDROID_RELAY")

        with self._lock:
            return {
                "engine": "UniversalIoTOrchestrator Mark 53.1",
                "configured_transports": configured_transports,
                "hmac_signing_enabled": bool((os.getenv("IOT_WEBHOOK_SECRET") or "").strip()),
                "metrics": dict(self._metrics),
                "recent_commands": list(self._audit_log)[-5:],
            }


iot_orchestrator = UniversalIoTOrchestrator()


# ==============================================================================
# 🎯 PUBLIC API (100% BACKWARD-COMPATIBLE WITH `main.py`)
# ==============================================================================
def trigger_iot_webhook(device_name: str, action: str) -> str:
    """
    Universal End-to-End Smart Home & IoT Command Trigger.
    Supports Home Assistant, Custom Device Webhooks, n8n, MacroDroid, IFTTT, and Android FCM Wi-Fi Relay.
    """
    try:
        res = iot_orchestrator.dispatch(device_name=device_name, action=action)
        return str(res.get("message") or "Boss, IoT command process nahi ho paayi.")
    except Exception as e:
        logger.error(f"🔴 IoT Engine Error: {e}")
        return "Boss, IoT controller mein internal error aa gaya."


def trigger_iot_universal(
    device_name: str,
    action: str,
    extra_params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Structured JSON IoT API for FastAPI routes, Android HUD controls, and n8n workflows."""
    return iot_orchestrator.dispatch(device_name=device_name, action=action, extra_params=extra_params)


def list_registered_iot_devices() -> Dict[str, Any]:
    """Lists configured custom devices and built-in smart-home aliases."""
    return iot_orchestrator.list_devices()


def get_iot_engine_health() -> Dict[str, Any]:
    """Returns configured IoT transports, execution metrics, and recent audit trail."""
    return iot_orchestrator.get_health()
