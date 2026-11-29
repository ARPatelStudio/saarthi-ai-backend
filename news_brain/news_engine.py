import os
import re
import html
import time
import logging
import datetime
import threading
import urllib.parse
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional, Tuple

import requests

try:
    import pytz
except ImportError:
    pytz = None

try:
    from duckduckgo_search import DDGS
except ImportError:
    DDGS = None

logger = logging.getLogger(__name__)

# ==============================================================================
# 📰🌍 UNIVERSAL END-TO-END SELF-HEALING NEWS ENGINE (Mark 53.1 — 29 Nov 2026)
# Developed By: ARK PATEL STUDIO & AR PATEL STUDIO (Amit Patel — India)
#
# 🛡️ ZERO-DELETION UPGRADE:
# 1. Preserves 100% backward-compatible `get_latest_news(topic: str) -> str`
#    for `main.py` tool execution.
# 2. 4-Tier Self-Healing Multi-Source Failover (zero extra pip packages):
#    Google News RSS (India/Global) -> DuckDuckGo News (multi-version safe) ->
#    Optional GNews / NewsAPI (if key set) -> Bing News RSS.
# 3. Hinglish/Hindi topic cleaner, fuzzy duplicate removal, IST relative time,
#    per-provider HTTP 429 cooldown quarantine, and 3-min hot / 20-min stale cache.
# 4. Structured APIs: `get_latest_news_universal()`, `get_india_headlines()`,
#    and `get_news_engine_health()` for FastAPI routes & n8n briefings.
# ==============================================================================

