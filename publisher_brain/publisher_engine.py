import os
import re
import hmac
import json
import html
import time
import hashlib
import logging
import datetime
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

# ==============================================================================
# 🚀📱📚 UNIVERSAL END-TO-END PUBLISHER & APP STORE ENGINE (Mark 53.1 — 29 Nov 2026)
# Developed By: ARK PATEL STUDIO & AR PATEL STUDIO (Amit Patel — India)
#
# 🛡️ ZERO-DELETION UPGRADE:
# 1. Preserves 100% backward-compatible `check_app_status(app_name, platform="uptodown") -> str`
#    for `main.py` tool execution.
# 2. Fixes fake KDP n8n claim: dispatches a REAL HMAC-signed n8n webhook (`KDP_REPORT_CHECK`)
#    when configured AND supports live Amazon ASIN storefront availability verification.
# 3. Deep Uptodown Inspector: clean URL slug builder, browser-grade headers, HTML title/version
#    extraction, and automatic Uptodown search fallback when direct slug returns 404.
# 4. Full Multi-Store Support: `uptodown`, `kdp`, `amazon` (Appstore), `getapps` (Xiaomi),
#    `playstore` (Google Play), and parallel `all` multi-store audit + `PUBLISHER_APPS_JSON` registry.
# 5. 5-Minute Thread-Safe Cache + Optional Auto-Alert to n8n when a live app gets delisted.
# ==============================================================================

HTTP_TIMEOUT_SEC = 10
STATUS_CACHE_TTL_SEC = 5 * 60
ALERT_COOLDOWN_SEC = 30 * 60

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

PLATFORM_ALIASES: Dict[str, str] = {
    "uptodown": "uptodown", "up to down": "uptodown",
    "kdp": "kdp", "kindle": "kdp", "amazon kdp": "kdp", "book": "kdp",
    "amazon": "amazon", "amazon appstore": "amazon", "appstore": "amazon",
    "getapps": "getapps", "xiaomi": "getapps", "xiaomi getapps": "getapps", "mi store": "getapps",
    "playstore": "playstore", "play store": "playstore", "google play": "playstore", "play": "playstore",
    "all": "all", "everywhere": "all", "sabhi": "all",
}


def _slugify_app_name(app_name: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "-", (app_name or "").strip().lower()).strip("-")
    return clean or "app"


def _normalize_platform(platform: str) -> str:
    low = re.sub(r"\s+", " ", (platform or "uptodown").strip().lower())
    return PLATFORM_ALIASES.get(low, low)


def _extract_html_metadata(html_text: str) -> Dict[str, str]:
    """Extracts clean page title, meta description, and detected version from store HTML."""
    meta: Dict[str, str] = {}
    if not html_text:
        return meta

    snippet = html_text[:60000]
    m_title = re.search(r"<title[^>]*>(.*?)</title>", snippet, flags=re.IGNORECASE | re.DOTALL)
    if m_title:
        meta["page_title"] = re.sub(r"\s+", " ", html.unescape(m_title.group(1))).strip()[:140]

    m_desc = re.search(
        r'<meta[^>]+(?:name|property)=["\'](?:description|og:description)["\'][^>]+content=["\']([^"\']+)["\']',
        snippet,
        flags=re.IGNORECASE,
    )
    if m_desc:
        meta["description"] = re.sub(r"\s+", " ", html.unescape(m_desc.group(1))).strip()[:200]

    m_ver = re.search(r'(?:version["\']?\s*[:=>]\s*["\']?|\bfor\s+Android\s+)(\d+\.\d+(?:\.\d+)?)', snippet, flags=re.IGNORECASE)
    if m_ver:
        meta["version"] = m_ver.group(1)

    return meta


