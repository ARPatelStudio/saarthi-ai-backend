import os
import re
import hmac
import json
import time
import uuid
import shutil
import hashlib
import logging
import datetime
import threading
import urllib.parse
from collections import deque
from typing import Any, Dict, List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

# ==============================================================================
# 🎬🎙️ UNIVERSAL END-TO-END AI STUDIO & RENDER PIPELINE ENGINE (Mark 53.1 — 29 Nov 2026)
# Developed By: ARK PATEL STUDIO & AR PATEL STUDIO (Amit Patel — India)
#
# 🛡️ ZERO-DELETION UPGRADE (Replaces Fake Hardcoded Mockup with Real Pipeline Ops):
# 1. Preserves 100% backward-compatible `check_render_status(project_name: str) -> str`
#    for `main.py` tool execution.
# 2. 4-Tier Real Render Status Resolution (Zero Fabricated Results):
#    Dedicated Studio Render Worker API (`STUDIO_RENDER_API_URL`) ->
#    MongoDB `studio_render_jobs` Tracker (with in-memory fallback ring buffer) ->
#    n8n Render Status Webhook (`N8N_STUDIO_STATUS_WEBHOOK_URL`) ->
#    Local Toolchain & Storage Readiness Probe (`ffmpeg`, `ffprobe`, `piper`, free disk MB).
# 3. Full Job Lifecycle APIs for n8n/Docker/FFmpeg/MoviePy/Piper TTS automation:
#    `trigger_studio_render_job()`, `update_studio_job_status()`,
#    `check_render_status_universal()`, and `get_studio_engine_health()`.
# ==============================================================================

HTTP_TIMEOUT_SEC = 10
STATUS_CACHE_TTL_SEC = 10
STUDIO_COLLECTION_NAME = "studio_render_jobs"
MAX_MEMORY_JOBS = 100


def _slugify_project(project_name: str) -> str:
    clean = re.sub(r"[^a-z0-9_-]+", "-", (project_name or "").strip().lower()).strip("-")
    return clean or "default-project"


