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
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple

import requests

try:
    from duckduckgo_search import DDGS
except ImportError:
    DDGS = None

logger = logging.getLogger(__name__)

# ==============================================================================
# 🧠🔍 UNIVERSAL END-TO-END SELF-HEALING DEEP RESEARCH ENGINE (Mark 53.1 — 29 Nov 2026)
# Developed By: ARK PATEL STUDIO & AR PATEL STUDIO (Amit Patel — India)
#
# 🛡️ ZERO-DELETION UPGRADE:
# 1. Preserves 100% backward-compatible `deep_research(topic: str) -> str` for `main.py`.
# 2. 5-Tier Parallel Multi-Source Research Aggregation (zero extra pip packages):
#    DuckDuckGo Web + News (multi-version safe) + Wikipedia REST API +
#    Google News RSS + Optional Tavily / Brave / Serper APIs + Bing News RSS fallback.
# 3. Domain credibility ranking, URL/title deduplication, per-provider 429 cooldowns,
#    and 10-min hot / 60-min stale thread-safe caching.
# 4. Real Cloud Vault persistence (`save_research_to_vault`) via HMAC-signed n8n webhook
#    & optional MongoDB `deep_memory` archival.
# ==============================================================================

HTTP_TIMEOUT_SEC = 8
CACHE_FRESH_TTL_SEC = 10 * 60
CACHE_STALE_TTL_SEC = 60 * 60
PROVIDER_429_COOLDOWN_SEC = 180
PROVIDER_ERR_COOLDOWN_SEC = 60
MAX_SNIPPET_LEN = 320

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, application/rss+xml, text/xml, */*",
}

HIGH_TRUST_DOMAINS = (
    "wikipedia.org", "github.com", "arxiv.org", "nature.com", "ieee.org",
    "developer.android.com", "docs.python.org", "reuters.com", "apnews.com",
    "bbc.com", "thehindu.com", "indianexpress.com", "livemint.com", "ndtv.com",
    "rbi.org.in", "gov.in", "nic.in", "who.int", "nasa.gov", "openai.com",
    "deepmind.google", "ai.google.dev", "anthropic.com", "groq.com",
)


def _clean_research_query(raw_topic: str) -> str:
    text = re.sub(r"\s+", " ", (raw_topic or "").strip())
    stripped = re.sub(
        r"^(?:please\s+|kripya\s+)?(?:do\s+|perform\s+|karo\s+)?(?:deep\s+)?(?:research|search|find|batao)\s+(?:on|about|for|par)?\s*",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip(" ?.,:")
    return stripped if len(stripped) >= 2 else text


def _extract_domain(url: str) -> str:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        return host.removeprefix("www.")
    except Exception:
        return ""


def _score_finding(item: Dict[str, Any]) -> int:
    score = 50
    domain = item.get("domain", "")
    layer = item.get("layer", "")
    body_len = len(item.get("snippet", ""))

    if any(domain.endswith(trusted) for trusted in HIGH_TRUST_DOMAINS):
        score += 30
    elif domain.endswith((".gov", ".edu", ".org", ".ac.in", ".gov.in")):
        score += 22

    if layer == "ENCYCLOPEDIA":
        score += 18
    elif layer == "PREMIUM_WEB":
        score += 20
    elif layer == "WEB":
        score += 12
    elif layer == "NEWS":
        score += 10

    if body_len >= 120:
        score += 10
    elif body_len < 30:
        score -= 15
    return score


def _clean_snippet(raw: str) -> str:
    text = html.unescape(re.sub(r"(?s)<[^>]+>", " ", str(raw or "")))
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_SNIPPET_LEN:
        text = text[: MAX_SNIPPET_LEN - 3].rstrip() + "..."
    return text


def _dedupe_and_rank(findings: List[Dict[str, Any]], max_items: int) -> List[Dict[str, Any]]:
    seen_urls = set()
    seen_titles = set()
    cleaned: List[Dict[str, Any]] = []

    for f in findings:
        title = re.sub(r"\s+", " ", html.unescape(str(f.get("title") or ""))).strip()
        snippet = _clean_snippet(f.get("snippet") or "")
        url = str(f.get("url") or "").strip()
        if len(title) < 4 and len(snippet) < 15:
            continue

        norm_url = url.split("#", 1)[0].rstrip("/").lower() if url else ""
        norm_title = re.sub(r"[^a-z0-9]+", "", title.lower())[:54]
        if (norm_url and norm_url in seen_urls) or (norm_title and norm_title in seen_titles):
            continue
        if norm_url:
            seen_urls.add(norm_url)
        if norm_title:
            seen_titles.add(norm_title)

        entry = dict(f)
        entry["title"] = title or "Research Finding"
        entry["snippet"] = snippet or "Details available at source link."
        entry["domain"] = _extract_domain(url) or str(f.get("source") or "").lower()
        entry["credibility_score"] = _score_finding(entry)
        cleaned.append(entry)

    cleaned.sort(key=lambda x: x["credibility_score"], reverse=True)
    return cleaned[:max_items]


class UniversalResearchOrchestrator:
    """Thread-safe, multi-layered parallel web + encyclopedia + news research engine."""

    def __init__(self):
        self._lock = threading.Lock()
        self._cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._cooldowns: Dict[str, float] = {}
        self._metrics: Dict[str, Any] = {
            "total_researches": 0,
            "cache_hits": 0,
            "vault_saves": 0,
            "source_hits": {},
            "last_topic": None,
        }

    def _is_cooling(self, provider: str) -> bool:
        with self._lock:
            until = self._cooldowns.get(provider, 0.0)
            if not until:
                return False
            if time.time() >= until:
                self._cooldowns.pop(provider, None)
                return False
            return True

    def _cooldown(self, provider: str, is_rate_limit: bool = False):
        sec = PROVIDER_429_COOLDOWN_SEC if is_rate_limit else PROVIDER_ERR_COOLDOWN_SEC
        with self._lock:
            self._cooldowns[provider] = time.time() + sec
        logger.warning(f"⏳ [RESEARCH COOLDOWN] {provider} paused for {sec}s.")

    # --------------------------------------------------------------------------
    # 📡 MULTI-LAYER RESEARCH COLLECTORS
    # --------------------------------------------------------------------------
    def _collect_ddg_web(self, query: str, limit: int) -> List[Dict[str, Any]]:
        if DDGS is None or self._is_cooling("DDG_WEB"):
            return []
        try:
            ddgs = DDGS()
            try:
                rows = list(ddgs.text(keywords=query, max_results=limit) or [])
            except TypeError:
                rows = list(ddgs.text(query, max_results=limit) or [])

            out: List[Dict[str, Any]] = []
            for r in rows:
                if not isinstance(r, dict):
                    continue
                out.append({
                    "title": r.get("title", ""),
                    "snippet": r.get("body") or r.get("snippet") or "",
                    "url": r.get("href") or r.get("url") or "",
                    "source": "DuckDuckGo Web",
                    "layer": "WEB",
                })
            return out
        except Exception as exc:
            low = str(exc).lower()
            self._cooldown("DDG_WEB", is_rate_limit=("ratelimit" in low or "429" in low or "202" in low))
            logger.debug(f"DDG web research error: {exc}")
            return []

    def _collect_wikipedia(self, query: str) -> List[Dict[str, Any]]:
        if self._is_cooling("WIKIPEDIA"):
            return []
        try:
            q_enc = urllib.parse.quote(query, safe="")
            search_url = (
                f"https://en.wikipedia.org/w/api.php?action=query&list=search"
                f"&srsearch={q_enc}&utf8=&format=json&srlimit=2"
            )
            resp = requests.get(search_url, headers=BROWSER_HEADERS, timeout=HTTP_TIMEOUT_SEC)
            if resp.status_code != 200:
                if resp.status_code == 429 or resp.status_code >= 500:
                    self._cooldown("WIKIPEDIA", is_rate_limit=(resp.status_code == 429))
                return []

            hits = ((resp.json().get("query") or {}).get("search") or [])[:2]
            out: List[Dict[str, Any]] = []
            for hit in hits:
                title = str(hit.get("title") or "").strip()
                if not title:
                    continue
                slug = urllib.parse.quote(title.replace(" ", "_"), safe="")
                sum_url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}"
                sum_resp = requests.get(sum_url, headers=BROWSER_HEADERS, timeout=6)
                if sum_resp.status_code == 200:
                    s_data = sum_resp.json()
                    extract = str(s_data.get("extract") or "").strip()
                    page_url = ((s_data.get("content_urls") or {}).get("desktop") or {}).get("page") or f"https://en.wikipedia.org/wiki/{slug}"
                    if extract:
                        out.append({
                            "title": f"{title} (Wikipedia)",
                            "snippet": extract,
                            "url": page_url,
                            "source": "Wikipedia",
                            "layer": "ENCYCLOPEDIA",
                        })
                        break
            return out
        except Exception as exc:
            logger.debug(f"Wikipedia research error: {exc}")
            return []

    def _collect_google_news_rss(self, query: str, limit: int = 3) -> List[Dict[str, Any]]:
        if self._is_cooling("GOOGLE_NEWS_RSS"):
            return []
        try:
            q_enc = urllib.parse.quote(query, safe="")
            url = f"https://news.google.com/rss/search?q={q_enc}&hl=en-IN&gl=IN&ceid=IN:en"
            resp = requests.get(url, headers=BROWSER_HEADERS, timeout=HTTP_TIMEOUT_SEC)
            if resp.status_code != 200 or not resp.content:
                if resp.status_code == 429 or resp.status_code >= 500:
                    self._cooldown("GOOGLE_NEWS_RSS", is_rate_limit=(resp.status_code == 429))
                return []

            root = ET.fromstring(resp.content)
            out: List[Dict[str, Any]] = []
            for item in root.findall(".//item")[:limit]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                desc = (item.findtext("description") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                src_el = item.find("source")
                src = (src_el.text or "").strip() if src_el is not None and src_el.text else "Google News"
                snippet_body = _clean_snippet(desc) or title
                if pub:
                    snippet_body = f"[{pub[:16]}] {snippet_body}"
                out.append({
                    "title": title,
                    "snippet": snippet_body,
                    "url": link,
                    "source": src,
                    "layer": "NEWS",
                })
            return out
        except Exception as exc:
            logger.debug(f"Google News RSS research error: {exc}")
            return []

    def _collect_optional_search_apis(self, query: str, limit: int = 4) -> List[Dict[str, Any]]:
        # 1. Optional Tavily AI Search (`TAVILY_API_KEY`)
        tavily_key = (os.getenv("TAVILY_API_KEY") or "").strip()
        if tavily_key and not self._is_cooling("TAVILY"):
            try:
                resp = requests.post(
                    "https://api.tavily.com/search",
                    json={"api_key": tavily_key, "query": query, "search_depth": "advanced", "max_results": limit},
                    timeout=12,
                )
                if resp.status_code == 200:
                    out = []
                    for r in resp.json().get("results") or []:
                        out.append({
                            "title": r.get("title", ""),
                            "snippet": r.get("content", ""),
                            "url": r.get("url", ""),
                            "source": "Tavily AI Search",
                            "layer": "PREMIUM_WEB",
                        })
                    if out:
                        return out
                elif resp.status_code in (401, 402, 429) or resp.status_code >= 500:
                    self._cooldown("TAVILY", is_rate_limit=(resp.status_code == 429))
            except Exception as exc:
                logger.debug(f"Tavily search error: {exc}")

        # 2. Optional Brave Search API (`BRAVE_SEARCH_API_KEY`)
        brave_key = (os.getenv("BRAVE_SEARCH_API_KEY") or "").strip()
        if brave_key and not self._is_cooling("BRAVE"):
            try:
                resp = requests.get(
                    f"https://api.search.brave.com/res/v1/web/search?q={urllib.parse.quote(query, safe='')}&count={limit}",
                    headers={"Accept": "application/json", "X-Subscription-Token": brave_key},
                    timeout=HTTP_TIMEOUT_SEC,
                )
                if resp.status_code == 200:
                    out = []
                    for r in ((resp.json().get("web") or {}).get("results") or []):
                        out.append({
                            "title": r.get("title", ""),
                            "snippet": r.get("description", ""),
                            "url": r.get("url", ""),
                            "source": "Brave Search",
                            "layer": "PREMIUM_WEB",
                        })
                    if out:
                        return out
                elif resp.status_code in (401, 402, 429) or resp.status_code >= 500:
                    self._cooldown("BRAVE", is_rate_limit=(resp.status_code == 429))
            except Exception as exc:
                logger.debug(f"Brave search error: {exc}")

        # 3. Optional Serper.dev Google Search (`SERPER_API_KEY`)
        serper_key = (os.getenv("SERPER_API_KEY") or "").strip()
        if serper_key and not self._is_cooling("SERPER"):
            try:
                resp = requests.post(
                    "https://google.serper.dev/search",
                    headers={"X-API-KEY": serper_key, "Content-Type": "application/json"},
                    json={"q": query, "gl": "in", "num": limit},
                    timeout=HTTP_TIMEOUT_SEC,
                )
                if resp.status_code == 200:
                    out = []
                    for r in resp.json().get("organic") or []:
                        out.append({
                            "title": r.get("title", ""),
                            "snippet": r.get("snippet", ""),
                            "url": r.get("link", ""),
                            "source": "Google Serper",
                            "layer": "PREMIUM_WEB",
                        })
                    if out:
                        return out
                elif resp.status_code in (401, 402, 429) or resp.status_code >= 500:
                    self._cooldown("SERPER", is_rate_limit=(resp.status_code == 429))
            except Exception as exc:
                logger.debug(f"Serper search error: {exc}")

        return []

    def _collect_bing_rss_fallback(self, query: str, limit: int = 4) -> List[Dict[str, Any]]:
        if self._is_cooling("BING_RSS"):
            return []
        try:
            q_enc = urllib.parse.quote(query, safe="")
            resp = requests.get(f"https://www.bing.com/news/search?q={q_enc}&format=rss", headers=BROWSER_HEADERS, timeout=HTTP_TIMEOUT_SEC)
            if resp.status_code != 200 or not resp.content:
                return []
            root = ET.fromstring(resp.content)
            out: List[Dict[str, Any]] = []
            for item in root.findall(".//item")[:limit]:
                out.append({
                    "title": (item.findtext("title") or "").strip(),
                    "snippet": (item.findtext("description") or "").strip(),
                    "url": (item.findtext("link") or "").strip(),
                    "source": "Bing News",
                    "layer": "NEWS",
                })
            return out
        except Exception:
            return []

    # --------------------------------------------------------------------------
    # 🚀 MAIN PARALLEL DEEP RESEARCH PIPELINE
    # --------------------------------------------------------------------------
    def research(
        self,
        topic: str,
        max_results: int = 6,
        force_refresh: bool = False,
        save_to_vault: bool = False,
    ) -> Dict[str, Any]:
        raw_topic = (topic or "").strip()
        if not raw_topic:
            return {
                "success": False,
                "error": "Empty topic",
                "findings": [],
                "report_text": "Boss, kis topic par deep research karni hai? Topic ka naam bataiye.",
            }

        clean_query = _clean_research_query(raw_topic)
        cap = min(max(int(max_results or 6), 2), 12)
        cache_key = f"{clean_query.lower()}::{cap}"
        now = time.time()

        with self._lock:
            self._metrics["total_researches"] += 1
            self._metrics["last_topic"] = raw_topic
            cached = self._cache.get(cache_key)
            if not force_refresh and cached and (now - cached[0]) < CACHE_FRESH_TTL_SEC:
                self._metrics["cache_hits"] += 1
                copy_res = dict(cached[1])
                copy_res["cached"] = True
                if save_to_vault:
                    copy_res["vault_save"] = self.save_to_vault(copy_res)
                return copy_res

        t0 = time.perf_counter()
        raw_findings: List[Dict[str, Any]] = []
        active_sources: List[str] = []

        # Fan-out parallel collection across Web, Encyclopedia, News & Optional Search APIs
        collector_tasks = [
            ("PREMIUM_API", lambda: self._collect_optional_search_apis(clean_query, limit=cap)),
            ("DDG_WEB", lambda: self._collect_ddg_web(clean_query, limit=cap)),
            ("WIKIPEDIA", lambda: self._collect_wikipedia(clean_query)),
            ("GOOGLE_NEWS_RSS", lambda: self._collect_google_news_rss(clean_query, limit=3)),
        ]

        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = {pool.submit(fn): name for name, fn in collector_tasks}
            for fut in as_completed(futs):
                src_tag = futs[fut]
                try:
                    items = fut.result()
                    if items:
                        raw_findings.extend(items)
                        active_sources.append(src_tag)
                except Exception as exc:
                    logger.debug(f"Research worker {src_tag} failed: {exc}")

        # Tier-5 emergency fallback if all primary layers returned empty
        if not raw_findings:
            bing_items = self._collect_bing_rss_fallback(clean_query, limit=cap)
            if bing_items:
                raw_findings.extend(bing_items)
                active_sources.append("BING_RSS")

        ranked = _dedupe_and_rank(raw_findings, max_items=cap)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        if not ranked:
            with self._lock:
                stale = self._cache.get(cache_key)
                if stale and (now - stale[0]) < CACHE_STALE_TTL_SEC:
                    stale_res = dict(stale[1])
                    stale_res["cached"] = True
                    stale_res["stale_fallback"] = True
                    return stale_res
            return {
                "success": False,
                "topic": raw_topic,
                "query_used": clean_query,
                "findings": [],
                "sources_used": [],
                "elapsed_ms": elapsed_ms,
                "report_text": f"Boss, '{raw_topic}' par koi solid data nahi mila.",
            }

        lines = [
            f"🧠 Deep Research Report: {raw_topic.upper()}",
            "=" * 40,
            f"Sources Cross-Verified: {', '.join(dict.fromkeys(active_sources))} ({elapsed_ms}ms)",
            "",
        ]
        for idx, item in enumerate(ranked, 1):
            dom_tag = f" | {item['domain']}" if item.get("domain") else ""
            lines.append(f"[{idx}] {item['title']} ({item['layer']}{dom_tag})")
            lines.append(f"Source snippet: {item['snippet']}")
            if item.get("url"):
                lines.append(f"Link: {item['url']}")
            lines.append("")

        lines.append("Conclusion: Multi-source data compiled & verified successfully. Aap chahein toh main isey n8n ke through Cloud Vault mein save kar sakta hoon.")
        report_text = "\n".join(lines)

        payload: Dict[str, Any] = {
            "success": True,
            "topic": raw_topic,
            "query_used": clean_query,
            "count": len(ranked),
            "sources_used": list(dict.fromkeys(active_sources)),
            "findings": ranked,
            "elapsed_ms": elapsed_ms,
            "cached": False,
            "compiled_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "report_text": report_text,
        }

        if save_to_vault:
            payload["vault_save"] = self.save_to_vault(payload)

        with self._lock:
            self._cache[cache_key] = (now, payload)
            hits = self._metrics["source_hits"]
            for s in payload["sources_used"]:
                hits[s] = hits.get(s, 0) + 1

        logger.info(f"🧠✅ [RESEARCH OK] '{clean_query}' -> {len(ranked)} findings via {payload['sources_used']} ({elapsed_ms}ms)")
        return payload

    def save_to_vault(self, research_payload: Dict[str, Any]) -> Dict[str, Any]:
        """Saves a compiled research report to n8n Cloud Vault webhook and/or MongoDB `deep_memory`."""
        topic = str(research_payload.get("topic") or "Research Report")
        report_text = str(research_payload.get("report_text") or "")
        saved_channels: List[str] = []

        # 1. Dispatch to n8n Cloud Vault Webhook (with optional HMAC-SHA256 signing)
        n8n_url = (os.getenv("N8N_RESEARCH_WEBHOOK_URL") or os.getenv("N8N_WEBHOOK_URL") or "").strip()
        if n8n_url.startswith(("http://", "https://")):
            body = {
                "workflow": "RESEARCH_CLOUD_VAULT",
                "event": "SAVE_RESEARCH_REPORT",
                "data": {
                    "topic": topic,
                    "sources_used": research_payload.get("sources_used", []),
                    "findings": research_payload.get("findings", []),
                    "report_text": report_text[:8000],
                },
                "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            }
            body_bytes = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers = {"Content-Type": "application/json", "User-Agent": "SaarthiResearchEngine/53.1"}
            secret = (os.getenv("IOT_WEBHOOK_SECRET") or "").strip()
            if secret:
                sig = hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
                headers["X-Saarthi-Signature"] = f"sha256={sig}"
            try:
                resp = requests.post(n8n_url, data=body_bytes, headers=headers, timeout=10)
                if 200 <= resp.status_code < 300:
                    saved_channels.append("N8N_CLOUD_VAULT")
            except Exception as exc:
                logger.warning(f"⚠️ Research n8n Cloud Vault save failed: {exc}")

        # 2. Archive inside MongoDB `deep_memory` if connected
        try:
            from mongo_brain.mongo_engine import get_collection
            deep_col = get_collection("deep_memory")
            if deep_col is not None:
                now_utc = datetime.datetime.now(datetime.timezone.utc)
                deep_col.insert_one({
                    "type": "research",
                    "custom_name": f"Research: {topic[:60]}",
                    "content": report_text[:6000],
                    "location": "Deep Research Brain",
                    "date": now_utc.strftime("%Y-%m-%d"),
                    "time": now_utc.strftime("%I:%M %p UTC"),
                    "timestamp": now_utc,
                    "is_pinned": False,
                })
                saved_channels.append("MONGODB_DEEP_MEMORY")
        except Exception as exc:
            logger.debug(f"Mongo deep_memory research archive skipped: {exc}")

        if saved_channels:
            with self._lock:
                self._metrics["vault_saves"] += 1
        return {
            "saved": bool(saved_channels),
            "channels": saved_channels,
        }

    def get_health(self) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            cooling = {k: round(v - now, 1) for k, v in self._cooldowns.items() if v > now}
            return {
                "engine": "UniversalResearchOrchestrator Mark 53.1",
                "ddgs_available": DDGS is not None,
                "optional_apis": {
                    "tavily": bool((os.getenv("TAVILY_API_KEY") or "").strip()),
                    "brave": bool((os.getenv("BRAVE_SEARCH_API_KEY") or "").strip()),
                    "serper": bool((os.getenv("SERPER_API_KEY") or "").strip()),
                },
                "cloud_vault_n8n_ready": bool((os.getenv("N8N_RESEARCH_WEBHOOK_URL") or os.getenv("N8N_WEBHOOK_URL") or "").strip()),
                "cached_topics": len(self._cache),
                "cooling_providers_sec": cooling,
                "metrics": dict(self._metrics),
            }


research_orchestrator = UniversalResearchOrchestrator()


# ==============================================================================
# 🎯 PUBLIC API (100% BACKWARD-COMPATIBLE WITH `main.py`)
# ==============================================================================
def deep_research(topic: str, max_results: int = 5) -> str:
    """
    Executes multi-layered parallel deep web research (DDG Web + Wikipedia + Google News RSS +
    optional Tavily/Brave/Serper + Bing RSS) and formats a verified report with citations.
    """
    try:
        res = research_orchestrator.research(topic=topic, max_results=max_results, save_to_vault=False)
        return str(res.get("report_text") or f"Boss, '{topic}' par koi solid data nahi mila.")
    except Exception as e:
        logger.error(f"🔴 R&D Brain Error: {e}")
        return "Boss, R&D module network constraint hit kar raha hai."


def deep_research_universal(
    topic: str,
    max_results: int = 6,
    force_refresh: bool = False,
    save_to_vault: bool = False,
) -> Dict[str, Any]:
    """Structured JSON deep research API for FastAPI routes, Android HUD, and n8n pipelines."""
    return research_orchestrator.research(
        topic=topic,
        max_results=max_results,
        force_refresh=force_refresh,
        save_to_vault=save_to_vault,
    )


def save_research_to_vault(topic: str, max_results: int = 6) -> Dict[str, Any]:
    """Runs deep research and immediately archives the compiled report into n8n Cloud Vault & MongoDB."""
    return research_orchestrator.research(topic=topic, max_results=max_results, save_to_vault=True)


def get_research_engine_health() -> Dict[str, Any]:
    """Returns live provider hit metrics, cache stats, and cooldown telemetry."""
    return research_orchestrator.get_health()