def _parse_publisher_registry() -> Dict[str, Dict[str, Any]]:
    """
    Loads optional `PUBLISHER_APPS_JSON` env variable mapping app slugs to exact store metadata:
    Example:
    {
      "gram-calculator": {"uptodown_url": "https://gram-calculator.en.uptodown.com/android"},
      "pahchano-kaun-animal": {"package_id": "com.arpatelstudio.pahchanokaunanimal", "amazon_asin": "B0XXXXXXXX"}
    }
    """
    raw = (os.getenv("PUBLISHER_APPS_JSON") or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            out: Dict[str, Dict[str, Any]] = {}
            for k, v in parsed.items():
                if isinstance(v, dict):
                    out[_slugify_app_name(k)] = v
            return out
    except Exception as exc:
        logger.warning(f"⚠️ Invalid PUBLISHER_APPS_JSON format: {exc}")
    return {}


def _is_asin(value: str) -> bool:
    return bool(re.match(r"^B0[A-Z0-9]{8}$", (value or "").strip().upper()))


class UniversalPublisherOrchestrator:
    """Thread-safe, multi-platform app & KDP distribution status monitor."""

    def __init__(self):
        self._lock = threading.Lock()
        self._cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._last_alert_by_key: Dict[str, float] = {}
        self._metrics: Dict[str, Any] = {
            "total_checks": 0,
            "cache_hits": 0,
            "n8n_triggers": 0,
            "last_check_utc": None,
        }

    @staticmethod
    def _http_get_with_retry(url: str, timeout_sec: float = HTTP_TIMEOUT_SEC) -> Tuple[Optional[requests.Response], Optional[str], float]:
        t0 = time.perf_counter()
        last_err: Optional[str] = None
        for attempt in range(1, 3):
            try:
                resp = requests.get(url, headers=BROWSER_HEADERS, timeout=timeout_sec, allow_redirects=True)
                latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                if resp.status_code in (502, 503, 504) and attempt < 2:
                    time.sleep(1.0)
                    continue
                return resp, None, latency_ms
            except requests.Timeout:
                last_err = f"Timeout after {timeout_sec}s"
                if attempt < 2:
                    time.sleep(0.6)
                    continue
            except Exception as exc:
                last_err = str(exc)[:140]
                break
        return None, last_err or "Network unreachable", round((time.perf_counter() - t0) * 1000.0, 1)

    def _trigger_n8n_publisher_event(self, workflow_name: str, payload_data: Dict[str, Any]) -> Tuple[bool, str]:
        url = (os.getenv("N8N_KDP_WEBHOOK_URL") or os.getenv("N8N_WEBHOOK_URL") or "").strip()
        if not url.startswith(("http://", "https://")):
            return False, "N8N_WEBHOOK_URL not configured"

        body = {
            "workflow": workflow_name,
            "event": workflow_name,
            "data": payload_data,
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        body_bytes = json.dumps(body, separators=(",", ":")).encode("utf-8")
        headers = {"Content-Type": "application/json", "User-Agent": "SaarthiPublisherMonitor/53.1"}
        secret = (os.getenv("PUBLISHER_WEBHOOK_SECRET") or os.getenv("IOT_WEBHOOK_SECRET") or "").strip()
        if secret:
            sig = hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
            headers["X-Saarthi-Signature"] = f"sha256={sig}"

        try:
            resp = requests.post(url, data=body_bytes, headers=headers, timeout=10)
            if 200 <= resp.status_code < 300:
                with self._lock:
                    self._metrics["n8n_triggers"] += 1
                return True, f"HTTP {resp.status_code}"
            return False, f"HTTP {resp.status_code}"
        except Exception as exc:
            return False, str(exc)[:120]

    def _maybe_alert_delisted(self, app_name: str, platform: str, result: Dict[str, Any]):
        if result.get("status") != "NOT_FOUND":
            return
        auto_alert = os.getenv("PUBLISHER_AUTO_ALERT_N8N", "false").strip().lower() in ("1", "true", "yes", "on")
        if not auto_alert:
            return
        key = f"{_slugify_app_name(app_name)}::{platform}"
        now = time.time()
        with self._lock:
            if (now - self._last_alert_by_key.get(key, 0.0)) < ALERT_COOLDOWN_SEC:
                return
            self._last_alert_by_key[key] = now
        self._trigger_n8n_publisher_event("PUBLISHER_APP_DELISTED", {
            "app_name": app_name,
            "platform": platform,
            "url": result.get("url", ""),
            "http_code": result.get("http_code"),
        })

    # --------------------------------------------------------------------------
    # 🏪 PLATFORM-SPECIFIC CHECKERS
    # --------------------------------------------------------------------------
    def _check_uptodown(self, app_name: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
        slug = _slugify_app_name(app_name)
        url = (cfg.get("uptodown_url") or f"https://{slug}.en.uptodown.com/android").strip()

        resp, err, latency_ms = self._http_get_with_retry(url)
        if resp is None:
            return {
                "success": False,
                "platform": "uptodown",
                "app_name": app_name,
                "status": "NETWORK_ERROR",
                "http_code": None,
                "latency_ms": latency_ms,
                "url": url,
                "error": err,
                "speech": f"Boss, '{app_name}' ka Uptodown status fetch karne mein network timeout/error hua ({err}).",
            }

        if resp.status_code == 200:
            meta = _extract_html_metadata(resp.text)
            ver_note = f" | Version: {meta['version']}" if meta.get("version") else ""
            return {
                "success": True,
                "platform": "uptodown",
                "app_name": app_name,
                "status": "LIVE",
                "http_code": 200,
                "latency_ms": latency_ms,
                "url": str(resp.url or url),
                "metadata": meta,
                "speech": f"Boss, '{app_name}' Uptodown par live aur accessible hai (Status 200 OK{ver_note} • {latency_ms}ms).",
            }

        if resp.status_code == 404:
            # Automatic Uptodown Search Fallback to detect alternate URL slug
            alt_match = self._search_uptodown_alternate(app_name)
            if alt_match:
                return {
                    "success": True,
                    "platform": "uptodown",
                    "app_name": app_name,
                    "status": "LIVE_ALTERNATE_URL",
                    "http_code": 200,
                    "latency_ms": latency_ms,
                    "url": alt_match,
                    "speech": f"Boss, direct slug 404 tha par '{app_name}' Uptodown par is alternate URL par live mili: {alt_match}",
                }
            return {
                "success": True,
                "platform": "uptodown",
                "app_name": app_name,
                "status": "NOT_FOUND",
                "http_code": 404,
                "latency_ms": latency_ms,
                "url": url,
                "speech": (
                    f"Boss, '{app_name}' Uptodown par nahi mili (HTTP 404). "
                    "Shayad baseline quality policy rejection ke kaaran hata di gayi hai ya URL slug mismatch hai."
                ),
            }

        if resp.status_code in (403, 429):
            return {
                "success": False,
                "platform": "uptodown",
                "app_name": app_name,
                "status": "BLOCKED_OR_CHALLENGED",
                "http_code": resp.status_code,
                "latency_ms": latency_ms,
                "url": url,
                "speech": f"Boss, Uptodown ne anti-bot/rate-limit challenge (HTTP {resp.status_code}) diya hai — thodi der baad dubara check karein.",
            }

        return {
            "success": False,
            "platform": "uptodown",
            "app_name": app_name,
            "status": "SERVER_ERROR",
            "http_code": resp.status_code,
            "latency_ms": latency_ms,
            "url": url,
            "speech": f"Boss, Uptodown server ne HTTP {resp.status_code} return kiya hai.",
        }

    def _search_uptodown_alternate(self, app_name: str) -> Optional[str]:
        try:
            q = urllib.parse.quote(app_name.strip(), safe="")
            resp = requests.get(f"https://en.uptodown.com/android/search/{q}", headers=BROWSER_HEADERS, timeout=8)
            if resp.status_code != 200:
                return None
            slug = _slugify_app_name(app_name)
            links = re.findall(r"https://[a-z0-9-]+\.en\.uptodown\.com/android", resp.text, flags=re.IGNORECASE)
            for link in dict.fromkeys(links):
                host_slug = link.split("://", 1)[1].split(".en.uptodown.com", 1)[0].lower()
                if slug in host_slug or host_slug in slug:
                    return link
        except Exception:
            pass
        return None

    def _check_kdp(self, app_name: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
        asin = str(cfg.get("kdp_asin") or cfg.get("amazon_asin") or (app_name if _is_asin(app_name) else "")).strip().upper()
        book_url = (cfg.get("kdp_url") or (f"https://www.amazon.in/dp/{asin}" if asin else "")).strip()

        store_status = "API_REQUIRED"
        http_code: Optional[int] = None
        meta: Dict[str, str] = {}

        if book_url:
            resp, _, _ = self._http_get_with_retry(book_url)
            if resp is not None:
                http_code = resp.status_code
                if resp.status_code == 200 and "captcha" not in (resp.text or "").lower()[:15000]:
                    store_status = "LIVE"
                    meta = _extract_html_metadata(resp.text)
                elif resp.status_code == 404:
                    store_status = "NOT_FOUND"
                else:
                    store_status = "BLOCKED_OR_CHALLENGED"

        n8n_ok, n8n_detail = self._trigger_n8n_publisher_event("KDP_REPORT_CHECK", {
            "title_or_asin": app_name,
            "asin": asin,
            "platform": "kdp",
            "store_status": store_status,
        })

        if store_status == "LIVE":
            n8n_note = "n8n KDP report workflow bhi trigger kar diya gaya hai." if n8n_ok else "Sales report ke liye n8n KDP webhook configure karein."
            speech = f"Boss, '{app_name}' Amazon KDP storefront par live hai (200 OK). {n8n_note}"
        elif n8n_ok:
            speech = f"Boss, KDP sales/royalty reports ke liye Amazon KDP sync required hota hai — maine aapka n8n KDP workflow trigger kar diya hai ({n8n_detail})."
        else:
            speech = (
                f"Boss, KDP reports ke liye Amazon KDP / n8n integration required hai "
                f"(abhi N8N_WEBHOOK_URL trigger nahi ho paaya: {n8n_detail})."
            )

        return {
            "success": store_status == "LIVE" or n8n_ok,
            "platform": "kdp",
            "app_name": app_name,
            "status": store_status if store_status != "API_REQUIRED" else ("N8N_TRIGGERED" if n8n_ok else "UNCONFIGURED"),
            "http_code": http_code,
            "url": book_url,
            "metadata": meta,
            "n8n_triggered": n8n_ok,
            "n8n_detail": n8n_detail,
            "speech": speech,
        }

    def _check_amazon_appstore(self, app_name: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
        asin = str(cfg.get("amazon_asin") or (app_name if _is_asin(app_name) else "")).strip().upper()
        url = (cfg.get("amazon_url") or (f"https://www.amazon.in/dp/{asin}" if asin else "")).strip()
        if not url:
            q = urllib.parse.quote(app_name.strip(), safe="")
            url = f"https://www.amazon.in/s?k={q}&i=mobile-apps"

        resp, err, latency_ms = self._http_get_with_retry(url)
        if resp is None:
            return {
                "success": False, "platform": "amazon", "app_name": app_name,
                "status": "NETWORK_ERROR", "http_code": None, "latency_ms": latency_ms, "url": url,
                "speech": f"Boss, Amazon Appstore check karte waqt network error aaya ({err}).",
            }

        is_captcha = "captcha" in (resp.text or "").lower()[:15000]
        if resp.status_code == 200 and not is_captcha:
            found = bool(asin) or (app_name.lower() in (resp.text or "").lower())
            status = "LIVE" if found else "NOT_INDEXED"
            speech = (
                f"Boss, '{app_name}' Amazon Appstore par live/indexed dikh rahi hai ({latency_ms}ms)."
                if found else
                f"Boss, '{app_name}' Amazon Appstore search mein directly match nahi hui — exact ASIN `PUBLISHER_APPS_JSON` mein map karein."
            )
            return {
                "success": True, "platform": "amazon", "app_name": app_name, "status": status,
                "http_code": 200, "latency_ms": latency_ms, "url": url, "metadata": _extract_html_metadata(resp.text),
                "speech": speech,
            }
        if resp.status_code == 404:
            return {
                "success": True, "platform": "amazon", "app_name": app_name, "status": "NOT_FOUND",
                "http_code": 404, "latency_ms": latency_ms, "url": url,
                "speech": f"Boss, '{app_name}' Amazon Appstore par nahi mili (HTTP 404).",
            }
        return {
            "success": False, "platform": "amazon", "app_name": app_name, "status": "BLOCKED_OR_CHALLENGED",
            "http_code": resp.status_code, "latency_ms": latency_ms, "url": url,
            "speech": f"Boss, Amazon Appstore ne bot-check/HTTP {resp.status_code} diya hai — manual ya n8n browser check recommend hai.",
        }

    def _check_xiaomi_getapps(self, app_name: str, cfg: Dict[str, Any], package_id: str = "") -> Dict[str, Any]:
        pkg = (package_id or cfg.get("package_id") or "").strip()
        url = (cfg.get("getapps_url") or (f"https://global.app.mi.com/details?id={urllib.parse.quote(pkg, safe='')}" if pkg else "")).strip()
        if not url:
            return {
                "success": False, "platform": "getapps", "app_name": app_name,
                "status": "PACKAGE_ID_REQUIRED", "http_code": None, "url": "",
                "speech": f"Boss, Xiaomi GetApps check karne ke liye '{app_name}' ka Android package_id (jaise com.arpatelstudio.*) `PUBLISHER_APPS_JSON` mein add karein.",
            }

        resp, err, latency_ms = self._http_get_with_retry(url)
        if resp is None:
            return {
                "success": False, "platform": "getapps", "app_name": app_name,
                "status": "NETWORK_ERROR", "http_code": None, "latency_ms": latency_ms, "url": url,
                "speech": f"Boss, Xiaomi GetApps connect karne mein timeout/error aaya ({err}).",
            }
        if resp.status_code == 200:
            body_low = (resp.text or "").lower()
            if "not found" in body_low[:8000] and pkg.lower() not in body_low:
                return {
                    "success": True, "platform": "getapps", "app_name": app_name, "status": "NOT_FOUND",
                    "http_code": 404, "latency_ms": latency_ms, "url": url,
                    "speech": f"Boss, '{app_name}' ({pkg}) Xiaomi GetApps par live nahi dikh rahi.",
                }
            return {
                "success": True, "platform": "getapps", "app_name": app_name, "status": "LIVE",
                "http_code": 200, "latency_ms": latency_ms, "url": url, "metadata": _extract_html_metadata(resp.text),
                "speech": f"Boss, '{app_name}' ({pkg}) Xiaomi GetApps par accessible hai (Status 200 OK • {latency_ms}ms).",
            }
        return {
            "success": False, "platform": "getapps", "app_name": app_name,
            "status": "NOT_FOUND" if resp.status_code == 404 else "SERVER_ERROR",
            "http_code": resp.status_code, "latency_ms": latency_ms, "url": url,
            "speech": f"Boss, Xiaomi GetApps ne HTTP {resp.status_code} return kiya hai.",
        }

    def _check_google_play(self, app_name: str, cfg: Dict[str, Any], package_id: str = "") -> Dict[str, Any]:
        pkg = (package_id or cfg.get("package_id") or "").strip()
        if not pkg:
            return {
                "success": False, "platform": "playstore", "app_name": app_name,
                "status": "PACKAGE_ID_REQUIRED", "http_code": None, "url": "",
                "speech": f"Boss, Google Play Store check karne ke liye '{app_name}' ka package_id required hai.",
            }
        url = f"https://play.google.com/store/apps/details?id={urllib.parse.quote(pkg, safe='')}&hl=en_IN&gl=IN"
        resp, err, latency_ms = self._http_get_with_retry(url)
        if resp is None:
            return {
                "success": False, "platform": "playstore", "app_name": app_name,
                "status": "NETWORK_ERROR", "http_code": None, "latency_ms": latency_ms, "url": url,
                "speech": f"Boss, Google Play check karte waqt network error aaya ({err}).",
            }
        if resp.status_code == 200:
            return {
                "success": True, "platform": "playstore", "app_name": app_name, "status": "LIVE",
                "http_code": 200, "latency_ms": latency_ms, "url": url, "metadata": _extract_html_metadata(resp.text),
                "speech": f"Boss, '{app_name}' ({pkg}) Google Play Store par live hai (200 OK • {latency_ms}ms).",
            }
        if resp.status_code == 404:
            return {
                "success": True, "platform": "playstore", "app_name": app_name, "status": "NOT_FOUND",
                "http_code": 404, "latency_ms": latency_ms, "url": url,
                "speech": f"Boss, '{app_name}' ({pkg}) Google Play Store par nahi mili (HTTP 404).",
            }
        return {
            "success": False, "platform": "playstore", "app_name": app_name, "status": "SERVER_ERROR",
            "http_code": resp.status_code, "latency_ms": latency_ms, "url": url,
            "speech": f"Boss, Google Play Store ne HTTP {resp.status_code} return kiya hai.",
        }

    # --------------------------------------------------------------------------
    # 🚀 MAIN DISPATCHER (SINGLE STORE OR PARALLEL MULTI-STORE AUDIT)
    # --------------------------------------------------------------------------
    def check_status(
        self,
        app_name: str,
        platform: str = "uptodown",
        package_id: str = "",
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        clean_app = (app_name or "").strip()
        if not clean_app:
            return {
                "success": False,
                "error": "Empty app name",
                "speech": "Boss, kis app ya book ka publishing status check karna hai? Naam bataiye.",
            }

        norm_plat = _normalize_platform(platform)
        slug = _slugify_app_name(clean_app)
        registry = _parse_publisher_registry()
        cfg = registry.get(slug, {})
        cache_key = f"{slug}::{norm_plat}::{package_id.strip()}"
        now = time.time()

        with self._lock:
            self._metrics["total_checks"] += 1
            cached = self._cache.get(cache_key)
            if not force_refresh and cached and (now - cached[0]) < STATUS_CACHE_TTL_SEC:
                self._metrics["cache_hits"] += 1
                res_copy = dict(cached[1])
                res_copy["cached"] = True
                return res_copy

        if norm_plat == "all":
            stores_to_check = ["uptodown", "amazon"]
            if package_id or cfg.get("package_id"):
                stores_to_check.extend(["getapps", "playstore"])
            if cfg.get("kdp_asin") or cfg.get("kdp_url"):
                stores_to_check.append("kdp")

            sub_results: List[Dict[str, Any]] = []
            with ThreadPoolExecutor(max_workers=min(5, len(stores_to_check))) as pool:
                futs = {
                    pool.submit(self.check_status, clean_app, st, package_id, force_refresh): st
                    for st in stores_to_check
                }
                for fut in as_completed(futs):
                    try:
                        sub_results.append(fut.result())
                    except Exception as exc:
                        sub_results.append({"platform": futs[fut], "status": "ERROR", "error": str(exc)})

            lines = [f"Boss, '{clean_app}' Multi-Store Audit Report:"]
            for sr in sub_results:
                st_label = sr.get("status", "UNKNOWN")
                icon = "✅" if "LIVE" in st_label else ("⚠️" if st_label in ("BLOCKED_OR_CHALLENGED", "NOT_INDEXED") else "🔴")
                lines.append(f"{icon} {str(sr.get('platform', '')).upper()}: {st_label}")

            result = {
                "success": True,
                "platform": "all",
                "app_name": clean_app,
                "results": sub_results,
                "checked_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "cached": False,
                "speech": "\n".join(lines),
            }
        elif norm_plat == "uptodown":
            result = self._check_uptodown(clean_app, cfg)
        elif norm_plat == "kdp":
            result = self._check_kdp(clean_app, cfg)
        elif norm_plat == "amazon":
            result = self._check_amazon_appstore(clean_app, cfg)
        elif norm_plat == "getapps":
            result = self._check_xiaomi_getapps(clean_app, cfg, package_id=package_id)
        elif norm_plat == "playstore":
            result = self._check_google_play(clean_app, cfg, package_id=package_id)
        else:
            return {
                "success": False,
                "platform": norm_plat,
                "app_name": clean_app,
                "status": "UNSUPPORTED_PLATFORM",
                "speech": "Boss, platform recognized nahi hua. Kripya Uptodown, KDP, Amazon, GetApps, PlayStore, ya All specify karein.",
            }

        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        result.setdefault("checked_at_utc", now_iso)
        result["cached"] = False

        with self._lock:
            self._cache[cache_key] = (now, result)
            self._metrics["last_check_utc"] = now_iso

        self._maybe_alert_delisted(clean_app, norm_plat, result)
        logger.info(f"📱 [PUBLISHER] '{clean_app}' on {norm_plat} -> {result.get('status')}")
        return result

    def audit_registered_apps(self, force_refresh: bool = False) -> Dict[str, Any]:
        """Audits every app configured inside `PUBLISHER_APPS_JSON` concurrently."""
        reg = _parse_publisher_registry()
        if not reg:
            return {
                "success": False,
                "apps": [],
                "message": "Boss, batch audit ke liye PUBLISHER_APPS_JSON environment variable mein apps register karein.",
            }
        reports = []
        with ThreadPoolExecutor(max_workers=min(4, len(reg))) as pool:
            futs = [
                pool.submit(self.check_status, slug.replace("-", " ").title(), "all", str(cfg.get("package_id") or ""), force_refresh)
                for slug, cfg in reg.items()
            ]
            for fut in as_completed(futs):
                try:
                    reports.append(fut.result())
                except Exception:
                    pass
        return {"success": True, "total_apps": len(reports), "reports": reports}

    def get_health(self) -> Dict[str, Any]:
        reg = _parse_publisher_registry()
        with self._lock:
            return {
                "engine": "UniversalPublisherOrchestrator Mark 53.1",
                "supported_platforms": ["uptodown", "kdp", "amazon", "getapps", "playstore", "all"],
                "registered_apps_count": len(reg),
                "n8n_kdp_webhook_ready": bool((os.getenv("N8N_KDP_WEBHOOK_URL") or os.getenv("N8N_WEBHOOK_URL") or "").strip()),
                "metrics": dict(self._metrics),
            }


publisher_orchestrator = UniversalPublisherOrchestrator()


# ==============================================================================
# 🎯 PUBLIC API (100% BACKWARD-COMPATIBLE WITH `main.py`)
# ==============================================================================
def check_app_status(app_name: str, platform: str = "uptodown") -> str:
    """
    Checks app indexing, metadata & live status on distribution platforms
    (Uptodown, KDP + Real n8n Trigger, Amazon Appstore, Xiaomi GetApps, Google Play, or All).
    """
    try:
        res = publisher_orchestrator.check_status(app_name=app_name, platform=platform)
        return str(res.get("speech") or "Boss, app status fetch karne mein network timeout hua.")
    except Exception as e:
        logger.error(f"🔴 Publisher Brain Error: {e}")
        return "Boss, app status fetch karne mein network timeout hua."


def check_app_status_universal(
    app_name: str,
    platform: str = "uptodown",
    package_id: str = "",
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """Structured JSON publisher status API for FastAPI endpoints, dashboards, and n8n workflows."""
    return publisher_orchestrator.check_status(
        app_name=app_name,
        platform=platform,
        package_id=package_id,
        force_refresh=force_refresh,
    )


def audit_all_registered_apps(force_refresh: bool = False) -> Dict[str, Any]:
    """Concurrently audits all apps registered in `PUBLISHER_APPS_JSON` across configured stores."""
    return publisher_orchestrator.audit_registered_apps(force_refresh=force_refresh)


def get_publisher_engine_health() -> Dict[str, Any]:
    """Returns live publisher engine configuration readiness and execution metrics."""
    return publisher_orchestrator.get_health()
