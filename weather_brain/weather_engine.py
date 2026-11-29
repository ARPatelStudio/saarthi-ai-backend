import os
import re
import time
import logging
import datetime
import threading
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import requests
import pytz

logger = logging.getLogger(__name__)

# ==============================================================================
# 🌤️⛈️ UNIVERSAL END-TO-END SELF-HEALING WEATHER & THREAT ENGINE (Mark 53.1 — 29 Nov 2026)
# Developed By: ARK PATEL STUDIO & AR PATEL STUDIO (Amit Patel — India)
#
# 🛡️ ZERO-DELETION UPGRADE:
# 1. Preserves 100% backward-compatible signatures for `main.py`:
#    - `get_live_weather(location: str, api_key: str = "") -> str`
#    - `analyze_weather_threats(lat: float, lon: float, api_key: str = "") -> Tuple[str, str, List[str]]`
# 2. Enforces HTTPS everywhere (fixes insecure plaintext `http://api.openweathermap.org`).
# 3. 3-Tier Zero-Downtime Failover (works even WITHOUT `WEATHER_API_KEY`!):
#    OpenWeatherMap HTTPS (multi-key support) -> Open-Meteo Free HTTPS (Geocoding +
#    Current + Reverse Geocode) -> wttr.in JSON Fallback.
# 4. Calibrated Extreme-Weather Threat Engine: fixes false flood alarm on light rain (`500`),
#    and adds Heatwave (>=42°C), Coldwave (<=4°C), Cyclone Winds (>=55 km/h), Dense Fog,
#    Thunderstorm, Heavy Rain/Flood, Hail/Snowstorm, Tornado, & WMO severe code detection.
# 5. Indian Ritu (Season) context + 5-min hot / 30-min stale thread-safe caching + Forecast API.
# ==============================================================================

HTTP_TIMEOUT_SEC = 8
WEATHER_FRESH_TTL_SEC = 5 * 60
WEATHER_STALE_TTL_SEC = 30 * 60
GEO_CACHE_TTL_SEC = 24 * 60 * 60
PROVIDER_429_COOLDOWN_SEC = 180
PROVIDER_ERR_COOLDOWN_SEC = 60

BROWSER_HEADERS = {
    "User-Agent": "SaarthiWeatherEngine/53.1 (+https://arpatelstudio.com)",
    "Accept": "application/json",
}

# WMO Weather Code -> (Hinglish/Hindi description, threat_category_or_None)
WMO_CODE_MAP: Dict[int, Tuple[str, Optional[str]]] = {
    0: ("saaf aasman", None),
    1: ("zyadatar saaf", None),
    2: ("halke baadal", None),
    3: ("ghane baadal", None),
    45: ("ghana kohra (fog)", "dense_fog"),
    48: ("jama hua kohra (freezing fog)", "dense_fog"),
    51: ("halki boondabandi", None),
    53: ("madhyam boondabandi", None),
    55: ("tez boondabandi", None),
    56: ("freezing drizzle", "ice"),
    57: ("bhaari freezing drizzle", "ice"),
    61: ("halki baarish", None),
    63: ("madhyam baarish", None),
    65: ("bhaari baarish", "heavy_rain"),
    66: ("freezing rain", "ice"),
    67: ("bhaari freezing rain", "ice"),
    71: ("halki barfbaari", None),
    73: ("madhyam barfbaari", "snowstorm"),
    75: ("bhaari barfbaari", "snowstorm"),
    77: ("snow grains", None),
    80: ("halki baarish ki bauchar", None),
    81: ("madhyam baarish ki bauchar", None),
    82: ("bahut tez baarish aur jalbharav", "heavy_rain"),
    85: ("halki barf ki bauchar", None),
    86: ("bhaari barfbaari (snowstorm)", "snowstorm"),
    95: ("garaj-chamak ke saath toofan (thunderstorm)", "thunderstorm"),
    96: ("toofan aur halki olavrishti (hail)", "thunderstorm_hail"),
    99: ("bhaari toofan aur tez olavrishti (severe hail)", "thunderstorm_hail"),
}