def _sign_hmac(body_bytes: bytes, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()


def _probe_local_media_toolchain() -> Dict[str, Any]:
    """Checks real availability of FFmpeg, FFprobe, Piper TTS, MoviePy, and container disk space."""
    ffmpeg_path = shutil.which("ffmpeg")
    ffprobe_path = shutil.which("ffprobe")
    piper_path = shutil.which("piper")
    try:
        import moviepy  # noqa: F401
        moviepy_ready = True
    except ImportError:
        moviepy_ready = False

    free_disk_mb: Optional[float] = None
    try:
        usage = shutil.disk_usage(os.getcwd())
        free_disk_mb = round(usage.free / (1024 * 1024), 1)
    except Exception:
        pass

    return {
        "ffmpeg_ready": bool(ffmpeg_path),
        "ffprobe_ready": bool(ffprobe_path),
        "piper_tts_ready": bool(piper_path),
        "moviepy_ready": moviepy_ready,
        "free_disk_mb": free_disk_mb,
    }


def _get_studio_mongo_col():
    try:
        from mongo_brain.mongo_engine import get_collection
        return get_collection(STUDIO_COLLECTION_NAME)
    except Exception:
        return None


class UniversalStudioOrchestrator:
    """Thread-safe, multi-tier AI video/audio render pipeline orchestrator & status monitor."""

    def __init__(self):
        self._lock = threading.Lock()
        self._jobs_mem: Dict[str, Dict[str, Any]] = {}
        self._recent_job_ids: deque = deque(maxlen=MAX_MEMORY_JOBS)
        self._status_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._metrics: Dict[str, Any] = {
            "total_status_checks": 0,
            "total_jobs_triggered": 0,
            "last_checked_utc": None,
        }

    def _studio_worker_headers(self, body_bytes: bytes = b"") -> Dict[str, str]:
        headers = {
            "User-Agent": "SaarthiStudioEngine/53.1",
            "Accept": "application/json",
        }
        api_key = (os.getenv("STUDIO_API_KEY") or os.getenv("SAARTHI_API_KEY") or "").strip()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
            headers["x-api-key"] = api_key
        secret = (os.getenv("STUDIO_WEBHOOK_SECRET") or os.getenv("IOT_WEBHOOK_SECRET") or "").strip()
        if secret and body_bytes:
            headers["X-Saarthi-Signature"] = f"sha256={_sign_hmac(body_bytes, secret)}"
        return headers

    # --------------------------------------------------------------------------
    # 🔍 TIER 1: DEDICATED STUDIO RENDER WORKER API
    # --------------------------------------------------------------------------
    def _query_remote_studio_worker(self, project_name: str, slug: str) -> Optional[Dict[str, Any]]:
        base_url = (os.getenv("STUDIO_RENDER_API_URL") or os.getenv("RENDER_PIPELINE_URL") or "").strip().rstrip("/")
        if not base_url.startswith(("http://", "https://")):
            return None

        headers = self._studio_worker_headers()
        q_proj = urllib.parse.quote(project_name, safe="")
        candidate_urls = [
            f"{base_url}/api/render/status?project={q_proj}",
            f"{base_url}/status/{urllib.parse.quote(slug, safe='')}",
            f"{base_url}/health",
        ]

        for url in candidate_urls:
            try:
                resp = requests.get(url, headers=headers, timeout=HTTP_TIMEOUT_SEC)
                if resp.status_code == 200:
                    try:
                        data = resp.json()
                    except Exception:
                        data = {"raw": (resp.text or "")[:200]}

                    if url.endswith("/health"):
                        return {
                            "source": "STUDIO_WORKER_HEALTH",
                            "found": True,
                            "project_name": project_name,
                            "status": "WORKER_ONLINE_IDLE",
                            "progress_pct": None,
                            "stage": "Render worker online — no active job matching project name",
                            "output_url": "",
                            "worker_payload": data,
                        }

                    status = str(data.get("status") or data.get("state") or "RUNNING").upper()
                    progress = data.get("progress_pct") if data.get("progress_pct") is not None else data.get("progress")
                    stage = str(data.get("stage") or data.get("detail") or data.get("message") or "").strip()
                    out_url = str(data.get("output_url") or data.get("video_url") or data.get("url") or "").strip()
                    return {
                        "source": "STUDIO_WORKER_API",
                        "found": True,
                        "job_id": str(data.get("job_id") or data.get("id") or ""),
                        "project_name": project_name,
                        "status": status,
                        "progress_pct": progress,
                        "stage": stage,
                        "output_url": out_url,
                        "worker_payload": data,
                    }
                if resp.status_code == 404:
                    continue
            except Exception as exc:
                logger.debug(f"Studio worker query failed on {url}: {exc}")
                continue
        return None

    # --------------------------------------------------------------------------
    # 🔍 TIER 2: MONGODB / IN-MEMORY RENDER JOB TRACKER
    # --------------------------------------------------------------------------
    def _query_tracked_job(self, project_name: str, slug: str) -> Optional[Dict[str, Any]]:
        col = _get_studio_mongo_col()
        if col is not None:
            try:
                doc = col.find_one(
                    {
                        "$or": [
                            {"project_slug": slug},
                            {"project_name": {"$regex": f"^{re.escape(project_name)}$", "$options": "i"}},
                            {"job_id": project_name},
                        ]
                    },
                    sort=[("updated_at", -1)],
                )
                if doc:
                    doc["_id"] = str(doc["_id"])
                    if isinstance(doc.get("created_at"), datetime.datetime):
                        doc["created_at"] = doc["created_at"].isoformat()
                    if isinstance(doc.get("updated_at"), datetime.datetime):
                        doc["updated_at"] = doc["updated_at"].isoformat()
                    return {
                        "source": "MONGODB_JOB_TRACKER",
                        "found": True,
                        "job_id": doc.get("job_id", ""),
                        "project_name": doc.get("project_name", project_name),
                        "status": str(doc.get("status") or "QUEUED").upper(),
                        "progress_pct": doc.get("progress_pct", 0),
                        "stage": str(doc.get("stage") or ""),
                        "output_url": str(doc.get("output_url") or ""),
                        "pipeline_type": str(doc.get("pipeline_type") or "video"),
                        "updated_at": doc.get("updated_at"),
                        "error": doc.get("error"),
                    }
            except Exception as exc:
                logger.debug(f"Studio MongoDB job lookup warning: {exc}")

        with self._lock:
            for job_id in reversed(self._recent_job_ids):
                job = self._jobs_mem.get(job_id)
                if not job:
                    continue
                if job.get("project_slug") == slug or job.get("job_id") == project_name:
                    return {
                        "source": "MEMORY_JOB_TRACKER",
                        "found": True,
                        "job_id": job.get("job_id", ""),
                        "project_name": job.get("project_name", project_name),
                        "status": str(job.get("status") or "QUEUED").upper(),
                        "progress_pct": job.get("progress_pct", 0),
                        "stage": str(job.get("stage") or ""),
                        "output_url": str(job.get("output_url") or ""),
                        "pipeline_type": str(job.get("pipeline_type") or "video"),
                        "updated_at": job.get("updated_at"),
                        "error": job.get("error"),
                    }
        return None

    # --------------------------------------------------------------------------
    # 🔍 TIER 3: n8n STUDIO STATUS WEBHOOK
    # --------------------------------------------------------------------------
    def _query_n8n_studio_status(self, project_name: str, slug: str) -> Optional[Dict[str, Any]]:
        n8n_status_url = (os.getenv("N8N_STUDIO_STATUS_WEBHOOK_URL") or "").strip()
        if not n8n_status_url.startswith(("http://", "https://")):
            return None
        payload = {
            "workflow": "STUDIO_RENDER_STATUS",
            "project_name": project_name,
            "project_slug": slug,
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        body_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = self._studio_worker_headers(body_bytes)
        headers["Content-Type"] = "application/json"
        try:
            resp = requests.post(n8n_status_url, data=body_bytes, headers=headers, timeout=HTTP_TIMEOUT_SEC)
            if 200 <= resp.status_code < 300:
                try:
                    data = resp.json()
                except Exception:
                    data = {"message": (resp.text or "")[:200]}
                return {
                    "source": "N8N_STUDIO_WEBHOOK",
                    "found": True,
                    "job_id": str(data.get("job_id") or ""),
                    "project_name": project_name,
                    "status": str(data.get("status") or "REPORTED").upper(),
                    "progress_pct": data.get("progress_pct"),
                    "stage": str(data.get("stage") or data.get("message") or "Status fetched from n8n"),
                    "output_url": str(data.get("output_url") or ""),
                }
        except Exception as exc:
            logger.debug(f"n8n studio status query failed: {exc}")
        return None

    # --------------------------------------------------------------------------
    # 🚀 MAIN STATUS CHECKER (HONEST MULTI-TIER RESOLUTION)
    # --------------------------------------------------------------------------
    def check_status(self, project_name: str, force_refresh: bool = False) -> Dict[str, Any]:
        clean_proj = (project_name or "").strip() or "Latest Render"
        slug = _slugify_project(clean_proj)
        now = time.time()

        with self._lock:
            self._metrics["total_status_checks"] += 1
            cached = self._status_cache.get(slug)
            if not force_refresh and cached and (now - cached[0]) < STATUS_CACHE_TTL_SEC:
                copy_res = dict(cached[1])
                copy_res["cached"] = True
                return copy_res

        found_job = (
            self._query_remote_studio_worker(clean_proj, slug)
            or self._query_tracked_job(clean_proj, slug)
            or self._query_n8n_studio_status(clean_proj, slug)
        )
        toolchain = _probe_local_media_toolchain()
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

        if found_job:
            status = found_job.get("status", "UNKNOWN")
            prog = found_job.get("progress_pct")
            stage = found_job.get("stage") or ""
            out_url = found_job.get("output_url") or ""
            prog_part = f" ({prog}%)" if prog is not None else ""
            stage_part = f" | Stage: {stage}" if stage else ""
            url_part = f" | Output: {out_url}" if out_url else ""

            speech = (
                f"Boss, Studio Engine status for '{clean_proj}' [{found_job['source']}]: "
                f"{status}{prog_part}{stage_part}{url_part}."
            )
            payload = {
                "success": True,
                "found": True,
                "project_name": clean_proj,
                "project_slug": slug,
                "job_id": found_job.get("job_id", ""),
                "source": found_job["source"],
                "status": status,
                "progress_pct": prog,
                "stage": stage,
                "output_url": out_url,
                "toolchain": toolchain,
                "cached": False,
                "checked_at_utc": now_iso,
                "speech": speech,
            }
        else:
            has_n8n = bool((os.getenv("N8N_STUDIO_WEBHOOK_URL") or os.getenv("N8N_WEBHOOK_URL") or "").strip())
            has_worker = bool((os.getenv("STUDIO_RENDER_API_URL") or os.getenv("RENDER_PIPELINE_URL") or "").strip())
            tools_ready = [
                name for name, ok in (
                    ("FFmpeg", toolchain["ffmpeg_ready"]),
                    ("Piper TTS", toolchain["piper_tts_ready"]),
                    ("MoviePy", toolchain["moviepy_ready"]),
                )
                if ok
            ]
            tools_str = ", ".join(tools_ready) if tools_ready else "Cloud-only mode"
            bridge_str = "Worker+n8n linked" if (has_worker and has_n8n) else ("n8n webhook linked" if has_n8n else ("Worker API linked" if has_worker else "No external render worker URL set"))

            speech = (
                f"Boss, '{clean_proj}' ke liye abhi koi active render job record nahi mili "
                f"({bridge_str} | Local media tools: {tools_str}). "
                "Naya video/audio render start karne ke liye `trigger_studio_render_job` ya n8n pipeline trigger karein."
            )
            payload = {
                "success": True,
                "found": False,
                "project_name": clean_proj,
                "project_slug": slug,
                "source": "LOCAL_DIAGNOSTIC",
                "status": "NO_ACTIVE_JOB",
                "progress_pct": None,
                "stage": bridge_str,
                "output_url": "",
                "toolchain": toolchain,
                "cached": False,
                "checked_at_utc": now_iso,
                "speech": speech,
            }

        with self._lock:
            self._status_cache[slug] = (now, payload)
            self._metrics["last_checked_utc"] = now_iso

        return payload

    # --------------------------------------------------------------------------
    # 🎬 JOB DISPATCH & CALLBACK STATE MACHINE (For n8n / Docker / FFmpeg Workers)
    # --------------------------------------------------------------------------
    def trigger_render_job(
        self,
        project_name: str,
        script_or_prompt: str,
        pipeline_type: str = "video",
        extra_config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        clean_proj = (project_name or "").strip() or f"Saarthi_Render_{int(time.time())}"
        slug = _slugify_project(clean_proj)
        job_id = f"render_{uuid.uuid4().hex[:10]}"
        now_dt = datetime.datetime.now(datetime.timezone.utc)
        now_iso = now_dt.isoformat()

        job_record: Dict[str, Any] = {
            "job_id": job_id,
            "project_name": clean_proj,
            "project_slug": slug,
            "pipeline_type": (pipeline_type or "video").strip().lower(),
            "script_or_prompt": (script_or_prompt or "").strip()[:4000],
            "extra_config": extra_config or {},
            "status": "QUEUED",
            "progress_pct": 0,
            "stage": "Dispatched to render pipeline",
            "output_url": "",
            "error": None,
            "created_at": now_iso,
            "updated_at": now_iso,
        }

        # Persist job in MongoDB + local ring buffer
        col = _get_studio_mongo_col()
        if col is not None:
            try:
                mongo_doc = dict(job_record)
                mongo_doc["created_at"] = now_dt
                mongo_doc["updated_at"] = now_dt
                col.insert_one(mongo_doc)
            except Exception as exc:
                logger.warning(f"⚠️ Studio job MongoDB insert warning: {exc}")

        with self._lock:
            self._jobs_mem[job_id] = dict(job_record)
            self._recent_job_ids.append(job_id)
            self._metrics["total_jobs_triggered"] += 1
            self._status_cache.pop(slug, None)

        # Dispatch to Studio Worker API or n8n Render Webhook
        dispatched_to = ""
        dispatch_error = ""

        worker_url = (os.getenv("STUDIO_RENDER_API_URL") or os.getenv("RENDER_PIPELINE_URL") or "").strip().rstrip("/")
        n8n_url = (os.getenv("N8N_STUDIO_WEBHOOK_URL") or os.getenv("N8N_WEBHOOK_URL") or "").strip()

        target_endpoint = f"{worker_url}/api/render/start" if worker_url.startswith(("http://", "https://")) else (
            n8n_url if n8n_url.startswith(("http://", "https://")) else ""
        )

        if target_endpoint:
            envelope = {
                "workflow": "STUDIO_RENDER_JOB",
                "event": "START_RENDER",
                "data": job_record,
                "timestamp": now_iso,
            }
            body_bytes = json.dumps(envelope, separators=(",", ":")).encode("utf-8")
            headers = self._studio_worker_headers(body_bytes)
            headers["Content-Type"] = "application/json"
            try:
                resp = requests.post(target_endpoint, data=body_bytes, headers=headers, timeout=12)
                if 200 <= resp.status_code < 300:
                    dispatched_to = "STUDIO_WORKER_API" if worker_url else "N8N_STUDIO_PIPELINE"
                else:
                    dispatch_error = f"HTTP {resp.status_code}"
            except Exception as exc:
                dispatch_error = str(exc)[:140]

        if dispatched_to:
            self.update_job_status(job_id, status="RUNNING", progress_pct=5, stage=f"Accepted by {dispatched_to}")
            return {
                "success": True,
                "job_id": job_id,
                "project_name": clean_proj,
                "dispatched_to": dispatched_to,
                "status": "RUNNING",
                "message": f"Boss, '{clean_proj}' (Job {job_id}) ko {dispatched_to} par render ke liye queue kar diya gaya hai.",
            }

        if not target_endpoint:
            return {
                "success": False,
                "job_id": job_id,
                "project_name": clean_proj,
                "status": "QUEUED_LOCAL_ONLY",
                "error": "No STUDIO_RENDER_API_URL or N8N_WEBHOOK_URL configured",
                "message": f"Boss, '{clean_proj}' (Job {job_id}) DB mein log ho gaya hai, par external render worker ya N8N_WEBHOOK_URL configured nahi hai.",
            }

        self.update_job_status(job_id, status="FAILED", progress_pct=0, stage="Dispatch failed", error=dispatch_error)
        return {
            "success": False,
            "job_id": job_id,
            "project_name": clean_proj,
            "status": "FAILED",
            "error": dispatch_error,
            "message": f"Boss, '{clean_proj}' render pipeline trigger fail ho gaya ({dispatch_error}).",
        }

    def update_job_status(
        self,
        job_id: str,
        status: str,
        progress_pct: Optional[int] = None,
        stage: str = "",
        output_url: str = "",
        error: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Updates job state (called by n8n / FFmpeg worker webhooks on progress or completion)."""
        now_dt = datetime.datetime.now(datetime.timezone.utc)
        now_iso = now_dt.isoformat()
        clean_status = (status or "RUNNING").strip().upper()
        updates: Dict[str, Any] = {"status": clean_status, "updated_at": now_dt}
        if progress_pct is not None:
            updates["progress_pct"] = max(0, min(100, int(progress_pct)))
        if stage:
            updates["stage"] = stage.strip()
        if output_url:
            updates["output_url"] = output_url.strip()
        if error is not None:
            updates["error"] = str(error)[:240]

        col = _get_studio_mongo_col()
        if col is not None:
            try:
                col.update_one({"job_id": job_id}, {"$set": updates})
            except Exception as exc:
                logger.warning(f"⚠️ Studio MongoDB status update warning: {exc}")

        with self._lock:
            mem_job = self._jobs_mem.get(job_id)
            if mem_job:
                mem_updates = dict(updates)
                mem_updates["updated_at"] = now_iso
                mem_job.update(mem_updates)
                self._status_cache.pop(mem_job.get("project_slug", ""), None)

        return {"success": True, "job_id": job_id, "status": clean_status, "updated_at": now_iso}

    def get_health(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "engine": "UniversalStudioOrchestrator Mark 53.1",
                "worker_api_configured": bool((os.getenv("STUDIO_RENDER_API_URL") or os.getenv("RENDER_PIPELINE_URL") or "").strip()),
                "n8n_studio_webhook_configured": bool((os.getenv("N8N_STUDIO_WEBHOOK_URL") or os.getenv("N8N_WEBHOOK_URL") or "").strip()),
                "mongodb_tracker_ready": _get_studio_mongo_col() is not None,
                "toolchain": _probe_local_media_toolchain(),
                "in_memory_jobs": len(self._jobs_mem),
                "metrics": dict(self._metrics),
            }


studio_orchestrator = UniversalStudioOrchestrator()


# ==============================================================================
# 🎯 PUBLIC API (100% BACKWARD-COMPATIBLE WITH `main.py`)
# ==============================================================================
def check_render_status(project_name: str) -> str:
    """
    Monitors real background AI video & audio programmatic pipelines across dedicated Studio Worker API,
    MongoDB `studio_render_jobs`, n8n status webhook, and local FFmpeg/Piper toolchain diagnostics.
    """
    try:
        res = studio_orchestrator.check_status(project_name=project_name)
        return str(res.get("speech") or "Boss, render status API unreachable.")
    except Exception as e:
        logger.error(f"🔴 Studio Engine Error: {e}")
        return "Boss, render status API unreachable."


def check_render_status_universal(project_name: str, force_refresh: bool = False) -> Dict[str, Any]:
    """Structured JSON render status API for FastAPI routes and Android/n8n dashboards."""
    return studio_orchestrator.check_status(project_name=project_name, force_refresh=force_refresh)


def trigger_studio_render_job(
    project_name: str,
    script_or_prompt: str,
    pipeline_type: str = "video",
    extra_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Queues and dispatches a real AI video/audio render job to Studio Worker or n8n pipeline."""
    return studio_orchestrator.trigger_render_job(
        project_name=project_name,
        script_or_prompt=script_or_prompt,
        pipeline_type=pipeline_type,
        extra_config=extra_config,
    )


def update_studio_job_status(
    job_id: str,
    status: str,
    progress_pct: Optional[int] = None,
    stage: str = "",
    output_url: str = "",
    error: Optional[str] = None,
) -> Dict[str, Any]:
    """Updates tracked studio render job progress/completion from n8n or FFmpeg worker callbacks."""
    return studio_orchestrator.update_job_status(
        job_id=job_id,
        status=status,
        progress_pct=progress_pct,
        stage=stage,
        output_url=output_url,
        error=error,
    )


def get_studio_engine_health() -> Dict[str, Any]:
    """Returns Studio Engine worker readiness, FFmpeg/Piper toolchain availability, and job metrics."""
    return studio_orchestrator.get_health()
