import os
import time
import platform
import logging
import datetime
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

# ==============================================================================
# 🛠️📡 UNIVERSAL END-TO-END SELF-HEALING DEVOPS ENGINE (Mark 53.1 — 29 Nov 2026)
# Developed By: ARK PATEL STUDIO & AR PATEL STUDIO (Amit Patel — India)
#
# 🛡️ ZERO-DELETION UPGRADE:
# 1. Preserves 100% backward-compatible `check_server_health() -> str` for `main.py`.
# 2. Fixes n8n false-positive ONLINE bug (checks real HTTP status + `/healthz`).
# 3. Concurrent `ThreadPoolExecutor` probing across Vector Brain (Render 2), n8n Server,
#    MongoDB Brain, Neon PostgreSQL Finance DB, Reminder Scheduler, Ollama LAN,
#    Cloudinary/Firebase readiness & optional `EXTRA_HEALTH_ENDPOINTS`.
# 4. Exact millisecond latency telemetry, 502/503 cold-start retry, 15s hot cache,
#    Render sleeping-service wakeup helper, and cooldown-guarded n8n incident alerts.
# ==============================================================================

BOOT_TIME_EPOCH = time.time()
HTTP_PROBE_TIMEOUT_SEC = 6
WAKEUP_TIMEOUT_SEC = 18
SLOW_LATENCY_MS = 2500.0
REPORT_CACHE_TTL_SEC = 15
N8N_ALERT_COOLDOWN_SEC = 15 * 60
MAX_PROBE_WORKERS = 6


def _sanitize_url_host(url: str) -> str:
    """Strips query strings, credentials, and paths so secrets never leak into logs or reports."""
    try:
        parsed = urllib.parse.urlparse((url or "").strip())
        if parsed.scheme and parsed.hostname:
            port_part = f":{parsed.port}" if parsed.port else ""
            return f"{parsed.scheme}://{parsed.hostname}{port_part}"
    except Exception:
        pass
    return "configured-endpoint"


def _normalize_base_url(raw_url: str, split_marker: Optional[str] = None) -> str:
    clean = (raw_url or "").strip().strip('"').strip("'")
    if not clean:
        return ""
    if split_marker and split_marker in clean:
        clean = clean.split(split_marker, 1)[0]
    return clean.rstrip("/")


def _parse_extra_endpoints() -> List[Tuple[str, str]]:
    """
    Parses optional `EXTRA_HEALTH_ENDPOINTS` env var:
    Format: "ServiceA=https://a.onrender.com/health,ServiceB=https://b.example.com"
    """
    raw = (os.getenv("EXTRA_HEALTH_ENDPOINTS") or "").strip()
    if not raw:
        return []
    endpoints: List[Tuple[str, str]] = []
    for entry in raw.split(","):
        item = entry.strip()
        if not item:
            continue
        if "=" in item:
            name, url = item.split("=", 1)
            name = name.strip() or "Custom Service"
            url = _normalize_base_url(url)
        else:
            url = _normalize_base_url(item)
            name = _sanitize_url_host(url)
        if url.startswith(("http://", "https://")):
            endpoints.append((name, url))
    return endpoints


