import os
import time
import logging
import threading
import datetime
from typing import Any, Dict, List, Optional, Tuple

from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.errors import OperationFailure, PyMongoError

try:
    import certifi
except ImportError:
    certifi = None

logger = logging.getLogger(__name__)

# ==============================================================================
# 🧠💾 UNIVERSAL END-TO-END SELF-HEALING MONGO ENGINE (Mark 53.2 — 29 Nov 2026)
# Developed By: ARK PATEL STUDIO & AR PATEL STUDIO (Amit Patel — India)
#
# 🛡️ ZERO-DELETION UPGRADE:
# 1. Preserves exact 7-tuple contract:
#    (mongo_client, location_col, memory_col, pc_col, deep_mem_col, pc_status_col, reminders_col)
# 2. Fixes dead-collection leak on connection failure (resets all refs to None cleanly).
# 3. Auto-detects Atlas SRV/TLS vs Local/Docker MongoDB URIs + 3-attempt retry backoff.
# 4. Fault-isolated compound indexes for Time-Matrix Reminders (SECOND -> YEAR + Repeat),
#    Stale-Lock Recovery, Deep Memory, Permanent Memory, Location History & PC Status.
# 5. Treats MongoDB code 85 (IndexOptionsConflict / equivalent existing index) as quiet
#    INFO for 100% warning-free Render startup logs.
# 6. Adds universal runtime helpers: `ensure_mongo_connected()`, `get_mongo_health()`,
#    `get_collection(name)`, and `close_mongo_engine()`.
# ==============================================================================

DEFAULT_DB_NAME = "saarthi_db"
DEFAULT_CONNECT_RETRIES = 3
DEFAULT_SERVER_SELECTION_TIMEOUT_MS = 6000
DEFAULT_CONNECT_TIMEOUT_MS = 8000
DEFAULT_SOCKET_TIMEOUT_MS = 20000
DEFAULT_MAX_POOL_SIZE = 30
DEFAULT_MAX_IDLE_TIME_MS = 45000

_mongo_lock = threading.Lock()
_state: Dict[str, Any] = {
    "client": None,
    "db": None,
    "db_name": DEFAULT_DB_NAME,
    "collections": {
        "location_col": None,
        "memory_col": None,
        "pc_col": None,
        "deep_mem_col": None,
        "pc_status_col": None,
        "reminders_col": None,
    },
    "connected_at_utc": None,
    "last_error": None,
    "indexes_verified": False,
}


def _resolve_mongo_uri() -> str:
    for env_key in ("MONGO_URI", "MONGODB_URI", "SAARTHI_MONGO_URI"):
        raw = os.getenv(env_key, "")
        if raw and raw.strip():
            return raw.strip().strip('"').strip("'")
    return ""


def _should_enable_tls(mongo_uri: str) -> bool:
    low = mongo_uri.lower()
    explicit_tls = os.getenv("MONGO_TLS", "").strip().lower()
    if explicit_tls in ("0", "false", "no", "off"):
        return False
    if explicit_tls in ("1", "true", "yes", "on"):
        return True
    return (
        low.startswith("mongodb+srv://")
        or "tls=true" in low
        or "ssl=true" in low
        or ".mongodb.net" in low
    )


def _is_index_options_conflict(op_err: OperationFailure) -> bool:
    """Returns True when MongoDB reports error code 85 (IndexOptionsConflict)."""
    err_code = getattr(op_err, "code", None)
    details = getattr(op_err, "details", None)
    code_name = details.get("codeName") if isinstance(details, dict) else None
    return err_code == 85 or code_name == "IndexOptionsConflict"


def _ensure_index(collection, keys: List[Tuple[str, int]], name: str, unique: bool = False) -> bool:
    """
    Creates an index safely without crashing database boot if an equivalent index
    already exists under another name (code 85) or legacy duplicates exist.
    """
    if collection is None:
        return False
    try:
        collection.create_index(keys, name=name, unique=unique)
        return True
    except OperationFailure as op_err:
        if _is_index_options_conflict(op_err):
            logger.info(f"ℹ️ Mongo Index '{name}' already covered by existing equivalent index (code 85).")
            return True
        if unique:
            # Legacy duplicate docs may block unique index -> degrade cleanly to non-unique index
            try:
                collection.create_index(keys, name=f"{name}_nonuniq", unique=False)
                logger.warning(f"⚠️ Mongo Index '{name}' created as non-unique due to existing duplicates.")
                return True
            except OperationFailure as inner_op:
                if _is_index_options_conflict(inner_op):
                    logger.info(f"ℹ️ Mongo Index '{name}' already covered by existing non-unique index (code 85).")
                    return True
                logger.warning(f"⚠️ Mongo Index fallback skipped for '{name}': {inner_op}")
            except Exception as inner_err:
                logger.warning(f"⚠️ Mongo Index fallback skipped for '{name}': {inner_err}")
        else:
            logger.warning(f"⚠️ Mongo Index warning for '{name}': {op_err}")
    except Exception as e:
        logger.warning(f"⚠️ Mongo Index error for '{name}': {e}")
    return False