HTTP_TIMEOUT_SEC = 8
NEWS_FRESH_TTL_SEC = 3 * 60
NEWS_STALE_TTL_SEC = 20 * 60
PROVIDER_429_COOLDOWN_SEC = 180
PROVIDER_ERR_COOLDOWN_SEC = 60

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml, application/json, */*",
}

TOPIC_ALIASES: Dict[str, str] = {
    "aaj": "India top news",
    "today": "India top news",
    "latest": "India top news",
    "breaking": "India breaking news",
    "headlines": "India top news",
    "world": "world breaking news",
    "duniya": "world breaking news",
    "bharat": "India news",
    "india": "India news",
    "tech": "technology AI news",
    "technology": "technology AI news",
    "ai": "artificial intelligence news",
    "cricket": "India cricket news",
    "sports": "sports news India",
    "khel": "sports news India",
    "business": "India business economy news",
    "market": "Indian stock market Sensex Nifty news",
    "share market": "Indian stock market Sensex Nifty news",
    "crypto": "cryptocurrency Bitcoin news",
    "indore": "Indore Madhya Pradesh news",
    "mp": "Madhya Pradesh news",
}

GOOGLE_NEWS_TOPIC_URLS: Dict[str, str] = {
    "general": "https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en",
    "india": "https://news.google.com/rss/headlines/section/topic/NATION?hl=en-IN&gl=IN&ceid=IN:en",
    "world": "https://news.google.com/rss/headlines/section/topic/WORLD?hl=en-IN&gl=IN&ceid=IN:en",
    "business": "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-IN&gl=IN&ceid=IN:en",
    "technology": "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-IN&gl=IN&ceid=IN:en",
    "sports": "https://news.google.com/rss/headlines/section/topic/SPORTS?hl=en-IN&gl=IN&ceid=IN:en",
    "science": "https://news.google.com/rss/headlines/section/topic/SCIENCE?hl=en-IN&gl=IN&ceid=IN:en",
    "health": "https://news.google.com/rss/headlines/section/topic/HEALTH?hl=en-IN&gl=IN&ceid=IN:en",
    "entertainment": "https://news.google.com/rss/headlines/section/topic/ENTERTAINMENT?hl=en-IN&gl=IN&ceid=IN:en",
}


def _clean_topic_query(raw_topic: str) -> str:
    text = re.sub(r"\s+", " ", (raw_topic or "").strip())
    if not text:
        return "India top news"
    low = text.lower()
    if low in TOPIC_ALIASES:
        return TOPIC_ALIASES[low]

    stripped = re.sub(
        r"\b(aaj\s+ki|taaza|taza|latest|breaking|news|khabar|khabrein|samachar|batao|sunao|ke\s+baare\s+mein|about|on|for)\b",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    stripped = re.sub(r"\s+", " ", stripped).strip(" ,.-:;")
    if not stripped:
        return "India top news"
    return TOPIC_ALIASES.get(stripped.lower(), stripped)


def _format_published_age(raw_date: Optional[str]) -> Tuple[str, Optional[float]]:
    """Parses RSS/ISO date into (human_age_or_ist_str, epoch_ts)."""
    if not raw_date:
        return "", None
    dt: Optional[datetime.datetime] = None
    try:
        dt = parsedate_to_datetime(str(raw_date).strip())
    except Exception:
        try:
            dt = datetime.datetime.fromisoformat(str(raw_date).strip().replace("Z", "+00:00"))
        except Exception:
            dt = None
    if dt is None:
        return "", None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    else:
        dt = dt.astimezone(datetime.timezone.utc)

    epoch = dt.timestamp()
    delta_sec = max(0.0, time.time() - epoch)
    if delta_sec < 3600:
        mins = max(1, int(delta_sec // 60))
        return f"{mins}m ago", epoch
    if delta_sec < 86400:
        hrs = int(delta_sec // 3600)
        return f"{hrs}h ago", epoch
    if pytz is not None:
        return dt.astimezone(pytz.timezone("Asia/Kolkata")).strftime("%d %b %I:%M %p IST"), epoch
    return dt.strftime("%d %b %H:%M UTC"), epoch


def _dedupe_articles(items: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
    seen_keys = set()
    unique: List[Dict[str, Any]] = []
    for item in items:
        title = re.sub(r"\s+", " ", html.unescape(str(item.get("title") or ""))).strip()
        if len(title) < 6:
            continue
        norm_key = re.sub(r"[^a-z0-9]+", "", title.lower())[:52]
        if not norm_key or norm_key in seen_keys:
            continue
        seen_keys.add(norm_key)
        clean_item = dict(item)
        clean_item["title"] = title
        unique.append(clean_item)
        if len(unique) >= limit:
            break
    return unique


class UniversalNewsOrchestrator:
    """Thread-safe, multi-source self-healing news aggregator with caching and cooldowns."""

    def __init__(self):
        self._lock = threading.Lock()
        self._cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._provider_cooldown: Dict[str, float] = {}
        self._metrics: Dict[str, Any] = {
            "total_requests": 0,
            "cache_hits": 0,
            "provider_hits": {},
            "last_provider_used": None,
            "last_error": None,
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
        logger.warning(f"⏳ [NEWS COOLDOWN] {provider} paused for {sec}s.")

    # --------------------------------------------------------------------------
    # 📡 4-TIER MULTI-SOURCE NEWS FETCHERS
    # --------------------------------------------------------------------------
    def _parse_rss_xml(self, xml_bytes: bytes, default_source: str, limit: int) -> List[Dict[str, Any]]:
        articles: List[Dict[str, Any]] = []
        root = ET.fromstring(xml_bytes)
        for item in root.findall(".//item"):
            raw_title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub_date = (item.findtext("pubDate") or "").strip()
            source_elem = item.find("source")
            source_name = (source_elem.text or "").strip() if source_elem is not None and source_elem.text else ""

            # Google News often appends " - Source Name" at the end of title
            clean_title = html.unescape(raw_title)
            if not source_name and " - " in clean_title:
                parts = clean_title.rsplit(" - ", 1)
                if 2 <= len(parts[1]) <= 45:
                    clean_title, source_name = parts[0].strip(), parts[1].strip()
            elif source_name and clean_title.endswith(f" - {source_name}"):
                clean_title = clean_title[: -(len(source_name) + 3)].strip()

            age_str, epoch = _format_published_age(pub_date)
            articles.append({
                "title": clean_title,
                "source": source_name or default_source,
                "url": link,
                "published": age_str,
                "published_epoch": epoch,
            })
            if len(articles) >= limit * 2:
                break
        return _dedupe_articles(articles, limit)

    def _fetch_google_news_rss(self, query: str, limit: int, region: str = "IN", direct_url: Optional[str] = None) -> List[Dict[str, Any]]:
        if self._is_cooling("GOOGLE_NEWS_RSS"):
            return []
        try:
            if direct_url:
                url = direct_url
            else:
                reg = (region or "IN").upper()
                hl = "en-IN" if reg == "IN" else "en-US"
                ceid = f"{reg}:en"
                q_enc = urllib.parse.quote(query, safe="")
                url = f"https://news.google.com/rss/search?q={q_enc}&hl={hl}&gl={reg}&ceid={ceid}"

            resp = requests.get(url, headers=BROWSER_HEADERS, timeout=HTTP_TIMEOUT_SEC)
            if resp.status_code == 200 and resp.content:
                return self._parse_rss_xml(resp.content, "Google News", limit)
            if resp.status_code == 429 or resp.status_code >= 500:
                self._cooldown("GOOGLE_NEWS_RSS", is_rate_limit=(resp.status_code == 429))
        except Exception as exc:
            logger.debug(f"Google News RSS error for '{query}': {exc}")
        return []

    def _fetch_ddg_news(self, query: str, limit: int) -> List[Dict[str, Any]]:
        if DDGS is None or self._is_cooling("DUCKDUCKGO"):
            return []
        try:
            ddgs = DDGS()
            try:
                raw_results = list(ddgs.news(keywords=query, max_results=limit + 2) or [])
            except TypeError:
                # Newer ddgs / duckduckgo_search versions accept positional or `query=`
                raw_results = list(ddgs.news(query, max_results=limit + 2) or [])

            articles: List[Dict[str, Any]] = []
            for r in raw_results:
                if not isinstance(r, dict):
                    continue
                age_str, epoch = _format_published_age(r.get("date"))
                articles.append({
                    "title": str(r.get("title") or "").strip(),
                    "source": str(r.get("source") or "DuckDuckGo News").strip(),
                    "url": str(r.get("url") or r.get("link") or "").strip(),
                    "published": age_str,
                    "published_epoch": epoch,
                })
            return _dedupe_articles(articles, limit)
        except Exception as exc:
            low = str(exc).lower()
            is_rl = "ratelimit" in low or "429" in low or "202" in low
            self._cooldown("DUCKDUCKGO", is_rate_limit=is_rl)
            logger.debug(f"DDG News error for '{query}': {exc}")
        return []

    def _fetch_optional_api_news(self, query: str, limit: int, region: str = "IN") -> Tuple[List[Dict[str, Any]], str]:
        # 1. Optional GNews API (`GNEWS_API_KEY`)
        gnews_key = (os.getenv("GNEWS_API_KEY") or "").strip()
        if gnews_key and not self._is_cooling("GNEWS_API"):
            try:
                params = urllib.parse.urlencode({
                    "q": query,
                    "lang": "en",
                    "country": (region or "in").lower(),
                    "max": min(limit, 10),
                    "apikey": gnews_key,
                })
                resp = requests.get(f"https://gnews.io/api/v4/search?{params}", timeout=HTTP_TIMEOUT_SEC)
                if resp.status_code == 200:
                    articles = []
                    for row in resp.json().get("articles") or []:
                        age_str, epoch = _format_published_age(row.get("publishedAt"))
                        src = (row.get("source") or {}).get("name") or "GNews"
                        articles.append({
                            "title": str(row.get("title") or "").strip(),
                            "source": str(src).strip(),
                            "url": str(row.get("url") or "").strip(),
                            "published": age_str,
                            "published_epoch": epoch,
                        })
                    deduped = _dedupe_articles(articles, limit)
                    if deduped:
                        return deduped, "GNews"
                elif resp.status_code in (401, 403, 429) or resp.status_code >= 500:
                    self._cooldown("GNEWS_API", is_rate_limit=(resp.status_code == 429))
            except Exception as exc:
                logger.debug(f"GNews API error: {exc}")

        # 2. Optional NewsAPI (`NEWSAPI_KEY`)
        newsapi_key = (os.getenv("NEWSAPI_KEY") or "").strip()
        if newsapi_key and not self._is_cooling("NEWSAPI"):
            try:
                params = urllib.parse.urlencode({
                    "q": query,
                    "language": "en",
                    "sortBy": "publishedAt",
                    "pageSize": min(limit + 2, 15),
                })
                resp = requests.get(
                    f"https://newsapi.org/v2/everything?{params}",
                    headers={"X-Api-Key": newsapi_key},
                    timeout=HTTP_TIMEOUT_SEC,
                )
                if resp.status_code == 200:
                    articles = []
                    for row in resp.json().get("articles") or []:
                        age_str, epoch = _format_published_age(row.get("publishedAt"))
                        src = (row.get("source") or {}).get("name") or "NewsAPI"
                        articles.append({
                            "title": str(row.get("title") or "").strip(),
                            "source": str(src).strip(),
                            "url": str(row.get("url") or "").strip(),
                            "published": age_str,
                            "published_epoch": epoch,
                        })
                    deduped = _dedupe_articles(articles, limit)
                    if deduped:
                        return deduped, "NewsAPI"
                elif resp.status_code in (401, 403, 429) or resp.status_code >= 500:
                    self._cooldown("NEWSAPI", is_rate_limit=(resp.status_code == 429))
            except Exception as exc:
                logger.debug(f"NewsAPI error: {exc}")

        return [], ""

    def _fetch_bing_news_rss(self, query: str, limit: int) -> List[Dict[str, Any]]:
        if self._is_cooling("BING_NEWS_RSS"):
            return []
        try:
            q_enc = urllib.parse.quote(query, safe="")
            url = f"https://www.bing.com/news/search?q={q_enc}&format=rss"
            resp = requests.get(url, headers=BROWSER_HEADERS, timeout=HTTP_TIMEOUT_SEC)
            if resp.status_code == 200 and resp.content:
                return self._parse_rss_xml(resp.content, "Bing News", limit)
            if resp.status_code == 429 or resp.status_code >= 500:
                self._cooldown("BING_NEWS_RSS", is_rate_limit=(resp.status_code == 429))
        except Exception as exc:
            logger.debug(f"Bing News RSS error for '{query}': {exc}")
        return []

    # --------------------------------------------------------------------------
    # 🚀 UNIVERSAL NEWS PIPELINE
    # --------------------------------------------------------------------------
    def fetch_news(
        self,
        topic: str = "world",
        limit: int = 3,
        region: str = "IN",
        force_refresh: bool = False,
        direct_rss_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        safe_limit = min(max(int(limit or 3), 1), 15)
        raw_topic = (topic or "world").strip() or "world"
        clean_query = _clean_topic_query(raw_topic)
        cache_key = f"{clean_query.lower()}::{region.upper()}::{safe_limit}::{direct_rss_url or ''}"
        now = time.time()

        with self._lock:
            self._metrics["total_requests"] += 1
            cached = self._cache.get(cache_key)
            if not force_refresh and cached and (now - cached[0]) < NEWS_FRESH_TTL_SEC:
                self._metrics["cache_hits"] += 1
                copy_res = dict(cached[1])
                copy_res["cached"] = True
                return copy_res

        articles: List[Dict[str, Any]] = []
        provider_used = ""

        # Tier 1: Google News RSS (fast, zero-key, Render IP friendly)
        articles = self._fetch_google_news_rss(clean_query, safe_limit, region=region, direct_url=direct_rss_url)
        if articles:
            provider_used = "GoogleNewsRSS"

        # Tier 2: DuckDuckGo News
        if not articles:
            articles = self._fetch_ddg_news(clean_query, safe_limit)
            if articles:
                provider_used = "DuckDuckGo"

        # Tier 3: Optional GNews / NewsAPI
        if not articles:
            articles, api_prov = self._fetch_optional_api_news(clean_query, safe_limit, region=region)
            if articles:
                provider_used = api_prov

        # Tier 4: Bing News RSS
        if not articles:
            articles = self._fetch_bing_news_rss(clean_query, safe_limit)
            if articles:
                provider_used = "BingNewsRSS"

        if not articles:
            with self._lock:
                stale = self._cache.get(cache_key)
                if stale and (now - stale[0]) < NEWS_STALE_TTL_SEC:
                    stale_res = dict(stale[1])
                    stale_res["cached"] = True
                    stale_res["stale_fallback"] = True
                    return stale_res
                self._metrics["last_error"] = f"No news returned for '{clean_query}'"

            return {
                "success": False,
                "topic": raw_topic,
                "query_used": clean_query,
                "articles": [],
                "provider": "NONE",
                "speech": f"Boss, mujhe '{raw_topic}' par koi taaza khabar nahi mili.",
            }

        lines = [f"Here is the latest news for '{raw_topic}' (via {provider_used}):"]
        for idx, art in enumerate(articles, 1):
            pub_note = f", {art['published']}" if art.get("published") else ""
            lines.append(f"{idx}. {art['title']} (Source: {art['source']}{pub_note})")

        payload = {
            "success": True,
            "topic": raw_topic,
            "query_used": clean_query,
            "region": region.upper(),
            "provider": provider_used,
            "count": len(articles),
            "articles": articles,
            "cached": False,
            "fetched_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "speech": "\n".join(lines) + "\n",
        }

        with self._lock:
            self._cache[cache_key] = (now, payload)
            hits = self._metrics["provider_hits"]
            hits[provider_used] = hits.get(provider_used, 0) + 1
            self._metrics["last_provider_used"] = provider_used
            self._metrics["last_error"] = None

        logger.info(f"📰 [NEWS OK via {provider_used}] '{clean_query}' ({len(articles)} headlines)")
        return payload

    def get_india_headlines(self, category: str = "general", limit: int = 5, force_refresh: bool = False) -> Dict[str, Any]:
        cat_key = (category or "general").strip().lower()
        rss_url = GOOGLE_NEWS_TOPIC_URLS.get(cat_key, GOOGLE_NEWS_TOPIC_URLS["general"])
        return self.fetch_news(
            topic=f"India {cat_key} headlines",
            limit=limit,
            region="IN",
            force_refresh=force_refresh,
            direct_rss_url=rss_url,
        )

    def get_health(self) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            cooling = {k: round(v - now, 1) for k, v in self._provider_cooldown.items() if v > now}
            return {
                "engine": "UniversalNewsOrchestrator Mark 53.1",
                "ddgs_available": DDGS is not None,
                "gnews_key_configured": bool((os.getenv("GNEWS_API_KEY") or "").strip()),
                "newsapi_key_configured": bool((os.getenv("NEWSAPI_KEY") or "").strip()),
                "cached_topics": len(self._cache),
                "cooling_providers_sec": cooling,
                "metrics": dict(self._metrics),
            }


news_orchestrator = UniversalNewsOrchestrator()


# ==============================================================================
# 🎯 PUBLIC API (100% BACKWARD-COMPATIBLE WITH `main.py`)
# ==============================================================================
def get_latest_news(topic: str = "world", limit: int = 3) -> str:
    """
    Universal Self-Healing Live News Fetcher (Google News RSS -> DuckDuckGo -> Optional APIs -> Bing RSS).
    100% backward-compatible with `main.py` tool execution.
    """
    try:
        res = news_orchestrator.fetch_news(topic=topic, limit=limit, region="IN")
        return str(res.get("speech") or f"Boss, mujhe '{topic}' par koi taaza khabar nahi mili.")
    except Exception as e:
        logger.error(f"🔴 News Search Error: {e}")
        return "Boss, duniya ki khabrein lane mein thoda server error aa raha hai."


def get_latest_news_universal(
    topic: str = "world",
    limit: int = 5,
    region: str = "IN",
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """Structured JSON news API with URLs, sources, and timestamps for FastAPI / n8n digests."""
    return news_orchestrator.fetch_news(topic=topic, limit=limit, region=region, force_refresh=force_refresh)


def get_india_headlines(category: str = "general", limit: int = 5, force_refresh: bool = False) -> Dict[str, Any]:
    """Fetches top India section headlines (general, india, world, business, technology, sports, science, health)."""
    return news_orchestrator.get_india_headlines(category=category, limit=limit, force_refresh=force_refresh)


def get_news_engine_health() -> Dict[str, Any]:
    """Returns live provider hit metrics and cooldown telemetry."""
    return news_orchestrator.get_health()