def get_current_indian_ritu(dt_ist: Optional[datetime.datetime] = None) -> str:
    """Returns current traditional Indian Ritu (season) in Hinglish."""
    now_ist = dt_ist or datetime.datetime.now(pytz.timezone("Asia/Kolkata"))
    m = now_ist.month
    if m in (3, 4):
        return "Vasant Ritu (Spring)"
    if m in (5, 6):
        return "Grishma Ritu (Summer)"
    if m in (7, 8):
        return "Varsha Ritu (Monsoon)"
    if m in (9, 10):
        return "Sharad Ritu (Autumn)"
    if m in (11, 12):
        return "Hemant Ritu (Pre-Winter)"
    return "Shishir Ritu (Winter)"


def _resolve_owm_keys(passed_api_key: Optional[str]) -> List[str]:
    keys: List[str] = []
    candidates = [passed_api_key or "", os.getenv("WEATHER_API_KEY", ""), os.getenv("OPENWEATHER_API_KEY", ""), os.getenv("WEATHER_API_KEYS", "")]
    for raw in candidates:
        if not raw:
            continue
        for part in str(raw).split(","):
            clean = part.strip().strip('"').strip("'")
            if clean and len(clean) >= 8 and not clean.upper().startswith(("PASTE_", "YOUR_")) and clean not in keys:
                keys.append(clean)
    return keys