def _verify_all_indexes(cols: Dict[str, Any]) -> int:
    """Builds all production compound indexes across Saarthi's 6 core collections."""
    created = 0
    location_col = cols["location_col"]
    memory_col = cols["memory_col"]
    pc_col = cols["pc_col"]
    deep_mem_col = cols["deep_mem_col"]
    pc_status_col = cols["pc_status_col"]
    reminders_col = cols["reminders_col"]

    # 1. Location History (Date regex + chronological pruning)
    created += int(_ensure_index(location_col, [("date", DESCENDING)], name="idx_location_date"))
    created += int(_ensure_index(location_col, [("city", ASCENDING), ("date", DESCENDING)], name="idx_location_city_date"))

    # 2. Permanent Key-Value Memory
    created += int(_ensure_index(memory_col, [("key", ASCENDING)], name="idx_memory_key_unique", unique=True))

    # 3. PC Remote Commands Queue
    created += int(_ensure_index(pc_col, [("target", ASCENDING), ("status", ASCENDING), ("timestamp", DESCENDING)], name="idx_pc_cmd_queue"))

    # 4. Deep Memory (Visual + Text + Pinned sorting)
    created += int(_ensure_index(deep_mem_col, [("timestamp", DESCENDING)], name="idx_deep_mem_ts"))
    created += int(_ensure_index(deep_mem_col, [("is_pinned", DESCENDING), ("timestamp", DESCENDING)], name="idx_deep_mem_pinned_ts"))
    created += int(_ensure_index(deep_mem_col, [("type", ASCENDING), ("timestamp", DESCENDING)], name="idx_deep_mem_type_ts"))

    # 5. Primary PC Live Status Telemetry
    created += int(_ensure_index(pc_status_col, [("device", ASCENDING)], name="idx_pc_status_device", unique=True))

    # 6. Universal Time-Matrix Reminders (Scheduler due-scan + Android sync + Stale-lock recovery + Repeat analytics)
    created += int(_ensure_index(reminders_col, [("status", ASCENDING), ("scheduledAt", ASCENDING)], name="idx_reminders_due_scan"))
    created += int(_ensure_index(reminders_col, [("userId", ASCENDING), ("status", ASCENDING), ("scheduledAt", ASCENDING)], name="idx_reminders_user_sync"))
    created += int(_ensure_index(reminders_col, [("status", ASCENDING), ("processingStartedAt", ASCENDING)], name="idx_reminders_stale_lock"))
    created += int(_ensure_index(reminders_col, [("isRecurring", ASCENDING), ("repeatUnit", ASCENDING), ("status", ASCENDING)], name="idx_reminders_repeat_matrix"))

    return created


def _reset_state_locked(error_message: Optional[str] = None):
    old_client = _state.get("client")
    if old_client is not None:
        try:
            old_client.close()
        except Exception:
            pass
    _state["client"] = None
    _state["db"] = None
    _state["collections"] = {
        "location_col": None,
        "memory_col": None,
        "pc_col": None,
        "deep_mem_col": None,
        "pc_status_col": None,
        "reminders_col": None,
    }
    _state["connected_at_utc"] = None
    _state["last_error"] = error_message
    _state["indexes_verified"] = False


def _current_tuple_locked():
    c = _state["collections"]
    return (
        _state["client"],
        c["location_col"],
        c["memory_col"],
        c["pc_col"],
        c["deep_mem_col"],
        c["pc_status_col"],
        c["reminders_col"],
    )