class UniversalDevOpsMonitor:
    """Thread-safe, parallel infrastructure health & self-healing DevOps orchestrator."""

    def __init__(self):
        self._lock = threading.Lock()
        self._cached_report: Optional[Tuple[float, Dict[str, Any]]] = None
        self._last_n8n_alert_epoch: float = 0.0
        self._metrics: Dict[str, Any] = {
            "total_scans": 0,
            "cache_hits": 0,
            "last_scan_utc": None,
            "last_overall_status": "UNKNOWN",
            "alerts_dispatched": 0,
        }

    # --------------------------------------------------------------------------
    # 🌐 HTTP ENDPOINT PROBE (WITH `/health` FALLBACK + 502/503 COLD-START RETRY)
    # --------------------------------------------------------------------------
    def _probe_http_service(
        self,
        name: str,
        base_url: str,
        candidate_paths: Tuple[str, ...] = ("/health", "/"),
        headers: Optional[Dict[str, str]] = None,
        timeout_sec: float = HTTP_PROBE_TIMEOUT_SEC,
        allow_cold_retry: bool = True,
        critical: bool = True,
    ) -> Dict[str, Any]:
        clean_base = _normalize_base_url(base_url)
        safe_host = _sanitize_url_host(clean_base)
        req_headers = {"User-Agent": "SaarthiDevOpsMonitor/53.1", "Accept": "application/json, text/plain, */*"}
        if headers:
            req_headers.update(headers)

        last_status_code: Optional[int] = None
        last_error: Optional[str] = None
        last_latency_ms: Optional[float] = None

        for path in candidate_paths:
            target_url = clean_base if not path else (
                f"{clean_base}{path}" if path.startswith("/") else f"{clean_base}/{path}"
            )
            max_attempts = 2 if allow_cold_retry else 1

            for attempt in range(1, max_attempts + 1):
                t0 = time.perf_counter()
                try:
                    resp = requests.get(target_url, headers=req_headers, timeout=timeout_sec)
                    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    last_status_code = resp.status_code
                    last_latency_ms = latency_ms

                    if 200 <= resp.status_code < 400:
                        status = "DEGRADED" if latency_ms > SLOW_LATENCY_MS else "ONLINE"
                        note = f"Slow response ({latency_ms}ms)" if status == "DEGRADED" else f"{latency_ms}ms"
                        return {
                            "name": name,
                            "category": "HTTP_SERVICE",
                            "status": status,
                            "http_code": resp.status_code,
                            "latency_ms": latency_ms,
                            "host": safe_host,
                            "critical": critical,
                            "detail": note,
                        }

                    # Auth-protected root endpoint is reachable and alive
                    if resp.status_code in (401, 403):
                        return {
                            "name": name,
                            "category": "HTTP_SERVICE",
                            "status": "ONLINE",
                            "http_code": resp.status_code,
                            "latency_ms": latency_ms,
                            "host": safe_host,
                            "critical": critical,
                            "detail": f"Auth-protected ({latency_ms}ms)",
                        }

                    # Try next candidate path if `/health` or `/healthz` returns 404/405
                    if resp.status_code in (404, 405) and path != candidate_paths[-1]:
                        break

                    # Transient Render cold-start / proxy wake codes -> brief retry once
                    if resp.status_code in (502, 503, 504) and attempt < max_attempts:
                        time.sleep(1.2)
                        continue

                    return {
                        "name": name,
                        "category": "HTTP_SERVICE",
                        "status": "DEGRADED" if resp.status_code < 500 else "OFFLINE",
                        "http_code": resp.status_code,
                        "latency_ms": latency_ms,
                        "host": safe_host,
                        "critical": critical,
                        "detail": f"HTTP {resp.status_code} ({latency_ms}ms)",
                    }
                except requests.Timeout:
                    last_latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    last_error = f"Timeout after {timeout_sec}s"
                    if attempt < max_attempts:
                        time.sleep(0.5)
                        continue
                except Exception as exc:
                    last_latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    last_error = str(exc)[:120]
                    break

        return {
            "name": name,
            "category": "HTTP_SERVICE",
            "status": "OFFLINE",
            "http_code": last_status_code,
            "latency_ms": last_latency_ms,
            "host": safe_host,
            "critical": critical,
            "detail": last_error or f"HTTP {last_status_code}",
        }

    # --------------------------------------------------------------------------
    # 💾 DATABASE, SCHEDULER & CLOUD INTEGRATION PROBES
    # --------------------------------------------------------------------------
    def _probe_mongodb(self) -> Optional[Dict[str, Any]]:
        has_uri = bool((os.getenv("MONGO_URI") or os.getenv("MONGODB_URI") or "").strip())
        try:
            from mongo_brain.mongo_engine import get_mongo_health
            health = get_mongo_health()
            if health.get("connected"):
                latency = health.get("latency_ms")
                status = "DEGRADED" if (latency is not None and latency > SLOW_LATENCY_MS) else "ONLINE"
                return {
                    "name": "MongoDB Brain",
                    "category": "DATABASE",
                    "status": status,
                    "latency_ms": latency,
                    "critical": True,
                    "detail": f"{latency}ms (db={health.get('db_name', 'saarthi_db')})",
                }
            if has_uri:
                return {
                    "name": "MongoDB Brain",
                    "category": "DATABASE",
                    "status": "OFFLINE",
                    "latency_ms": None,
                    "critical": True,
                    "detail": str(health.get("last_error") or "Disconnected")[:120],
                }
            return None
        except Exception:
            if not has_uri:
                return None
            return {
                "name": "MongoDB Brain",
                "category": "DATABASE",
                "status": "DEGRADED",
                "latency_ms": None,
                "critical": True,
                "detail": "Health hook unavailable",
            }

    def _probe_neon_postgres(self) -> Optional[Dict[str, Any]]:
        raw_url = (os.getenv("NEON_DB_URL") or "").strip().strip('"').strip("'")
        if not raw_url or not raw_url.startswith("postgres"):
            return None
        conn = None
        t0 = time.perf_counter()
        try:
            import psycopg2
            conn = psycopg2.connect(raw_url, connect_timeout=5)
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
                cur.fetchone()
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            return {
                "name": "Neon Finance DB",
                "category": "DATABASE",
                "status": "DEGRADED" if latency_ms > SLOW_LATENCY_MS else "ONLINE",
                "latency_ms": latency_ms,
                "critical": False,
                "detail": f"PostgreSQL OK ({latency_ms}ms)",
            }
        except ImportError:
            return {
                "name": "Neon Finance DB",
                "category": "DATABASE",
                "status": "DEGRADED",
                "latency_ms": None,
                "critical": False,
                "detail": "psycopg2 not installed",
            }
        except Exception as exc:
            return {
                "name": "Neon Finance DB",
                "category": "DATABASE",
                "status": "OFFLINE",
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "critical": False,
                "detail": str(exc)[:100],
            }
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def _probe_reminder_scheduler(self) -> Optional[Dict[str, Any]]:
        get_status_fn = None
        try:
            from reminder_scheduler import get_scheduler_status
            get_status_fn = get_scheduler_status
        except ImportError:
            try:
                from mongo_brain.reminder_scheduler import get_scheduler_status
                get_status_fn = get_scheduler_status
            except ImportError:
                return None

        try:
            st = get_status_fn()
            running = bool(st.get("running"))
            return {
                "name": "Reminder Scheduler",
                "category": "WORKER",
                "status": "ONLINE" if running else "OFFLINE",
                "latency_ms": 0.0,
                "critical": False,
                "detail": f"Triggered={st.get('totalTriggered', 0)}, Rescheduled={st.get('totalRescheduled', 0)}",
            }
        except Exception:
            return None

    @staticmethod
    def _probe_cloud_sdks() -> List[Dict[str, Any]]:
        checks: List[Dict[str, Any]] = []

        # Cloudinary Config Readiness
        if all((os.getenv(k) or "").strip() for k in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET")):
            checks.append({
                "name": "Cloudinary Vault",
                "category": "INTEGRATION",
                "status": "ONLINE",
                "latency_ms": 0.0,
                "critical": False,
                "detail": "Configured & Ready",
            })

        # Firebase Admin SDK + FCM Push Readiness
        try:
            import firebase_admin
            fcm_ready = bool(getattr(firebase_admin, "_apps", None))
            has_token = bool((os.getenv("FCM_TARGET_TOKEN") or "").strip())
            if fcm_ready or has_token:
                checks.append({
                    "name": "Firebase FCM Push",
                    "category": "INTEGRATION",
                    "status": "ONLINE" if (fcm_ready and has_token) else "DEGRADED",
                    "latency_ms": 0.0,
                    "critical": False,
                    "detail": "SDK+Token Ready" if (fcm_ready and has_token) else ("SDK Missing" if not fcm_ready else "FCM_TARGET_TOKEN missing"),
                })
        except ImportError:
            pass

        return checks

    @staticmethod
    def _get_host_runtime() -> Dict[str, Any]:
        info: Dict[str, Any] = {
            "uptime_sec": int(time.time() - BOOT_TIME_EPOCH),
            "python_version": platform.python_version(),
            "platform": platform.system(),
        }
        try:
            import psutil
            mem = psutil.virtual_memory()
            info["ram_percent"] = round(mem.percent, 1)
            info["cpu_percent"] = round(psutil.cpu_percent(interval=0.05), 1)
        except Exception:
            pass
        return info

    # --------------------------------------------------------------------------
    # 🚨 COOLDOWN-GUARDED n8n / TELEGRAM INCIDENT ALERT DISPATCHER
    # --------------------------------------------------------------------------
    def _maybe_dispatch_n8n_incident(self, report: Dict[str, Any], force_notify: bool = False):
        n8n_url = (os.getenv("N8N_WEBHOOK_URL") or "").strip()
        if not n8n_url:
            return
        auto_alert = os.getenv("DEVOPS_AUTO_ALERT_N8N", "false").strip().lower() in ("1", "true", "yes", "on")
        if not (force_notify or auto_alert):
            return

        offline_items = [c for c in report.get("components", []) if c.get("status") == "OFFLINE"]
        # Do not attempt to alert n8n if n8n itself is the only offline component
        non_n8n_offline = [c for c in offline_items if c.get("name") != "n8n Server"]
        if not non_n8n_offline:
            return

        now = time.time()
        with self._lock:
            if not force_notify and (now - self._last_n8n_alert_epoch) < N8N_ALERT_COOLDOWN_SEC:
                return
            self._last_n8n_alert_epoch = now

        try:
            resp = requests.post(
                n8n_url,
                json={
                    "workflow": "DEVOPS_HEALTH_ALERT",
                    "event": "SERVICE_OFFLINE",
                    "overall_status": report.get("overall_status"),
                    "offline_services": [
                        {"name": c["name"], "detail": c.get("detail", "")}
                        for c in non_n8n_offline
                    ],
                    "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                },
                timeout=8,
            )
            if 200 <= resp.status_code < 300:
                with self._lock:
                    self._metrics["alerts_dispatched"] += 1
                logger.warning(f"🚨 [DEVOPS ALERT] Dispatched offline incident to n8n ({len(non_n8n_offline)} services).")
        except Exception as exc:
            logger.debug(f"DevOps n8n alert dispatch skipped: {exc}")

    # --------------------------------------------------------------------------
    # 🚀 FULL PARALLEL INFRASTRUCTURE SCAN
    # --------------------------------------------------------------------------
    def run_health_scan(
        self,
        force_refresh: bool = False,
        include_deep_checks: bool = True,
        notify_n8n_on_failure: bool = False,
    ) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            self._metrics["total_scans"] += 1
            if not force_refresh and self._cached_report and (now - self._cached_report[0]) < REPORT_CACHE_TTL_SEC:
                self._metrics["cache_hits"] += 1
                cached_copy = dict(self._cached_report[1])
                cached_copy["cached"] = True
                return cached_copy

        t_start = time.perf_counter()
        tasks: List[Tuple[int, Any]] = []
        saarthi_key = (os.getenv("SAARTHI_API_KEY") or "").strip()
        auth_headers = {"x-api-key": saarthi_key} if saarthi_key else None

        # 1. Vector Brain (Render 2)
        vector_url = _normalize_base_url(os.getenv("VECTOR_SERVER_URL", ""))
        if vector_url:
            tasks.append((1, lambda u=vector_url: self._probe_http_service(
                name="Vector Brain (Render 2)",
                base_url=u,
                candidate_paths=("/health", "/"),
                headers=auth_headers,
                critical=True,
            )))

        # 2. n8n Automation Server (derived from N8N_BASE_URL or N8N_WEBHOOK_URL)
        n8n_raw = os.getenv("N8N_BASE_URL") or os.getenv("N8N_WEBHOOK_URL") or ""
        n8n_base = _normalize_base_url(n8n_raw, split_marker="/webhook")
        if n8n_base:
            tasks.append((2, lambda u=n8n_base: self._probe_http_service(
                name="n8n Server",
                base_url=u,
                candidate_paths=("/healthz", "/"),
                critical=True,
            )))

        # 3. Optional Local/LAN Ollama Server
        ollama_raw = _normalize_base_url(os.getenv("OLLAMA_BASE_URL", ""), split_marker="/v1")
        if ollama_raw and "192.168.X.X" not in ollama_raw:
            tasks.append((3, lambda u=ollama_raw: self._probe_http_service(
                name="Ollama Local LLM",
                base_url=u,
                candidate_paths=("/api/tags", "/"),
                timeout_sec=4,
                allow_cold_retry=False,
                critical=False,
            )))

        # 4. Extra Custom Infrastructure Endpoints (`EXTRA_HEALTH_ENDPOINTS`)
        for idx, (ext_name, ext_url) in enumerate(_parse_extra_endpoints(), start=4):
            tasks.append((idx, lambda n=ext_name, u=ext_url: self._probe_http_service(
                name=n,
                base_url=u,
                candidate_paths=("", "/health"),
                timeout_sec=HTTP_PROBE_TIMEOUT_SEC,
                critical=False,
            )))

        # 5. Deep Core Infrastructure Probes (MongoDB, Neon PostgreSQL, Reminder Scheduler)
        if include_deep_checks:
            tasks.append((50, self._probe_mongodb))
            tasks.append((51, self._probe_neon_postgres))
            tasks.append((52, self._probe_reminder_scheduler))

        ordered_results: List[Tuple[int, Dict[str, Any]]] = []
        if tasks:
            worker_count = min(MAX_PROBE_WORKERS, max(1, len(tasks)))
            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                future_map = {pool.submit(fn): order_idx for order_idx, fn in tasks}
                for fut in as_completed(future_map):
                    order_idx = future_map[fut]
                    try:
                        res = fut.result()
                        if isinstance(res, dict):
                            ordered_results.append((order_idx, res))
                    except Exception as exc:
                        logger.warning(f"⚠️ DevOps probe worker exception: {exc}")

        ordered_results.sort(key=lambda pair: pair[0])
        components = [item for _, item in ordered_results]

        if include_deep_checks:
            components.extend(self._probe_cloud_sdks())

        total_ms = round((time.perf_counter() - t_start) * 1000.0, 1)
        runtime_info = self._get_host_runtime()

        if not components:
            report_text = "Boss, external server URLs configured nahi hain."
            overall = "UNCONFIGURED"
        else:
            offline_cnt = sum(1 for c in components if c["status"] == "OFFLINE")
            degraded_cnt = sum(1 for c in components if c["status"] == "DEGRADED")
            critical_offline = any(c["status"] == "OFFLINE" and c.get("critical") for c in components)

            if critical_offline:
                overall = "CRITICAL"
            elif offline_cnt > 0 or degraded_cnt > 0:
                overall = "DEGRADED"
            else:
                overall = "HEALTHY"

            lines: List[str] = []
            for comp in components:
                st = comp["status"]
                icon = "✅" if st == "ONLINE" else ("⚠️" if st == "DEGRADED" else "🔴")
                detail = comp.get("detail") or ""
                detail_str = f" ({detail})" if detail else ""
                lines.append(f"{icon} {comp['name']}: {st}{detail_str}")

            report_text = f"Server Status Report [{overall} • {total_ms}ms]:\n" + "\n".join(lines)

        payload: Dict[str, Any] = {
            "success": True,
            "overall_status": overall,
            "total_scan_ms": total_ms,
            "components": components,
            "host_runtime": runtime_info,
            "checked_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "cached": False,
            "report_text": report_text,
        }

        with self._lock:
            self._cached_report = (time.time(), payload)
            self._metrics["last_scan_utc"] = payload["checked_at_utc"]
            self._metrics["last_overall_status"] = overall

        self._maybe_dispatch_n8n_incident(payload, force_notify=notify_n8n_on_failure)
        logger.info(f"🛠️ [DEVOPS SCAN] Status={overall} | Components={len(components)} | {total_ms}ms")
        return payload

    def wake_sleeping_services(self) -> Dict[str, Any]:
        """Concurrently wakes sleeping Render free-tier services (Vector Brain, n8n, custom URLs) with 18s timeout."""
        targets: List[Tuple[str, str, Tuple[str, ...]]] = []
        vector_url = _normalize_base_url(os.getenv("VECTOR_SERVER_URL", ""))
        if vector_url:
            targets.append(("Vector Brain (Render 2)", vector_url, ("/health", "/")))

        n8n_raw = os.getenv("N8N_BASE_URL") or os.getenv("N8N_WEBHOOK_URL") or ""
        n8n_base = _normalize_base_url(n8n_raw, split_marker="/webhook")
        if n8n_base:
            targets.append(("n8n Server", n8n_base, ("/healthz", "/")))

        for ext_name, ext_url in _parse_extra_endpoints():
            targets.append((ext_name, ext_url, ("", "/health")))

        if not targets:
            return {"success": False, "woken": [], "message": "Boss, wake-up karne ke liye koi external server URL configured nahi hai."}

        saarthi_key = (os.getenv("SAARTHI_API_KEY") or "").strip()
        auth_headers = {"x-api-key": saarthi_key} if saarthi_key else None
        results: List[Dict[str, Any]] = []

        with ThreadPoolExecutor(max_workers=min(MAX_PROBE_WORKERS, len(targets))) as pool:
            futs = [
                pool.submit(
                    self._probe_http_service,
                    name,
                    url,
                    paths,
                    auth_headers if "Vector" in name else None,
                    WAKEUP_TIMEOUT_SEC,
                    True,
                    True,
                )
                for name, url, paths in targets
            ]
            for fut in as_completed(futs):
                try:
                    results.append(fut.result())
                except Exception:
                    pass

        online_count = sum(1 for r in results if r.get("status") in ("ONLINE", "DEGRADED"))
        return {
            "success": online_count > 0,
            "woken_count": online_count,
            "total_targets": len(targets),
            "results": results,
            "message": f"Boss, {online_count}/{len(targets)} cloud servers wake-up aur responsive hain.",
        }

    def get_telemetry(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "engine": "UniversalDevOpsMonitor Mark 53.1",
                "host_runtime": self._get_host_runtime(),
                "metrics": dict(self._metrics),
            }


devops_monitor = UniversalDevOpsMonitor()


# ==============================================================================
# 🎯 PUBLIC API (100% BACKWARD-COMPATIBLE WITH `main.py`)
# ==============================================================================
def check_server_health(force_refresh: bool = False) -> str:
    """
    Pings all core Saarthi infrastructure concurrently (Vector Brain, n8n Server, MongoDB,
    Neon Finance DB, Reminder Scheduler, Cloud Integrations, Ollama & custom endpoints)
    and returns a clean status report with exact latency telemetry.
    """
    try:
        report = devops_monitor.run_health_scan(force_refresh=force_refresh, include_deep_checks=True)
        return str(report.get("report_text") or "Boss, server health report generate nahi ho paayi.")
    except Exception as e:
        logger.error(f"🔴 DevOps Health Check Error: {e}")
        return "Boss, server health check karte waqt internal error aa gaya."


def check_server_health_universal(
    force_refresh: bool = False,
    include_deep_checks: bool = True,
    notify_n8n_on_failure: bool = False,
) -> Dict[str, Any]:
    """Structured JSON health diagnostics for `/health` endpoints, Android diagnostics, and n8n workflows."""
    return devops_monitor.run_health_scan(
        force_refresh=force_refresh,
        include_deep_checks=include_deep_checks,
        notify_n8n_on_failure=notify_n8n_on_failure,
    )


def wake_sleeping_services() -> Dict[str, Any]:
    """Concurrently warms up sleeping Render containers (Vector Brain, n8n, custom URLs)."""
    return devops_monitor.wake_sleeping_services()


def get_devops_telemetry() -> Dict[str, Any]:
    """Returns DevOps monitor metrics and host runtime uptime/CPU/RAM telemetry."""
    return devops_monitor.get_telemetry()