class UniversalWeatherOrchestrator:
    """Thread-safe, 3-tier self-healing weather & extreme-threat engine (OWM HTTPS -> Open-Meteo -> wttr.in)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._weather_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._geo_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._rev_geo_cache: Dict[str, Tuple[float, str]] = {}
        self._provider_cooldown: Dict[str, float] = {}
        self._metrics: Dict[str, Any] = {
            "total_requests": 0,
            "cache_hits": 0,
            "threat_scans": 0,
            "provider_hits": {},
            "last_provider_used": None,
        }

    def _is_cooling(self, provider: str) -> bool:
        with self._lock:
            until = self._provider_cooldown.get(provider, 0.0)
            if not until:
                return False
            if time.time() >= until:
                self._provider_cooldown.pop(provider, None)
                return False
            return True

    def _cooldown(self, provider: str, is_rate_limit: bool = False):
        sec = PROVIDER_429_COOLDOWN_SEC if is_rate_limit else PROVIDER_ERR_COOLDOWN_SEC
        with self._lock:
            self._provider_cooldown[provider] = time.time() + sec
        logger.warning(f"⏳ [WEATHER COOLDOWN] {provider} paused for {sec}s.")

    # --------------------------------------------------------------------------
    # 📍 GEOCODING & REVERSE GEOCODING (ZERO-KEY OPEN-METEO & BIGDATACLOUD)
    # --------------------------------------------------------------------------
    def _geocode_city(self, location: str) -> Optional[Dict[str, Any]]:
        key = location.strip().lower()
        now = time.time()
        with self._lock:
            cached = self._geo_cache.get(key)
            if cached and (now - cached[0]) < GEO_CACHE_TTL_SEC:
                return dict(cached[1])

        try:
            q_enc = urllib.parse.quote(location.strip(), safe="")
            url = f"https://geocoding-api.open-meteo.com/v1/search?name={q_enc}&count=3&language=en&format=json"
            resp = requests.get(url, headers=BROWSER_HEADERS, timeout=HTTP_TIMEOUT_SEC)
            if resp.status_code == 200:
                results = resp.json().get("results") or []
                if results:
                    # Prefer Indian city match if multiple cities share the same name
                    in_matches = [r for r in results if str(r.get("country_code", "")).upper() == "IN"]
                    top = in_matches[0] if in_matches else results[0]
                    geo = {
                        "name": str(top.get("name") or location).strip(),
                        "admin1": str(top.get("admin1") or "").strip(),
                        "country": str(top.get("country") or "").strip(),
                        "lat": float(top["latitude"]),
                        "lon": float(top["longitude"]),
                    }
                    with self._lock:
                        self._geo_cache[key] = (now, geo)
                    return dict(geo)
        except Exception as exc:
            logger.debug(f"Open-Meteo geocoding error for '{location}': {exc}")
        return None

    def _reverse_geocode_city(self, lat: float, lon: float) -> str:
        key = f"{lat:.2f},{lon:.2f}"
        now = time.time()
        with self._lock:
            cached = self._rev_geo_cache.get(key)
            if cached and (now - cached[0]) < GEO_CACHE_TTL_SEC:
                return cached[1]

        # Fast free reverse geocode (BigDataCloud client API — no key required)
        try:
            url = f"https://api.bigdatacloud.net/data/reverse-geocode-client?latitude={lat}&longitude={lon}&localityLanguage=en"
            resp = requests.get(url, headers=BROWSER_HEADERS, timeout=6)
            if resp.status_code == 200:
                d = resp.json()
                city = str(d.get("city") or d.get("locality") or d.get("principalSubdivision") or "").strip()
                if city:
                    with self._lock:
                        self._rev_geo_cache[key] = (now, city)
                    return city
        except Exception:
            pass
        return "Unknown Area"

    # --------------------------------------------------------------------------
    # 📡 3-TIER WEATHER PROVIDERS
    # --------------------------------------------------------------------------
    def _fetch_openweather_by_city(self, location: str, api_keys: List[str]) -> Optional[Dict[str, Any]]:
        if not api_keys or self._is_cooling("OPENWEATHER"):
            return None
        q_enc = urllib.parse.quote(location.strip(), safe="")
        for key in api_keys:
            try:
                url = f"https://api.openweathermap.org/data/2.5/weather?q={q_enc}&appid={key}&units=metric&lang=hi"
                resp = requests.get(url, headers=BROWSER_HEADERS, timeout=HTTP_TIMEOUT_SEC)
                if resp.status_code == 200:
                    d = resp.json()
                    if str(d.get("cod")) == "200":
                        return self._parse_owm_payload(d, fallback_name=location)
                elif resp.status_code == 429 or resp.status_code >= 500:
                    self._cooldown("OPENWEATHER", is_rate_limit=(resp.status_code == 429))
                    break
            except Exception as exc:
                logger.debug(f"OpenWeather city error for '{location}': {exc}")
        return None

    def _fetch_openweather_by_coords(self, lat: float, lon: float, api_keys: List[str]) -> Optional[Dict[str, Any]]:
        if not api_keys or self._is_cooling("OPENWEATHER"):
            return None
        for key in api_keys:
            try:
                url = f"https://api.openweathermap.org/data/2.5/weather?lat={lat}&lon={lon}&appid={key}&units=metric&lang=hi"
                resp = requests.get(url, headers=BROWSER_HEADERS, timeout=HTTP_TIMEOUT_SEC)
                if resp.status_code == 200:
                    d = resp.json()
                    if str(d.get("cod")) == "200":
                        return self._parse_owm_payload(d, fallback_name="Unknown Area")
                elif resp.status_code == 429 or resp.status_code >= 500:
                    self._cooldown("OPENWEATHER", is_rate_limit=(resp.status_code == 429))
                    break
            except Exception as exc:
                logger.debug(f"OpenWeather coords error ({lat},{lon}): {exc}")
        return None

    @staticmethod
    def _parse_owm_payload(d: Dict[str, Any], fallback_name: str) -> Dict[str, Any]:
        main = d.get("main") or {}
        weather_list = d.get("weather") or [{}]
        w0 = weather_list[0] if isinstance(weather_list[0], dict) else {}
        wind = d.get("wind") or {}
        rain = d.get("rain") or {}
        coord = d.get("coord") or {}
        wind_ms = float(wind.get("speed") or 0.0)
        return {
            "city": str(d.get("name") or fallback_name).strip(),
            "temp_c": float(main.get("temp", 0.0)),
            "feels_like_c": float(main.get("feels_like", main.get("temp", 0.0))),
            "humidity_pct": int(main.get("humidity", 0)),
            "wind_kmh": round(wind_ms * 3.6, 1),
            "visibility_m": int(d["visibility"]) if d.get("visibility") is not None else None,
            "rain_1h_mm": float(rain.get("1h", 0.0)),
            "description": str(w0.get("description") or "clear").strip(),
            "owm_weather_id": int(w0.get("id", 800)),
            "wmo_code": None,
            "lat": float(coord["lat"]) if coord.get("lat") is not None else None,
            "lon": float(coord["lon"]) if coord.get("lon") is not None else None,
            "provider": "OpenWeatherMap",
        }

    def _fetch_open_meteo(self, lat: float, lon: float, city_label: str) -> Optional[Dict[str, Any]]:
        if self._is_cooling("OPEN_METEO"):
            return None
        try:
            url = (
                f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
                "&current=temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m"
                "&timezone=auto"
            )
            resp = requests.get(url, headers=BROWSER_HEADERS, timeout=HTTP_TIMEOUT_SEC)
            if resp.status_code == 200:
                cur = resp.json().get("current") or {}
                if cur.get("temperature_2m") is not None:
                    wmo = int(cur.get("weather_code", 0))
                    desc, _ = WMO_CODE_MAP.get(wmo, ("clear", None))
                    return {
                        "city": city_label,
                        "temp_c": float(cur["temperature_2m"]),
                        "feels_like_c": float(cur.get("apparent_temperature", cur["temperature_2m"])),
                        "humidity_pct": int(cur.get("relative_humidity_2m", 0)),
                        "wind_kmh": round(float(cur.get("wind_speed_10m", 0.0)), 1),
                        "visibility_m": None,
                        "rain_1h_mm": float(cur.get("precipitation", 0.0)),
                        "description": desc,
                        "owm_weather_id": None,
                        "wmo_code": wmo,
                        "lat": lat,
                        "lon": lon,
                        "provider": "OpenMeteo",
                    }
            elif resp.status_code == 429 or resp.status_code >= 500:
                self._cooldown("OPEN_METEO", is_rate_limit=(resp.status_code == 429))
        except Exception as exc:
            logger.debug(f"Open-Meteo error ({lat},{lon}): {exc}")
        return None

    def _fetch_wttr_fallback(self, location: str) -> Optional[Dict[str, Any]]:
        if self._is_cooling("WTTR_IN"):
            return None
        try:
            q_enc = urllib.parse.quote(location.strip(), safe="")
            resp = requests.get(f"https://wttr.in/{q_enc}?format=j1", headers=BROWSER_HEADERS, timeout=HTTP_TIMEOUT_SEC)
            if resp.status_code == 200:
                cur_list = resp.json().get("current_condition") or []
                if cur_list and isinstance(cur_list[0], dict):
                    c0 = cur_list[0]
                    desc_arr = c0.get("weatherDesc") or [{}]
                    desc = str(desc_arr[0].get("value") or "clear").strip()
                    vis_km = float(c0.get("visibility") or 10.0)
                    return {
                        "city": location.strip().title(),
                        "temp_c": float(c0.get("temp_C", 0.0)),
                        "feels_like_c": float(c0.get("FeelsLikeC", c0.get("temp_C", 0.0))),
                        "humidity_pct": int(c0.get("humidity", 0)),
                        "wind_kmh": round(float(c0.get("windspeedKmph", 0.0)), 1),
                        "visibility_m": int(vis_km * 1000),
                        "rain_1h_mm": float(c0.get("precipMM", 0.0)),
                        "description": desc,
                        "owm_weather_id": None,
                        "wmo_code": None,
                        "lat": None,
                        "lon": None,
                        "provider": "wttr.in",
                    }
            elif resp.status_code == 429 or resp.status_code >= 500:
                self._cooldown("WTTR_IN", is_rate_limit=(resp.status_code == 429))
        except Exception as exc:
            logger.debug(f"wttr.in error for '{location}': {exc}")
        return None

    # --------------------------------------------------------------------------
    # 🌪️ CALIBRATED EXTREME-WEATHER THREAT ANALYZER (ZERO FALSE FLOOD ALARMS)
    # --------------------------------------------------------------------------
    @staticmethod
    def _evaluate_threats(data: Dict[str, Any]) -> List[str]:
        alerts: List[str] = []
        owm_id = data.get("owm_weather_id")
        wmo = data.get("wmo_code")
        temp_c = float(data.get("temp_c") or 25.0)
        wind_kmh = float(data.get("wind_kmh") or 0.0)
        rain_mm = float(data.get("rain_1h_mm") or 0.0)
        vis_m = data.get("visibility_m")

        # 1. OpenWeatherMap Condition IDs (calibrated: excludes light rain 500/501 from flood alerts!)
        if owm_id is not None:
            if 200 <= owm_id <= 299:
                alerts.append("thunderstorm (bhaari toofan aur bijli)")
            elif owm_id in (502, 503, 504, 511, 522, 531):
                alerts.append("bhaari baarish aur jalbharav/flood risk")
            elif owm_id in (602, 622) or (600 <= owm_id <= 622 and temp_c <= 0):
                alerts.append("heavy snowfall ya barfbaari")
            elif owm_id == 781:
                alerts.append("TORNADO ALERT")
            elif owm_id == 762:
                alerts.append("Volcanic ash alert")
            elif owm_id in (731, 751, 761):
                alerts.append("dhool bhari aandhi (dust storm)")

        # 2. Open-Meteo WMO Severe Weather Codes
        if wmo is not None:
            _, cat = WMO_CODE_MAP.get(wmo, ("", None))
            if cat == "thunderstorm":
                alerts.append("thunderstorm (bhaari toofan)")
            elif cat == "thunderstorm_hail":
                alerts.append("bhaari toofan aur olavrishti (hailstorm)")
            elif cat == "heavy_rain":
                alerts.append("bhaari baarish aur jalbharav/flood risk")
            elif cat == "snowstorm":
                alerts.append("heavy snowfall ya barfbaari")
            elif cat == "ice":
                alerts.append("freezing rain / icy road warning")
            elif cat == "dense_fog":
                alerts.append("ghana kohra (low visibility fog)")

        # 3. Physical Meteorological Thresholds (Universal across all providers)
        if temp_c >= 42.0:
            alerts.append(f"extreme heatwave ({temp_c:.1f}°C — loo aur dehydration se bachein)")
        elif temp_c <= 4.0:
            alerts.append(f"severe cold wave ({temp_c:.1f}°C — sheetlahar alert)")

        if wind_kmh >= 55.0:
            alerts.append(f"tez aandhi / cyclonic wind ({wind_kmh:.0f} km/h)")

        if rain_mm >= 12.0 and not any("baarish" in a for a in alerts):
            alerts.append(f"bhaari baarish ({rain_mm:.1f} mm/hr)")

        if vis_m is not None and vis_m <= 400 and not any("kohra" in a for a in alerts):
            alerts.append(f"low visibility dense fog ({vis_m}m)")

        return list(dict.fromkeys(alerts))

    # --------------------------------------------------------------------------
    # 🚀 PUBLIC ORCHESTRATOR METHODS
    # --------------------------------------------------------------------------
    def get_weather_by_city(self, location: str, api_key: str = "", force_refresh: bool = False) -> Dict[str, Any]:
        clean_loc = re.sub(r"\s+", " ", (location or "").strip())
        if not clean_loc:
            return {
                "success": False,
                "error": "Empty location",
                "speech": "Boss, kis shehar ka live mausam check karna hai? Location ka naam bataiye.",
            }

        cache_key = f"city::{clean_loc.lower()}"
        now = time.time()
        with self._lock:
            self._metrics["total_requests"] += 1
            cached = self._weather_cache.get(cache_key)
            if not force_refresh and cached and (now - cached[0]) < WEATHER_FRESH_TTL_SEC:
                self._metrics["cache_hits"] += 1
                res_copy = dict(cached[1])
                res_copy["cached"] = True
                return res_copy

        api_keys = _resolve_owm_keys(api_key)
        data = self._fetch_openweather_by_city(clean_loc, api_keys)

        if data is None:
            geo = self._geocode_city(clean_loc)
            if geo:
                label = f"{geo['name']}, {geo['admin1']}" if geo.get("admin1") else geo["name"]
                data = self._fetch_open_meteo(geo["lat"], geo["lon"], label)

        if data is None:
            data = self._fetch_wttr_fallback(clean_loc)

        if data is None:
            with self._lock:
                stale = self._weather_cache.get(cache_key)
                if stale and (now - stale[0]) < WEATHER_STALE_TTL_SEC:
                    stale_res = dict(stale[1])
                    stale_res["cached"] = True
                    stale_res["stale_fallback"] = True
                    return stale_res
            return {
                "success": False,
                "location": clean_loc,
                "error": "All weather providers unavailable",
                "speech": f"Sorry boss, mujhe {clean_loc} ka exact live weather data abhi nahi mil pa raha.",
            }

        threats = self._evaluate_threats(data)
        ritu = get_current_indian_ritu()
        alert_suffix = f" ⚠️ Alert: {', '.join(threats)}." if threats else ""
        speech = (
            f"Live Update: {data['city']} mein abhi temp {data['temp_c']:.1f}°C hai "
            f"(feels like {data['feels_like_c']:.1f}°C), mausam '{data['description']}' jaisa hai, "
            f"humidity {data['humidity_pct']}% aur hawa {data['wind_kmh']} km/h chal rahi hai ({ritu}).{alert_suffix}"
        )

        payload: Dict[str, Any] = {
            "success": True,
            **data,
            "ritu": ritu,
            "threats": threats,
            "cached": False,
            "fetched_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "speech": speech,
        }

        with self._lock:
            self._weather_cache[cache_key] = (now, payload)
            hits = self._metrics["provider_hits"]
            prov = data["provider"]
            hits[prov] = hits.get(prov, 0) + 1
            self._metrics["last_provider_used"] = prov

        logger.info(f"🌤️ [WEATHER OK via {data['provider']}] {data['city']} = {data['temp_c']:.1f}°C ({data['description']})")
        return payload

    def analyze_threats_by_coords(
        self,
        lat: float,
        lon: float,
        api_key: str = "",
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        cache_key = f"coords::{lat:.2f},{lon:.2f}"
        now = time.time()
        with self._lock:
            self._metrics["threat_scans"] += 1
            cached = self._weather_cache.get(cache_key)
            if not force_refresh and cached and (now - cached[0]) < WEATHER_FRESH_TTL_SEC:
                res_copy = dict(cached[1])
                res_copy["cached"] = True
                return res_copy

        api_keys = _resolve_owm_keys(api_key)
        data = self._fetch_openweather_by_coords(lat, lon, api_keys)

        if data is None:
            city_name = self._reverse_geocode_city(lat, lon)
            data = self._fetch_open_meteo(lat, lon, city_name)

        if data is None:
            return {
                "success": False,
                "city": "Unknown Area",
                "description": "clear",
                "threats": [],
                "provider": "NONE",
            }

        threats = self._evaluate_threats(data)
        payload = {
            "success": True,
            **data,
            "threats": threats,
            "ritu": get_current_indian_ritu(),
            "cached": False,
            "fetched_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        with self._lock:
            self._weather_cache[cache_key] = (now, payload)
            hits = self._metrics["provider_hits"]
            prov = data["provider"]
            hits[prov] = hits.get(prov, 0) + 1
            self._metrics["last_provider_used"] = prov

        return payload

    def get_forecast(self, location: str, days: int = 3) -> Dict[str, Any]:
        """Returns 1-to-7 day daily weather forecast via free Open-Meteo API."""
        safe_days = min(max(int(days or 3), 1), 7)
        geo = self._geocode_city(location)
        if not geo:
            return {"success": False, "location": location, "days": [], "speech": f"Boss, '{location}' ki forecast location resolve nahi ho paayi."}
        try:
            url = (
                f"https://api.open-meteo.com/v1/forecast?latitude={geo['lat']}&longitude={geo['lon']}"
                f"&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"
                f"&forecast_days={safe_days}&timezone=auto"
            )
            resp = requests.get(url, headers=BROWSER_HEADERS, timeout=HTTP_TIMEOUT_SEC)
            if resp.status_code == 200:
                daily = resp.json().get("daily") or {}
                dates = daily.get("time") or []
                tmax = daily.get("temperature_2m_max") or []
                tmin = daily.get("temperature_2m_min") or []
                rain_p = daily.get("precipitation_probability_max") or []
                wmos = daily.get("weather_code") or []
                forecast_list = []
                for i in range(min(len(dates), safe_days)):
                    desc, _ = WMO_CODE_MAP.get(int(wmos[i]) if i < len(wmos) and wmos[i] is not None else 0, ("clear", None))
                    forecast_list.append({
                        "date": dates[i],
                        "min_c": tmin[i] if i < len(tmin) else None,
                        "max_c": tmax[i] if i < len(tmax) else None,
                        "rain_chance_pct": rain_p[i] if i < len(rain_p) else None,
                        "description": desc,
                    })
                return {"success": True, "location": geo["name"], "days": forecast_list}
        except Exception as exc:
            logger.debug(f"Forecast error for '{location}': {exc}")
        return {"success": False, "location": location, "days": []}

    def get_health(self) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            cooling = {k: round(v - now, 1) for k, v in self._provider_cooldown.items() if v > now}
            return {
                "engine": "UniversalWeatherOrchestrator Mark 53.1",
                "owm_keys_configured": len(_resolve_owm_keys("")),
                "zero_key_open_meteo_ready": True,
                "current_indian_ritu": get_current_indian_ritu(),
                "cached_locations": len(self._weather_cache),
                "cooling_providers_sec": cooling,
                "metrics": dict(self._metrics),
            }


weather_orchestrator = UniversalWeatherOrchestrator()


# ==============================================================================
# 🎯 PUBLIC API (100% BACKWARD-COMPATIBLE WITH `main.py`)
# ==============================================================================
def get_live_weather(location: str, api_key: str = "") -> str:
    """
    Universal 3-Tier Live Weather Fetcher (OpenWeatherMap HTTPS -> Open-Meteo Free -> wttr.in).
    Works seamlessly even when `api_key` is missing or rate-limited.
    """
    try:
        res = weather_orchestrator.get_weather_by_city(location=location, api_key=api_key or "")
        return str(res.get("speech") or "Weather API mein thoda glitch aaya boss.")
    except Exception as e:
        logger.error(f"🔴 Weather API error: {e}")
        return "Weather API mein thoda glitch aaya boss."


def analyze_weather_threats(lat: float, lon: float, api_key: str = "") -> Tuple[str, str, List[str]]:
    """
    Returns exact 3-tuple: (city_name, weather_desc, alerts_detected)
    100% backward-compatible with `main.py` `/api/track_location`.
    """
    try:
        res = weather_orchestrator.analyze_threats_by_coords(lat=lat, lon=lon, api_key=api_key or "")
        city_name = str(res.get("city") or "Unknown Area")
        weather_desc = str(res.get("description") or "clear").lower()
        alerts_detected = list(res.get("threats") or [])
        return city_name, weather_desc, alerts_detected
    except Exception as e:
        logger.error(f"🔴 Weather Threat API Error: {e}")
        return "Unknown Area", "clear", []


def get_live_weather_universal(location: str, api_key: str = "", force_refresh: bool = False) -> Dict[str, Any]:
    """Structured JSON live weather API with humidity, wind, feels-like, Ritu, and threat alerts."""
    return weather_orchestrator.get_weather_by_city(location=location, api_key=api_key, force_refresh=force_refresh)


def analyze_weather_threats_universal(lat: float, lon: float, api_key: str = "", force_refresh: bool = False) -> Dict[str, Any]:
    """Structured JSON coordinate-based weather & extreme threat telemetry."""
    return weather_orchestrator.analyze_threats_by_coords(lat=lat, lon=lon, api_key=api_key, force_refresh=force_refresh)


def get_weather_forecast(location: str, days: int = 3) -> Dict[str, Any]:
    """Returns 1-to-7 day weather forecast via zero-key Open-Meteo."""
    return weather_orchestrator.get_forecast(location=location, days=days)


def get_weather_engine_health() -> Dict[str, Any]:
    """Returns weather engine provider hits, Ritu status, and cooldown telemetry."""
    return weather_orchestrator.get_health()