def init_mongo_engine(force_reconnect: bool = False):
    """
    Initializes and returns the MongoDB client and all 6 core collections as a 7-tuple:
    (mongo_client, location_col, memory_col, pc_col, deep_mem_col, pc_status_col, reminders_col).
    Includes exponential backoff retries, Atlas/Local TLS auto-detection, and fault-isolated indexing.
    """
    with _mongo_lock:
        if not force_reconnect and _state["client"] is not None:
            try:
                _state["client"].admin.command("ping")
                return _current_tuple_locked()
            except Exception:
                logger.warning("⚠️ Existing MongoDB connection dropped — reconnecting cleanly...")
                _reset_state_locked("Existing connection lost")

        mongo_uri = _resolve_mongo_uri()
        if not mongo_uri:
            _reset_state_locked("MONGO_URI missing")
            logger.warning("🚨 MONGO_URI missing from environment variables! DB features disabled.")
            return _current_tuple_locked()

        db_name = (os.getenv("MONGO_DB_NAME") or DEFAULT_DB_NAME).strip() or DEFAULT_DB_NAME
        _state["db_name"] = db_name

        try:
            max_retries = max(1, int(os.getenv("MONGO_CONNECT_RETRIES", str(DEFAULT_CONNECT_RETRIES))))
        except Exception:
            max_retries = DEFAULT_CONNECT_RETRIES

        use_tls = _should_enable_tls(mongo_uri)
        client_kwargs: Dict[str, Any] = {
            "serverSelectionTimeoutMS": DEFAULT_SERVER_SELECTION_TIMEOUT_MS,
            "connectTimeoutMS": DEFAULT_CONNECT_TIMEOUT_MS,
            "socketTimeoutMS": DEFAULT_SOCKET_TIMEOUT_MS,
            "maxPoolSize": DEFAULT_MAX_POOL_SIZE,
            "minPoolSize": 1,
            "maxIdleTimeMS": DEFAULT_MAX_IDLE_TIME_MS,
            "retryWrites": True,
            "retryReads": True,
            "tz_aware": True,
            "appname": "SaarthiOmniCore",
        }
        if use_tls:
            client_kwargs["tls"] = True
            if certifi is not None:
                client_kwargs["tlsCAFile"] = certifi.where()

        last_exc: Optional[Exception] = None
        for attempt in range(1, max_retries + 1):
            candidate_client = None
            try:
                # 1. Connect to MongoDB
                candidate_client = MongoClient(mongo_uri, **client_kwargs)

                # 2. Verify live connection BEFORE exposing collection handles
                candidate_client.admin.command("ping")

                # 3. Bind Database & All 6 Core Collections (Exact Original Names Preserved)
                db = candidate_client[db_name]
                cols = {
                    "location_col": db["location_history"],
                    "memory_col": db["permanent_memory"],
                    "pc_col": db["device_commands"],
                    "deep_mem_col": db["deep_memory"],
                    "pc_status_col": db["pc_status"],
                    "reminders_col": db["reminders"],
                }

                # 4. Verify Production Compound Indexes (fault-isolated per index)
                idx_count = _verify_all_indexes(cols)

                _state["client"] = candidate_client
                _state["db"] = db
                _state["collections"] = cols
                _state["connected_at_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                _state["last_error"] = None
                _state["indexes_verified"] = idx_count > 0

                logger.info(
                    f"🟢 Mongo Brain (Mark 53.2): Connected to '{db_name}' "
                    f"(TLS={use_tls}, Attempt={attempt}/{max_retries}, IndexesVerified={idx_count})!"
                )
                return _current_tuple_locked()

            except (PyMongoError, Exception) as e:
                last_exc = e
                if candidate_client is not None:
                    try:
                        candidate_client.close()
                    except Exception:
                        pass
                logger.warning(f"⚠️ Mongo Brain connection attempt {attempt}/{max_retries} failed: {e}")
                if attempt < max_retries:
                    time.sleep(min(2 ** (attempt - 1), 4))

        # Guaranteed clean state reset on total failure (no dangling dead collection handles)
        _reset_state_locked(str(last_exc) if last_exc else "Unknown connection failure")
        logger.error(f"🔴 Mongo Brain Connection Error after {max_retries} attempts: {last_exc}")
        return _current_tuple_locked()


def ensure_mongo_connected():
    """Self-healing helper: verifies active ping and auto-reconnects if Atlas/network dropped."""
    return init_mongo_engine(force_reconnect=False)


def get_collection(collection_name: str):
    """
    Universal collection accessor for any future Saarthi brain module (e.g., security_audit_logs,
    n8n_dispatch_logs) without breaking the 7-tuple contract of `init_mongo_engine()`.
    """
    clean_name = (collection_name or "").strip()
    if not clean_name:
        return None
    with _mongo_lock:
        db = _state.get("db")
    if db is None:
        init_mongo_engine(force_reconnect=False)
        with _mongo_lock:
            db = _state.get("db")
    return db[clean_name] if db is not None else None


def get_mongo_health() -> Dict[str, Any]:
    """Returns safe live MongoDB telemetry (latency ms, server version, status) with zero URI exposure."""
    with _mongo_lock:
        cli = _state.get("client")
        db_name = _state.get("db_name", DEFAULT_DB_NAME)
        connected_at = _state.get("connected_at_utc")
        last_err = _state.get("last_error")
        idx_ok = _state.get("indexes_verified", False)

    if cli is None:
        return {
            "connected": False,
            "db_name": db_name,
            "latency_ms": None,
            "indexes_verified": False,
            "last_error": last_err,
        }

    t0 = time.perf_counter()
    try:
        cli.admin.command("ping")
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "connected": True,
            "db_name": db_name,
            "latency_ms": latency_ms,
            "connected_at_utc": connected_at,
            "indexes_verified": idx_ok,
            "last_error": None,
        }
    except Exception as e:
        return {
            "connected": False,
            "db_name": db_name,
            "latency_ms": None,
            "connected_at_utc": connected_at,
            "indexes_verified": idx_ok,
            "last_error": str(e),
        }


def close_mongo_engine():
    """Gracefully closes the MongoDB client pool on application shutdown."""
    with _mongo_lock:
        _reset_state_locked(None)
    logger.info("🔴 Mongo Brain connection pool closed cleanly.")
