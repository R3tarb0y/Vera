"""Daiken quotation workspace — local HTTP API backend.

Stdlib only: ThreadingHTTPServer + SQLite.  Run:

    python app/server.py run --host 127.0.0.1 --port 8765

The SQLite database is seeded once from data/seed.json.  pricing.py and
extraction.py are owned by other modules and imported lazily so the API keeps
working (in a clearly degraded state) when they are unavailable.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import importlib
import inspect
import io
import ipaddress
import json
import logging
import math
import mimetypes
import os
import re
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
import traceback
import unicodedata
import uuid
from dataclasses import dataclass, fields
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

LOGGER = logging.getLogger("daiken.server")

import auth as auth_module
import mom_requirements
import references

try:  # Optional at import time; required only when a Postgres URL is configured.
    import pg_adapter  # noqa: F401
except Exception:  # pragma: no cover - missing module must not break local SQLite mode
    pg_adapter = None  # type: ignore[assignment]

# Cloud (Vercel) mode: PostgreSQL-backed, no filesystem uploads, no local OCR,
# no unauthenticated master setup over HTTP.  Set automatically when a
# DATABASE_URL is present and VERA_DEPLOY_MODE is not forcing local mode.
CLOUD_MODE_ENV = "VERA_DEPLOY_MODE"


def cloud_mode_enabled() -> bool:
    if os.environ.get("VERCEL") == "1":
        return True
    mode = os.environ.get(CLOUD_MODE_ENV, "").strip().casefold()
    if mode == "cloud":
        return True
    if mode == "local":
        return False
    return False

DOCUMENT_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}
UPLOAD_SUFFIX_FAMILIES = {
    ".pdf": "pdf",
    ".png": "png",
    ".jpg": "jpg",
    ".jpeg": "jpg",
    ".tif": "other",
    ".tiff": "other",
    ".webp": "other",
}
STATIC_SUFFIXES = {".html", ".css", ".js", ".svg", ".png", ".jpg", ".jpeg", ".ico", ".webp", ".woff", ".woff2", ".json"}
CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".webp": "image/webp",
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}
XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
INVALID_PRICING_STATUSES = {
    "blocked",
    "invalid",
    "incomplete",
    "draft",
    "error",
    "unavailable",
    "pending",
    "empty",
    "none",
    "unknown",
}
ITEM_STATUS_CANDIDATE = "candidate"
ITEM_STATUSES = frozenset({"draft", "candidate", "confirmed", "historical", "rejected"})
ITEM_STATUS_ALIASES = {"imported": "historical"}
QUOTE_EXCLUDED_STATUSES = frozenset({ITEM_STATUS_CANDIDATE, "rejected"})
ISSUE_STATUSES = {"open", "resolved"}
ISSUE_BASE_KEYS = {"id", "code", "title", "detail", "severity", "status", "resolution", "updated_at"}
RULE_STATUSES = {"draft", "approved"}
RULE_COMPONENTS_PER_RULE_LIMIT = 100
RULE_COMPONENTS_TOTAL_LIMIT = 1000
RULES_PAYLOAD_BYTES_LIMIT = 256 * 1024
RULE_NESTING_DEPTH_LIMIT = 8
MAX_SAFE_INTEGER_BITS = 53  # JavaScript-safe; every API number stays far below this
WRITE_METHODS = frozenset({"POST", "PATCH", "PUT", "DELETE"})

# Provenance: kept beside the production fields, never folded into them.
ITEM_SOURCE_BASE_KEYS = {"file", "page"}
ITEM_SOURCE_EXTRA_LIMIT = 4000
ITEM_EVIDENCE_KEYS = {"file", "page", "method", "excerpt"}
SOURCE_DIMENSION_KEYS = {
    "quantity", "width_mm", "height_mm", "thickness_mm", "leaf_widths_mm", "note",
}
# Uploaded files are stored under a hashed name; the item must keep pointing at
# the estimator's original filename once a re-extraction knows it.
UPLOAD_FILENAME_RE = re.compile(
    r"^[0-9a-f]{32}\.(?:pdf|png|jpe?g|tiff?|webp)$", re.I
)
# Measured drawing metadata is kept bounded, but the width keys are what a
# re-extraction must never lose, so they are written first and the rest of the
# metadata only fills the remaining budget.
DIMENSION_REQUIRED_KEYS = (
    "dimension_width_mm", "dimension_width_bbox", "dimension_basis",
    "dimension_status", "dimension_element_type", "dimension_page",
    "dimension_width_note",
)
DIMENSION_METADATA_BYTES_LIMIT = 1200
WIDTH_BACKFILL_NOTE = (
    "Lebar produksi diisi dari angka yang tercetak pada panel gambar "
    "(bukaan/kusen, bukan lebar daun). Verifikasi terhadap detail daun "
    "sebelum produksi."
)
ITEM_PROVENANCE_COLUMNS = (
    ("source_extra", "TEXT NOT NULL DEFAULT '{}'"),
    ("source_dimensions", "TEXT NOT NULL DEFAULT '{}'"),
    ("evidence", "TEXT NOT NULL DEFAULT '{}'"),
    ("quantity_unit", "TEXT"),
    ("estimator_confirmed_at", "TEXT"),
    ("af_json", "TEXT NOT NULL DEFAULT '{}'"),
    # MOM 1-3: canonical material vocabulary plus structured kusen inputs.
    ("material_provenance", "TEXT NOT NULL DEFAULT '{}'"),
    ("frame_type", "TEXT"),
    ("frame_profile", "TEXT"),
    ("frame_thickness_mm", "REAL"),
    ("frame_wall_mm", "REAL"),
    ("frame_joint", "TEXT"),
    ("frame_scope", "TEXT"),
    ("mikiri_wall_mm", "REAL"),
    ("mikiri_sides", "TEXT"),
    ("cover_length_mm", "REAL"),
    ("cover_sides", "TEXT"),
    ("groove_lines", "INTEGER"),
    # Attached MOM 9 Dec 2026 + Item quotation.xlsx: the panel series is a
    # separate decision from surface finishing; design and edging are
    # structured, explicitly chosen quotation fields.
    ("panel_series", "TEXT"),
    ("series_provenance", "TEXT NOT NULL DEFAULT '{}'"),
    ("design_type", "TEXT"),
    ("glass_specs", "TEXT NOT NULL DEFAULT '[]'"),
    ("louver_specs", "TEXT NOT NULL DEFAULT '[]'"),
    ("edging_material", "TEXT"),
    ("edging_type", "TEXT"),
)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Config:
    db_path: Path
    seed_path: Path
    uploads_dir: Path
    static_dir: Path
    workspace_root: Path
    database_url: str | None = None
    cloud_mode: bool = False
    max_body_bytes: int = 20 * 1024 * 1024
    max_upload_file_bytes: int = 12 * 1024 * 1024
    max_upload_files: int = 10
    max_items: int = 2000
    max_issues: int = 500
    max_rules: int = 200
    max_candidates_per_document: int = 500
    max_documents_per_extract: int = 3
    max_documents_per_project: int = 200
    extraction_deadline_seconds: float = 120.0
    schedule_analysis_timeout_seconds: float = 55.0
    request_timeout: float = 60.0

    def __post_init__(self):
        for field in fields(self):
            if field.name.endswith("_dir") or field.name.endswith("_path") or field.name == "workspace_root":
                object.__setattr__(self, field.name, Path(getattr(self, field.name)))

    @classmethod
    def defaults(cls, **overrides) -> "Config":
        data_dir = APP_DIR / "data"
        database_url = os.environ.get("DATABASE_URL") or None
        cloud = cloud_mode_enabled()
        values = {
            "db_path": Path(os.environ.get("DAIKEN_DB_PATH", data_dir / "workspace.db")),
            "seed_path": Path(os.environ.get("DAIKEN_SEED_PATH", data_dir / "seed.json")),
            "uploads_dir": Path(os.environ.get("DAIKEN_UPLOADS_DIR", data_dir / "uploads")),
            "static_dir": Path(os.environ.get("DAIKEN_STATIC_DIR", APP_DIR / "static")),
            "workspace_root": Path(os.environ.get("DAIKEN_WORKSPACE_ROOT", APP_DIR.parent)),
            "database_url": database_url,
            "cloud_mode": cloud,
        }
        values.update(overrides)
        if values.get("database_url") and values.get("cloud_mode") is None:
            values["cloud_mode"] = cloud
        return cls(**values)


# ---------------------------------------------------------------------------
# Errors / small utilities
# ---------------------------------------------------------------------------

class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: Any = None,
                 headers: dict[str, str] | None = None, close: bool = False):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers or {}
        self.close = close

    def payload(self) -> dict:
        error: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            error["details"] = self.details
        return {"error": error}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _json_safe(value: Any) -> Any:
    """Convert values into JSON-serialisable data without inventing numbers."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value if _safe_integer(value) else None
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return str(value)


def _safe_integer(value: int) -> bool:
    """Reject integers too large to survive JSON/JavaScript or math.isfinite."""
    try:
        return value.bit_length() <= MAX_SAFE_INTEGER_BITS
    except (AttributeError, TypeError):
        return False


def _is_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, int):
        return _safe_integer(value)
    return math.isfinite(value)


def _has_unsafe_number(value: Any) -> bool:
    """True when nested JSON contains a non-finite or >53-bit number."""
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, bool) or current is None or isinstance(current, str):
            continue
        if isinstance(current, int):
            if not _safe_integer(current):
                return True
        elif isinstance(current, float):
            if not math.isfinite(current):
                return True
        elif isinstance(current, dict):
            stack.extend(current.values())
        elif isinstance(current, (list, tuple, set)):
            stack.extend(current)
    return False


def normalize_item_status(value: Any, default: str | None = None) -> str | None:
    """Allowlist + canonicalise an item status (strip, casefold, aliases)."""
    if value is None:
        return default
    text = str(value).strip().casefold()
    text = ITEM_STATUS_ALIASES.get(text, text)
    return text if text in ITEM_STATUSES else default


def is_quote_item(item: dict) -> bool:
    """Candidates/rejected items never enter quotes, pricing or approval."""
    return normalize_item_status(item.get("status"), "confirmed") not in QUOTE_EXCLUDED_STATUSES


def _json_depth(value: Any, limit: int = 64) -> int:
    """Iterative depth measurement so hostile nesting cannot exhaust the stack."""
    deepest = 0
    stack = [(value, 1)]
    while stack:
        current, depth = stack.pop()
        if depth > limit:
            return depth
        if isinstance(current, dict):
            deepest = max(deepest, depth)
            stack.extend((item, depth + 1) for item in current.values())
        elif isinstance(current, (list, tuple)):
            deepest = max(deepest, depth)
            stack.extend((item, depth + 1) for item in current)
    return deepest


def _count_rule_components(value: Any) -> int:
    """Count entries in every ``components`` list, including nested catalogs."""
    total = 0
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            for key, item in current.items():
                if key == "components" and isinstance(item, list):
                    total += len(item)
                    stack.extend(item)
                else:
                    stack.append(item)
        elif isinstance(current, list):
            stack.extend(current)
    return total


def _json_dumps(value: Any) -> str:
    return json.dumps(_json_safe(value), ensure_ascii=False, allow_nan=False)


def _json_dict_or_empty(raw: Any) -> dict:
    """Best-effort JSON object decode for a stored TEXT column."""
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _is_loopback_address(remote: Any) -> bool:
    """True only for a real loopback peer address.

    Setup of the first Master is restricted to the machine itself.  The socket
    peer address is authoritative; proxy headers such as ``X-Forwarded-For``
    are never consulted, so a remote client cannot claim to be local.
    """
    try:
        return ipaddress.ip_address(str(remote).strip()).is_loopback
    except ValueError:
        return False


def _accepts_keyword(func: Any, name: str) -> bool:
    """True when ``func`` declares ``name`` or takes ``**kwargs``.

    Optional pricing modules (and test stubs) may predate the catalog-aware
    signature, so callers pass the extra context only when it is understood.
    """
    try:
        parameters = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    if name in parameters:
        return True
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


def _json_list_or_empty(raw: Any) -> list:
    """Best-effort JSON array decode for a stored TEXT column."""
    if isinstance(raw, list):
        return raw
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def slugify(value: str) -> str:
    text = unicodedata.normalize("NFKD", value or "")
    text = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")
    return text[:60] or "proyek"


def sanitize_display_name(filename: str) -> str:
    name = unicodedata.normalize("NFKC", filename or "")
    name = name.replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if ch.isprintable() and ch not in "\r\n\t")
    name = name.strip().strip(".")
    if not name:
        name = "dokumen"
    if len(name) > 120:
        stem, suffix = os.path.splitext(name)
        name = stem[: 120 - len(suffix)] + suffix
    return name


def content_disposition(name: str, inline: bool = True) -> str:
    name = re.sub(r"[\x00-\x1f\x7f]", "", str(name)) or "dokumen"
    ascii_name = name.encode("ascii", "replace").decode("ascii").replace('"', "").replace("\\", "")
    return f"{'inline' if inline else 'attachment'}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"


def load_optional_module(name: str):
    try:
        return importlib.import_module(name)
    except Exception:  # ImportError, or None in sys.modules, or module raising at import
        LOGGER.debug("Modul %s tidak tersedia", name, exc_info=True)
        return None


def _validate_host(host: str) -> None:
    if host in ("localhost", "ip6-localhost"):
        return
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise SystemExit(f"Host '{host}' bukan alamat loopback. Server lokal hanya mengikat 127.0.0.1/::1.")
    if not address.is_loopback:
        raise SystemExit(f"Host '{host}' bukan alamat loopback. Server lokal hanya mengikat 127.0.0.1/::1.")


# ---------------------------------------------------------------------------
# SQLite schema
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    customer TEXT,
    af_quantity INTEGER,
    af_quantity_unit TEXT,
    po_date TEXT,
    status TEXT NOT NULL DEFAULT 'draft',
    approved_at TEXT,
    approved_snapshot TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    position INTEGER NOT NULL DEFAULT 0,
    code TEXT,
    description TEXT,
    quantity NUMERIC,
    width_mm NUMERIC,
    height_mm NUMERIC,
    thickness_mm NUMERIC,
    leaf_widths_mm TEXT NOT NULL DEFAULT '[]',
    core TEXT,
    substrate TEXT,
    finishing TEXT,
    scope TEXT,
    status TEXT NOT NULL DEFAULT 'confirmed',
    source_file TEXT,
    source_page INTEGER,
    source_extra TEXT NOT NULL DEFAULT '{}',
    source_dimensions TEXT NOT NULL DEFAULT '{}',
    evidence TEXT NOT NULL DEFAULT '{}',
    af_json TEXT NOT NULL DEFAULT '{}',
    quantity_unit TEXT,
    estimator_confirmed_at TEXT,
    historical_unit_price NUMERIC,
    historical_total_price NUMERIC,
    components TEXT NOT NULL DEFAULT '[]',
    fingerprint TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_items_project ON items(project_id, position);
CREATE UNIQUE INDEX IF NOT EXISTS idx_items_candidate_fingerprint
    ON items(project_id, fingerprint) WHERE fingerprint IS NOT NULL;
CREATE TABLE IF NOT EXISTS project_af_profiles (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    document_id TEXT,
    source_file TEXT,
    scope_json TEXT NOT NULL DEFAULT '{}',
    extracted_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    kind TEXT,
    pages INTEGER,
    size INTEGER,
    origin TEXT NOT NULL DEFAULT 'seed',
    extraction_method TEXT,
    extraction_status TEXT,
    extraction_chars INTEGER,
    extraction_warnings TEXT NOT NULL DEFAULT '[]',
    extracted_at TEXT,
    reading_note TEXT,
    reading_reviewed_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_documents_project ON documents(project_id);
CREATE TABLE IF NOT EXISTS drawing_crops (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page INTEGER NOT NULL,
    label TEXT,
    code TEXT,
    bbox TEXT NOT NULL,
    coordinate_space TEXT NOT NULL,
    page_width REAL,
    page_height REAL,
    method TEXT,
    crop_path TEXT,
    crop_width INTEGER,
    crop_height INTEGER,
    crop_scale REAL,
    ocr_text TEXT,
    candidates TEXT NOT NULL DEFAULT '[]',
    observations TEXT NOT NULL DEFAULT '[]',
    patterns TEXT NOT NULL DEFAULT '[]',
    warnings TEXT NOT NULL DEFAULT '[]',
    status TEXT,
    reading_state TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_drawing_crops_document
    ON drawing_crops(document_id, page);
CREATE TABLE IF NOT EXISTS drawing_schedule_runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    method TEXT,
    pages TEXT NOT NULL DEFAULT '[]',
    page_count INTEGER NOT NULL DEFAULT 0,
    panel_count INTEGER NOT NULL DEFAULT 0,
    width_count INTEGER NOT NULL DEFAULT 0,
    level_count INTEGER NOT NULL DEFAULT 0,
    shared_cell_count INTEGER NOT NULL DEFAULT 0,
    unit_total_single INTEGER,
    unit_total_all INTEGER,
    af_quantity INTEGER,
    warnings TEXT NOT NULL DEFAULT '[]',
    meta TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_drawing_schedule_document
    ON drawing_schedule_runs(document_id, created_at);
CREATE TABLE IF NOT EXISTS drawing_observations (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES drawing_schedule_runs(id) ON DELETE CASCADE,
    project_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    page INTEGER NOT NULL,
    code TEXT,
    kind TEXT NOT NULL,
    value_mm NUMERIC,
    unit TEXT,
    level_text TEXT,
    scope TEXT,
    interpretation TEXT,
    method TEXT,
    ocr_conf REAL,
    bbox TEXT NOT NULL DEFAULT '{}',
    bbox_space TEXT,
    crop_path TEXT,
    crop_url TEXT,
    cell TEXT,
    shared_cell INTEGER NOT NULL DEFAULT 0,
    category TEXT,
    is_door INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'needs_review',
    review_required INTEGER NOT NULL DEFAULT 1,
    flags TEXT NOT NULL DEFAULT '[]',
    note TEXT,
    ocr_excerpt TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_drawing_observations_run
    ON drawing_observations(run_id, page);
CREATE INDEX IF NOT EXISTS idx_drawing_observations_document
    ON drawing_observations(document_id, page);
CREATE TABLE IF NOT EXISTS issues (
    id TEXT PRIMARY KEY,
    project_id TEXT REFERENCES projects(id) ON DELETE CASCADE,
    code TEXT,
    title TEXT NOT NULL,
    detail TEXT,
    severity TEXT NOT NULL DEFAULT 'info',
    status TEXT NOT NULL DEFAULT 'open',
    resolution TEXT,
    extra TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_issues_project ON issues(project_id);
CREATE TABLE IF NOT EXISTS project_reviews (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'draft',
    note TEXT,
    snapshot TEXT NOT NULL DEFAULT '{}',
    snapshot_digest TEXT,
    accepted_at TEXT,
    accepted_by TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS review_acknowledgements (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    conflict_id TEXT NOT NULL,
    signature TEXT NOT NULL,
    note TEXT NOT NULL,
    acknowledged_by TEXT,
    acknowledged_at TEXT NOT NULL,
    PRIMARY KEY (project_id, conflict_id)
);
CREATE TABLE IF NOT EXISTS rules (
    id TEXT PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'draft',
    data TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pricelists (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    issuer TEXT,
    ref TEXT,
    status TEXT NOT NULL DEFAULT 'extracted',
    issue_date TEXT,
    valid_from TEXT,
    valid_to TEXT,
    source_file TEXT,
    source_path TEXT,
    page_count INTEGER,
    file_sha256 TEXT NOT NULL,
    raw_sha256 TEXT,
    method TEXT,
    raw_text TEXT NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}',
    reviewed_at TEXT,
    reviewed_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_pricelists_file_sha ON pricelists(file_sha256);
CREATE TABLE IF NOT EXISTS pricelist_entries (
    pricelist_id TEXT NOT NULL REFERENCES pricelists(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    position INTEGER NOT NULL,
    category TEXT NOT NULL,
    section TEXT,
    page INTEGER,
    label TEXT NOT NULL,
    unit TEXT,
    rate NUMERIC,
    rates TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'extracted',
    needs_review INTEGER NOT NULL DEFAULT 0,
    review_note TEXT,
    raw_text TEXT,
    data TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (pricelist_id, id)
);
CREATE INDEX IF NOT EXISTS idx_pricelist_entries_category
    ON pricelist_entries(pricelist_id, category, position);
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT,
    role TEXT NOT NULL CHECK (role IN ('master','admin')),
    password_hash TEXT NOT NULL,
    password_salt TEXT NOT NULL,
    password_params TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_login_at TEXT,
    created_by TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf_token TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    absolute_expires_at TEXT NOT NULL,
    revoked_at TEXT,
    user_agent TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    actor_id TEXT,
    actor_username TEXT,
    action TEXT NOT NULL,
    target_type TEXT,
    target_id TEXT,
    detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(at);
CREATE TABLE IF NOT EXISTS master_references (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    code TEXT NOT NULL,
    label TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    data TEXT NOT NULL DEFAULT '{}',
    version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT,
    UNIQUE(kind, code)
);
CREATE INDEX IF NOT EXISTS idx_master_references_kind
    ON master_references(kind, position, label);
CREATE TABLE IF NOT EXISTS master_rules (
    field TEXT PRIMARY KEY,
    required_flag INTEGER NOT NULL DEFAULT 1 CHECK (required_flag IN (0, 1)),
    version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    updated_by TEXT
);
"""


# ---------------------------------------------------------------------------
# Service layer
# ---------------------------------------------------------------------------

def _pg_schema_cached() -> str:
    return pg_adapter.translate_schema(SCHEMA)


def _pg_schema() -> str:
    """Postgres DDL derived from the canonical SQLite SCHEMA (see pg_adapter)."""
    if pg_adapter is None:  # pragma: no cover - guarded by cloud-mode __init__
        raise RuntimeError("pg_adapter unavailable: cannot build Postgres schema")
    return _pg_schema_cached()


class WorkspaceService:
    def __init__(self, config: Config):
        self.config = config
        self._write_lock = threading.RLock()
        self._login_lock = threading.Lock()
        self._login_attempts = {}
        self._extraction_semaphore = threading.BoundedSemaphore(1)
        self._parser_capacity = threading.BoundedSemaphore(1)
        if config.cloud_mode:
            # Serverless: no writable private filesystem, no chmod dance, and
            # absolutely no fallback to an ephemeral local SQLite file.  A
            # missing/invalid DATABASE_URL must fail closed here.
            if not config.database_url:
                raise RuntimeError(
                    "Cloud mode requires DATABASE_URL (pooled Neon Postgres). "
                    "Refusing to start with an ephemeral SQLite fallback."
                )
            if pg_adapter is None:
                raise RuntimeError("pg_adapter module is unavailable for cloud mode.")
            # Cloud DDL and data backfills are operator jobs, never request work.
            self.seed_status = {"loaded": False, "warnings": []}
            return
        else:
            config.db_path.parent.mkdir(parents=True, exist_ok=True)
            config.uploads_dir.mkdir(parents=True, exist_ok=True)
            # Local workspace contains sessions, customer drawings and commercial data.
            if os.name == "posix":
                for directory in (config.db_path.parent, config.uploads_dir):
                    directory.chmod(0o700)
                if config.db_path.exists():
                    config.db_path.chmod(0o600)
        self._init_schema()
        if not config.cloud_mode and os.name == "posix":
            for suffix in ("", "-wal", "-shm"):
                private_file = Path(str(config.db_path) + suffix)
                if private_file.exists():
                    private_file.chmod(0o600)
        self.seed_status = self._seed()
        try:
            self._backfill_af_profiles()
        except Exception:
            LOGGER.exception("Backfill default AF gagal")

    def _backfill_af_profiles(self) -> None:
        """Apply already-stored AF scopes once after a restart.

        This preserves user values (empty fields only) and closes the gap where
        AF and drawings were uploaded in separate requests before this feature.
        """
        profiles = {
            row["project_id"] for row in self._read(lambda connection: connection.execute(
                "SELECT project_id FROM project_af_profiles"
            ).fetchall())
        }
        documents = self._read(lambda connection: connection.execute(
            "SELECT * FROM documents ORDER BY rowid"
        ).fetchall())
        for document in documents:
            if document["project_id"] in profiles:
                continue
            if self.document_role(document["name"], document["kind"]) != "af":
                continue
            try:
                read = self._capture_af_scope_from_path(document["project_id"], document)
            except Exception as exc:
                LOGGER.debug("Backfill AF %s dilewati: %s", document["name"], exc)
                continue
            if read:
                profiles.add(document["project_id"])
        for project_id in profiles:
            self._reapply_af_profile(project_id)

    # -- connections ------------------------------------------------------
    def _connect(self):
        if self.config.cloud_mode:
            if pg_adapter is None:  # pragma: no cover - guarded in __init__
                raise RuntimeError("pg_adapter unavailable in cloud mode")
            return pg_adapter.PgConnection(self.config.database_url)
        connection = sqlite3.connect(str(self.config.db_path), timeout=15.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def _column_exists(self, connection, table: str, column: str) -> bool:
        if getattr(self.config, "cloud_mode", False):
            row = connection.execute(
                "SELECT 1 FROM information_schema.columns WHERE table_name=? AND column_name=?",
                (table, column),
            ).fetchone()
            return row is not None
        return column in {
            row["name"] for row in connection.execute(f"PRAGMA table_info({table})")
        }

    def _init_schema(self) -> None:
        connection = self._connect()
        try:
            if not self.config.cloud_mode:
                connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(SCHEMA if not self.config.cloud_mode else _pg_schema())
            if not self._column_exists(connection, "issues", "extra"):
                connection.execute(
                    "ALTER TABLE issues ADD COLUMN extra TEXT NOT NULL DEFAULT '{}'"
                )
            for column, definition in ITEM_PROVENANCE_COLUMNS:
                if not self._column_exists(connection, "items", column):
                    connection.execute(f"ALTER TABLE items ADD COLUMN {column} {definition}")
            # Fill only a missing panel series.  AF series wins; an unambiguous
            # legacy finishing name is labelled inferred.  Supported values are
            # never overwritten.
            for row in connection.execute(
                    "SELECT id, panel_series, finishing, description, af_json, source_extra"
                    " FROM items WHERE panel_series IS NULL OR panel_series=''").fetchall():
                try:
                    af = json.loads(row["af_json"] or "{}")
                except (TypeError, ValueError):
                    af = {}
                legacy = {"finishing": row["finishing"], "description": row["description"],
                          "af": af if isinstance(af, dict) else {}}
                resolved = mom_requirements.resolve_series(legacy)
                if not resolved["value"]:
                    continue
                connection.execute(
                    "UPDATE items SET panel_series=?, series_provenance=? WHERE id=?",
                    (resolved["value"], _json_dumps({
                        "source": resolved["source"], "raw": resolved["raw"],
                    }), row["id"]),
                )
            if not self._column_exists(connection, "projects", "af_quantity_unit"):
                connection.execute("ALTER TABLE projects ADD COLUMN af_quantity_unit TEXT")
            if not self._column_exists(connection, "projects", "po_date"):
                connection.execute("ALTER TABLE projects ADD COLUMN po_date TEXT")
            for column, definition in (
                ("extraction_method", "TEXT"),
                ("extraction_status", "TEXT"),
                ("extraction_chars", "INTEGER"),
                ("extraction_warnings", "TEXT NOT NULL DEFAULT '[]'"),
                ("extracted_at", "TEXT"),
                ("reading_note", "TEXT"),
                ("reading_reviewed_at", "TEXT"),
            ):
                if not self._column_exists(connection, "documents", column):
                    connection.execute(f"ALTER TABLE documents ADD COLUMN {column} {definition}")
            references_seeded = connection.execute(
                "SELECT value FROM meta WHERE key='master_references_seeded'"
            ).fetchone() is not None
            if connection.execute(
                "SELECT COUNT(*) AS total FROM master_references"
            ).fetchone()["total"] == 0 and not references_seeded:
                now = utc_now()
                for entry in references.default_references():
                    connection.execute(
                        "INSERT INTO master_references (id,kind,code,label,position,data,"
                        "version,status,created_at,updated_at,updated_by) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (new_id("ref"), entry["kind"], entry["code"], entry["label"],
                         entry["position"], _json_dumps(entry["data"]), 1, "active",
                         now, now, None),
                    )
            elif not references_seeded:
                # Existing databases gain the newer managed kinds as *missing*
                # rows only; a Master deletion is a deliberate empty list and
                # is never resurrected.
                now = utc_now()
                for entry in references.default_references():
                    if entry["kind"] in ("substrate", "core", "frame_type",
                                         "frame_joint"):
                        continue
                    connection.execute(
                        "INSERT OR IGNORE INTO master_references (id,kind,code,label,"
                        "position,data,version,status,created_at,updated_at,updated_by)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (new_id("ref"), entry["kind"], entry["code"], entry["label"],
                         entry["position"], _json_dumps(entry["data"]), 1, "active",
                         now, now, None),
                    )
            now = utc_now()
            connection.execute(
                "INSERT OR IGNORE INTO meta (key, value)"
                " VALUES ('master_references_seeded', ?)",
                (now,),
            )
            for entry in references.default_rules():
                connection.execute(
                    "INSERT OR IGNORE INTO master_rules (field, required_flag, version,"
                    " updated_at, updated_by) VALUES (?, ?, 1, ?, NULL)",
                    (entry["field"], 1 if entry["required"] else 0, utc_now()),
                )
            connection.commit()
        finally:
            connection.close()

    def _read(self, function):
        connection = self._connect()
        try:
            return function(connection)
        finally:
            connection.close()

    def _write(self, function):
        with self._write_lock:
            connection = self._connect()
            try:
                result = function(connection)
                connection.commit()
                return result
            except BaseException:
                connection.rollback()
                raise
            finally:
                connection.close()

    # -- seeding ----------------------------------------------------------
    def _seed(self) -> dict:
        status = {"loaded": False, "seeded_at": None, "error": None, "warnings": [], "projects": 0}

        def existing(connection):
            row = connection.execute("SELECT value FROM meta WHERE key='seeded_at'").fetchone()
            if row:
                return row["value"]
            if not self.config.seed_path.exists():
                return None
            try:
                payload = json.loads(self.config.seed_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ApiError(500, "seed_invalid", f"seed.json tidak dapat dibaca: {exc}") from exc
            if not isinstance(payload, dict):
                raise ApiError(500, "seed_invalid", "seed.json harus berupa objek {projects,rules,issues}.")

            seeded_at = utc_now()
            warnings: list[str] = []
            projects = payload.get("projects") or []
            rules = payload.get("rules") or []
            global_issues = payload.get("issues") or []
            if not isinstance(projects, list) or not isinstance(rules, list) or not isinstance(global_issues, list):
                raise ApiError(500, "seed_invalid", "projects/rules/issues pada seed harus berupa list.")

            for index, raw_project in enumerate(projects):
                if not isinstance(raw_project, dict):
                    warnings.append(f"project #{index + 1} bukan objek, dilewati")
                    continue
                self._seed_project(connection, raw_project, seeded_at, warnings)
            for raw_rule in rules:
                if isinstance(raw_rule, dict):
                    self._seed_rule(connection, raw_rule, seeded_at)
                else:
                    warnings.append("rule bukan objek, dilewati")
            for raw_issue in global_issues:
                if isinstance(raw_issue, dict):
                    self._seed_issue(connection, raw_issue, None, seeded_at, warnings)

            connection.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('seeded_at', ?)", (seeded_at,)
            )
            connection.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('seed_warnings', ?)",
                (_json_dumps(warnings),),
            )
            status.update(
                loaded=True,
                seeded_at=seeded_at,
                warnings=warnings,
                error=None,
                projects=connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0],
            )
            return seeded_at

        try:
            found = self._write(existing)
        except ApiError as exc:
            status["error"] = exc.message
            LOGGER.error("Seed gagal: %s", exc.message)
            return status
        if found and not status["loaded"]:
            status["loaded"] = True
            status["seeded_at"] = found
            try:
                def read_meta(connection):
                    projects = connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
                    row = connection.execute("SELECT value FROM meta WHERE key='seed_warnings'").fetchone()
                    warnings = json.loads(row["value"]) if row else []
                    return projects, warnings
                status["projects"], status["warnings"] = self._read(read_meta)
            except (sqlite3.Error, ValueError):
                pass
        elif not found and not status["loaded"] and not status["error"]:
            status["error"] = f"seed.json tidak ditemukan: {self.config.seed_path}"
        return status

    def _seed_project(self, connection, raw: dict, now: str, warnings: list[str]) -> None:
        project_id = str(raw.get("id") or new_id("prj"))[:100]
        name = str(raw.get("name") or "").strip()
        if not name:
            warnings.append(f"project {project_id} tanpa nama, dilewati")
            return
        try:
            meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
            af_unit = self._clean_quantity_unit(
                raw.get("af_quantity_unit") or meta.get("af_quantity_unit")
            )
            connection.execute(
                "INSERT INTO projects (id, name, customer, af_quantity, af_quantity_unit, status,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'draft', ?, ?)",
                (
                    project_id,
                    name[:200],
                    (str(raw["customer"])[:200] if raw.get("customer") is not None else None),
                    self._seed_integer(raw.get("af_quantity")),
                    af_unit,
                    now,
                    now,
                ),
            )
        except sqlite3.IntegrityError:
            warnings.append(f"project {project_id} duplikat, dilewati")
            return

        for position, raw_item in enumerate(raw.get("items") or []):
            if isinstance(raw_item, dict):
                self._seed_item(connection, raw_item, project_id, position, now, warnings)
        for raw_document in raw.get("documents") or []:
            if isinstance(raw_document, dict):
                self._seed_document(connection, raw_document, project_id, now, warnings)
        for raw_issue in raw.get("issues") or []:
            if isinstance(raw_issue, dict):
                self._seed_issue(connection, raw_issue, project_id, now, warnings)

    def _seed_item(self, connection, raw: dict, project_id: str, position: int, now: str,
                   warnings: list[str]) -> None:
        item_id = str(raw.get("id") or new_id("itm"))[:100]
        if connection.execute("SELECT 1 FROM items WHERE id=?", (item_id,)).fetchone():
            item_id = new_id("itm")
        source = raw.get("source") if isinstance(raw.get("source"), dict) else {}
        historical = raw.get("historical") if isinstance(raw.get("historical"), dict) else {}
        components = raw.get("components") if isinstance(raw.get("components"), list) else []
        clean_components = []
        for index, component in enumerate(components, start=1):
            if not isinstance(component, dict):
                continue
            clean_components.append({
                "name": str(component.get("name") or f"Komponen {index}")[:200],
                "quantity": self._seed_number(component.get("quantity")),
                "unit_price": self._seed_number(component.get("unit_price")),
                "amount": self._seed_number(component.get("amount")),
                "approved": component.get("approved") is True,
            })
        raw_status = self._seed_text(raw.get("status")) or "confirmed"
        raw_normalized = str(raw_status).strip().casefold()
        status = normalize_item_status(raw_status, "confirmed")
        if raw_normalized not in ITEM_STATUSES and raw_normalized not in ITEM_STATUS_ALIASES:
            warnings.append(
                f"item {item_id} status '{raw_status}' tidak dikenal, dipakai 'confirmed'"
            )
        try:
            connection.execute(
                "INSERT INTO items (id, project_id, position, code, description, quantity, width_mm,"
                " height_mm, thickness_mm, leaf_widths_mm, core, substrate, finishing, scope, status,"
                " source_file, source_page, source_extra, source_dimensions, evidence, quantity_unit,"
                " estimator_confirmed_at, historical_unit_price, historical_total_price, components,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?, ?, ?, ?)",
                (
                    item_id,
                    project_id,
                    position,
                    self._seed_text(raw.get("code")),
                    self._seed_text(raw.get("description")),
                    self._seed_number(raw.get("quantity")),
                    self._seed_number(raw.get("width_mm")),
                    self._seed_number(raw.get("height_mm")),
                    self._seed_number(raw.get("thickness_mm")),
                    _json_dumps([
                        number for number in (
                            self._seed_number(value)
                            for value in (raw.get("leaf_widths_mm") or [])
                        ) if number is not None and number > 0
                    ]),
                    self._seed_text(raw.get("core")),
                    self._seed_text(raw.get("substrate")),
                    self._seed_text(raw.get("finishing")),
                    self._seed_text(raw.get("scope")),
                    status,
                    self._seed_text(source.get("file")),
                    self._seed_integer(source.get("page")),
                    _json_dumps(self._source_extra(source)),
                    _json_dumps(self._clean_source_dimensions(raw.get("source_dimensions"))),
                    _json_dumps(self._clean_evidence(raw.get("evidence"))),
                    self._clean_quantity_unit(raw.get("quantity_unit")),
                    None,  # seed rows are imported, never estimator-confirmed
                    self._seed_number(historical.get("unit_price")),
                    self._seed_number(historical.get("total_price")),
                    _json_dumps(clean_components),
                    now,
                ),
            )
        except sqlite3.IntegrityError:
            warnings.append(f"item {item_id} duplikat, dilewati")

    def _seed_document(self, connection, raw: dict, project_id: str, now: str,
                       warnings: list[str]) -> None:
        document_id = str(raw.get("id") or new_id("doc"))[:100]
        path = raw.get("path")
        if not path:
            warnings.append(f"dokumen {document_id} tanpa path, dilewati")
            return
        name = sanitize_display_name(str(raw.get("name") or Path(str(path)).name))
        suffix = Path(str(path)).suffix.lower()
        kind = str(raw.get("kind") or ("pdf" if suffix == ".pdf" else "image" if suffix in IMAGE_SUFFIXES else "other"))
        try:
            connection.execute(
                "INSERT INTO documents (id, project_id, name, path, kind, pages, size, origin, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, NULL, 'seed', ?)",
                (document_id, project_id, name, str(path), kind[:20], self._seed_integer(raw.get("pages")), now),
            )
        except sqlite3.IntegrityError:
            warnings.append(f"dokumen {document_id} duplikat, dilewati")

    def _seed_issue(self, connection, raw: dict, project_id: str | None, now: str,
                    warnings: list[str]) -> None:
        title = str(raw.get("title") or "").strip()
        if not title:
            warnings.append("issue tanpa judul, dilewati")
            return
        issue_id = str(raw.get("id") or new_id("iss"))[:100]
        status = "resolved" if str(raw.get("status") or "").lower() == "resolved" else "open"
        resolution = self._seed_text(raw.get("resolution")) if status == "resolved" else None
        extra = self._issue_extra(raw)
        try:
            connection.execute(
                "INSERT INTO issues (id, project_id, code, title, detail, severity, status,"
                " resolution, extra, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    issue_id,
                    project_id,
                    self._seed_text(raw.get("code")),
                    title[:300],
                    self._seed_text(raw.get("detail")),
                    (self._seed_text(raw.get("severity")) or "info")[:40],
                    status,
                    resolution,
                    _json_dumps(extra),
                    now,
                    now,
                ),
            )
        except sqlite3.IntegrityError:
            warnings.append(f"issue {issue_id} duplikat, dilewati")

    @staticmethod
    def _issue_extra(raw: dict) -> dict:
        return {
            str(key): _json_safe(value)
            for key, value in raw.items()
            if key not in ISSUE_BASE_KEYS
        }

    def _seed_rule(self, connection, raw: dict, now: str) -> None:
        rule_id = str(raw.get("id") or new_id("rule"))[:100]
        key = str(raw.get("key") or rule_id)[:100]
        status = str(raw.get("status") or "draft").strip().casefold()
        if status not in RULE_STATUSES:
            status = "draft"
        data = dict(raw)
        data["id"] = rule_id
        data["key"] = key
        data["status"] = status
        try:
            connection.execute(
                "INSERT INTO rules (id, key, status, data, updated_at) VALUES (?, ?, ?, ?, ?)",
                (rule_id, key, status, _json_dumps(data), now),
            )
        except sqlite3.IntegrityError:
            LOGGER.warning("Rule %s duplikat, dilewati", key)

    @staticmethod
    def _seed_number(value):
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value if _safe_integer(value) else None
        if isinstance(value, float):
            return value if math.isfinite(value) else None
        if isinstance(value, str):
            try:
                parsed = float(value)
            except (ValueError, OverflowError):
                return None
            return parsed if math.isfinite(parsed) else None
        return None

    @staticmethod
    def _seed_integer(value):
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value if _safe_integer(value) else None
        if isinstance(value, float) and math.isfinite(value) and float(value).is_integer():
            return int(value) if _safe_integer(int(value)) else None
        if isinstance(value, str) and value.strip().isdigit():
            try:
                parsed = int(value.strip())
            except (ValueError, OverflowError):
                return None
            return parsed if _safe_integer(parsed) else None
        return None

    @staticmethod
    def _seed_text(value):
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    # -- provenance helpers ------------------------------------------------
    @staticmethod
    def _json_dict(value) -> dict:
        """Best-effort JSON object parse for TEXT columns (never raises)."""
        if isinstance(value, dict):
            return value
        if not value:
            return {}
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    @classmethod
    def _scalar_metadata(cls, mapping, *, limit: int = 1000) -> dict:
        """Keep JSON-safe scalar metadata (source cells, evidence extras).

        Nested structures are dropped rather than flattened or invented; the
        result is bounded so a hostile payload cannot bloat the row.
        """
        clean: dict[str, Any] = {}
        if not isinstance(mapping, dict):
            return clean
        for key, value in mapping.items():
            name = str(key).strip()[:50]
            if not name or value is None:
                continue
            if isinstance(value, bool):
                clean[name] = value
            elif isinstance(value, (int, float)):
                if _is_number(value):
                    clean[name] = value
            elif isinstance(value, str):
                text = value.strip()
                if text:
                    clean[name] = text[:500]
        if len(_json_dumps(clean)) > limit:
            return {}
        return clean

    @classmethod
    def _source_extra(cls, source) -> dict:
        if not isinstance(source, dict):
            return {}
        return cls._scalar_metadata(
            {key: value for key, value in source.items() if key not in ITEM_SOURCE_BASE_KEYS},
            limit=ITEM_SOURCE_EXTRA_LIMIT,
        )

    @classmethod
    def _clean_quantity_unit(cls, value):
        text = cls._seed_text(value)
        return text[:40] if text else None

    @staticmethod
    def _clean_bbox(value):
        """Validate a drawing bbox as ``x0,top,x1,bottom`` page points."""
        if isinstance(value, (list, tuple)) and len(value) == 4:
            parts = list(value)
        else:
            text = str(value or "").strip()
            parts = text.split(",") if text else []
        if len(parts) != 4:
            return None
        try:
            numbers = [float(part) for part in parts]
        except (TypeError, ValueError):
            return None
        if any(not math.isfinite(number) for number in numbers):
            return None
        x0, top, x1, bottom = numbers
        if x1 <= x0 or bottom <= top:
            return None
        return "%.1f,%.1f,%.1f,%.1f" % (x0, top, x1, bottom)

    @classmethod
    def _clean_evidence(cls, value) -> dict:
        if not isinstance(value, dict):
            return {}
        evidence: dict[str, Any] = {}
        file_name = cls._seed_text(value.get("file"))
        if file_name:
            evidence["file"] = file_name[:300]
        page = cls._seed_integer(value.get("page"))
        if page is not None and page > 0:
            evidence["page"] = page
        method = cls._seed_text(value.get("method"))
        if method:
            evidence["method"] = method[:40]
        excerpt = cls._seed_text(value.get("excerpt"))
        if excerpt:
            evidence["excerpt"] = excerpt[:500]
        bbox = cls._clean_bbox(value.get("bbox"))
        if bbox:
            evidence["bbox"] = bbox
        evidence.update(cls._scalar_metadata(
            {key: extra for key, extra in value.items() if key not in ITEM_EVIDENCE_KEYS},
            limit=1000,
        ))
        field_map = cls._scalar_metadata(value.get("fields"), limit=500)
        if field_map:
            evidence["fields"] = field_map
        return evidence

    @classmethod
    def _clean_source_dimensions(cls, value) -> dict:
        """Drawing/schedule dimensions, kept apart from item production values."""
        if not isinstance(value, dict):
            return {}
        dimensions: dict[str, Any] = {}
        for key in ("quantity", "width_mm", "height_mm", "thickness_mm"):
            number = cls._seed_number(value.get(key))
            if number is not None:
                dimensions[key] = number
        leaves = value.get("leaf_widths_mm")
        if isinstance(leaves, list):
            clean_leaves = [
                number for number in (cls._seed_number(leaf) for leaf in leaves)
                if number is not None and number > 0
            ]
            if clean_leaves:
                dimensions["leaf_widths_mm"] = clean_leaves
        source = value.get("source")
        if isinstance(source, dict):
            source_ref: dict[str, Any] = {}
            file_name = cls._seed_text(source.get("file"))
            if file_name:
                source_ref["file"] = file_name[:300]
            page = cls._seed_integer(source.get("page"))
            if page is not None and page > 0:
                source_ref["page"] = page
            kind = cls._seed_text(source.get("kind"))
            if kind:
                source_ref["kind"] = kind[:40]
            bbox = cls._clean_bbox(source.get("bbox"))
            if bbox:
                source_ref["bbox"] = bbox
            source_ref.update(cls._scalar_metadata(
                {key: extra for key, extra in source.items()
                 if key not in ("file", "page", "kind", "bbox")},
                limit=1000,
            ))
            if source_ref:
                dimensions["source"] = source_ref
        note = cls._seed_text(value.get("note"))
        if note:
            dimensions["note"] = note[:500]
        dimensions.update(cls._dimension_metadata(
            {key: extra for key, extra in value.items()
             if key not in SOURCE_DIMENSION_KEYS and key != "source"}
        ))
        return dimensions

    @classmethod
    def _dimension_metadata(cls, mapping, *, limit=DIMENSION_METADATA_BYTES_LIMIT) -> dict:
        """Bounded scalar dimension metadata that never drops the measurement.

        A panel with a long OCR note used to exceed the generic 1000-byte
        budget, which made ``_scalar_metadata`` return ``{}`` and deleted the
        measured width from ``source_dimensions``. Width-bearing keys are now
        written first (strings truncated to fit) and the remaining keys only
        use the budget that is left. Nested OCR candidate lists are dropped,
        never flattened or invented.
        """
        clean = cls._scalar_metadata(mapping, limit=10 ** 9)
        if not clean:
            return {}
        ordered = [key for key in DIMENSION_REQUIRED_KEYS if key in clean]
        ordered.extend(sorted(key for key in clean if key not in ordered))
        kept: dict[str, Any] = {}
        for key in ordered:
            value = clean[key]
            trial = {**kept, key: value}
            if len(_json_dumps(trial)) <= limit:
                kept = trial
                continue
            if not isinstance(value, str):
                continue
            shortened = value
            while shortened and len(_json_dumps({**kept, key: shortened})) > limit:
                shortened = shortened[:-40]
            if shortened:
                kept[key] = shortened
        return kept

    # -- authentication ---------------------------------------------------
    @staticmethod
    def _user_public(row) -> dict:
        return {
            "id": row["id"],
            "username": row["username"],
            "display_name": row["display_name"] or row["username"],
            "role": row["role"],
            "role_label": auth_module.role_label(row["role"]),
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "last_login_at": row["last_login_at"],
        }

    def _audit(self, connection, actor, action: str, target_type: str,
               target_id: str | None, detail: dict | None = None) -> None:
        connection.execute(
            "INSERT INTO audit_log (at,actor_id,actor_username,action,target_type,"
            "target_id,detail) VALUES (?,?,?,?,?,?,?)",
            (utc_now(), (actor or {}).get("id"), (actor or {}).get("username"),
             action, target_type, target_id, _json_dumps(_json_safe(detail or {}))),
        )

    def setup_required(self) -> bool:
        return self._read(lambda connection: connection.execute(
            "SELECT COUNT(*) AS total FROM users"
        ).fetchone()["total"]) == 0

    def _create_session(self, connection, user_id: str, user_agent: str | None):
        token = auth_module.new_token()
        csrf = auth_module.new_token()
        now = utc_now()
        idle, absolute = auth_module.session_expiry()
        connection.execute(
            "INSERT INTO sessions (token_hash,user_id,csrf_token,created_at,last_seen_at,"
            "expires_at,absolute_expires_at,user_agent) VALUES (?,?,?,?,?,?,?,?)",
            (auth_module.token_digest(token), user_id, csrf, now, now, idle, absolute,
             (user_agent or "")[:300]),
        )
        return token, csrf

    def setup_master(self, username: str, password: str, user_agent: str | None = None,
                     allow_cloud: bool = False):
        if getattr(self.config, "cloud_mode", False) and not allow_cloud:
            raise ApiError(
                403, "setup_local_only",
                "Setup Master Admin pertama hanya dapat dilakukan melalui "
                "provision-admin lokal (terminal), bukan HTTP cloud.",
            )
        try:
            username = auth_module.validate_username(username)
            hashed = auth_module.hash_password(password)
        except ValueError as exc:
            raise self._validation(str(exc), "username") from exc
        now = utc_now()
        user_id = new_id("usr")

        def run(connection):
            if connection.execute("SELECT COUNT(*) AS total FROM users").fetchone()["total"]:
                raise ApiError(409, "setup_complete",
                               "Master Admin pertama sudah dibuat; gunakan halaman masuk.")
            connection.execute(
                "INSERT INTO users (id,username,display_name,role,password_hash,password_salt,"
                "password_params,status,created_at,updated_at,created_by) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (user_id, username, username, "master", hashed["password_hash"],
                 hashed["password_salt"], hashed["password_params"], "active", now, now, user_id),
            )
            token, csrf = self._create_session(connection, user_id, user_agent)
            self._audit(connection, {"id": user_id, "username": username},
                        "auth.setup", "user", user_id, {"role": "master"})
            return token, csrf
        token, csrf = self._write(run)
        row = self._read(lambda connection: connection.execute(
            "SELECT * FROM users WHERE id=?", (user_id,)
        ).fetchone())
        return {"user": self._user_public(row), "token": token, "csrf_token": csrf}

    def login(self, username: str, password: str, user_agent: str | None = None,
              remote: str = ""):
        key = ("account", remote[:64], str(username or '')[:64].casefold())
        remote_key = ("remote", remote[:64])
        now_ts = time.monotonic()
        attempts = self._login_attempts
        with self._login_lock:
            for bucket in list(attempts):
                recent = [stamp for stamp in attempts[bucket] if now_ts - stamp < 300]
                if recent:
                    attempts[bucket] = recent
                else:
                    del attempts[bucket]
            if (len(attempts.get(key, [])) >= 5 or
                    len(attempts.get(remote_key, [])) >= 20 or len(attempts) >= 4096):
                raise ApiError(429, "too_many_attempts",
                               "Terlalu banyak percobaan masuk. Coba lagi beberapa menit.",
                               headers={"Retry-After": "300"})
            # Reserve before KDF/DB work so concurrent attempts cannot bypass the budget.
            attempts.setdefault(key, []).append(now_ts)
            attempts.setdefault(remote_key, []).append(now_ts)
        row = self._read(lambda connection: connection.execute(
            "SELECT * FROM users WHERE username=? COLLATE NOCASE", (str(username or ""),)
        ).fetchone())
        valid = bool(row) and row["status"] == "active" and auth_module.verify_password(
            password, row["password_hash"], row["password_salt"], row["password_params"]
        )
        if not valid:
            actor = {"id": row["id"], "username": row["username"]} if row else {
                "id": None, "username": str(username or "")[:64]
            }
            self._write(lambda connection: self._audit(
                connection, actor, "auth.login_failed", "user",
                row["id"] if row else None, {"remote": remote[:64]},
            ))
            raise ApiError(401, "invalid_credentials", "Username atau kata sandi salah.")
        now = utc_now()

        def run(connection):
            token, csrf = self._create_session(connection, row["id"], user_agent)
            connection.execute("UPDATE users SET last_login_at=? WHERE id=?", (now, row["id"]))
            self._audit(connection, {"id": row["id"], "username": row["username"]},
                        "auth.login", "user", row["id"], {"remote": remote[:64]})
            return token, csrf
        token, csrf = self._write(run)
        with self._login_lock:
            attempts.pop(key, None)
            bucket = attempts.get(remote_key)
            if bucket:
                try:
                    bucket.remove(now_ts)
                except ValueError:
                    pass
                if not bucket:
                    attempts.pop(remote_key, None)
        return {"user": self._user_public(row), "token": token, "csrf_token": csrf}

    def resolve_session(self, token: str | None):
        if not token:
            return None
        digest = auth_module.token_digest(token)
        row = self._read(lambda connection: connection.execute(
            "SELECT s.*, u.username, u.display_name, u.role, u.status AS user_status "
            "FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=?",
            (digest,),
        ).fetchone())
        if row is None or row["revoked_at"] or row["user_status"] != "active":
            return None
        now = datetime.now(timezone.utc)
        try:
            expires = datetime.fromisoformat(row["expires_at"])
            absolute = datetime.fromisoformat(row["absolute_expires_at"])
        except ValueError:
            return None
        if now >= expires or now >= absolute:
            return None
        last_seen = datetime.fromisoformat(row["last_seen_at"]) if row["last_seen_at"] else None
        if last_seen is None or (now - last_seen).total_seconds() > 60:
            idle, _ = auth_module.session_expiry(now)
            try:
                self._write(lambda connection: connection.execute(
                    "UPDATE sessions SET last_seen_at=?, expires_at=? WHERE token_hash=?",
                    (now.replace(microsecond=0).isoformat(), idle, digest),
                ))
            except sqlite3.Error:
                LOGGER.debug("Session touch gagal", exc_info=True)
        return {
            "id": row["user_id"], "username": row["username"],
            "display_name": row["display_name"] or row["username"], "role": row["role"],
            "csrf_token": row["csrf_token"], "token_hash": digest,
        }

    def logout(self, token: str | None) -> dict:
        if token:
            digest = auth_module.token_digest(token)
            def run(connection):
                row = connection.execute(
                    "SELECT * FROM sessions WHERE token_hash=?", (digest,)
                ).fetchone()
                connection.execute(
                    "UPDATE sessions SET revoked_at=? WHERE token_hash=?", (utc_now(), digest)
                )
                if row:
                    user = connection.execute(
                        "SELECT username FROM users WHERE id=?", (row["user_id"],)
                    ).fetchone()
                    self._audit(connection, {"id": row["user_id"],
                                             "username": user["username"] if user else None},
                                "auth.logout", "session", digest[:12])
            self._write(run)
        return {"ok": True}

    def list_users(self) -> dict:
        rows = self._read(lambda connection: connection.execute(
            "SELECT * FROM users ORDER BY role='master' DESC, username COLLATE NOCASE"
        ).fetchall())
        return {"users": [self._user_public(row) for row in rows],
                "roles": [{"value": key, "label": auth_module.ROLE_LABELS[key]}
                          for key in auth_module.ROLES]}

    def _validate_new_user(self, payload: dict):
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        try:
            username = auth_module.validate_username(payload.get("username"))
            hashed = auth_module.hash_password(payload.get("password"))
        except ValueError as exc:
            raise self._validation(str(exc), "username") from exc
        role = str(payload.get("role") or "admin").strip().casefold()
        if role not in auth_module.ROLES:
            raise self._validation("Role harus master atau admin.", "role")
        return username, hashed, role

    def create_user(self, payload: dict, actor: dict) -> dict:
        username, hashed, role = self._validate_new_user(payload)
        user_id = new_id("usr")
        now = utc_now()
        display = str(payload.get("display_name") or username).strip()[:120]

        def run(connection):
            if connection.execute(
                "SELECT 1 FROM users WHERE username=? COLLATE NOCASE", (username,)
            ).fetchone():
                raise ApiError(409, "username_taken", "Username sudah dipakai.")
            connection.execute(
                "INSERT INTO users (id,username,display_name,role,password_hash,password_salt,"
                "password_params,status,created_at,updated_at,created_by) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (user_id, username, display, role, hashed["password_hash"],
                 hashed["password_salt"], hashed["password_params"], "active", now, now,
                 actor["id"]),
            )
            self._audit(connection, actor, "user.create", "user", user_id,
                        {"username": username, "role": role})
            return connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        row = self._write(run)
        return {"user": self._user_public(row)}

    def update_user(self, user_id: str, payload: dict, actor: dict) -> dict:
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        changes = {}
        if "display_name" in payload:
            changes["display_name"] = self._text(payload.get("display_name"), "display_name",
                                                 max_length=120)
        if "role" in payload:
            role = str(payload.get("role") or "").strip().casefold()
            if role not in auth_module.ROLES:
                raise self._validation("Role harus master atau admin.", "role")
            changes["role"] = role
        if "status" in payload:
            status = str(payload.get("status") or "").strip().casefold()
            if status not in auth_module.USER_STATUSES:
                raise self._validation("Status harus active atau disabled.", "status")
            changes["status"] = status
        if not changes:
            raise self._validation("Tidak ada perubahan yang dikenali.", "body")
        now = utc_now()

        def run(connection):
            row = connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if row is None:
                raise ApiError(404, "not_found", "Pengguna tidak ditemukan.")
            new_role = changes.get("role", row["role"])
            new_status = changes.get("status", row["status"])
            if row["role"] == "master" and (new_role != "master" or new_status != "active"):
                masters = connection.execute(
                    "SELECT COUNT(*) AS total FROM users WHERE role='master' AND status='active'"
                ).fetchone()["total"]
                if masters <= 1:
                    raise ApiError(409, "last_master",
                                   "Master Admin terakhir tidak dapat dinonaktifkan atau diturunkan.")
            assignments = ", ".join(f"{field}=?" for field in changes)
            connection.execute(
                f"UPDATE users SET {assignments}, updated_at=? WHERE id=?",
                (*changes.values(), now, user_id),
            )
            if new_status != "active" or new_role != row["role"]:
                connection.execute(
                    "UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                    (now, user_id),
                )
            self._audit(connection, actor, "user.update", "user", user_id,
                        {"fields": sorted(changes), "role": new_role, "status": new_status})
            return connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        row = self._write(run)
        return {"user": self._user_public(row)}

    def reset_password(self, user_id: str, payload: dict, actor: dict) -> dict:
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        try:
            hashed = auth_module.hash_password(payload.get("password"))
        except ValueError as exc:
            raise self._validation(str(exc), "password") from exc
        now = utc_now()

        def run(connection):
            row = connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if row is None:
                raise ApiError(404, "not_found", "Pengguna tidak ditemukan.")
            connection.execute(
                "UPDATE users SET password_hash=?, password_salt=?, password_params=?,"
                " updated_at=? WHERE id=?",
                (hashed["password_hash"], hashed["password_salt"],
                 hashed["password_params"], now, user_id),
            )
            connection.execute(
                "UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                (now, user_id),
            )
            self._audit(connection, actor, "user.password_reset", "user", user_id)
            return connection.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        row = self._write(run)
        return {"user": self._user_public(row)}

    def list_audit(self, limit: int = 100) -> dict:
        rows = self._read(lambda connection: connection.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (max(1, min(limit, 500)),)
        ).fetchall())
        return {"audit": [{
            "id": row["id"], "at": row["at"], "actor_id": row["actor_id"],
            "actor_username": row["actor_username"], "action": row["action"],
            "target_type": row["target_type"], "target_id": row["target_id"],
            "detail": _json_dict_or_empty(row["detail"]),
        } for row in rows]}

    # -- master references -------------------------------------------------
    @staticmethod
    def _reference_public(row) -> dict:
        return {
            "id": row["id"], "kind": row["kind"], "code": row["code"],
            "label": row["label"], "position": row["position"],
            "data": _json_dict_or_empty(row["data"]), "version": row["version"],
            "status": row["status"], "created_at": row["created_at"],
            "updated_at": row["updated_at"], "updated_by": row["updated_by"],
        }

    @staticmethod
    def _vocabulary(connection) -> dict:
        """Active Master-managed reference rows grouped by kind.

        Once Master seeding/migration has run (``meta`` marker
        ``master_references_seeded``), every known kind is authoritative:
        a kind with no active rows stays empty instead of falling back to
        ``references.default_vocabulary``.  Before that marker exists (a
        database created by the pre-marker code), kinds with no rows keep
        their built-in defaults so legacy workspaces are unchanged.
        """
        grouped: dict[str, list[dict]] = {}
        for row in connection.execute(
            "SELECT kind, code, label, data FROM master_references"
            " ORDER BY kind, position, label"
        ).fetchall():
            grouped.setdefault(row["kind"], []).append({
                "kind": row["kind"], "code": row["code"], "label": row["label"],
                "data": _json_dict_or_empty(row["data"]),
            })
        vocabulary = references.default_vocabulary()
        for kind, entries in grouped.items():
            vocabulary[kind] = [e for e in entries]  # rows exist: honour them
        # status filter: keep only active rows when the kind has any row at all
        active: dict[str, list[dict]] = {}
        for row in connection.execute(
            "SELECT kind, code, label, data, status FROM master_references"
            " WHERE status='active' ORDER BY kind, position, label"
        ).fetchall():
            active.setdefault(row["kind"], []).append({
                "kind": row["kind"], "code": row["code"], "label": row["label"],
                "data": _json_dict_or_empty(row["data"]),
            })
        for kind in grouped:
            vocabulary[kind] = active.get(kind, [])
        # Post-seed workspaces: a kind whose rows were all deleted by a
        # Master stays empty; never resurrect default_vocabulary for it.
        try:
            marker = connection.execute(
                "SELECT value FROM meta WHERE key='master_references_seeded'"
            ).fetchone()
        except sqlite3.Error:
            marker = None
        if marker is not None:
            for kind in vocabulary:
                if kind not in grouped:
                    vocabulary[kind] = []
        return vocabulary

    @staticmethod
    def _rule_rows(connection) -> list[dict]:
        stored = {
            row["field"]: {
                "field": row["field"],
                "required": bool(row["required_flag"]),
                "configurable": row["field"] in references.CONFIGURABLE_RULE_FIELDS,
                "version": row["version"],
                "updated_at": row["updated_at"],
                "updated_by": row["updated_by"],
            }
            for row in connection.execute("SELECT * FROM master_rules").fetchall()
        }
        rows = []
        for default in references.default_rules():
            field = default["field"]
            rows.append(stored.get(field) or {
                "field": field, "required": default["required"],
                "configurable": default["configurable"], "version": 1,
                "updated_at": None, "updated_by": None,
            })
        return rows

    def _master_policy(self, connection) -> dict:
        """Effective mandatory-rule + vocabulary policy (digestable)."""
        rules = {row["field"]: row["required"] for row in self._rule_rows(connection)}
        vocabulary = self._vocabulary(connection)
        return {"rules": rules, "vocabulary": vocabulary}

    @staticmethod
    def _invalidate_after_master_change(connection, now: str) -> None:
        """A Master rule/reference change never keeps an old acceptance alive.

        Accepted reviews are invalidated (re-acceptance required) and approved
        projects return to draft.  Item values themselves are never rewritten.
        """
        WorkspaceService._invalidate_all_reviews(connection, now)
        connection.execute(
            "UPDATE projects SET status='draft', approved_at=NULL,"
            " approved_snapshot=NULL, updated_at=?"
            " WHERE status='approved' OR approved_at IS NOT NULL",
            (now,),
        )

    @staticmethod
    def _clean_aliases(data: dict) -> dict:
        aliases = data.get("aliases")
        if aliases is None:
            return {}
        if not isinstance(aliases, list) or len(aliases) > 20:
            raise ApiError(400, "validation_error",
                           "data.aliases harus list maksimal 20 item.",
                           details={"field": "data.aliases"})
        clean = []
        for alias in aliases:
            text = str(alias or "").strip()
            if text:
                clean.append(text[:120])
        return {"aliases": clean}

    def _validate_reference_data(self, kind: str, data) -> dict:
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise self._validation("data harus objek.", "data")
        clean = _json_safe(data)
        if not isinstance(clean, dict):
            raise self._validation("data harus objek.", "data")
        if len(_json_dumps(clean)) > 4000:
            raise self._validation("data terlalu besar.", "data")
        aliases = self._clean_aliases(clean)
        if aliases:
            clean["aliases"] = aliases["aliases"]
        elif "aliases" in clean:
            clean["aliases"] = []
        return clean

    def list_master_references(self) -> dict:
        def run(connection):
            rows = connection.execute(
                "SELECT * FROM master_references ORDER BY kind, position, label"
            ).fetchall()
            references_list = [self._reference_public(row) for row in rows]
            vocabulary = self._vocabulary(connection)
            result = {
                "references": references_list,
                "kinds": sorted({entry["kind"] for entry in references_list}),
                "substrates": [entry["code"] for entry in vocabulary["substrate"]],
                "cores": [entry["code"] for entry in vocabulary["core"]],
                "options": mom_requirements.options(vocabulary),
                "rules": self._rule_rows(connection),
            }
            for kind in ("glass", "louver"):
                result[kind] = vocabulary.get(kind) or []
            for kind in ("series", "design", "edging_material", "edging_type"):
                result[kind] = vocabulary.get(kind) or []
            return result
        return self._read(run)

    def create_master_reference(self, payload: dict, actor: dict) -> dict:
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        kind = self._text(payload.get("kind"), "kind", required=True, max_length=40)
        if kind not in references.REFERENCE_KINDS:
            raise self._validation(
                "kind referensi harus salah satu dari: "
                + ", ".join(references.REFERENCE_KINDS) + ".", "kind")
        code = self._text(payload.get("code"), "code", required=True, max_length=120)
        label = self._text(payload.get("label") or code, "label", max_length=200)
        data = self._validate_reference_data(kind, payload.get("data"))
        position = self._number(payload.get("position"), "position", minimum=0, integer=True) or 0
        ref_id = new_id("ref")
        now = utc_now()

        def run(connection):
            if connection.execute(
                "SELECT 1 FROM master_references WHERE kind=? AND code=? COLLATE NOCASE",
                (kind, code),
            ).fetchone():
                raise ApiError(409, "reference_exists", "Referensi dengan kode itu sudah ada.")
            connection.execute(
                "INSERT INTO master_references (id,kind,code,label,position,data,version,"
                "status,created_at,updated_at,updated_by) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (ref_id, kind, code, label, position, _json_dumps(data), 1,
                 "active", now, now, actor["id"]),
            )
            self._invalidate_after_master_change(connection, now)
            self._audit(connection, actor, "master_reference.create", "master_reference",
                        ref_id, {"kind": kind, "code": code})
            return connection.execute(
                "SELECT * FROM master_references WHERE id=?", (ref_id,)
            ).fetchone()
        row = self._write(run)
        return {"reference": self._reference_public(row)}

    def update_master_reference(self, ref_id: str, payload: dict, actor: dict) -> dict:
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        if "code" in payload or "kind" in payload:
            raise self._validation(
                "Kode/jenis referensi tidak dapat diubah; nonaktifkan lalu buat entri baru.",
                "code")
        updates = {}
        if "label" in payload:
            updates["label"] = self._text(payload.get("label"), "label", required=True,
                                          max_length=200)
        if "position" in payload:
            updates["position"] = self._number(payload.get("position"), "position",
                                               minimum=0, integer=True)
        if "status" in payload:
            status = self._text(payload.get("status"), "status", max_length=20)
            if status not in ("active", "inactive"):
                raise self._validation("Status referensi harus active atau inactive.", "status")
            updates["status"] = status
        if "data" in payload:
            updates["data"] = _json_dumps(
                self._validate_reference_data("", payload.get("data")))
        if not updates:
            raise self._validation("Tidak ada perubahan yang dikenali.", "body")

        def run(connection):
            row = connection.execute(
                "SELECT * FROM master_references WHERE id=?", (ref_id,)
            ).fetchone()
            if row is None:
                raise ApiError(404, "not_found", "Referensi tidak ditemukan.")
            now = utc_now()
            assignments = ", ".join(f"{field}=?" for field in updates)
            connection.execute(
                f"UPDATE master_references SET {assignments}, version=version+1,"
                " updated_at=?, updated_by=? WHERE id=?",
                (*updates.values(), now, actor["id"], ref_id),
            )
            self._invalidate_after_master_change(connection, now)
            self._audit(connection, actor, "master_reference.update", "master_reference",
                        ref_id, {"fields": sorted(updates), "version": row["version"] + 1})
            return connection.execute(
                "SELECT * FROM master_references WHERE id=?", (ref_id,)
            ).fetchone()
        row = self._write(run)
        return {"reference": self._reference_public(row)}

    def delete_master_reference(self, ref_id: str, actor: dict) -> dict:
        def run(connection):
            row = connection.execute(
                "SELECT * FROM master_references WHERE id=?", (ref_id,)
            ).fetchone()
            if row is None:
                raise ApiError(404, "not_found", "Referensi tidak ditemukan.")
            now = utc_now()
            connection.execute("DELETE FROM master_references WHERE id=?", (ref_id,))
            self._invalidate_after_master_change(connection, now)
            self._audit(connection, actor, "master_reference.delete", "master_reference",
                        ref_id, {"kind": row["kind"], "code": row["code"]})
            return {"ok": True, "deleted": ref_id}
        return self._write(run)

    # -- master mandatory rules --------------------------------------------
    def list_master_rules(self) -> dict:
        def run(connection):
            return {"rules": self._rule_rows(connection),
                    "fields": self._rule_rows(connection)}
        return self._read(run)

    def _apply_rule_change(self, connection, actor, field: str, required: bool) -> dict:
        if field not in references.CONFIGURABLE_RULE_FIELDS:
            raise self._validation(
                f"Field {field} tidak dapat dikonfigurasi wajib/opsional.",
                field)
        now = utc_now()
        connection.execute(
            "INSERT INTO master_rules (field, required_flag, version, updated_at,"
            " updated_by) VALUES (?, ?, 1, ?, ?)"
            " ON CONFLICT(field) DO UPDATE SET required_flag=excluded.required_flag,"
            " version=master_rules.version+1, updated_at=excluded.updated_at,"
            " updated_by=excluded.updated_by",
            (field, 1 if required else 0, now, actor["id"]),
        )
        self._invalidate_after_master_change(connection, now)
        row = connection.execute(
            "SELECT * FROM master_rules WHERE field=?", (field,)
        ).fetchone()
        result = {
            "field": row["field"], "required": bool(row["required_flag"]),
            "configurable": True, "version": row["version"],
            "updated_at": row["updated_at"], "updated_by": row["updated_by"],
        }
        self._audit(connection, actor, "master_rule.update", "master_rule",
                    field, {"required": result["required"],
                            "version": result["version"]})
        return result

    def update_master_rule(self, field: str, payload: dict, actor: dict) -> dict:
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        if "required" not in payload or not isinstance(payload.get("required"), bool):
            raise self._validation("required harus boolean.", "required")
        def run(connection):
            return self._apply_rule_change(connection, actor, field, payload["required"])
        rule = self._write(run)
        return {"rule": rule}

    def update_master_rules(self, payload: dict, actor: dict) -> dict:
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        changes = payload.get("rules")
        if not isinstance(changes, dict) or not changes:
            raise self._validation("rules harus objek field->required.", "rules")
        # Validate the whole batch before writing anything (atomic).
        parsed: dict[str, bool] = {}
        for field, value in changes.items():
            field = str(field)
            if field not in references.CONFIGURABLE_RULE_FIELDS:
                raise self._validation(
                    f"Field {field} tidak dapat dikonfigurasi wajib/opsional.", field)
            if isinstance(value, dict):
                if not isinstance(value.get("required"), bool):
                    raise self._validation("required harus boolean.", field)
                parsed[field] = value["required"]
            elif isinstance(value, bool):
                parsed[field] = value
            else:
                raise self._validation("required harus boolean.", field)

        def run(connection):
            updated = []
            for field in sorted(parsed):
                updated.append(self._apply_rule_change(
                    connection, actor, field, parsed[field]))
            return {"rules": updated, "fields": self._rule_rows(connection)}
        return self._write(run)

    def master_options(self) -> dict:
        """Options consumed by the item editor and completion forms."""
        return self.list_master_references()

    # -- health / helpers -------------------------------------------------
    def health(self) -> dict:
        pricing = load_optional_module("pricing")
        extraction = load_optional_module("extraction")
        pricelist_module = load_optional_module("pricelist")
        if getattr(self.config, "cloud_mode", False):
            try:
                seeded_at = self._read_seed_time()
            except Exception as exc:
                raise ApiError(503, "database_unavailable", "Database VERA belum dapat dihubungi.") from exc
            return {
                "status": "ok",
                "time": utc_now(),
                "database": "postgres",
                "deploy_mode": "cloud",
                "seed": {
                    "loaded": bool(seeded_at),
                    "seeded_at": seeded_at or self.seed_status.get("seeded_at"),
                    "projects": self.seed_status.get("projects", 0),
                    "error": self.seed_status.get("error"),
                    "warnings": self.seed_status.get("warnings", []),
                },
                "modules": {
                    "pricing": bool(pricing and hasattr(pricing, "calculate_project")),
                    "extraction": False,
                    "pricelist": bool(pricelist_module and hasattr(pricelist_module, "extract_pricelist")),
                    "schedule": False,
                },
                "limits": {
                    "max_body_bytes": self.config.max_body_bytes,
                    "max_upload_file_bytes": 0,
                    "max_upload_files": 0,
                    "max_documents_per_extract": 0,
                    "max_documents_per_project": 0,
                    "extraction_deadline_seconds": self.config.extraction_deadline_seconds,
                    "schedule_analysis_timeout_seconds": self.config.schedule_analysis_timeout_seconds,
                },
            }
        try:
            seeded_at = self._read_seed_time()
        except sqlite3.Error:
            seeded_at = None
        return {
            "status": "ok",
            "time": utc_now(),
            "database": str(self.config.db_path.name),
            "seed": {
                "loaded": bool(self.seed_status.get("loaded")),
                "seeded_at": seeded_at or self.seed_status.get("seeded_at"),
                "projects": self.seed_status.get("projects", 0),
                "error": self.seed_status.get("error"),
                "warnings": self.seed_status.get("warnings", []),
            },
            "modules": {
                "pricing": bool(pricing and hasattr(pricing, "calculate_project")),
                "extraction": bool(extraction and hasattr(extraction, "extract_document")),
                "pricelist": bool(pricelist_module and hasattr(pricelist_module, "extract_pricelist")),
                "schedule": bool(load_optional_module("drawing_schedule")
                                 and hasattr(load_optional_module("drawing_schedule"),
                                             "analyze_document")),
            },
            "limits": {
                "max_body_bytes": self.config.max_body_bytes,
                "max_upload_file_bytes": self.config.max_upload_file_bytes,
                "max_upload_files": self.config.max_upload_files,
                "max_documents_per_extract": self.config.max_documents_per_extract,
                "max_documents_per_project": self.config.max_documents_per_project,
                "extraction_deadline_seconds": self.config.extraction_deadline_seconds,
                "schedule_analysis_timeout_seconds": self.config.schedule_analysis_timeout_seconds,
            },
        }

    def _read_seed_time(self):
        return self._read(
            lambda connection: (connection.execute(
                "SELECT value FROM meta WHERE key='seeded_at'"
            ).fetchone() or {"value": None})["value"]
        )

    # -- loading ----------------------------------------------------------
    def _load_project(self, connection, project_id: str) -> dict:
        row = connection.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Proyek tidak ditemukan.")
        items = [
            self._row_to_item(item_row)
            for item_row in connection.execute(
                "SELECT * FROM items WHERE project_id=? ORDER BY position, rowid", (project_id,)
            )
        ]
        documents = [
            self._document_public(document_row)
            for document_row in connection.execute(
                "SELECT * FROM documents WHERE project_id=? ORDER BY rowid", (project_id,)
            )
        ]
        issues = [
            self._row_to_issue(issue_row)
            for issue_row in connection.execute(
                "SELECT * FROM issues WHERE project_id=? ORDER BY rowid", (project_id,)
            )
        ]
        af_row = connection.execute(
            "SELECT * FROM project_af_profiles WHERE project_id=?", (project_id,)
        ).fetchone()
        af_scope = self._af_scope_public(af_row) if af_row else None
        af_source_quantity = (af_scope or {}).get("quantity")
        af_quantity = row["af_quantity"]
        # The AF document quantity is a source fact; the project value is the
        # estimator's field. Expose both, never overwrite the estimator value.
        af_quantity_matches = None
        if isinstance(af_source_quantity, int) and af_quantity is not None:
            try:
                af_quantity_matches = int(af_quantity) == af_source_quantity
            except (TypeError, ValueError):
                af_quantity_matches = None
        return {
            "id": row["id"],
            "name": row["name"],
            "customer": row["customer"],
            "af_quantity": af_quantity,
            "af_quantity_unit": row["af_quantity_unit"],
            "po_date": row["po_date"],
            "af_source_quantity": af_source_quantity,
            "af_source_quantity_unit": (af_scope or {}).get("quantity_unit"),
            "af_source_quantity_file": (af_scope or {}).get("source_file"),
            "af_quantity_matches_source": af_quantity_matches,
            "af_scope": af_scope,
            "status": row["status"],
            "approved_at": row["approved_at"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "items": items,
            "documents": documents,
            "issues": issues,
        }

    @classmethod
    def _row_to_item(cls, row) -> dict:
        source = {"file": row["source_file"], "page": row["source_page"]}
        source.update(cls._json_dict(row["source_extra"]))
        historical = {
            "unit_price": row["historical_unit_price"],
            "total_price": row["historical_total_price"],
        }
        status = normalize_item_status(row["status"], "confirmed")
        confirmed_at = row["estimator_confirmed_at"]
        has_historical = _is_number(historical["unit_price"]) or _is_number(historical["total_price"])
        return {
            "id": row["id"],
            "code": row["code"],
            "description": row["description"],
            "quantity": row["quantity"],
            "quantity_unit": row["quantity_unit"],
            "width_mm": row["width_mm"],
            "height_mm": row["height_mm"],
            "thickness_mm": row["thickness_mm"],
            "leaf_widths_mm": json.loads(row["leaf_widths_mm"] or "[]"),
            "core": row["core"],
            "substrate": row["substrate"],
            "material_provenance": (
                cls._json_dict(row["material_provenance"])
                if "material_provenance" in row.keys() else {}
            ),
            "frame_type": row["frame_type"] if "frame_type" in row.keys() else None,
            "frame_profile": row["frame_profile"] if "frame_profile" in row.keys() else None,
            "frame_thickness_mm": (
                row["frame_thickness_mm"] if "frame_thickness_mm" in row.keys() else None
            ),
            "frame_wall_mm": row["frame_wall_mm"] if "frame_wall_mm" in row.keys() else None,
            "frame_joint": row["frame_joint"] if "frame_joint" in row.keys() else None,
            "frame_scope": row["frame_scope"] if "frame_scope" in row.keys() else None,
            "mikiri_wall_mm": row["mikiri_wall_mm"] if "mikiri_wall_mm" in row.keys() else None,
            "mikiri_sides": row["mikiri_sides"] if "mikiri_sides" in row.keys() else None,
            "cover_length_mm": row["cover_length_mm"] if "cover_length_mm" in row.keys() else None,
            "cover_sides": row["cover_sides"] if "cover_sides" in row.keys() else None,
            "groove_lines": row["groove_lines"] if "groove_lines" in row.keys() else None,
            "panel_series": row["panel_series"] if "panel_series" in row.keys() else None,
            "series_provenance": (
                cls._json_dict(row["series_provenance"])
                if "series_provenance" in row.keys() else {}
            ),
            "design_type": row["design_type"] if "design_type" in row.keys() else None,
            "glass_specs": (
                json.loads(row["glass_specs"] or "[]")
                if "glass_specs" in row.keys() else []
            ),
            "louver_specs": (
                json.loads(row["louver_specs"] or "[]")
                if "louver_specs" in row.keys() else []
            ),
            "edging_material": (
                row["edging_material"] if "edging_material" in row.keys() else None
            ),
            "edging_type": row["edging_type"] if "edging_type" in row.keys() else None,
            "finishing": row["finishing"],
            "scope": row["scope"],
            "status": status,
            "estimator_confirmed_at": confirmed_at,
            # Imported historical prices are not an estimator decision: the UI
            # must label them as needing review instead of "confirmed".
            "needs_review": bool(status == "confirmed" and has_historical and not confirmed_at),
            "source": source,
            "af": cls._json_dict(row["af_json"]) if "af_json" in row.keys() else {},
            "source_dimensions": cls._json_dict(row["source_dimensions"]),
            "evidence": cls._json_dict(row["evidence"]),
            "historical": historical,
            "components": json.loads(row["components"] or "[]"),
            "fingerprint": row["fingerprint"] if "fingerprint" in row.keys() else None,
        }

    @staticmethod
    def _document_public(row) -> dict:
        warnings = []
        try:
            stored = json.loads(row["extraction_warnings"] or "[]")
            if isinstance(stored, list):
                warnings = [str(item) for item in stored]
        except (KeyError, ValueError, TypeError):
            warnings = []
        return {
            "id": row["id"],
            "name": row["name"],
            "kind": row["kind"],
            "role": WorkspaceService.document_role(
                row["name"], row["kind"] if "kind" in row.keys() else None
            ),
            "pages": row["pages"],
            "size": row["size"],
            "origin": row["origin"],
            "extraction_method": row["extraction_method"] if "extraction_method" in row.keys() else None,
            "extraction_status": row["extraction_status"] if "extraction_status" in row.keys() else None,
            "extraction_chars": row["extraction_chars"] if "extraction_chars" in row.keys() else None,
            "extraction_warnings": warnings,
            "extracted_at": row["extracted_at"] if "extracted_at" in row.keys() else None,
            "reading_note": row["reading_note"] if "reading_note" in row.keys() else None,
            "reading_reviewed_at": row["reading_reviewed_at"] if "reading_reviewed_at" in row.keys() else None,
            "url": f"/api/documents/{row['id']}/file",
        }

    @classmethod
    def _row_to_issue(cls, row) -> dict:
        issue = {
            "id": row["id"],
            "code": row["code"],
            "title": row["title"],
            "detail": row["detail"],
            "severity": row["severity"],
            "status": row["status"],
            "resolution": row["resolution"],
            "updated_at": row["updated_at"],
        }
        try:
            extra = json.loads(row["extra"] or "{}")
        except (KeyError, ValueError):
            extra = {}
        if isinstance(extra, dict):
            for key, value in extra.items():
                issue.setdefault(key, value)
        return issue

    def _load_rules(self, connection) -> list[dict]:
        rules = []
        for row in connection.execute("SELECT * FROM rules ORDER BY rowid"):
            try:
                data = json.loads(row["data"])
            except ValueError:
                data = {}
            data = dict(data) if isinstance(data, dict) else {}
            data.update({"id": row["id"], "key": row["key"], "status": row["status"],
                         "updated_at": row["updated_at"]})
            rules.append(_json_safe(data))
        return rules

    # -- pricing ----------------------------------------------------------
    def _pricing_unavailable(self, reason: str) -> dict:
        return {
            "status": "unavailable",
            "unit_price": None,
            "total_price": None,
            "components": [],
            "blockers": [reason],
        }

    def _calculate_project_pricing(self, project: dict, rules: list[dict], *, connection=None) -> dict:
        module = load_optional_module("pricing")
        items = project.get("items") or []
        quote_items = [
            dict(item) for item in items
            if is_quote_item(item)
        ]

        if module is None or not hasattr(module, "calculate_project"):
            for item in items:
                if not is_quote_item(item):
                    item["pricing"] = self._candidate_pricing()
                else:
                    item["pricing"] = self._pricing_unavailable("Modul pricing tidak tersedia.")
            return self._pricing_unavailable("Modul pricing tidak tersedia.")

        catalog_entries = self._catalog_entries(connection) if connection is not None else self._read(self._catalog_entries)
        for item in items:
            if not is_quote_item(item):
                item["pricing"] = self._candidate_pricing()
                continue
            calculator = getattr(module, "calculate_item", None)
            if calculator is None:
                item["pricing"] = self._pricing_unavailable("calculate_item tidak tersedia.")
                continue
            try:
                if _accepts_keyword(calculator, "catalog_entries"):
                    result = calculator(
                        dict(item), rules, catalog_entries=catalog_entries
                    )
                else:
                    result = calculator(dict(item), rules)
                item["pricing"] = _json_safe(result) if isinstance(result, dict) else self._pricing_unavailable(
                    "Hasil pricing tidak valid."
                )
            except Exception as exc:  # pricing failures must not break the API
                LOGGER.exception("calculate_item gagal")
                item["pricing"] = {
                    "status": "error",
                    "unit_price": None,
                    "total_price": None,
                    "components": [],
                    "blockers": [f"Kesalahan pricing: {exc.__class__.__name__}"],
                }

        try:
            apply_kwargs = (
                {"catalog_entries": catalog_entries}
                if _accepts_keyword(module.calculate_project, "catalog_entries")
                else {}
            )
            result = module.calculate_project(
                {**project, "items": quote_items}, rules, **apply_kwargs
            )
            if not isinstance(result, dict):
                return self._pricing_unavailable("Hasil calculate_project tidak valid.")
            return _json_safe(result)
        except Exception as exc:
            LOGGER.exception("calculate_project gagal")
            return {
                "status": "error",
                "unit_price": None,
                "total_price": None,
                "components": [],
                "blockers": [f"Kesalahan pricing: {exc.__class__.__name__}"],
            }

    @staticmethod
    def _candidate_pricing() -> dict:
        return {
            "status": "candidate",
            "unit_price": None,
            "total_price": None,
            "components": [],
            "blockers": ["Kandidat belum dikonfirmasi; tidak dihitung dalam penawaran."],
        }

    def _project_with_pricing(self, connection, project_id: str) -> tuple[dict, dict]:
        project = self._load_project(connection, project_id)
        rules = self._load_rules(connection)
        pricing = self._calculate_project_pricing(project, rules, connection=connection)
        return project, pricing

    # -- pre-QT reading review --------------------------------------------
    REVIEW_FIELD_LABELS = {
        "code": "Kode",
        "description": "Deskripsi",
        "quantity": "Jumlah",
        "quantity_unit": "Satuan jumlah",
        "width_mm": "Lebar (mm)",
        "height_mm": "Tinggi (mm)",
        "thickness_mm": "Tebal (mm)",
        "leaf_widths_mm": "Lebar daun sumber (mm)",
        "core": "Core",
        "substrate": "Substrat",
        "finishing": "Finishing",
        "scope": "Lingkup",
    }
    REVIEW_CRITICAL_FIELDS = ("code", "quantity", "width_mm", "height_mm")
    # Source leaf geometry is read-only evidence: it stays in the field
    # states/values and source discrepancies, but it is never listed as a
    # fillable missing field and never edited manually anywhere.
    REVIEW_READONLY_FIELDS = frozenset({"leaf_widths_mm"})

    @staticmethod
    def _canonical_code(value) -> str:
        text = str(value or "").strip().upper()
        return re.sub(r"[^A-Z0-9']", "", text)

    @staticmethod
    def _review_value(value):
        if isinstance(value, list):
            return [round(float(item), 3) if _is_number(item) else item for item in value]
        if _is_number(value):
            return float(value)
        return value if value not in ("",) else None

    @classmethod
    def _item_provenance(cls, item: dict) -> str:
        historical = item.get("historical") or {}
        evidence = item.get("evidence") or {}
        if (_is_number(historical.get("unit_price"))
                or _is_number(historical.get("total_price"))):
            return "historical_import"
        if item.get("fingerprint") or evidence.get("method") or evidence.get("excerpt"):
            return "extraction"
        return "manual"

    @classmethod
    def _item_field_states(cls, item: dict) -> dict:
        states = {}
        values = {}
        missing = []
        for field, label in cls.REVIEW_FIELD_LABELS.items():
            value = item.get(field)
            blank = value is None or value == "" or value == []
            states[field] = "missing" if blank else "present"
            values[field] = cls._review_value(value)
            if blank and field not in cls.REVIEW_READONLY_FIELDS:
                missing.append({
                    "field": field,
                    "label": label,
                    "critical": field in cls.REVIEW_CRITICAL_FIELDS,
                    "field_path": f"items/{item['id']}/{field}",
                    "action": f"Isi {label.lower()} dari sumber atau koreksi manual.",
                })
        return {"states": states, "values": values, "missing_fields": missing}

    @staticmethod
    def _conflict_signature(source_value, production_value) -> str:
        encoded = json.dumps(
            {"source": source_value, "production": production_value},
            sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str,
        )
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @classmethod
    def _source_discrepancies(cls, item: dict) -> list[dict]:
        dimensions = item.get("source_dimensions") or {}
        if not isinstance(dimensions, dict):
            return []
        discrepancies = []
        for field, label in cls.REVIEW_FIELD_LABELS.items():
            if field not in dimensions or field in ("code", "description", "scope"):
                continue
            source_value = dimensions.get(field)
            if source_value in (None, "", []):
                continue
            production_value = item.get(field)
            left = cls._review_value(source_value)
            right = cls._review_value(production_value)
            if left != right:
                discrepancies.append({
                    "conflict_id": f"source_vs_production:{item['id']}:{field}",
                    "signature": cls._conflict_signature(left, right),
                    "field": field,
                    "label": label,
                    "source_value": left,
                    "production_value": right,
                    "message": f"{label} pada sumber {left!r} berbeda dengan data produksi {right!r}.",
                    "field_path": f"items/{item['id']}/{field}",
                })
        return discrepancies

    @staticmethod
    def _first_number(*values):
        for value in values:
            if _is_number(value):
                return float(value)
        return None

    @classmethod
    def _catalog_substrate(cls, value) -> str | None:
        text = str(value or "").upper()
        for token in ("PLYWOOD", "BLOCKBOARD", "PARTICLE", "HMR", "HDF", "MDF", "SOLID"):
            if token in text:
                return token
        return None

    @classmethod
    def _catalog_family(cls, item: dict) -> str | None:
        haystack = " ".join(
            str(item.get(field) or "") for field in ("description", "finishing", "substrate", "core")
        ).casefold()
        for family in ("premiere", "signature", "classic", "essential"):
            if family in haystack:
                return family.capitalize()
        return None

    def _catalog_entries(self, connection) -> list[dict]:
        entries = []
        for pricelist in connection.execute("SELECT * FROM pricelists ORDER BY rowid"):
            for row in connection.execute(
                "SELECT * FROM pricelist_entries WHERE pricelist_id=? ORDER BY rowid",
                (pricelist["id"],),
            ):
                data = _json_dict_or_empty(row["data"])
                rates = row["rates"]
                if isinstance(rates, str):
                    try:
                        rates = json.loads(rates)
                    except ValueError:
                        rates = []
                entries.append({
                    "pricelist": {
                        "id": pricelist["id"],
                        "title": pricelist["title"],
                        "status": pricelist["status"],
                        "valid_from": pricelist["valid_from"],
                        "valid_to": pricelist["valid_to"],
                    },
                    "id": row["id"],
                    "category": row["category"],
                    "section": row["section"],
                    "page": row["page"],
                    "label": row["label"],
                    # The printed description carries the construction (e.g.
                    # "Hollow Core Finish Daiken Premiere 00 Design"), which the
                    # core proposal needs to know what the panel rate includes.
                    "description": data.get("description") if isinstance(data.get("description"), str) else None,
                    "unit": row["unit"],
                    "rate": row["rate"],
                    "rates": _json_safe(rates) if isinstance(rates, list) else [],
                    "status": row["status"],
                    "needs_review": bool(row["needs_review"]),
                    "attributes": data.get("attributes") if isinstance(data.get("attributes"), dict) else {},
                })
        return entries

    def _auto_catalog_proposals(self, item: dict, entries: list[dict],
                                project: dict | None = None) -> list[dict]:
        """Deterministic, priced, *unapproved* proposals for one item.

        The matcher lives in ``pricelist`` so the review, the prices preview and
        the QT path all share one rule set.  A failure here must never take the
        review down: the item simply keeps its manual component editor.
        """
        module = load_optional_module("pricelist")
        if module is None or not hasattr(module, "propose_components"):
            return []
        try:
            proposals = module.propose_components(
                dict(item), {"entries": entries}, project=project or {}
            )
        except Exception:  # pragma: no cover - defensive
            LOGGER.exception("propose_components gagal")
            return []
        return _json_safe(proposals) if isinstance(proposals, list) else []

    @classmethod
    def _component_plan(cls, stored, proposals) -> dict:
        """Merge stored components with proposals for display (never persisted)."""
        module = load_optional_module("pricelist")
        stored = [entry for entry in stored if isinstance(entry, dict)] \
            if isinstance(stored, list) else []
        overrides: dict = {}
        counts: dict = {}
        if module is not None and hasattr(module, "merge_components"):
            merged, overrides = module.merge_components(stored, proposals)
            counts = module.proposal_counts(proposals)
        else:
            merged = list(stored)
        proposed = [
            component for component in merged
            if isinstance(component, dict) and component.get("proposed")
        ]
        proposed_total = 0.0
        for component in proposed:
            quantity = component.get("quantity")
            rate = component.get("unit_price")
            if _is_number(quantity) and _is_number(rate):
                proposed_total += float(quantity) * float(rate)
        catalog_blockers = []
        for proposal in proposals or []:
            for detail in proposal.get("blocker_details") or []:
                catalog_blockers.append({
                    "role": proposal.get("role"),
                    "role_label": proposal.get("role_label"),
                    "code": detail.get("code"),
                    "message": detail.get("message"),
                    "field": detail.get("field"),
                })
        manual = [
            component for component in stored
            if not component.get("catalog_id")
        ]
        return {
            "components": _json_safe(merged),
            "counts": counts,
            "stored_count": len(stored),
            "approved_count": sum(
                1 for component in stored if component.get("approved") is True
            ),
            "proposed_count": len(proposed),
            "manual_component_count": len(manual),
            "overrides": _json_safe(overrides),
            "catalog_blockers": catalog_blockers,
            "proposed_total": round(proposed_total, 2) if proposed else None,
            "proposed_total_note": (
                "Total usulan katalog per unit, belum disetujui; bukan harga QT."
                if proposed else None
            ),
        }


    @classmethod
    def _document_reading(cls, document: dict) -> dict:
        warnings = document.get("extraction_warnings") or []
        status = document.get("extraction_status")
        note = document.get("reading_note")
        reviewed_at = document.get("reading_reviewed_at")
        # AF is optional supplementary evidence: an unread AF must not block
        # review acceptance, QT export or approval.  Drawings/other sources
        # keep their blocking reading gate.
        optional_af = cls.document_role(document.get("name"), document.get("kind")) == "af"
        if reviewed_at:
            reading_status = "manually_reviewed"
            task = None
        elif status in ("unreadable", "error"):
            reading_status = "unreadable"
            task = {
                "type": "document_unreadable",
                "severity": "warning" if optional_af else "blocker",
                "title": "AF opsional belum terbaca" if optional_af else "Dokumen belum terbaca",
                "detail": "AF opsional: pembacaan lokal tidak menemukan teks yang dapat dipercaya. "
                          "Item tetap dapat dinilai dari gambar kerja dan input estimator."
                          if optional_af else
                          "Pembacaan lokal tidak menemukan teks yang dapat dipercaya. "
                          "Lampirkan sumber yang lebih jelas atau tandai sudah diperiksa manual dengan catatan.",
                "field_path": f"documents/{document['id']}",
                "document_id": document["id"],
            }
        elif status in ("ok", "partial"):
            reading_status = status
            task = None
        else:
            reading_status = "not_extracted"
            task = {
                "type": "document_not_extracted",
                "severity": "warning" if optional_af else "blocker",
                "title": "AF opsional belum dibaca" if optional_af else "Dokumen belum dibaca oleh ekstraksi lokal",
                "detail": "AF opsional: tidak perlu diunggah atau diekstraksi untuk menerima review. "
                          "Jalankan ekstraksi bila ingin memakai default materialnya."
                          if optional_af else
                          "Jalankan ekstraksi untuk membaca dokumen, atau tandai sudah diperiksa "
                          "manual dengan catatan. Dokumen ini menghalangi penerimaan review.",
                "field_path": f"documents/{document['id']}",
                "document_id": document["id"],
            }
        return {
            "status": reading_status,
            "method": document.get("extraction_method"),
            "chars": document.get("extraction_chars"),
            "warnings": warnings,
            "extracted_at": document.get("extracted_at"),
            "note": note,
            "reviewed_at": reviewed_at,
            "task": task,
        }

    def _review_snapshot(self, connection, project: dict) -> tuple[dict, str]:
        item_fields = (
            "id", "code", "description", "quantity", "quantity_unit", "width_mm",
            "height_mm", "thickness_mm", "leaf_widths_mm", "core", "substrate",
            "finishing", "scope", "status", "source", "source_dimensions",
            "evidence", "historical", "components", "fingerprint",
            # Attached MOM 9 Dec 2026 + Item quotation B10:B15: these final-QT
            # specifications must be inside the accepted snapshot, otherwise a
            # later design/edging/panel-series change would not invalidate it.
            "panel_series", "series_provenance", "design_type", "groove_lines",
            "glass_specs", "louver_specs", "edging_material", "edging_type",
        )
        rules = self._load_rules(connection)
        pricelists = []
        catalog_parts = []
        for row in connection.execute("SELECT * FROM pricelists ORDER BY rowid"):
            pricelists.append({
                "id": row["id"], "status": row["status"],
                "valid_from": row["valid_from"], "valid_to": row["valid_to"],
                "file_sha256": row["file_sha256"],
            })
            for entry in connection.execute(
                "SELECT id, rate, rates, status, needs_review FROM pricelist_entries"
                " WHERE pricelist_id=? ORDER BY id", (row["id"],)
            ):
                catalog_parts.append({
                    "id": entry["id"], "rate": entry["rate"],
                    "rates": _json_safe(entry["rates"]), "status": entry["status"],
                    "needs_review": bool(entry["needs_review"]),
                })
        catalog_digest = hashlib.sha256(
            json.dumps(catalog_parts, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=False, default=str).encode("utf-8")
        ).hexdigest()
        snapshot = {
            "project": {
                "id": project["id"], "name": project["name"],
                "customer": project["customer"], "af_quantity": project["af_quantity"],
                "af_quantity_unit": project["af_quantity_unit"],
            },
            "master_policy": _json_safe(self._master_policy(connection)),
            "documents": [{
                "id": doc["id"], "name": doc["name"], "pages": doc["pages"],
                "extraction_status": doc.get("extraction_status"),
                "reading_note": doc.get("reading_note"),
                "reading_reviewed_at": doc.get("reading_reviewed_at"),
            } for doc in project["documents"]],
            "items": [{
                field: _json_safe(item.get(field)) for field in item_fields
            } for item in project["items"]],
            "rules": _json_safe(rules),
            "pricelists": pricelists,
            "catalog_sha256": catalog_digest,
            "acknowledgements": [{
                "conflict_id": row["conflict_id"], "signature": row["signature"],
                "note": row["note"], "acknowledged_by": row["acknowledged_by"],
                "acknowledged_at": row["acknowledged_at"],
            } for row in connection.execute(
                "SELECT conflict_id, signature, note, acknowledged_by, acknowledged_at"
                " FROM review_acknowledgements WHERE project_id=? ORDER BY conflict_id",
                (project["id"],),
            )],
        }
        encoded = json.dumps(
            snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
        )
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        return snapshot, digest

    def _review_state(self, connection, project_id: str, current_digest: str) -> dict:
        row = connection.execute(
            "SELECT * FROM project_reviews WHERE project_id=?", (project_id,)
        ).fetchone()
        if row is None:
            return {
                "status": "not_started", "accepted": False, "accepted_at": None,
                "accepted_by": None, "note": None, "snapshot_digest": None,
                "updated_at": None, "digest_matches": False,
            }
        digest = row["snapshot_digest"]
        matches = bool(digest and digest == current_digest)
        status = row["status"]
        if status == "accepted" and not matches:
            status = "invalidated"
        accepted = status == "accepted" and matches
        return {
            "status": status,
            "accepted": accepted,
            "accepted_at": row["accepted_at"] if accepted else None,
            "accepted_by": row["accepted_by"] if accepted else None,
            "note": row["note"],
            "snapshot_digest": digest,
            "updated_at": row["updated_at"],
            "digest_matches": matches,
        }

    def _review_acknowledgements(self, connection, project_id: str) -> dict:
        return {
            row["conflict_id"]: {
                "note": row["note"],
                "acknowledged_by": row["acknowledged_by"],
                "acknowledged_at": row["acknowledged_at"],
                "signature": row["signature"],
            }
            for row in connection.execute(
                "SELECT conflict_id, signature, note, acknowledged_by, acknowledged_at"
                " FROM review_acknowledgements WHERE project_id=?",
                (project_id,),
            )
        }

    def _build_review(self, connection, project: dict, pricing: dict) -> dict:
        _snapshot, current_digest = self._review_snapshot(connection, project)
        state = self._review_state(connection, project["id"], current_digest)
        items = project["items"]
        acknowledgements = self._review_acknowledgements(connection, project["id"])

        groups: dict[str, list[dict]] = {}
        for item in items:
            groups.setdefault(self._canonical_code(item.get("code")), []).append(item)
        group_conflicts = []
        for code, group in groups.items():
            signatures = {
                (
                    self._review_value(item.get("quantity")),
                    self._review_value(item.get("width_mm")),
                    self._review_value(item.get("height_mm")),
                    self._review_value(item.get("thickness_mm")),
                    tuple(self._review_value(item.get("leaf_widths_mm")) or []),
                )
                for item in group
            }
            if code and len(group) > 1 and len(signatures) > 1:
                group_conflicts.append({
                    "code": code,
                    "item_ids": [item["id"] for item in group],
                    "values": [
                        {
                            "item_id": item["id"],
                            "quantity": item.get("quantity"),
                            "width_mm": item.get("width_mm"),
                            "height_mm": item.get("height_mm"),
                            "thickness_mm": item.get("thickness_mm"),
                        }
                        for item in group
                    ],
                })

        entries = self._catalog_entries(connection)
        pricing_module = load_optional_module("pricing")
        reviewed_items = []
        blockers = []
        unresolved_tasks = []
        advisory = []
        estimated_subtotal = None
        estimated_items = 0
        for item in items:
            provenance = self._item_provenance(item)
            field_info = self._item_field_states(item)
            discrepancies = []
            for entry in self._source_discrepancies(item):
                acknowledgement = acknowledgements.get(entry["conflict_id"])
                acknowledged = bool(
                    acknowledgement
                    and acknowledgement["signature"] == entry["signature"]
                )
                discrepancies.append({
                    **entry,
                    "acknowledged": acknowledged,
                    "acknowledgement": acknowledgement if acknowledged else None,
                })
            unresolved_discrepancies = [
                entry for entry in discrepancies if not entry["acknowledged"]
            ]
            conflicts = []
            for conflict in group_conflicts:
                if item["id"] in conflict["item_ids"]:
                    conflicts.append({
                        "field": "code",
                        "label": "Kode",
                        "message": "Kode %s muncul dengan data berbeda pada proyek ini; konflik harus diselesaikan."
                                   % conflict["code"],
                        "values": conflict["values"],
                        "field_path": f"items/{item['id']}/code",
                    })
            for missing in field_info["missing_fields"]:
                task = {
                    "type": "missing_field",
                    "severity": "blocker" if missing["critical"] else "warning",
                    "title": f"{missing['label']} belum terbaca",
                    "detail": f"Item {item.get('code') or item['id']}: {missing['action']}",
                    "field_path": missing["field_path"],
                    "item_id": item["id"],
                    "field": missing["field"],
                }
                if missing["critical"]:
                    blockers.append({
                        "code": "missing_field",
                        "message": task["detail"],
                        **task,
                        "label": missing["label"],
                        "field": missing["field"],
                    })
                else:
                    advisory.append(task)
                unresolved_tasks.append(task)
            for conflict in conflicts:
                blocker = {
                    "code": "conflict",
                    "message": conflict["message"],
                    "field_path": conflict["field_path"],
                    "item_id": item["id"],
                    "field": conflict["field"],
                    "label": conflict["label"],
                }
                blockers.append(blocker)
                unresolved_tasks.append({
                    "type": "conflict", "severity": "blocker",
                    "title": "Konflik data", "detail": conflict["message"],
                    "field_path": conflict["field_path"], "item_id": item["id"],
                })
            for discrepancy in unresolved_discrepancies:
                blocker = {
                    "code": "source_conflict",
                    "message": discrepancy["message"]
                               + " Akui konflik dengan catatan atau koreksi nilai produksi.",
                    "field_path": discrepancy["field_path"],
                    "item_id": item["id"],
                    "field": discrepancy["field"],
                    "label": discrepancy["label"],
                    "conflict_id": discrepancy["conflict_id"],
                    "source_value": discrepancy["source_value"],
                    "production_value": discrepancy["production_value"],
                }
                blockers.append(blocker)
                unresolved_tasks.append({
                    "type": "source_conflict", "severity": "blocker",
                    "title": "Konflik sumber", "detail": blocker["message"],
                    "field_path": discrepancy["field_path"], "item_id": item["id"],
                    "conflict_id": discrepancy["conflict_id"],
                })
            reading_status = "conflict" if conflicts or unresolved_discrepancies else (
                "partial" if any(entry["critical"] for entry in field_info["missing_fields"])
                else "complete"
            )
            pricing_review = item.get("pricing") or {
                "status": "unavailable", "unit_price": None, "total_price": None,
                "components": [], "blockers": ["Pricing tidak tersedia."],
            }
            auto_proposals = self._auto_catalog_proposals(
                item, entries,
                project={"id": project.get("id"), "po_date": project.get("po_date")},
            )
            component_plan = self._component_plan(
                item.get("components") or [], auto_proposals
            )
            estimate = None
            diagnostics_module = load_optional_module("diagnostics")
            try:
                if diagnostics_module is not None and hasattr(
                    diagnostics_module, "estimate_item_for_review"
                ):
                    estimate = _json_safe(diagnostics_module.estimate_item_for_review(
                        item, component_plan.get("components") or [], entries,
                        project={"id": project.get("id"), "po_date": project.get("po_date")},
                    ))
                    if isinstance(estimate, dict):
                        estimate["estimated_unit_subtotal_including_unverified"] = \
                            estimate.get("estimated_unit_subtotal")
                        estimate["estimated_total_subtotal_including_unverified"] = \
                            estimate.get("estimated_total_subtotal")
                        estimate["estimated_unit_subtotal"] = \
                            estimate.get("verified_unit_subtotal")
                        estimate["estimated_total_subtotal"] = \
                            estimate.get("verified_total_subtotal")
                elif pricing_module is not None and hasattr(pricing_module, "estimate_item"):
                    estimate = _json_safe(pricing_module.estimate_item(
                        item, component_plan.get("components") or []
                    ))
            except Exception:
                LOGGER.exception("estimate_item gagal untuk item %s", item.get("id"))
                estimate = None
            if isinstance(estimate, dict) and _is_number(estimate.get("estimated_total_subtotal")):
                estimated_subtotal = (estimated_subtotal or 0.0) + float(
                    estimate["estimated_total_subtotal"]
                )
                estimated_items += 1
            reviewed_items.append({
                **item,
                "provenance": provenance,
                "reading": {
                    "status": reading_status,
                    "field_states": field_info["states"],
                    "values": field_info["values"],
                    "missing_fields": field_info["missing_fields"],
                    "conflicts": conflicts,
                    "source_vs_production": discrepancies,
                },
                "pricing_review": {
                    "status": pricing_review.get("status"),
                    "unit_price": pricing_review.get("unit_price"),
                    "total_price": pricing_review.get("total_price"),
                    "components": pricing_review.get("components") or [],
                    "blockers": pricing_review.get("blockers") or [],
                },
                "catalog_proposals": auto_proposals,
                "component_plan": component_plan,
                "estimate": estimate,
            })

        documents = []
        for document in project["documents"]:
            reading = self._document_reading(document)
            documents.append({**document, "reading": reading})
            if reading["task"]:
                unresolved_tasks.append(reading["task"])
                if reading["task"]["severity"] == "blocker":
                    blockers.append({
                        "code": reading["task"]["type"],
                        "message": reading["task"]["detail"],
                        "field_path": reading["task"]["field_path"],
                        "document_id": document["id"],
                        "label": document["name"],
                    })

        if not items:
            blockers.append({
                "code": "no_items",
                "message": "Belum ada item hasil pembacaan pada proyek ini.",
                "field_path": "items",
                "label": "Item",
            })

        critical_missing = sum(
            1 for item in reviewed_items for entry in item["reading"]["missing_fields"]
            if entry["critical"]
        )
        advisory_missing = sum(
            1 for item in reviewed_items for entry in item["reading"]["missing_fields"]
            if not entry["critical"]
        )
        complete_items = sum(1 for item in reviewed_items if item["reading"]["status"] == "complete")
        total_fields = len(reviewed_items) * len(self.REVIEW_FIELD_LABELS)
        present_fields = sum(
            sum(1 for value in item["reading"]["field_states"].values() if value == "present")
            for item in reviewed_items
        )
        quote_items = [item for item in items if is_quote_item(item)]
        priced_items = [
            item for item in quote_items
            if (item.get("pricing") or {}).get("status") == "ok"
            and _is_number((item.get("pricing") or {}).get("total_price"))
        ]
        quote_total = pricing.get("total_price") if _is_number(pricing.get("total_price")) else None
        priced_subtotal = sum(
            float(item["pricing"]["total_price"]) for item in priced_items
        ) if priced_items else None
        historical_total = None
        for item in items:
            historical = item.get("historical") or {}
            value = historical.get("total_price")
            if not _is_number(value):
                unit_price = historical.get("unit_price")
                quantity = item.get("quantity")
                value = unit_price * quantity if _is_number(unit_price) and _is_number(quantity) else None
            if _is_number(value):
                historical_total = (historical_total or 0.0) + float(value)
        total_status = "available" if quote_total is not None else "incomplete"
        if quote_total is not None:
            total_reason = None
        elif not items:
            total_reason = "Proyek belum memiliki item."
        elif not quote_items:
            total_reason = (
                f"Belum ada item terkonfirmasi untuk dihitung; {len(items)} item masih berstatus "
                "kandidat hasil pembacaan. Konfirmasi item pada Data Pintu setelah review bacaan."
            )
        else:
            total_reason = (
                "; ".join(str(blocker) for blocker in (pricing.get("blockers") or [])[:3])
                or "Harga belum lengkap; total penawaran sengaja dikosongkan."
            )
        # Component-first partial totals: every applicable priced component
        # contributes now; unknown roles stay explicitly empty (never zero).
        known_subtotal = estimated_subtotal
        reference_total = None
        unknown_roles: list[str] = []
        by_role: dict[str, dict] = {}
        quantity_missing_items = 0
        validity_warnings: list[str] = []
        estimate_validity = "unconfirmed" if not project.get("po_date") else "valid"
        for reviewed in reviewed_items:
            estimate = reviewed.get("estimate") if isinstance(reviewed.get("estimate"), dict) else {}
            value = estimate.get("reference_total_subtotal")
            if _is_number(value):
                reference_total = (reference_total or 0.0) + float(value)
            if estimate.get("quantity_missing"):
                quantity_missing_items += 1
            if estimate.get("validity_status") == "invalid":
                estimate_validity = "invalid"
            for warning in estimate.get("validity_warnings") or []:
                if warning and warning not in validity_warnings:
                    validity_warnings.append(str(warning))
            for role in estimate.get("unknown_roles") or []:
                if role and role not in unknown_roles:
                    unknown_roles.append(role)
            plan = reviewed.get("component_plan") if isinstance(
                reviewed.get("component_plan"), dict) else {}
            est = reviewed.get("estimate") if isinstance(reviewed.get("estimate"), dict) else None
            for blocker in plan.get("catalog_blockers") or []:
                if not isinstance(blocker, dict):
                    continue
                role = str(blocker.get("role") or "").strip().casefold()
                if not role:
                    continue
                if role not in unknown_roles:
                    unknown_roles.append(role)
                if est is not None:
                    est_unknown = est.setdefault("unknown_roles", [])
                    if role not in est_unknown:
                        est_unknown.append(role)
                    est_rows = est.setdefault("by_role", [])
                    if not any(
                        isinstance(row, dict) and row.get("role") == role
                        for row in est_rows
                    ):
                        est_rows.append({
                            "role": role,
                            "role_label": blocker.get("role_label") or role,
                            "kind": (
                                pricing_module.role_kind(role)
                                if pricing_module is not None and hasattr(pricing_module, "role_kind")
                                else "other"
                            ),
                            "status": "unknown",
                            "unit_price": None,
                            "quantity": None,
                            "amount": None,
                            "included": False,
                            "reference_amount": None,
                            "catalog_id": None,
                            "source": None,
                            "reason": "missing_price",
                            "note": blocker.get("message") or "Rate belum tersedia",
                            "item_id": reviewed.get("id"),
                            "item_code": reviewed.get("code"),
                        })
                    est["coverage"] = "partial"
                if role not in by_role:
                    label = blocker.get("role_label") or (
                        pricing_module.role_label(role)
                        if pricing_module is not None and hasattr(pricing_module, "role_label")
                        else role
                    )
                    by_role[role] = {
                        "role": role,
                        "role_label": label,
                        "kind": (
                            pricing_module.role_kind(role)
                            if pricing_module is not None and hasattr(pricing_module, "role_kind")
                            else "other"
                        ),
                        "status": "unknown",
                        "unit_price": None,
                        "amount": None,
                        "reference_amount": None,
                        "included": False,
                        "items": [reviewed.get("code") or reviewed.get("id")],
                        "notes": [blocker.get("message") or "Rate belum tersedia"],
                    }
            for row in estimate.get("by_role") or []:
                if not isinstance(row, dict):
                    continue
                role = str(row.get("role") or "other")
                aggregate = by_role.get(role)
                if aggregate is None:
                    aggregate = {
                        "role": role,
                        "role_label": row.get("role_label") or role,
                        "kind": row.get("kind") or "other",
                        "status": "unknown",
                        "unit_price": row.get("unit_price"),
                        "amount": None,
                        "reference_amount": None,
                        "included": False,
                        "items": [],
                        "notes": [],
                    }
                    by_role[role] = aggregate
                elif (aggregate.get("unit_price") is not None
                      and row.get("unit_price") is not None
                      and aggregate["unit_price"] != row["unit_price"]):
                    aggregate["unit_price"] = None
                code = reviewed.get("code") or reviewed.get("id")
                if code and code not in aggregate["items"]:
                    aggregate["items"].append(code)
                quantity = reviewed.get("quantity")
                amount = row.get("amount")
                line = amount * quantity if _is_number(amount) and _is_number(quantity) else amount
                if row.get("included"):
                    aggregate["included"] = True
                    aggregate["status"] = "included"
                    aggregate["amount"] = (aggregate["amount"] or 0.0) + (line or 0.0)
                elif row.get("status") == "reference":
                    aggregate["reference_amount"] = (
                        (aggregate["reference_amount"] or 0.0) + (line or 0.0)
                    )
                    if not aggregate["included"]:
                        aggregate["status"] = "reference"
                elif row.get("note") and row["note"] not in aggregate["notes"]:
                    aggregate["notes"].append(row["note"])
            # Roles the printed panel rate already includes (Hollow Core is part
            # of every 9.1/9.2 rate).  Shown once as included, never as a
            # zero-price add-on and never as a missing rate.
            for proposal in reviewed.get("catalog_proposals") or []:
                if not isinstance(proposal, dict):
                    continue
                if str(proposal.get("status") or "").strip().casefold() != "included":
                    continue
                role = str(proposal.get("role") or "other")
                if role in by_role:
                    continue
                by_role[role] = {
                    "role": role,
                    "role_label": proposal.get("role_label") or (
                        pricing_module.role_label(role)
                        if pricing_module is not None and hasattr(pricing_module, "role_label")
                        else role
                    ),
                    "kind": (
                        pricing_module.role_kind(role)
                        if pricing_module is not None and hasattr(pricing_module, "role_kind")
                        else "other"
                    ),
                    "status": "included",
                    "unit_price": None,
                    "amount": None,
                    "reference_amount": None,
                    "included": False,
                    "included_in_panel": True,
                    "reason": "included_in_panel",
                    "items": [reviewed.get("code") or reviewed.get("id")],
                    "notes": [proposal.get("reason") or "Sudah termasuk harga panel."],
                }
        partial_roles = [
            role for role in unknown_roles
            if role in by_role and by_role[role].get("included")
        ]
        unknown_roles = [role for role in unknown_roles if role not in partial_roles]
        for role in partial_roles:
            by_role[role]["status"] = "partial"
            by_role[role]["partial"] = True
            note = "Sebagian item sudah berharga; sebagian lain belum punya rate."
            if note not in by_role[role]["notes"]:
                by_role[role]["notes"].append(note)
        if estimate_validity == "unconfirmed" and not validity_warnings:
            validity_warnings.append(
                "Tanggal PO belum diisi; subtotal diketahui bersifat kondisional."
            )
        coverage = (
            "complete" if (
                known_subtotal is not None and estimated_items == len(reviewed_items)
                and not unknown_roles and not partial_roles and quantity_missing_items == 0
            ) else "partial" if known_subtotal is not None else "none"
        )
        verified_subtotal = known_subtotal if estimate_validity == "valid" else None
        base_entries = [
            entry for entry in by_role.values()
            if entry.get("kind") == "base" and entry.get("included")
        ]
        addon_entries = [
            entry for entry in by_role.values()
            if entry.get("kind") == "addon" and entry.get("included")
        ]
        base_missing = any(
            entry.get("kind") == "base" and entry.get("status") in {"unknown", "partial"}
            for entry in by_role.values()
        )
        addon_missing = any(
            entry.get("kind") == "addon" and entry.get("status") in {"unknown", "partial"}
            for entry in by_role.values()
        )
        base_subtotal = sum(
            (entry.get("amount") or 0.0) for entry in base_entries
        ) if base_entries else (None if base_missing else 0.0)
        addon_subtotal = sum(
            (entry.get("amount") or 0.0) for entry in addon_entries
        ) if addon_entries else (None if addon_missing else 0.0)

        unreadable_documents = sum(
            1 for document in documents if document["reading"]["status"] == "unreadable"
        )
        not_extracted_documents = sum(
            1 for document in documents if document["reading"]["status"] == "not_extracted"
        )
        source_conflicts = [
            entry for item in reviewed_items
            for entry in item["reading"]["source_vs_production"]
        ]
        unresolved_source_conflicts = [
            entry for entry in source_conflicts if not entry["acknowledged"]
        ]
        acknowledged_conflicts = [
            {
                "conflict_id": entry["conflict_id"],
                "item_id": entry["conflict_id"].split(":")[1] if ":" in entry["conflict_id"] else None,
                "field": entry["field"],
                "label": entry["label"],
                "source_value": entry["source_value"],
                "production_value": entry["production_value"],
                "note": (entry["acknowledgement"] or {}).get("note"),
                "acknowledged_by": (entry["acknowledgement"] or {}).get("acknowledged_by"),
                "acknowledged_at": (entry["acknowledgement"] or {}).get("acknowledged_at"),
            }
            for entry in source_conflicts if entry["acknowledged"]
        ]
        policy = self._master_policy(connection)
        mandatory_blockers = mom_requirements.final_qt_blockers(
            project.get("items") or [], policy["rules"], policy["vocabulary"])
        mandatory_decisions = mom_requirements.qt_decisions(mandatory_blockers)
        final_qt = {
            "ready": not mandatory_blockers,
            "blockers": mandatory_blockers,
            "decisions": mandatory_decisions,
            "decision_count": len(mandatory_decisions),
            "summary": mom_requirements.qt_summary(
                project.get("items") or [], mandatory_blockers, policy["rules"]),
            "blocked_items": sorted({
                entry.get("item_id") for entry in mandatory_blockers
                if entry.get("item_id")
            }),
            "policy": {
                "message": "Mandatory hanya untuk QT final; estimasi parsial yang sudah "
                           "diketahui tetap ditampilkan.",
                "field_rules": dict(policy["rules"]),
                "vocabulary": {
                    kind: [entry["code"] for entry in (policy["vocabulary"].get(kind) or [])]
                    for kind in ("substrate", "core", "glass", "louver", "series",
                                 "design", "edging_material", "edging_type")
                },
            },
        }
        completeness = {
            "items": len(items),
            "complete_items": complete_items,
            "partial_items": len(items) - complete_items,
            "critical_missing": critical_missing,
            "advisory_missing": advisory_missing,
            "conflicts": len(group_conflicts) + len(source_conflicts),
            "project_conflicts": len(group_conflicts),
            "source_conflicts": len(source_conflicts),
            "acknowledged_conflicts": len(acknowledged_conflicts),
            "unresolved_conflicts": len(group_conflicts) + len(unresolved_source_conflicts),
            "documents_unreadable": unreadable_documents,
            "documents_not_extracted": not_extracted_documents,
            "present_fields": present_fields,
            "total_fields": total_fields,
            "percent": round(present_fields * 100 / total_fields) if total_fields else None,
        }
        return {
            "project_id": project["id"],
            "generated_at": utc_now(),
            "status": state["status"],
            "accepted": state["accepted"],
            "accepted_at": state["accepted_at"],
            "accepted_by": state["accepted_by"],
            "note": state["note"],
            "snapshot_digest": state["snapshot_digest"],
            "current_digest": current_digest,
            "digest_matches": state["digest_matches"],
            "documents": documents,
            "items": reviewed_items,
            "project_conflicts": group_conflicts,
            "acknowledged_conflicts": acknowledged_conflicts,
            "unresolved_tasks": unresolved_tasks,
            "acceptance_blockers": blockers,
            "acceptance_warnings": advisory,
            "can_accept": not blockers,
            "final_qt": final_qt,
            "completeness": completeness,
            "totals": {
                "status": total_status,
                "quote_total": quote_total,
                "quote_ready": quote_total is not None,
                "priced_subtotal": priced_subtotal,
                "historical_total": historical_total,
                "priced_items": len(priced_items),
                "quote_items": len(quote_items),
                "reason": total_reason,
                "estimated_subtotal": estimated_subtotal,
                "known_subtotal": known_subtotal,
                "verified_subtotal": verified_subtotal,
                "reference_subtotal": reference_total,
                "base_subtotal": base_subtotal,
                "addon_subtotal": addon_subtotal,
                "coverage": coverage,
                "status_label": (
                    "Lengkap" if coverage == "complete"
                    else "Parsial" if coverage == "partial" else "Belum ada"
                ),
                "unknown_roles": unknown_roles,
                "partial_roles": partial_roles,
                "by_role": list(by_role.values()),
                "conditional": estimate_validity == "unconfirmed",
                "validity_status": estimate_validity,
                "validity_warnings": validity_warnings,
                "quantity_missing_items": quantity_missing_items,
                "estimated_items": estimated_items,
                "estimate_note": (
                    "known_subtotal adalah subtotal komponen yang sudah punya harga dan "
                    "lolos validasi katalog. Peran yang belum diketahui tetap kosong "
                    "(bukan 0) dan ditambahkan kemudian; ini bukan quote_total."
                ),
            },
            "disclaimer": "Penerimaan review bukan approval komersial. Approval final tetap memerlukan harga lengkap dan keputusan estimator.",
        }

    def get_review(self, project_id: str) -> dict:
        def run(connection):
            project, pricing = self._project_with_pricing(connection, project_id)
            return {"review": self._build_review(connection, project, pricing)}
        return self._read(run)

    def get_diagnostics(self, project_id: str) -> dict:
        module = load_optional_module("diagnostics")
        if module is None or not hasattr(module, "build_project_diagnostics"):
            raise ApiError(500, "diagnostics_unavailable",
                           "Modul diagnostics tidak tersedia.")

        def run(connection):
            project, pricing = self._project_with_pricing(connection, project_id)
            review = self._build_review(connection, project, pricing)
            entries = self._catalog_entries(connection)
            result = module.build_project_diagnostics(project, review, entries)
            # Diagnostics exposes the same effective final-QT policy as the
            # review gate (never a separate, weaker copy).
            result["final_qt"] = review.get("final_qt") or {}
            result["master_policy"] = review.get("final_qt", {}).get("policy") or {}
            return result
        return self._read(run)

    def catalog_eligibility(self, project_id: str, item_id: str,
                            role: str = "panel") -> dict:
        """Shared catalog eligibility for the picker (never UI-only filtering)."""
        module = load_optional_module("pricelist")
        if module is None or not hasattr(module, "entry_eligibility"):
            raise ApiError(503, "pricelist_unavailable",
                           "Modul katalog tidak tersedia.")
        role = str(role or "panel").strip().lower()
        categories = {
            "panel": "panel", "core": "core_addon", "frame": "waku",
            "mikiri": "mikiri", "cover": "cover", "finish": "finish",
            "grooving": "additional", "glass": "additional",
            "louver": "additional", "edging": "additional",
        }
        if role not in categories:
            raise self._validation("role katalog tidak dikenal.", "role")

        def load(connection):
            project = self._load_project(connection, project_id)
            if not any(entry["id"] == item_id for entry in project["items"]):
                raise ApiError(404, "not_found", "Item tidak ditemukan.",
                               details={"field": "item_id"})
            return project, self._catalog_entries(connection)

        project, entries = self._read(load)
        item = next(entry for entry in project["items"] if entry["id"] == item_id)
        rows = []
        requirements = None
        role_words = {"glass": ("GLASS", "KACA"), "louver": ("LOUVER",),
                      "edging": ("EDGING", "EDGE BAND")}
        for entry in entries:
            if entry.get("category") != categories[role]:
                continue
            if role in role_words:
                text = ((entry.get("label") or "") + " "
                        + (entry.get("description") or "")).upper()
                if not any(word in text for word in role_words[role]):
                    continue
            decision = module.entry_eligibility(item, entry, role)
            requirements = requirements or decision.get("required") or None
            rows.append({
                "id": entry.get("id"),
                "category": entry.get("category"),
                "section": entry.get("section"),
                "label": entry.get("label"),
                "unit": entry.get("unit"),
                "rate": entry.get("rate"),
                "status": entry.get("status"),
                "attributes": entry.get("attributes") or {},
                "eligibility": decision,
            })
        return _json_safe({
            "role": role,
            "project_id": project_id,
            "item_id": item_id,
            "requirements": requirements,
            "entries": rows,
        })

    def set_catalog_component(self, project_id: str, item_id: str,
                              payload: dict) -> dict:
        """Revalidate one picker selection server-side and persist it unapproved."""
        module = load_optional_module("pricelist")
        if module is None or not hasattr(module, "entry_component"):
            raise ApiError(503, "pricelist_unavailable",
                           "Modul katalog tidak tersedia.")
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        entry_id = str(payload.get("entry_id") or "").strip()
        pricelist_id = str(payload.get("pricelist_id") or "").strip()
        if not entry_id:
            raise self._validation("entry_id wajib diisi.", "entry_id")
        role = str(payload.get("role") or "").strip().lower() or None

        def load(connection):
            project = self._load_project(connection, project_id)
            return project, self._catalog_entries(connection)

        project, entries = self._read(load)
        item = next(
            (entry for entry in project["items"] if entry["id"] == item_id), None)
        if item is None:
            raise ApiError(404, "not_found", "Item tidak ditemukan.",
                           details={"field": "item_id"})
        entry = next(
            (row for row in entries
             if row.get("id") == entry_id
             and (not pricelist_id
                  or (row.get("pricelist") or {}).get("id") == pricelist_id)),
            None,
        )
        if entry is None:
            raise ApiError(404, "not_found", "Entri katalog tidak ditemukan.",
                           details={"field": "entry_id"})
        category_role = {
            "panel": "panel", "core_addon": "core", "waku": "frame",
            "mikiri": "mikiri", "cover": "cover", "finish": "finish",
            "additional": "grooving",
        }.get(entry.get("category"), entry.get("category"))
        role = role or category_role
        decision = module.entry_eligibility(item, entry, role)
        if not decision.get("eligible"):
            raise ApiError(
                409, "component_ineligible",
                "Entri katalog tidak memenuhi syarat item: %s"
                % (decision.get("reason") or decision.get("state")),
                details={"entry_id": entry_id, "state": decision.get("state"),
                         "reason": decision.get("reason"),
                         "required": decision.get("required")},
            )
        if payload.get("validate_only") is True:
            return _json_safe({
                "eligible": True,
                "eligibility": decision,
                "entry_id": entry_id,
                "role": role,
            })
        quantity = payload.get("quantity")
        if quantity is None:
            quantity = 1
            if role in ("panel", "core", "finish"):
                quantity = (decision.get("required") or {}).get("leaf_count") or 1
        try:
            component = module.entry_component(entry, quantity=quantity,
                                               rate=payload.get("rate"))
        except Exception as exc:  # PricelistError or bad rate
            code = getattr(exc, "code", "pricelist_invalid_entry")
            raise ApiError(409 if code == "pricelist_unresolved" else 400,
                           code, str(exc)) from exc
        component["approved"] = False
        component["selection_validated_at"] = utc_now()
        component["eligibility_state"] = decision.get("state")

        items = []
        for row in project["items"]:
            if row.get("id") != item_id:
                items.append(row)
                continue
            components = [
                existing for existing in (row.get("components") or [])
                if isinstance(existing, dict)
                and existing.get("role") != role
                and existing.get("catalog_id") != entry_id
            ]
            components.append(component)
            updated = dict(row)
            updated["components"] = components
            items.append(updated)
        result = self.update_project(project_id, {"items": items})
        result["component"] = component
        result["eligibility"] = decision
        return result

    def apply_catalog_proposals(self, project_id: str, item_id: str,
                                payload: dict) -> dict:
        """Adopt automatic catalog proposals as **unapproved** components.

        This is the only write path for proposals: it copies the proposed
        component (rate, quantity, catalog entry, validity and reason) into the
        item, keeps ``approved: false``, and lets the existing PATCH validation
        persist it.  Nothing is approved here and no manual component is
        replaced unless the estimator sends ``replace: true``.
        """
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        roles = payload.get("roles")
        if roles is not None:
            if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
                raise self._validation("roles harus list nama peran katalog.", "roles")
            roles = {role.strip().lower() for role in roles if role.strip()}
        entry_ids = payload.get("entry_ids")
        if entry_ids is not None:
            if not isinstance(entry_ids, list) or not all(
                isinstance(entry_id, str) for entry_id in entry_ids
            ):
                raise self._validation("entry_ids harus list id entri katalog.", "entry_ids")
            entry_ids = set(entry_ids)
        replace = payload.get("replace") is True
        note = self._text(payload.get("note"), "note", max_length=500)

        def load(connection):
            project = self._load_project(connection, project_id)
            if not any(item["id"] == item_id for item in project["items"]):
                raise ApiError(
                    404, "not_found", "Item tidak ditemukan.",
                    details={"field": "item_id"},
                )
            return project, self._catalog_entries(connection)

        project, entries = self._read(load)
        item = next(entry for entry in project["items"] if entry["id"] == item_id)
        proposals = self._auto_catalog_proposals(
            item, entries,
            project={"id": project.get("id"), "po_date": project.get("po_date")},
        )
        existing = [
            component for component in item.get("components") or []
            if isinstance(component, dict)
        ]
        manual = [component for component in existing if not component.get("catalog_id")]
        if manual and not replace:
            raise ApiError(
                409,
                "manual_components_present",
                "Item sudah memiliki %d komponen manual; kirim replace=true untuk "
                "menggantinya dengan usulan katalog." % len(manual),
                details={"manual_components": [
                    component.get("name") for component in manual
                ]},
            )

        selected = []
        for proposal in proposals:
            if proposal.get("status") != "proposed":
                continue
            if roles is not None and proposal.get("role") not in roles:
                continue
            if entry_ids is not None and proposal.get("entry_id") not in entry_ids:
                continue
            selected.append(proposal)
        if not selected:
            raise ApiError(
                409,
                "no_applicable_proposal",
                "Tidak ada usulan katalog berstatus 'proposed' untuk item ini.",
                details={"proposals": [
                    {"role": proposal.get("role"), "status": proposal.get("status")}
                    for proposal in proposals
                ]},
            )

        components = [] if replace else list(existing)
        applied, skipped = [], []
        for proposal in selected:
            component = proposal.get("proposed_component") or {}
            catalog_id = component.get("catalog_id")
            role = proposal.get("role")
            # A fresh proposal for the same role supersedes an older automatic
            # component (MOM changed frame size/core).  A manual or explicitly
            # picked component is kept and reported as an override.
            components = [
                existing_component for existing_component in components
                if not (
                    existing_component.get("role") == role
                    and existing_component.get("catalog_id") != catalog_id
                    and (
                        existing_component.get("origin") == "auto_proposal"
                        or (
                            existing_component.get("source") == "catalog"
                            and existing_component.get("catalog_id")
                            and not existing_component.get("selection_validated_at")
                        )
                    )
                )
            ]
            if any(existing_component.get("catalog_id") == catalog_id
                   for existing_component in components):
                skipped.append({
                    "role": role,
                    "catalog_id": catalog_id,
                    "reason": "Usulan sudah ada pada komponen item.",
                })
                continue
            components.append({
                "name": component.get("name"),
                "quantity": component.get("quantity"),
                "unit_price": component.get("unit_price"),
                "amount": None,
                "approved": False,
                "source": "catalog",
                "origin": "auto_proposal",
                "spec_digest": proposal.get("spec_digest"),
                "role": role,
                "section": proposal.get("section"),
                "unit": proposal.get("unit"),
                "catalog_id": catalog_id,
                "pricelist_id": component.get("pricelist_id"),
                "note": note or proposal.get("reason"),
                "validity": component.get("validity"),
            })
            applied.append({
                "role": proposal.get("role"),
                "catalog_id": catalog_id,
                "entry_id": proposal.get("entry_id"),
                "quantity": component.get("quantity"),
                "unit_price": component.get("unit_price"),
            })
        if not applied:
            raise ApiError(
                409, "already_applied",
                "Semua usulan terpilih sudah ada pada komponen item.",
                details={"skipped": skipped},
            )

        items = [dict(entry) for entry in project["items"]]
        for entry in items:
            if entry["id"] == item_id:
                entry["components"] = components
        result = self.update_project(project_id, {"items": items})
        result["applied"] = applied
        result["skipped"] = skipped
        return result

    # Fields that the completion form may fill.  This mirrors exactly the
    # persisted item schema validated by ``_validate_item``.  The frame,
    # mikiri, cover and groove columns are real item columns and are the
    # fields MOM edits most often, so they must be editable here.
    COMPLETION_ITEM_FIELDS = (
        "width_mm", "height_mm", "thickness_mm",
        "substrate", "core", "finishing", "scope",
        "frame_type", "frame_profile", "frame_thickness_mm", "frame_wall_mm",
        "frame_joint", "frame_scope", "mikiri_wall_mm", "mikiri_sides",
        "cover_length_mm", "cover_sides", "groove_lines",
    )

    def complete_fields(self, project_id: str, payload: dict) -> dict:
        """Fill only blank persisted fields, then recalculate review/diagnostics.

        The estimator's existing values are never overwritten: a non-blank
        field is reported in ``skipped`` with the reason.  Any write goes
        through ``update_project`` so the normal validation, fingerprint
        merge, AF re-apply and review invalidation apply unchanged.
        """
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        entries = payload.get("entries")
        if not isinstance(entries, list) or not entries:
            raise self._validation("entries harus list minimal satu isian.", "entries")
        if len(entries) > 200:
            raise self._validation("entries maksimal 200 isian.", "entries")
        allowed = self.COMPLETION_ITEM_FIELDS + ("po_date",)
        cleaned = []
        for index, entry in enumerate(entries):
            prefix = f"entries[{index}]"
            if not isinstance(entry, dict):
                raise self._validation(f"{prefix} harus objek.", prefix)
            field = entry.get("field")
            if not isinstance(field, str) or field not in allowed:
                raise self._validation(
                    "Field %r tidak dapat diisi lewat completion; pilihan: %s."
                    % (field, ", ".join(allowed)),
                    "field",
                )
            value = entry.get("value")
            if field == "po_date":
                value = self._date(value, "po_date")
                if value is None:
                    raise self._validation("po_date wajib berisi tanggal.", "po_date")
            elif field in ("width_mm", "height_mm", "thickness_mm",
                           "frame_thickness_mm", "frame_wall_mm",
                           "mikiri_wall_mm", "cover_length_mm"):
                value = self._number(value, field)
                if value is None or value <= 0:
                    raise self._validation(f"{field} harus lebih dari nol.", field)
                if field == "thickness_mm" and not references.door_thickness_in_range(value):
                    raise self._validation(
                        f"thickness_mm {value:g} mm di luar rentang katalog "
                        f"T{references.DOOR_THICKNESS_MIN_MM:g}–T{references.DOOR_THICKNESS_MAX_MM:g} mm; "
                        "periksa pemetaan kolom tebal, nilai tidak diubah otomatis.",
                        field,
                    )
            elif field == "groove_lines":
                value = self._number(value, field, minimum=0, integer=True)
                if value is None:
                    raise self._validation(
                        "groove_lines harus bilangan bulat minimal nol.", field)
            else:
                value = self._text(value, field, required=True, max_length=200)
            item_ids = entry.get("item_ids")
            if item_ids is not None:
                if not isinstance(item_ids, list) or not all(
                    isinstance(item_id, str) and item_id.strip() for item_id in item_ids
                ):
                    raise self._validation(
                        f"{prefix}.item_ids harus list id item.", f"{prefix}.item_ids"
                    )
                item_ids = [item_id.strip() for item_id in item_ids]
            cleaned.append({"field": field, "value": value, "item_ids": item_ids})

        project = self._read(lambda connection: self._load_project(connection, project_id))
        items = [dict(entry) for entry in project["items"]]
        by_id = {entry["id"]: entry for entry in items}
        applied, skipped = [], []

        def is_blank(value) -> bool:
            if value is None:
                return True
            if isinstance(value, str) and not value.strip():
                return True
            if isinstance(value, (list, tuple, dict)) and not value:
                return True
            return False

        updates: dict[str, Any] = {}
        items_changed = False
        for entry in cleaned:
            field = entry["field"]
            if field == "po_date":
                updates["po_date"] = entry["value"]
                applied.append({"scope": "project", "field": field,
                                "previous": project.get("po_date"), "value": entry["value"]})
                continue
            targets = entry["item_ids"] if entry["item_ids"] is not None else list(by_id)
            for item_id in targets:
                item = by_id.get(item_id)
                if item is None:
                    skipped.append({"item_id": item_id, "field": field,
                                    "reason": "Item tidak ditemukan pada proyek ini."})
                    continue
                current = item.get(field)
                if not is_blank(current):
                    skipped.append({
                        "item_id": item_id, "field": field, "previous": current,
                        "reason": "Nilai estimator sudah terisi (%s); tidak ditimpa."
                                  % current,
                    })
                    continue
                item[field] = entry["value"]
                items_changed = True
                applied.append({"item_id": item_id, "field": field,
                                "previous": current, "value": entry["value"]})
        if items_changed:
            updates["items"] = items
        if not updates:
            raise ApiError(
                409, "nothing_to_fill",
                "Tidak ada field kosong yang cocok; nilai yang sudah terisi tidak ditimpa.",
                details={"skipped": skipped},
            )
        result = self.update_project(project_id, updates)
        result["applied"] = applied
        result["skipped"] = skipped
        result["diagnostics"] = self.get_diagnostics(project_id)
        return result

    def save_review(self, project_id: str, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        note = self._text(payload.get("note"), "note", max_length=2000)
        now = utc_now()

        def run(connection):
            project, pricing = self._project_with_pricing(connection, project_id)
            snapshot, digest = self._review_snapshot(connection, project)
            connection.execute(
                "INSERT INTO project_reviews (project_id, status, note, snapshot,"
                " snapshot_digest, accepted_at, accepted_by, updated_at)"
                " VALUES (?, 'draft', ?, ?, ?, NULL, NULL, ?)"
                " ON CONFLICT(project_id) DO UPDATE SET status='draft', note=excluded.note,"
                " snapshot=excluded.snapshot, snapshot_digest=excluded.snapshot_digest,"
                " accepted_at=NULL, accepted_by=NULL, updated_at=excluded.updated_at",
                (project_id, note, _json_dumps(snapshot), digest, now),
            )
            return self._build_review(connection, project, pricing)
        review = self._write(run)
        return {"review": review, "saved": True}

    def accept_review(self, project_id: str, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        if payload.get("confirmed") is not True:
            raise ApiError(
                400, "review_confirmation_required",
                "Centang konfirmasi bahwa hasil pembacaan sudah diperiksa.",
                details={"field": "confirmed"},
            )
        note = self._text(payload.get("note"), "note", max_length=2000)
        accepted_by = self._text(payload.get("estimator"), "estimator", max_length=120) or "estimator"
        now = utc_now()

        def run(connection):
            project, pricing = self._project_with_pricing(connection, project_id)
            review = self._build_review(connection, project, pricing)
            if not review["can_accept"]:
                raise ApiError(
                    409, "review_incomplete",
                    "Review Pembacaan belum lengkap; QT belum dapat dibuat.",
                    details={
                        "blockers": review["acceptance_blockers"],
                        "fields": [entry.get("field_path") for entry in review["acceptance_blockers"]],
                        "unresolved_conflicts": [
                            entry for entry in review["acceptance_blockers"]
                            if entry.get("code") in ("conflict", "source_conflict")
                        ],
                        "documents_not_extracted": [
                            entry for entry in review["acceptance_blockers"]
                            if entry.get("code") == "document_not_extracted"
                        ],
                        "review_url": f"#/p/{project_id}/review",
                    },
                )
            snapshot, digest = self._review_snapshot(connection, project)
            connection.execute(
                "INSERT INTO project_reviews (project_id, status, note, snapshot,"
                " snapshot_digest, accepted_at, accepted_by, updated_at)"
                " VALUES (?, 'accepted', ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(project_id) DO UPDATE SET status='accepted', note=excluded.note,"
                " snapshot=excluded.snapshot, snapshot_digest=excluded.snapshot_digest,"
                " accepted_at=excluded.accepted_at, accepted_by=excluded.accepted_by,"
                " updated_at=excluded.updated_at",
                (project_id, note, _json_dumps(snapshot), digest, now, accepted_by, now),
            )
            return self._build_review(connection, project, pricing)
        review = self._write(run)
        return {"review": review, "accepted": True}

    def acknowledge_document(self, project_id: str, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        document_id = self._text(payload.get("document_id"), "document_id", required=True, max_length=100)
        note = self._text(payload.get("note"), "note", required=True, max_length=1000)
        if len(note) < 5:
            raise self._validation("Catatan pemeriksaan minimal 5 karakter.", "note")
        now = utc_now()

        def run(connection):
            self._require_project(connection, project_id)
            row = connection.execute(
                "SELECT id FROM documents WHERE id=? AND project_id=?",
                (document_id, project_id),
            ).fetchone()
            if row is None:
                raise ApiError(404, "not_found", "Dokumen tidak ditemukan pada proyek ini.")
            connection.execute(
                "UPDATE documents SET reading_note=?, reading_reviewed_at=? WHERE id=?",
                (note, now, document_id),
            )
            self._invalidate_review(connection, project_id, now)
            project, pricing = self._project_with_pricing(connection, project_id)
            return self._build_review(connection, project, pricing)
        review = self._write(run)
        return {"review": review, "document_id": document_id}

    def acknowledge_conflict(self, project_id: str, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        conflict_id = self._text(
            payload.get("conflict_id"), "conflict_id", required=True, max_length=200
        )
        note = self._text(payload.get("note"), "note", required=True, max_length=1000)
        if len(note) < 5:
            raise self._validation("Catatan penyelesaian konflik minimal 5 karakter.", "note")
        acknowledged_by = (
            self._text(payload.get("estimator"), "estimator", max_length=120) or "estimator"
        )
        now = utc_now()

        def run(connection):
            project, pricing = self._project_with_pricing(connection, project_id)
            review = self._build_review(connection, project, pricing)
            conflict = next(
                (
                    entry
                    for item in review["items"]
                    for entry in item["reading"]["source_vs_production"]
                    if entry["conflict_id"] == conflict_id
                ),
                None,
            )
            if conflict is None:
                raise ApiError(
                    404, "not_found",
                    "Konflik sumber tidak ditemukan pada review proyek ini.",
                    details={"field": "conflict_id", "conflict_id": conflict_id},
                )
            connection.execute(
                "INSERT INTO review_acknowledgements (project_id, conflict_id, signature,"
                " note, acknowledged_by, acknowledged_at) VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(project_id, conflict_id) DO UPDATE SET"
                " signature=excluded.signature, note=excluded.note,"
                " acknowledged_by=excluded.acknowledged_by,"
                " acknowledged_at=excluded.acknowledged_at",
                (project_id, conflict_id, conflict["signature"], note, acknowledged_by, now),
            )
            self._invalidate_review(connection, project_id, now)
            project, pricing = self._project_with_pricing(connection, project_id)
            return self._build_review(connection, project, pricing)
        review = self._write(run)
        return {"review": review, "conflict_id": conflict_id}

    @staticmethod
    def _invalidate_review(connection, project_id: str, now: str) -> None:
        connection.execute(
            "UPDATE project_reviews SET status='invalidated', accepted_at=NULL,"
            " accepted_by=NULL, updated_at=? WHERE project_id=? AND status='accepted'",
            (now, project_id),
        )

    @staticmethod
    def _invalidate_all_reviews(connection, now: str) -> None:
        connection.execute(
            "UPDATE project_reviews SET status='invalidated', accepted_at=NULL,"
            " accepted_by=NULL, updated_at=? WHERE status='accepted'",
            (now,),
        )

    def get_project(self, project_id: str) -> dict:
        def run(connection):
            project, pricing = self._project_with_pricing(connection, project_id)
            review = self._build_review(connection, project, pricing)
            return {"project": project, "pricing": pricing, "review": review}
        return self._read(run)

    def _cloud_summaries(self, connection) -> dict:
        # Aggregate independently to avoid multiplying counts by document count.
        summaries = {}
        for row in connection.execute("""
            SELECT p.id, p.name, p.customer, p.af_quantity, p.af_quantity_unit,
                   p.po_date, p.status, p.approved_at, p.updated_at,
                   COALESCE(i.total, 0) AS item_count,
                   COALESCE(i.candidates, 0) AS candidate_count,
                   COALESCE(i.quoted, 0) AS confirmed_count,
                   COALESCE(d.total, 0) AS document_count
            FROM projects p
            LEFT JOIN (
                SELECT project_id, COUNT(*) AS total,
                       COUNT(*) FILTER (WHERE LOWER(TRIM(status))='candidate') AS candidates,
                       COUNT(*) FILTER (WHERE LOWER(TRIM(status)) NOT IN ('candidate','rejected')) AS quoted
                FROM items GROUP BY project_id
            ) i ON i.project_id=p.id
            LEFT JOIN (SELECT project_id, COUNT(*) AS total FROM documents GROUP BY project_id) d
              ON d.project_id=p.id
            ORDER BY p.created_at DESC, p.rowid DESC
        """):
            summaries[row['id']] = dict(dict(row), open_issue_count=0, blocking_issue_count=0,
                advisory_issue_count=0, pricing={'status': 'deferred', 'total_price': None, 'blockers': []})
        # Keep the same advisory decoding as the detail endpoint, including legacy JSON.
        global_issues = []
        for issue in connection.execute("SELECT * FROM issues WHERE project_id IS NULL OR status!='resolved' ORDER BY rowid"):
            parsed = self._row_to_issue(issue)
            if issue['project_id'] is None:
                global_issues.append(parsed)
            elif issue['project_id'] in summaries:
                summary = summaries[issue['project_id']]
                summary['open_issue_count'] += 1
                summary['advisory_issue_count' if parsed.get('advisory') else 'blocking_issue_count'] += 1
        return {'projects': list(summaries.values()), 'global_issues': global_issues, 'count': len(summaries)}

    def list_projects(self) -> dict:
        if self.config.cloud_mode:
            return self._read(self._cloud_summaries)
        def run(connection):
            summaries = []
            for row in connection.execute("SELECT id FROM projects ORDER BY rowid"):
                project, pricing = self._project_with_pricing(connection, row["id"])
                items = project["items"]
                summaries.append({
                    "id": project["id"],
                    "name": project["name"],
                    "customer": project["customer"],
                    "af_quantity": project["af_quantity"],
                    "af_quantity_unit": project["af_quantity_unit"],
                    "po_date": project.get("po_date"),
                    "status": project["status"],
                    "approved_at": project["approved_at"],
                    "updated_at": project["updated_at"],
                    "item_count": len(items),
                    "confirmed_count": sum(1 for item in items if is_quote_item(item)),
                    "candidate_count": sum(
                        1 for item in items
                        if normalize_item_status(item["status"], "confirmed") == ITEM_STATUS_CANDIDATE
                    ),
                    "document_count": len(project["documents"]),
                    "open_issue_count": sum(1 for issue in project["issues"] if issue["status"] != "resolved"),
                    "blocking_issue_count": sum(
                        1 for issue in project["issues"]
                        if issue["status"] != "resolved" and not issue.get("advisory")
                    ),
                    "advisory_issue_count": sum(
                        1 for issue in project["issues"]
                        if issue["status"] != "resolved" and issue.get("advisory")
                    ),
                    "pricing": {
                        "status": pricing.get("status"),
                        "total_price": pricing.get("total_price"),
                        "blockers": pricing.get("blockers") or [],
                    },
                })
            global_issues = [
                self._row_to_issue(row)
                for row in connection.execute(
                    "SELECT * FROM issues WHERE project_id IS NULL ORDER BY rowid"
                )
            ]
            return {"projects": summaries, "global_issues": global_issues, "count": len(summaries)}
        return self._read(run)

    # -- validation --------------------------------------------------------
    def _validation(self, message: str, field: str) -> ApiError:
        return ApiError(400, "validation_error", message, details={"field": field})

    def _text(self, value, field: str, *, required: bool = False, max_length: int = 500,
              allow_number: bool = False):
        if value is None:
            if required:
                raise self._validation(f"{field} wajib diisi.", field)
            return None
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise self._validation(f"{field} harus teks.", field)
        text = str(value).strip()
        if not text:
            if required:
                raise self._validation(f"{field} tidak boleh kosong.", field)
            return None
        if len(text) > max_length:
            raise self._validation(f"{field} maksimal {max_length} karakter.", field)
        return text

    def _date(self, value, field: str):
        if value is None:
            return None
        if not isinstance(value, str):
            raise self._validation(f"{field} harus tanggal YYYY-MM-DD atau null.", field)
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d")
        except ValueError:
            raise self._validation(f"{field} harus tanggal YYYY-MM-DD.", field)
        return parsed.date().isoformat()

    def _number(self, value, field: str, *, minimum: float | None = None,
                allow_none: bool = True, integer: bool = False, maximum: float = 1e12):
        if value is None:
            if allow_none:
                return None
            raise self._validation(f"{field} wajib berupa angka.", field)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise self._validation(f"{field} harus angka atau null.", field)
        if isinstance(value, int):
            if not _safe_integer(value):
                raise self._validation(f"{field} terlalu besar.", field)
        elif not math.isfinite(value):
            raise self._validation(f"{field} harus angka terbatas.", field)
        if integer:
            if isinstance(value, float):
                if not value.is_integer():
                    raise self._validation(f"{field} harus bilangan bulat.", field)
            value = int(value)
        if minimum is not None and value < minimum:
            raise self._validation(f"{field} minimal {minimum}.", field)
        if value > maximum:
            raise self._validation(f"{field} terlalu besar.", field)
        return value

    def _validate_item(self, raw, index: int, used_ids: set[str],
                       candidate_fingerprints: set[str], policy=None) -> dict:
        field_prefix = f"items[{index}]"
        if not isinstance(raw, dict):
            raise self._validation(f"{field_prefix} harus objek.", field_prefix)
        item_id = raw.get("id")
        if item_id is None or (isinstance(item_id, str) and not item_id.strip()):
            item_id = new_id("itm")
        if not isinstance(item_id, str) or len(item_id) > 100 or any(ch in item_id for ch in "\r\n/\\\x00"):
            raise self._validation(f"{field_prefix}.id tidak valid.", f"{field_prefix}.id")
        item_id = item_id.strip()
        if item_id in used_ids:
            raise self._validation(f"id item duplikat: {item_id}", f"{field_prefix}.id")
        used_ids.add(item_id)

        raw_status = self._text(raw.get("status"), f"{field_prefix}.status", max_length=40)
        if raw_status is None:
            status = "confirmed"
        else:
            status = normalize_item_status(raw_status)
            if status is None:
                raise self._validation(
                    f"{field_prefix}.status harus salah satu dari: "
                    f"{', '.join(sorted(ITEM_STATUSES))}.",
                    f"{field_prefix}.status",
                )
        quantity = self._number(raw.get("quantity"), f"{field_prefix}.quantity", minimum=0)
        width = self._number(raw.get("width_mm"), f"{field_prefix}.width_mm")
        height = self._number(raw.get("height_mm"), f"{field_prefix}.height_mm")
        thickness = self._number(raw.get("thickness_mm"), f"{field_prefix}.thickness_mm")
        for label, value in (("width_mm", width), ("height_mm", height), ("thickness_mm", thickness)):
            if value is not None and value <= 0:
                raise self._validation(f"{field_prefix}.{label} harus lebih dari nol.", f"{field_prefix}.{label}")
        if thickness is not None and not references.door_thickness_in_range(thickness):
            raise self._validation(
                f"{field_prefix}.thickness_mm {thickness:g} mm di luar rentang katalog "
                f"T{references.DOOR_THICKNESS_MIN_MM:g}–T{references.DOOR_THICKNESS_MAX_MM:g} mm. "
                "Periksa apakah kolom tebal tertukar dengan lebar; nilai tidak diubah otomatis.",
                f"{field_prefix}.thickness_mm",
            )

        leaf_widths = raw.get("leaf_widths_mm")
        if leaf_widths is None:
            leaf_widths = []
        if not isinstance(leaf_widths, list):
            raise self._validation(f"{field_prefix}.leaf_widths_mm harus list.", f"{field_prefix}.leaf_widths_mm")
        if len(leaf_widths) > 20:
            raise self._validation(f"{field_prefix}.leaf_widths_mm maksimal 20 nilai.", f"{field_prefix}.leaf_widths_mm")
        clean_widths = []
        for leaf_index, value in enumerate(leaf_widths):
            number = self._number(value, f"{field_prefix}.leaf_widths_mm[{leaf_index}]", minimum=0.1)
            clean_widths.append(number)

        source = raw.get("source")
        if source is not None and not isinstance(source, dict):
            raise self._validation(f"{field_prefix}.source harus objek.", f"{field_prefix}.source")
        source = source or {}
        source_file = self._text(source.get("file"), f"{field_prefix}.source.file", max_length=300)
        source_page = self._number(
            source.get("page"), f"{field_prefix}.source.page", minimum=1, integer=True
        )
        raw_source_extra = {
            key: value for key, value in source.items() if key not in ITEM_SOURCE_BASE_KEYS
        }
        if len(_json_dumps(raw_source_extra)) > ITEM_SOURCE_EXTRA_LIMIT:
            raise self._validation(
                f"{field_prefix}.source metadata tambahan terlalu besar.", f"{field_prefix}.source"
            )
        source_extra = self._source_extra(source)

        quantity_unit = self._text(
            raw.get("quantity_unit"), f"{field_prefix}.quantity_unit", max_length=40
        )

        evidence_raw = raw.get("evidence")
        if evidence_raw is not None and not isinstance(evidence_raw, dict):
            raise self._validation(
                f"{field_prefix}.evidence harus objek.", f"{field_prefix}.evidence"
            )
        evidence = self._clean_evidence(evidence_raw)

        dimensions_raw = raw.get("source_dimensions")
        if dimensions_raw is not None and not isinstance(dimensions_raw, dict):
            raise self._validation(
                f"{field_prefix}.source_dimensions harus objek.",
                f"{field_prefix}.source_dimensions",
            )
        source_dimensions = self._clean_source_dimensions(dimensions_raw)
        for key in ("quantity", "width_mm", "height_mm", "thickness_mm"):
            value = source_dimensions.get(key)
            if value is not None and value < 0:
                raise self._validation(
                    f"{field_prefix}.source_dimensions.{key} tidak boleh negatif.",
                    f"{field_prefix}.source_dimensions.{key}",
                )

        historical = raw.get("historical")
        if historical is not None and not isinstance(historical, dict):
            raise self._validation(f"{field_prefix}.historical harus objek.", f"{field_prefix}.historical")
        historical = historical or {}
        historical_unit = self._number(
            historical.get("unit_price"), f"{field_prefix}.historical.unit_price", minimum=0
        )
        historical_total = self._number(
            historical.get("total_price"), f"{field_prefix}.historical.total_price", minimum=0
        )

        components_raw = raw.get("components")
        if components_raw is None:
            components_raw = []
        if not isinstance(components_raw, list):
            raise self._validation(f"{field_prefix}.components harus list.", f"{field_prefix}.components")
        if len(components_raw) > 50:
            raise self._validation(f"{field_prefix}.components maksimal 50.", f"{field_prefix}.components")
        components = []
        for component_index, component in enumerate(components_raw):
            component_field = f"{field_prefix}.components[{component_index}]"
            if not isinstance(component, dict):
                raise self._validation(f"{component_field} harus objek.", component_field)
            approved = component.get("approved")
            if approved is None:
                approved = False
            if not isinstance(approved, bool):
                raise self._validation(f"{component_field}.approved harus boolean.", f"{component_field}.approved")
            clean_component = {
                "name": self._text(component.get("name"), f"{component_field}.name", required=True, max_length=200),
                "quantity": self._number(component.get("quantity"), f"{component_field}.quantity", minimum=0),
                "unit_price": self._number(component.get("unit_price"), f"{component_field}.unit_price", minimum=0),
                "amount": self._number(component.get("amount"), f"{component_field}.amount", minimum=0),
                "approved": approved,
            }
            # Catalog provenance must survive a PATCH so the review page can
            # show where a component came from and which validity applied.
            for key in ("catalog_id", "pricelist_id", "unit", "note", "source",
                        "validity", "role", "section", "origin",
                        "selection_validated_at", "eligibility_state",
                        "spec_digest"):
                if key not in component:
                    continue
                value = _json_safe(component.get(key))
                if value is None:
                    continue
                if len(_json_dumps(value)) > 2000:
                    raise self._validation(
                        f"{component_field}.{key} terlalu besar.",
                        f"{component_field}.{key}",
                    )
                clean_component[key] = value
            components.append(clean_component)

        core_text = self._text(raw.get("core"), f"{field_prefix}.core", max_length=200)
        substrate_text = self._text(
            raw.get("substrate"), f"{field_prefix}.substrate", max_length=200
        )
        material_provenance = references.normalize_materials(core_text, substrate_text)
        if isinstance(policy, dict):
            vocabulary = policy.get("vocabulary") if isinstance(policy.get("vocabulary"), dict) else None
        else:
            vocabulary = None
        if vocabulary is not None and "core" in vocabulary:
            core_source = (core_text or "").strip()
            if core_source:
                managed_core = references.normalize_core_managed(
                    core_source, vocabulary.get("core"))
                material_provenance["core"] = {
                    **material_provenance.get("core", {}),
                    "normalized": managed_core["normalized"],
                    "managed": True,
                }
        if vocabulary is not None and "substrate" in vocabulary:
            substrate_source = (substrate_text or "").strip()
            if substrate_source:
                managed_substrate = references.normalize_substrate_managed(
                    substrate_source, vocabulary.get("substrate"))
                material_provenance["substrate"] = {
                    **material_provenance.get("substrate", {}),
                    "normalized": managed_substrate["normalized"],
                    "managed": True,
                }
        core_value = material_provenance["core"]["normalized"] or core_text
        substrate_value = material_provenance["substrate"]["normalized"] or substrate_text

        frame_types = {"waku": "waku", "adumanis": "adumanis", "adu manis": "adumanis",
                       "tanpa_kusen": "tanpa_kusen", "tanpa kusen": "tanpa_kusen"}
        frame_type = self._text(raw.get("frame_type"), f"{field_prefix}.frame_type",
                                max_length=40)
        if frame_type is not None:
            frame_type = frame_types.get(frame_type.strip().casefold())
            if frame_type is None:
                raise self._validation(
                    "frame_type harus waku, adumanis atau tanpa_kusen.",
                    f"{field_prefix}.frame_type",
                )
        frame_scope = self._text(raw.get("frame_scope"), f"{field_prefix}.frame_scope",
                                 max_length=20)
        if frame_scope is not None:
            frame_scope = frame_scope.strip().casefold()
            if frame_scope not in ("include", "exclude", "unknown"):
                raise self._validation(
                    "frame_scope harus include, exclude atau unknown.",
                    f"{field_prefix}.frame_scope",
                )
        frame_thickness = self._number(raw.get("frame_thickness_mm"),
                                       f"{field_prefix}.frame_thickness_mm")
        frame_wall = self._number(raw.get("frame_wall_mm"), f"{field_prefix}.frame_wall_mm")
        mikiri_wall = self._number(raw.get("mikiri_wall_mm"), f"{field_prefix}.mikiri_wall_mm")
        cover_length = self._number(raw.get("cover_length_mm"),
                                    f"{field_prefix}.cover_length_mm")
        for label, value in (("frame_thickness_mm", frame_thickness),
                             ("frame_wall_mm", frame_wall),
                             ("mikiri_wall_mm", mikiri_wall),
                             ("cover_length_mm", cover_length)):
            if value is not None and value <= 0:
                raise self._validation(f"{field_prefix}.{label} harus lebih dari nol.",
                                       f"{field_prefix}.{label}")
        mikiri_sides = self._text(raw.get("mikiri_sides"), f"{field_prefix}.mikiri_sides",
                                  max_length=20)
        cover_sides = self._text(raw.get("cover_sides"), f"{field_prefix}.cover_sides",
                                 max_length=20)
        for label, value in (("mikiri_sides", mikiri_sides), ("cover_sides", cover_sides)):
            if value is None:
                continue
            value = value.strip().casefold().replace("-", " ")
            if value not in ("1 sisi", "2 sisi"):
                raise self._validation(f"{field_prefix}.{label} harus '1 sisi' atau '2 sisi'.",
                                       f"{field_prefix}.{label}")
            if label == "mikiri_sides":
                mikiri_sides = value
            else:
                cover_sides = value
        groove_lines = self._number(raw.get("groove_lines"), f"{field_prefix}.groove_lines",
                                    minimum=0, integer=True)
        panel_series_raw = self._text(
            raw.get("panel_series"), f"{field_prefix}.panel_series", max_length=80)
        panel_series = None
        series_provenance = {}
        if panel_series_raw:
            panel_series = mom_requirements.canonical_series(
                panel_series_raw,
                vocabulary.get("series") if vocabulary else None)
            if panel_series is None:
                raise self._validation(
                    "panel_series harus Daiken Premiere, Daiken Luxure atau "
                    "Daiken Luxure Diamond.",
                    f"{field_prefix}.panel_series",
                )
            provenance_raw = raw.get("series_provenance")
            provenance_raw = provenance_raw if isinstance(provenance_raw, dict) else {}
            source = str(provenance_raw.get("source") or "manual").strip().casefold()
            if source not in ("manual", "af", "legacy_finishing"):
                source = "manual"
            series_provenance = {
                "source": source,
                "raw": self._text(
                    provenance_raw.get("raw") or panel_series_raw,
                    f"{field_prefix}.series_provenance.raw", max_length=120,
                ),
            }
        design_type = self._text(
            raw.get("design_type"), f"{field_prefix}.design_type", max_length=30)
        if design_type is not None:
            design_type = design_type.strip().casefold()
            if design_type not in mom_requirements.DESIGN_TYPES:
                raise self._validation(
                    "design_type harus plain, grooveline, glass, louver atau mixed.",
                    f"{field_prefix}.design_type",
                )
        design_specs = {}
        for kind in ("glass", "louver"):
            specs_raw = raw.get(f"{kind}_specs")
            if specs_raw is None:
                specs_raw = []
            if not isinstance(specs_raw, list):
                raise self._validation(
                    f"{field_prefix}.{kind}_specs harus list.",
                    f"{field_prefix}.{kind}_specs",
                )
            if len(specs_raw) > 20:
                raise self._validation(
                    f"{field_prefix}.{kind}_specs maksimal 20 baris.",
                    f"{field_prefix}.{kind}_specs",
                )
            clean_specs, errors = mom_requirements.normalise_specs(
                specs_raw, kind,
                vocabulary.get(kind) if vocabulary else None)
            if errors:
                raise self._validation(
                    f"{field_prefix}.{kind}_specs tidak valid: {', '.join(errors)}.",
                    f"{field_prefix}.{kind}_specs",
                )
            for spec_index, spec in enumerate(clean_specs):
                if (spec["width_mm"] > 20_000 or spec["height_mm"] > 20_000
                        or spec["quantity"] > 1_000):
                    raise self._validation(
                        f"{field_prefix}.{kind}_specs[{spec_index}] di luar batas.",
                        f"{field_prefix}.{kind}_specs",
                    )
            design_specs[kind] = clean_specs
        edging_material = self._text(
            raw.get("edging_material"), f"{field_prefix}.edging_material", max_length=80)
        edging_type = self._text(
            raw.get("edging_type"), f"{field_prefix}.edging_type", max_length=40)
        if edging_type is not None:
            edging_type = edging_type.strip().casefold()
            edging_type_allowed = {
                "standard", "custom", "none",
            } if not vocabulary else {
                str(entry.get("code") or "").strip().casefold()
                for entry in (vocabulary.get("edging_type") or [])
                if isinstance(entry, dict) and str(entry.get("code") or "").strip()
            }
            if edging_type not in edging_type_allowed:
                raise self._validation(
                    "edging_type harus standard, custom atau none.",
                    f"{field_prefix}.edging_type",
                )
        if edging_material is not None and edging_material.casefold() == "none":
            edging_material = "none"
        if (vocabulary is not None and edging_material is not None
                and "edging_material" in vocabulary):
            allowed_edging = {
                str(entry.get("code") or "").strip().casefold()
                for entry in (vocabulary.get("edging_material") or [])
                if isinstance(entry, dict) and str(entry.get("code") or "").strip()
            }
            if edging_material.casefold() not in allowed_edging | {"none", "custom"}:
                raise self._validation(
                    "edging_material tidak ada di referensi Master aktif.",
                    f"{field_prefix}.edging_material",
                )
        edging = mom_requirements.edging_state({
            "edging_material": edging_material, "edging_type": edging_type,
        })
        if edging["invalid"]:
            raise self._validation(
                f"{field_prefix} edging tidak konsisten: {', '.join(edging['errors'])}.",
                f"{field_prefix}.edging_material",
            )

        item = {
            "id": item_id,
            "code": self._text(raw.get("code"), f"{field_prefix}.code", max_length=100),
            "description": self._text(raw.get("description"), f"{field_prefix}.description", max_length=2000),
            "quantity": quantity,
            "quantity_unit": quantity_unit,
            "width_mm": width,
            "height_mm": height,
            "thickness_mm": thickness,
            "leaf_widths_mm": clean_widths,
            "core": core_value,
            "substrate": substrate_value,
            "material_provenance": material_provenance,
            "finishing": self._text(raw.get("finishing"), f"{field_prefix}.finishing", max_length=200),
            "scope": self._text(raw.get("scope"), f"{field_prefix}.scope", max_length=200),
            "frame_type": frame_type,
            "frame_profile": self._text(
                raw.get("frame_profile"), f"{field_prefix}.frame_profile", max_length=120
            ),
            "frame_thickness_mm": frame_thickness,
            "frame_wall_mm": frame_wall,
            "frame_joint": self._text(
                raw.get("frame_joint"), f"{field_prefix}.frame_joint", max_length=120
            ),
            "frame_scope": frame_scope,
            "mikiri_wall_mm": mikiri_wall,
            "mikiri_sides": mikiri_sides,
            "cover_length_mm": cover_length,
            "cover_sides": cover_sides,
            "groove_lines": groove_lines,
            "panel_series": panel_series,
            "series_provenance": series_provenance,
            "design_type": design_type,
            "glass_specs": design_specs["glass"],
            "louver_specs": design_specs["louver"],
            "edging_material": edging_material,
            "edging_type": edging_type,
            "status": status,
            "source": {"file": source_file, "page": source_page, **source_extra},
            "af": _json_safe(raw.get("af")) if isinstance(raw.get("af"), dict) else {},
            "source_dimensions": source_dimensions,
            "evidence": evidence,
            "historical": {"unit_price": historical_unit, "total_price": historical_total},
            "components": components,
        }
        if item["status"] == ITEM_STATUS_CANDIDATE:
            fingerprint = self._fingerprint(item)
            if fingerprint in candidate_fingerprints:
                raise self._validation("Kandidat duplikat dalam payload.", f"{field_prefix}.id")
            candidate_fingerprints.add(fingerprint)
            item["fingerprint"] = fingerprint
        else:
            # Extraction fingerprints are provenance too: keep the one stored
            # when the candidate was created so a re-run still recognises it
            # after the estimator confirms the item.
            preserved = raw.get("fingerprint")
            if isinstance(preserved, str) and preserved:
                item["fingerprint"] = preserved[:100]
        return item

    @staticmethod
    def _normalise_code(code) -> str:
        """Door type identity: ``P.01`` == ``P 01`` == ``P01``."""
        return "".join(str(code or "").upper().replace(".", "").split())

    @classmethod
    def _merge_missing_dict(cls, base: dict, extra: dict) -> bool:
        """Fill only empty keys; never replace existing evidence."""
        changed = False
        for key, value in extra.items():
            if isinstance(value, dict) and isinstance(base.get(key), dict):
                changed = cls._merge_missing_dict(base[key], value) or changed
            elif base.get(key) in (None, "", [], {}):
                base[key] = value
                changed = True
        return changed

    def _enrich_existing_item(self, connection, row, candidate_item, now: str) -> None:
        """Add drawing source dimensions/bbox to an already-present item.

        A duplicate door code is the same type; the drawing may carry geometry
        the seed or first extraction did not. Only empty provenance fields are
        filled, so production values and existing evidence stay untouched.

        A re-extraction reads the same panels a first extraction would, so an
        unconfirmed candidate that still has a blank width receives that
        observed width. This keeps a re-run equal to a fresh run without ever
        touching an estimator value: confirmed items, non-null widths and
        explicit source overrides win. The applied value keeps its drawing
        basis (``width_basis``/``width_note``): a printed panel dimension is an
        opening, not a leaf production width.
        """
        try:
            dimensions = json.loads(row["source_dimensions"] or "{}")
        except (TypeError, ValueError):
            dimensions = {}
        try:
            evidence = json.loads(row["evidence"] or "{}")
        except (TypeError, ValueError):
            evidence = {}
        dimensions = dimensions if isinstance(dimensions, dict) else {}
        evidence = evidence if isinstance(evidence, dict) else {}
        candidate_dimensions = candidate_item.get("source_dimensions") or {}
        candidate_evidence = candidate_item.get("evidence") or {}
        changed = self._merge_missing_dict(dimensions, candidate_dimensions)
        changed = self._merge_missing_dict(evidence, candidate_evidence) or changed
        original_name = self._original_source_name(candidate_item)
        changed = self._backfill_source_filename(evidence, original_name) or changed
        source_ref = dimensions.get("source")
        if isinstance(source_ref, dict):
            changed = self._backfill_source_filename(source_ref, original_name) or changed
        applied_width = None
        if self._can_backfill_width(row, candidate_item):
            applied_width = candidate_item["width_mm"]
            if dimensions.get("width_mm") in (None, ""):
                dimensions["width_mm"] = applied_width
            dimensions["width_basis"] = (
                candidate_dimensions.get("dimension_basis") or "drawing_title"
            )
            dimensions["width_applied_from"] = "reextraction_drawing"
            dimensions["width_note"] = WIDTH_BACKFILL_NOTE
            changed = True
        if changed or applied_width is not None:
            source_file = row["source_file"]
            if isinstance(source_file, str) and UPLOAD_FILENAME_RE.match(source_file):
                if original_name:
                    source_file = original_name
            connection.execute(
                "UPDATE items SET width_mm=COALESCE(width_mm, ?), source_file=?,"
                " source_dimensions=?, evidence=? WHERE id=?",
                (applied_width, source_file, _json_dumps(dimensions),
                 _json_dumps(evidence), row["id"]),
            )

    @staticmethod
    def _can_backfill_width(row, candidate_item) -> bool:
        """An unconfirmed, never-filled candidate may take an observed width."""
        if str(row["status"] or "") != ITEM_STATUS_CANDIDATE:
            return False
        if row["estimator_confirmed_at"]:
            return False
        if row["width_mm"] is not None:
            return False
        width = candidate_item.get("width_mm")
        if isinstance(width, bool) or not isinstance(width, (int, float)):
            return False
        return width > 0

    @classmethod
    def _original_source_name(cls, candidate_item) -> str | None:
        """Original upload name from a candidate, never its hashed filename."""
        evidence = candidate_item.get("evidence") or {}
        source = candidate_item.get("source") or {}
        for value in (evidence.get("file"), source.get("file")):
            text = cls._optional_text(value)
            if text and not UPLOAD_FILENAME_RE.match(text):
                return text
        return None

    @staticmethod
    def _backfill_source_filename(mapping, original_name: str | None) -> bool:
        if not original_name:
            return False
        current = mapping.get("file")
        if isinstance(current, str) and UPLOAD_FILENAME_RE.match(current):
            mapping["file"] = original_name
            return True
        return False

    @staticmethod
    def _fingerprint(item: dict) -> str:
        payload = {
            "code": item.get("code"),
            "description": " ".join((item.get("description") or "").split()).lower() or None,
            "quantity": item.get("quantity"),
            "width_mm": item.get("width_mm"),
            "height_mm": item.get("height_mm"),
            "thickness_mm": item.get("thickness_mm"),
            "leaf_widths_mm": item.get("leaf_widths_mm") or [],
            "core": item.get("core"),
            "substrate": item.get("substrate"),
            "finishing": item.get("finishing"),
            "scope": item.get("scope"),
            "source": item.get("source") or {},
        }
        return hashlib.sha256(_json_dumps(payload).encode("utf-8")).hexdigest()

    def _validate_issue(self, raw, index: int, used_ids: set[str]) -> dict:
        field_prefix = f"issues[{index}]"
        if not isinstance(raw, dict):
            raise self._validation(f"{field_prefix} harus objek.", field_prefix)
        issue_id = raw.get("id")
        if issue_id is None or (isinstance(issue_id, str) and not issue_id.strip()):
            issue_id = new_id("iss")
        if not isinstance(issue_id, str) or len(issue_id) > 100 or any(ch in issue_id for ch in "\r\n/\\\x00"):
            raise self._validation(f"{field_prefix}.id tidak valid.", f"{field_prefix}.id")
        issue_id = issue_id.strip()
        if issue_id in used_ids:
            raise self._validation(f"id issue duplikat: {issue_id}", f"{field_prefix}.id")
        used_ids.add(issue_id)

        if "status" not in raw:
            raise self._validation(
                f"{field_prefix}.status wajib eksplisit (open/resolved).", f"{field_prefix}.status"
            )
        status = raw.get("status")
        if status not in ISSUE_STATUSES:
            raise self._validation(
                f"{field_prefix}.status harus 'open' atau 'resolved'.", f"{field_prefix}.status"
            )
        resolution = self._text(raw.get("resolution"), f"{field_prefix}.resolution", max_length=2000)
        if status == "resolved" and not resolution:
            raise self._validation(
                f"{field_prefix}.resolution wajib saat status resolved.", f"{field_prefix}.resolution"
            )
        if status == "open":
            resolution = None

        extra = self._issue_extra(raw)
        if len(_json_dumps(extra)) > 4000:
            raise self._validation(f"{field_prefix} metadata tambahan terlalu besar.", field_prefix)
        return {
            "id": issue_id,
            "code": self._text(raw.get("code"), f"{field_prefix}.code", max_length=100),
            "title": self._text(raw.get("title"), f"{field_prefix}.title", required=True, max_length=300),
            "detail": self._text(raw.get("detail"), f"{field_prefix}.detail", max_length=2000),
            "severity": self._text(raw.get("severity"), f"{field_prefix}.severity", max_length=40) or "info",
            "status": status,
            "resolution": resolution,
            "extra": extra,
        }

    # -- persistence helpers ----------------------------------------------
    def _insert_item(self, connection, project_id: str, position: int, item: dict, now: str) -> None:
        connection.execute(
            "INSERT INTO items (id, project_id, position, code, description, quantity, quantity_unit,"
            " width_mm, height_mm, thickness_mm, leaf_widths_mm, core, substrate, finishing, scope,"
            " material_provenance, frame_type, frame_profile, frame_thickness_mm, frame_wall_mm,"
            " frame_joint, frame_scope, mikiri_wall_mm, mikiri_sides, cover_length_mm,"
            " cover_sides, groove_lines, panel_series, series_provenance, design_type,"
            " glass_specs, louver_specs, edging_material, edging_type,"
            " status, source_file, source_page, source_extra, source_dimensions, evidence,"
            " estimator_confirmed_at, historical_unit_price, historical_total_price, components,"
            " af_json, fingerprint, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
            " ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                item["id"],
                project_id,
                position,
                item.get("code"),
                item.get("description"),
                item.get("quantity"),
                item.get("quantity_unit"),
                item.get("width_mm"),
                item.get("height_mm"),
                item.get("thickness_mm"),
                _json_dumps(item.get("leaf_widths_mm") or []),
                item.get("core"),
                item.get("substrate"),
                item.get("finishing"),
                item.get("scope"),
                _json_dumps(item.get("material_provenance") or {}),
                item.get("frame_type"),
                item.get("frame_profile"),
                item.get("frame_thickness_mm"),
                item.get("frame_wall_mm"),
                item.get("frame_joint"),
                item.get("frame_scope"),
                item.get("mikiri_wall_mm"),
                item.get("mikiri_sides"),
                item.get("cover_length_mm"),
                item.get("cover_sides"),
                item.get("groove_lines"),
                item.get("panel_series"),
                _json_dumps(item.get("series_provenance") or {}),
                item.get("design_type"),
                _json_dumps(item.get("glass_specs") or []),
                _json_dumps(item.get("louver_specs") or []),
                item.get("edging_material"),
                item.get("edging_type"),
                item.get("status") or "confirmed",
                (item.get("source") or {}).get("file"),
                (item.get("source") or {}).get("page"),
                _json_dumps(self._source_extra(item.get("source") or {})),
                _json_dumps(self._clean_source_dimensions(item.get("source_dimensions"))),
                _json_dumps(self._clean_evidence(item.get("evidence"))),
                item.get("estimator_confirmed_at"),
                (item.get("historical") or {}).get("unit_price"),
                (item.get("historical") or {}).get("total_price"),
                _json_dumps(item.get("components") or []),
                _json_dumps(item.get("af") or {}),
                item.get("fingerprint"),
                now,
            ),
        )

    @staticmethod
    def _estimator_confirmed_at(item: dict, previous, now: str):
        """Only an explicit confirmation (status change into 'confirmed') counts."""
        if item.get("status") != "confirmed":
            return None
        if previous is not None and previous["status"] == "confirmed":
            return previous["estimator_confirmed_at"]
        return now

    def _item_provenance_rows(self, connection, project_id: str) -> dict:
        return {
            row["id"]: row
            for row in connection.execute("SELECT * FROM items WHERE project_id=?", (project_id,))
        }

    def _merge_item_provenance(self, raw_items: list, previous: dict) -> list:
        """Fill provenance the client omitted from the stored row (PATCH is a replace).

        The drawer edits production fields only; without this merge a normal save
        would wipe drawing dimensions, OCR evidence, quantity units, source cells
        and extraction fingerprints.
        """
        merged = []
        for raw in raw_items:
            if not isinstance(raw, dict):
                merged.append(raw)
                continue
            copy = dict(raw)
            raw_id = copy.get("id")
            previous_row = previous.get(raw_id.strip()) if isinstance(raw_id, str) else None
            if previous_row is None:
                copy.pop("fingerprint", None)
                merged.append(copy)
                continue
            if "status" not in copy:
                copy["status"] = normalize_item_status(previous_row["status"], "confirmed")
            if "quantity_unit" not in copy and previous_row["quantity_unit"]:
                copy["quantity_unit"] = previous_row["quantity_unit"]
            for field in ("material_provenance", "frame_type", "frame_profile",
                          "frame_thickness_mm", "frame_wall_mm", "frame_joint",
                          "frame_scope", "mikiri_wall_mm", "mikiri_sides",
                          "cover_length_mm", "cover_sides", "groove_lines",
                          "panel_series", "series_provenance", "design_type",
                          "glass_specs", "louver_specs", "edging_material",
                          "edging_type"):
                if field in copy:
                    continue
                try:
                    value = previous_row[field]
                except (IndexError, KeyError):
                    continue
                if isinstance(value, str) and field in (
                        "material_provenance", "series_provenance"):
                    value = self._json_dict(value)
                if isinstance(value, str) and field in ("glass_specs", "louver_specs"):
                    try:
                        value = json.loads(value or "[]")
                    except ValueError:
                        value = []
                if value not in (None, "", {}, []):
                    copy[field] = value
            if "source_dimensions" not in copy:
                dimensions = self._json_dict(previous_row["source_dimensions"])
                if dimensions:
                    copy["source_dimensions"] = dimensions
            if "evidence" not in copy:
                evidence = self._json_dict(previous_row["evidence"])
                if evidence:
                    copy["evidence"] = evidence
            copy["fingerprint"] = previous_row["fingerprint"]
            previous_source = {
                "file": previous_row["source_file"],
                "page": previous_row["source_page"],
            }
            previous_source.update(self._json_dict(previous_row["source_extra"]))
            previous_source = {
                key: value for key, value in previous_source.items() if value is not None
            }
            source = copy.get("source")
            if source is None:
                copy["source"] = previous_source
            elif isinstance(source, dict):
                merged_source = dict(source)
                for key, value in previous_source.items():
                    merged_source.setdefault(key, value)
                copy["source"] = merged_source
            merged.append(copy)
        return merged

    @staticmethod
    def _invalidate_approval(connection, project_id: str, now: str) -> None:
        connection.execute(
            "UPDATE projects SET status='draft', approved_at=NULL, approved_snapshot=NULL,"
            " updated_at=? WHERE id=?",
            (now, project_id),
        )

    def _project_exists(self, connection, project_id: str) -> bool:
        return connection.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone() is not None

    def _require_project(self, connection, project_id: str) -> None:
        if not self._project_exists(connection, project_id):
            raise ApiError(404, "not_found", "Proyek tidak ditemukan.")

    # -- project writes ----------------------------------------------------
    def create_project(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        name = self._text(payload.get("name"), "name", required=True, max_length=200)
        customer = self._text(payload.get("customer"), "customer", max_length=200)
        af_quantity = self._number(payload.get("af_quantity"), "af_quantity", minimum=0, integer=True)
        af_quantity_unit = self._text(
            payload.get("af_quantity_unit"), "af_quantity_unit", max_length=20
        )
        po_date = self._date(payload.get("po_date"), "po_date")
        items_raw = payload.get("items") or []
        issues_raw = payload.get("issues") or []
        if not isinstance(items_raw, list) or len(items_raw) > self.config.max_items:
            raise self._validation(f"items harus list maksimal {self.config.max_items}.", "items")
        if not isinstance(issues_raw, list) or len(issues_raw) > self.config.max_issues:
            raise self._validation(f"issues harus list maksimal {self.config.max_issues}.", "issues")

        used_item_ids: set[str] = set()
        candidate_fingerprints: set[str] = set()
        item_policy = self._read(lambda connection: self._master_policy(connection))
        items = [
            self._validate_item(raw, index, used_item_ids, candidate_fingerprints, item_policy)
            for index, raw in enumerate(items_raw)
        ]
        used_issue_ids: set[str] = set()
        issues = [self._validate_issue(raw, index, used_issue_ids) for index, raw in enumerate(issues_raw)]

        project_id = new_id("prj")
        now = utc_now()
        for item in items:
            item["estimator_confirmed_at"] = self._estimator_confirmed_at(item, None, now)

        def run(connection):
            connection.execute(
                "INSERT INTO projects (id, name, customer, af_quantity, af_quantity_unit, po_date, status,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'draft', ?, ?)",
                (project_id, name, customer, af_quantity, af_quantity_unit, po_date, now, now),
            )
            for position, item in enumerate(items):
                self._insert_item(connection, project_id, position, item, now)
            for issue in issues:
                self._insert_issue(connection, project_id, issue, now)
            return project_id

        self._write(run)
        return self.get_project(project_id)

    def update_project(self, project_id: str, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        known = {"name", "customer", "af_quantity", "af_quantity_unit", "po_date", "items", "issues"}
        if not any(key in payload for key in known):
            raise self._validation(
                "PATCH harus berisi minimal satu field: name, customer, af_quantity,"
                " af_quantity_unit, po_date, items, issues.",
                "body",
            )

        changed: list[str] = []
        updates: dict[str, Any] = {}
        if "name" in payload:
            updates["name"] = self._text(payload.get("name"), "name", required=True, max_length=200)
            changed.append("name")
        if "customer" in payload:
            updates["customer"] = self._text(payload.get("customer"), "customer", max_length=200)
            changed.append("customer")
        if "af_quantity" in payload:
            updates["af_quantity"] = self._number(
                payload.get("af_quantity"), "af_quantity", minimum=0, integer=True
            )
            changed.append("af_quantity")
        if "af_quantity_unit" in payload:
            updates["af_quantity_unit"] = self._text(
                payload.get("af_quantity_unit"), "af_quantity_unit", max_length=20
            )
            changed.append("af_quantity_unit")
        if "po_date" in payload:
            updates["po_date"] = self._date(payload.get("po_date"), "po_date")
            changed.append("po_date")

        items = None
        previous_items: dict = {}
        if "items" in payload:
            items_raw = payload.get("items")
            if not isinstance(items_raw, list):
                raise self._validation("items harus list.", "items")
            if len(items_raw) > self.config.max_items:
                raise self._validation(f"items maksimal {self.config.max_items}.", "items")
            previous_items = self._read(
                lambda connection: self._item_provenance_rows(connection, project_id)
            )
            items_raw = self._merge_item_provenance(items_raw, previous_items)
            used_item_ids: set[str] = set()
            candidate_fingerprints: set[str] = set()
            item_policy = self._read(lambda connection: self._master_policy(connection))
            items = [
                self._validate_item(raw, index, used_item_ids, candidate_fingerprints, item_policy)
                for index, raw in enumerate(items_raw)
            ]
            changed.append("items")

        issues = None
        if "issues" in payload:
            issues_raw = payload.get("issues")
            if not isinstance(issues_raw, list):
                raise self._validation("issues harus list.", "issues")
            if len(issues_raw) > self.config.max_issues:
                raise self._validation(f"issues maksimal {self.config.max_issues}.", "issues")
            used_issue_ids: set[str] = set()
            issues = [
                self._validate_issue(raw, index, used_issue_ids)
                for index, raw in enumerate(issues_raw)
            ]
            changed.append("issues")

        now = utc_now()
        if items is not None:
            for item in items:
                item["estimator_confirmed_at"] = self._estimator_confirmed_at(
                    item, previous_items.get(item["id"]), now
                )
                # The write path validates a full replacement before rows are
                # inserted, so the AF profile is not yet re-applied.  Carry the
                # stored AF defaults into the proposal input; otherwise a save
                # loses series/core names and blocks a panel it had just priced
                # (Rumah P.2: finishing "Daiken Sheet", AF series "Premiere").
                if item.get("af"):
                    continue
                previous_row = previous_items.get(item.get("id"))
                if previous_row is None:
                    continue
                af = self._json_dict(previous_row["af_json"])
                if af:
                    item["af"] = af

        # A saved MOM edit changes the inputs of the automatic proposal.  Any
        # automatic component already stored on the item is only a cache of
        # the previous proposal, so refresh it now.  Manual components are
        # never touched and new proposals still require explicit adoption.
        component_reconciliation: list[dict] = []
        if items is not None:
            rows = self._read(lambda connection: (
                self._catalog_entries(connection),
                connection.execute(
                    "SELECT po_date FROM projects WHERE id=?", (project_id,)
                ).fetchone(),
            ))
            entries, project_row = rows
            po_date = updates.get("po_date") if "po_date" in updates else (
                project_row["po_date"] if project_row is not None else None
            )
            pricelist_module = load_optional_module("pricelist")
            if pricelist_module is not None and hasattr(
                pricelist_module, "reconcile_components"
            ):
                for item in items:
                    proposals = self._auto_catalog_proposals(
                        item, entries,
                        project={"id": project_id, "po_date": po_date},
                    )
                    refreshed, changes = pricelist_module.reconcile_components(
                        item.get("components") or [], proposals
                    )
                    if changes:
                        item["components"] = refreshed
                        component_reconciliation.append({
                            "item_id": item.get("id"),
                            "item_code": item.get("code"),
                            "changes": changes,
                        })

        def run(connection):
            self._require_project(connection, project_id)
            assignments = ["updated_at=?", "status='draft'", "approved_at=NULL", "approved_snapshot=NULL"]
            values: list[Any] = [now]
            for field in ("name", "customer", "af_quantity", "af_quantity_unit", "po_date"):
                if field in updates:
                    assignments.append(f"{field}=?")
                    values.append(updates[field])
            values.append(project_id)
            connection.execute(f"UPDATE projects SET {', '.join(assignments)} WHERE id=?", values)
            if items is not None:
                connection.execute("DELETE FROM items WHERE project_id=?", (project_id,))
                for position, item in enumerate(items):
                    self._insert_item(connection, project_id, position, item, now)
            if issues is not None:
                connection.execute("DELETE FROM issues WHERE project_id=?", (project_id,))
                for issue in issues:
                    self._insert_issue(connection, project_id, issue, now)
            if items is not None:
                # Replacing rows drops af_json. Re-apply the stored AF scope so
                # an estimator PATCH never silently loses AF provenance or the
                # defaults for fields they left empty.
                profile = connection.execute(
                    "SELECT * FROM project_af_profiles WHERE project_id=?", (project_id,)
                ).fetchone()
                if profile is not None:
                    scope = self._af_scope_public(profile) or {}
                    if scope:
                        self._apply_af_defaults(connection, project_id, scope, now)
            if "items" in changed or "af_quantity" in changed or "af_quantity_unit" in changed \
                    or "po_date" in changed:
                self._invalidate_review(connection, project_id, now)

        self._write(run)
        result = self.get_project(project_id)
        result["changed"] = changed
        if component_reconciliation:
            result["component_reconciliation"] = component_reconciliation
        return result

    def delete_project(self, project_id: str, payload: dict) -> dict:
        """Delete one project's database records after an exact name check.

        Files are deliberately never removed.  Originals live in the workspace
        and uploads/crops are referenced evidence; deleting a project must not
        break another project that shares a source or a pricelist.  The caller
        is told that the files stay archived.
        """
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        confirm_name = payload.get("confirm_name")
        if not isinstance(confirm_name, str) or not confirm_name.strip():
            raise ApiError(
                400, "confirmation_required",
                "Ketik nama proyek persis untuk mengonfirmasi penghapusan.",
                details={"field": "confirm_name"},
            )

        counted_tables = (
            ("items", "items"),
            ("documents", "documents"),
            ("issues", "issues"),
            ("project_reviews", "project_reviews"),
            ("review_acknowledgements", "review_acknowledgements"),
            ("project_af_profiles", "af_profiles"),
            ("drawing_crops", "drawing_crops"),
            ("drawing_schedule_runs", "drawing_schedule_runs"),
            ("drawing_observations", "drawing_observations"),
        )

        def run(connection):
            row = connection.execute(
                "SELECT id, name FROM projects WHERE id=?", (project_id,)
            ).fetchone()
            if row is None:
                raise ApiError(404, "not_found", "Proyek tidak ditemukan.")
            # Re-check the typed name inside the write transaction so a rename
            # between the UI dialog and the request cannot delete the wrong name.
            if confirm_name.strip() != str(row["name"]).strip():
                raise ApiError(
                    400, "confirmation_mismatch",
                    "Nama proyek yang diketik tidak sama persis. Proyek tidak dihapus.",
                    details={"field": "confirm_name"},
                )

            counts = {
                key: connection.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE project_id=?", (project_id,)
                ).fetchone()[0]
                for table, key in counted_tables
            }

            # Explicit, ordered deletes keep the cascade correct even on a
            # database opened without PRAGMA foreign_keys.  Global issues have
            # project_id IS NULL and are intentionally out of this scope.
            connection.execute(
                "DELETE FROM review_acknowledgements WHERE project_id=?", (project_id,)
            )
            connection.execute(
                "DELETE FROM project_reviews WHERE project_id=?", (project_id,)
            )
            connection.execute(
                "DELETE FROM drawing_observations WHERE project_id=?", (project_id,)
            )
            connection.execute(
                "DELETE FROM drawing_schedule_runs WHERE project_id=?", (project_id,)
            )
            connection.execute(
                "DELETE FROM drawing_crops WHERE project_id=?", (project_id,)
            )
            connection.execute(
                "DELETE FROM documents WHERE project_id=?", (project_id,)
            )
            connection.execute(
                "DELETE FROM project_af_profiles WHERE project_id=?", (project_id,)
            )
            connection.execute(
                "DELETE FROM issues WHERE project_id=?", (project_id,)
            )
            connection.execute(
                "DELETE FROM items WHERE project_id=?", (project_id,)
            )
            connection.execute("DELETE FROM projects WHERE id=?", (project_id,))
            if connection.execute(
                "SELECT 1 FROM projects WHERE id=?", (project_id,)
            ).fetchone() is not None:
                raise ApiError(500, "delete_failed", "Proyek gagal dihapus.")
            return {"name": row["name"], "counts": counts}

        result = self._write(run)
        return {
            "deleted": True,
            "project_id": project_id,
            "name": result["name"],
            "counts": result["counts"],
            "file_policy": "files_kept",
            "preserved": {
                "pricelists": True,
                "rules": True,
                "global_issues": True,
                "files": "archived",
                "note": (
                    "Pricelist, aturan, isu bersama, dan semua file sumber/unggahan/crop "
                    "tetap disimpan di disk."
                ),
            },
        }

    def _insert_issue(self, connection, project_id: str | None, issue: dict, now: str) -> None:
        connection.execute(
            "INSERT INTO issues (id, project_id, code, title, detail, severity, status, resolution,"
            " extra, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                issue["id"],
                project_id,
                issue.get("code"),
                issue["title"],
                issue.get("detail"),
                issue.get("severity") or "info",
                issue["status"],
                issue.get("resolution"),
                _json_dumps(issue.get("extra") or {}),
                now,
                now,
            ),
        )

    # -- global issues -----------------------------------------------------
    def list_global_issues(self) -> dict:
        def run(connection):
            issues = [
                self._row_to_issue(row)
                for row in connection.execute(
                    "SELECT * FROM issues WHERE project_id IS NULL ORDER BY rowid"
                )
            ]
            return {
                "global_issues": issues,
                "count": len(issues),
                "unresolved_count": sum(1 for issue in issues if issue["status"] != "resolved"),
            }
        return self._read(run)

    def update_global_issues(self, payload: dict) -> dict:
        """Resolve/reopen shared blockers with an explicit note.

        Global issues belong to no project; resolving one is a deliberate
        estimator decision and invalidates approvals that relied on it.
        """
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        issues_raw = payload.get("issues")
        if not isinstance(issues_raw, list):
            raise self._validation("issues harus list.", "issues")
        if not issues_raw:
            raise self._validation("issues tidak boleh kosong.", "issues")
        if len(issues_raw) > self.config.max_issues:
            raise self._validation(f"issues maksimal {self.config.max_issues}.", "issues")

        def run(connection):
            existing = {
                row["id"]: row
                for row in connection.execute("SELECT * FROM issues WHERE project_id IS NULL")
            }
            now = utc_now()
            updated = 0
            for index, raw in enumerate(issues_raw):
                prefix = f"issues[{index}]"
                if not isinstance(raw, dict):
                    raise self._validation(f"{prefix} harus objek.", prefix)
                issue_id = raw.get("id")
                if not isinstance(issue_id, str) or issue_id not in existing:
                    raise ApiError(
                        404, "not_found",
                        f"Issue global '{issue_id}' tidak ditemukan.",
                        details={"field": f"{prefix}.id"},
                    )
                if "status" not in raw:
                    raise self._validation(
                        f"{prefix}.status wajib eksplisit (open/resolved).", f"{prefix}.status"
                    )
                status = raw.get("status")
                if status not in ISSUE_STATUSES:
                    raise self._validation(
                        f"{prefix}.status harus 'open' atau 'resolved'.", f"{prefix}.status"
                    )
                resolution = self._text(
                    raw.get("resolution"), f"{prefix}.resolution", max_length=2000
                )
                if status == "resolved" and not resolution:
                    raise self._validation(
                        f"{prefix}.resolution wajib saat status resolved.",
                        f"{prefix}.resolution",
                    )
                if status == "open":
                    resolution = None
                note = self._text(raw.get("note"), f"{prefix}.note", max_length=2000)
                extra = self._json_dict(existing[issue_id]["extra"])
                if note:
                    extra["note"] = note
                connection.execute(
                    "UPDATE issues SET status=?, resolution=?, extra=?, updated_at=? WHERE id=?",
                    (status, resolution, _json_dumps(extra), now, issue_id),
                )
                updated += 1
            if updated:
                self._invalidate_all_approvals(connection, now)
            return updated

        updated = self._write(run)
        result = self.list_global_issues()
        result["updated"] = updated
        return result

    @staticmethod
    def _invalidate_all_approvals(connection, now: str) -> None:
        connection.execute(
            "UPDATE projects SET status='draft', approved_at=NULL, approved_snapshot=NULL,"
            " updated_at=? WHERE status='approved' OR approved_at IS NOT NULL",
            (now,),
        )

    # -- approval ----------------------------------------------------------
    def _pricing_valid(self, project: dict, pricing: dict) -> tuple[bool, str]:
        status = str(pricing.get("status") or "").strip().lower()
        if status in INVALID_PRICING_STATUSES:
            return False, f"Status pricing '{status or 'kosong'}' belum valid."
        if pricing.get("blockers"):
            return False, "Pricing masih memiliki blocker."
        quote_items = [
            item for item in project["items"]
            if is_quote_item(item)
        ]
        if not quote_items:
            return False, "Belum ada item terkonfirmasi untuk dihitung."
        for item in quote_items:
            item_pricing = item.get("pricing") or {}
            item_status = str(item_pricing.get("status") or "").strip().lower()
            if item_status in INVALID_PRICING_STATUSES:
                return False, f"Item {item.get('code') or item['id']} belum memiliki harga valid."
            if item_pricing.get("blockers"):
                return False, f"Item {item.get('code') or item['id']} memiliki blocker harga."
            if not _is_number(item_pricing.get("total_price")):
                return False, f"Item {item.get('code') or item['id']} belum memiliki total harga."
        if not _is_number(pricing.get("total_price")):
            return False, "Total harga proyek belum tersedia."
        return True, ""

    def approve_project(self, project_id: str) -> dict:
        def run(connection):
            project, pricing = self._project_with_pricing(connection, project_id)
            open_issues = [issue for issue in project["issues"] if issue["status"] != "resolved"]
            # AF reconciliation is optional supplementary evidence.  Issues
            # flagged advisory (for example an AF target-vs-item quantity
            # difference) stay visible but never block commercial approval.
            advisory_issues = [issue for issue in open_issues if issue.get("advisory")]
            unresolved = [issue for issue in open_issues if not issue.get("advisory")]
            global_issues = [
                self._row_to_issue(row)
                for row in connection.execute(
                    "SELECT * FROM issues WHERE project_id IS NULL ORDER BY rowid"
                )
            ]
            unresolved_global = [
                issue for issue in global_issues if issue["status"] != "resolved"
            ]
            valid, reason = self._pricing_valid(project, pricing)
            if unresolved or unresolved_global or not valid:
                details: dict[str, Any] = {
                    "unresolved_issues": unresolved,
                    "unresolved_global_issues": unresolved_global,
                    "advisory_issues": advisory_issues,
                    "pricing": {
                        "status": pricing.get("status"),
                        "total_price": pricing.get("total_price"),
                        "blockers": pricing.get("blockers") or [],
                    },
                }
                if reason:
                    details["reason"] = reason
                raise ApiError(
                    409,
                    "approval_blocked",
                    "Finalisasi diblokir: selesaikan issue proyek dan issue global yang terbuka,"
                    " lalu pastikan harga valid.",
                    details=details,
                )
            now = utc_now()
            snapshot = {
                "approved_at": now,
                "pricing": pricing,
                "item_count": len([item for item in project["items"] if is_quote_item(item)]),
            }
            connection.execute(
                "UPDATE projects SET status='approved', approved_at=?, approved_snapshot=?, updated_at=?"
                " WHERE id=?",
                (now, _json_dumps(snapshot), now, project_id),
            )
            project["status"] = "approved"
            project["approved_at"] = now
            return {
                "project": project,
                "pricing": pricing,
                "approval": {"status": "approved", "approved_at": now, "pricing": pricing},
            }

        return self._write(run)

    # -- uploads / documents ----------------------------------------------
    def add_upload(self, project_id: str, content_type: str, body: bytes) -> dict:
        if "multipart/form-data" not in (content_type or "").lower():
            raise ApiError(415, "unsupported_media_type", "Upload harus multipart/form-data.")
        parts = self._parse_multipart(content_type, body)
        files = [(filename, payload, part_type) for filename, payload, part_type in parts if filename]
        if not files:
            raise ApiError(400, "invalid_multipart", "Tidak ada file pada multipart.")
        if len(files) > self.config.max_upload_files:
            raise ApiError(
                400, "too_many_files",
                f"Maksimal {self.config.max_upload_files} file per unggahan.",
                details={"max_upload_files": self.config.max_upload_files, "received": len(files)},
            )

        prepared = []
        for filename, payload, part_type in files:
            if len(payload) > self.config.max_upload_file_bytes:
                raise ApiError(
                    413, "payload_too_large",
                    f"File {sanitize_display_name(filename)} melebihi batas ukuran.",
                    details={"max_upload_file_bytes": self.config.max_upload_file_bytes},
                )
            if not payload:
                raise ApiError(400, "validation_error", f"File {filename} kosong.", details={"field": "file"})
            detected = self._detect_kind(filename, payload, part_type)
            if detected is None:
                raise ApiError(
                    415, "unsupported_media_type",
                    "Jenis file tidak didukung. Gunakan PDF atau gambar.",
                    details={"file": sanitize_display_name(filename)},
                )
            kind, suffix = detected
            display_name = sanitize_display_name(filename)
            prepared.append((display_name, payload, kind, suffix))

        now = utc_now()
        stored: list[tuple[Path, dict]] = []
        try:
            for display_name, payload, kind, suffix in prepared:
                stored_name = f"{uuid.uuid4().hex}{suffix}"
                destination = self.config.uploads_dir / stored_name
                self._write_file(destination, payload)
                document_id = new_id("doc")
                stored.append((destination, {
                    "id": document_id,
                    "name": display_name,
                    "path": str(destination.resolve()),
                    "kind": kind,
                    "size": len(payload),
                }))

            def run(connection):
                self._require_project(connection, project_id)
                existing_documents = connection.execute(
                    "SELECT COUNT(*) FROM documents WHERE project_id=?", (project_id,)
                ).fetchone()[0]
                if existing_documents + len(stored) > self.config.max_documents_per_project:
                    raise ApiError(
                        400, "too_many_documents",
                        f"Maksimal {self.config.max_documents_per_project} dokumen per proyek.",
                        details={
                            "max_documents_per_project": self.config.max_documents_per_project,
                            "existing": existing_documents,
                            "received": len(stored),
                        },
                    )
                for _path, document in stored:
                    connection.execute(
                        "INSERT INTO documents (id, project_id, name, path, kind, pages, size, origin,"
                        " created_at) VALUES (?, ?, ?, ?, ?, NULL, ?, 'upload', ?)",
                        (
                            document["id"], project_id, document["name"], document["path"],
                            document["kind"], document["size"], now,
                        ),
                    )
                self._invalidate_approval(connection, project_id, now)
                self._invalidate_review(connection, project_id, now)

            self._write(run)
        except BaseException:
            for path, _document in stored:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

        documents = self._read(lambda connection: [
            self._document_public(row)
            for row in connection.execute(
                "SELECT * FROM documents WHERE id IN ({})".format(",".join("?" * len(stored))),
                tuple(document["id"] for _path, document in stored),
            )
        ])
        return {"documents": documents, "project_id": project_id}

    @staticmethod
    def _write_file(destination: Path, payload: bytes) -> None:
        descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
        except BaseException:
            destination.unlink(missing_ok=True)
            raise

    def _parse_multipart(self, content_type: str, body: bytes):
        if "boundary=" not in content_type.lower():
            raise ApiError(400, "invalid_multipart", "Boundary multipart tidak ditemukan.")
        try:
            header = (
                f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n"
            ).encode("latin-1", "replace")
            message = BytesParser(policy=policy.default).parsebytes(header + body)
        except Exception as exc:
            raise ApiError(400, "invalid_multipart", f"Multipart tidak dapat dibaca: {exc}") from exc
        if not message.is_multipart():
            raise ApiError(400, "invalid_multipart", "Body bukan multipart yang valid.")
        parts = []
        for part in message.iter_parts():
            filename = part.get_filename()
            payload = part.get_payload(decode=True) or b""
            parts.append((filename, payload, part.get_content_type()))
        return parts

    @staticmethod
    def _detect_kind(filename: str, payload: bytes, part_type: str | None):
        """Identify uploads from magic bytes only; extension/MIME never suffice."""
        head = payload[:16]
        if head.startswith(b"%PDF-"):
            kind, suffix = "pdf", ".pdf"
        elif head.startswith(b"\x89PNG\r\n\x1a\n"):
            kind, suffix = "image", ".png"
        elif head.startswith(b"\xff\xd8\xff"):
            kind, suffix = "image", ".jpg"
        else:
            return None

        # A claimed document extension that contradicts the bytes is a
        # mismatch, not a file we silently relabel.
        claimed = Path(filename).suffix.strip().casefold()
        expected_family = UPLOAD_SUFFIX_FAMILIES.get(claimed)
        if expected_family is not None and expected_family != suffix.lstrip("."):
            return None
        if not WorkspaceService._decodes_as(payload, suffix):
            return None
        return kind, suffix

    @staticmethod
    def _decodes_as(payload: bytes, suffix: str) -> bool:
        """Best-effort bounded decode with pypdf/Pillow when installed.

        Malformed PDFs/images are rejected even when their first four bytes
        look right.  Missing decoders degrade to the magic-byte check rather
        than accepting by extension or MIME type.
        """
        try:
            if suffix == ".pdf":
                from pypdf import PdfReader

                reader = PdfReader(io.BytesIO(payload), strict=False)
                if getattr(reader, "is_encrypted", False):
                    try:
                        reader.decrypt("")
                    except Exception:
                        return False
                if len(reader.pages) > 2000:
                    return False
                return True
            from PIL import Image

            with Image.open(io.BytesIO(payload)) as image:
                width, height = image.size
                if width <= 0 or height <= 0 or width * height > 50_000_000:
                    return False
                image.verify()
            return True
        except ImportError:
            return True
        except Exception:
            return False

    def document_file(self, document_id: str) -> tuple[Path, dict]:
        row = self._read(lambda connection: connection.execute(
            "SELECT * FROM documents WHERE id=?", (document_id,)
        ).fetchone())
        if row is None:
            raise ApiError(404, "not_found", "Dokumen tidak ditemukan.")
        path = self._resolve_document_path(row["path"])
        if path.suffix.lower() not in DOCUMENT_SUFFIXES or not path.is_file():
            raise ApiError(404, "not_found", "Dokumen tidak ditemukan.")
        return path, self._document_public(row)

    def _resolve_document_path(self, stored: str) -> Path:
        candidate = Path(stored)
        if not candidate.is_absolute():
            candidate = self.config.workspace_root / candidate
        try:
            resolved = candidate.resolve()
        except OSError:
            raise ApiError(404, "not_found", "Dokumen tidak ditemukan.")
        roots = [self.config.workspace_root.resolve(), self.config.uploads_dir.resolve()]
        if not any(resolved == root or root in resolved.parents for root in roots):
            raise ApiError(404, "not_found", "Dokumen tidak ditemukan.")
        return resolved

    # -- drawing inspector -------------------------------------------------
    @staticmethod
    def _drawing_module():
        module = load_optional_module("drawing")
        required = ("page_info", "render_page_png", "render_crop_png",
                    "detect_regions", "normalize_bbox", "ocr_words",
                    "candidate_fields_local", "dimension_observations")
        if module is None or any(not hasattr(module, name) for name in required):
            raise ApiError(503, "drawing_unavailable", "Modul pembacaan gambar tidak tersedia.")
        return module

    @staticmethod
    def _dimension_module():
        module = load_optional_module("dimension_evidence")
        required = ("read_page_dimensions", "read_document_dimensions",
                    "attach_dimension_evidence")
        if module is None or any(not hasattr(module, name) for name in required):
            raise ApiError(503, "dimension_unavailable",
                           "Modul bukti dimensi gambar tidak tersedia.")
        return module

    @staticmethod
    def _tile_url(document_id, page: int, box) -> str:
        return (
            "/api/documents/%s/tile.png?page=%d&x0=%.2f&y0=%.2f&x1=%.2f&y1=%.2f"
            % (quote(str(document_id), safe=""), int(page),
               float(box[0]), float(box[1]), float(box[2]), float(box[3]))
        )

    def _drawing_dimension_payload(self, document_id: str, path, page: int) -> dict:
        module = self._dimension_module()
        payload = module.read_page_dimensions(path, page)
        for panel in payload.get("panels") or []:
            panel["crop_urls"] = {
                key: self._tile_url(document_id, page, box)
                for key, box in (panel.get("crops") or {}).items()
            }
        return payload

    @staticmethod
    def document_role(name, kind=None) -> str:
        """Classify a source by its real filename; AF is metadata, not doors."""
        upper = str(name or "").upper()
        suffix = Path(str(name or "")).suffix.lower()
        if (
            upper.startswith("AF ")
            or "ANALISA" in upper
            or "ANALISIS" in upper
            or "ANALYSIS" in upper
            or "RAB" in upper
        ):
            return "af"
        if (
            suffix in (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp")
            and any(token in upper for token in (
                "GAMBAR", "DRAWING", "SHOP DRAWING", "DENAH", "SCHEDULE", "SKEDUL",
            ))
        ):
            return "drawing"
        if kind == "image":
            return "drawing"
        return "other"

    @staticmethod
    def _looks_door_parser_warning(text: str) -> bool:
        lower = str(text or "").lower()
        return (
            ("kode pintu" in lower or "kode" in lower)
            and ("tidak ditemukan" in lower or "tidak terbaca" in lower)
        )

    def _drawing_document(self, document_id: str):
        row = self._read(lambda connection: connection.execute(
            "SELECT * FROM documents WHERE id=?", (document_id,)
        ).fetchone())
        if row is None:
            raise ApiError(404, "not_found", "Dokumen tidak ditemukan.")
        path = self._resolve_document_path(row["path"])
        if path.suffix.lower() not in DOCUMENT_SUFFIXES or not path.is_file():
            raise ApiError(404, "not_found", "Dokumen tidak ditemukan.")
        return row, path

    @staticmethod
    def _page_number(value, default: int = 1) -> int:
        if value is None or value == "":
            return default
        if isinstance(value, bool):
            raise ApiError(400, "validation_error", "page harus bilangan bulat.",
                           details={"field": "page"})
        try:
            page = int(value)
        except (TypeError, ValueError):
            raise ApiError(400, "validation_error", "page harus bilangan bulat.",
                           details={"field": "page"})
        if page < 1:
            raise ApiError(400, "validation_error", "page minimal 1.",
                           details={"field": "page"})
        return page

    def _drawing_page_data(self, document_id: str, page_value) -> dict:
        module = self._drawing_module()
        row, path = self._drawing_document(document_id)
        page = self._page_number(page_value)
        try:
            info = module.page_info(path, page)
        except Exception as exc:
            raise ApiError(400, "invalid_page", str(exc))
        warnings = []
        try:
            detected = module.detect_regions(path, page)
            regions = detected.get("regions") or []
            warnings.extend(detected.get("warnings") or [])
            method = detected.get("method")
        except Exception as exc:
            regions = []
            method = None
            warnings.append(f"Deteksi panel otomatis gagal: {exc}")
        crops = [
            self._crop_public(crop_row)
            for crop_row in self._read(lambda connection: connection.execute(
                "SELECT * FROM drawing_crops WHERE document_id=? AND page=? ORDER BY rowid DESC",
                (document_id, page),
            ).fetchall())
        ]
        dimensions = None
        try:
            dimensions = self._drawing_dimension_payload(document_id, path, page)
        except Exception as exc:
            LOGGER.debug("bukti dimensi gambar gagal", exc_info=True)
            warnings.append(f"Bukti dimensi gambar tidak terbaca: {exc}")
        return {
            "document": self._document_public(row),
            "role": self.document_role(row["name"], row["kind"]),
            "page": info,
            "regions": regions,
            "crops": crops,
            "dimensions": dimensions,
            "schedule": self._schedule_payload(document_id, page),
            "method": method,
            "warnings": warnings,
            "coordinate_convention": getattr(module, "COORDINATE_CONVENTION", None),
        }

    def drawing_page(self, document_id: str, page_value=None) -> dict:
        return self._drawing_page_data(document_id, page_value)

    def drawing_page_png(self, document_id: str, page_value=None, width_value=None):
        module = self._drawing_module()
        row, path = self._drawing_document(document_id)
        page = self._page_number(page_value)
        width = 1400
        if width_value not in (None, ""):
            try:
                width = int(width_value)
            except (TypeError, ValueError):
                raise ApiError(400, "validation_error", "width harus bilangan bulat.")
            width = max(320, min(2400, width))
        try:
            png, actual_width, actual_height, scale = module.render_page_png(
                path, page, max_pixels=4_000_000, max_dim=width
            )
        except Exception as exc:
            raise ApiError(400, "invalid_page", str(exc))
        return png, {
            "width": actual_width, "height": actual_height, "scale": scale,
            "page": page, "document_id": row["id"],
        }

    def drawing_tile(self, document_id: str, page_value=None, query=None):
        """Render a bounded high-resolution crop for zoomed inspection."""
        module = self._drawing_module()
        row, path = self._drawing_document(document_id)
        page = self._page_number(page_value)
        query = query if isinstance(query, dict) else {}
        values = {}
        for key in ("x0", "y0", "x1", "y1"):
            raw = query.get(key)
            raw = raw[0] if isinstance(raw, (list, tuple)) and raw else raw
            if raw in (None, ""):
                raise ApiError(400, "validation_error", f"{key} wajib diisi.",
                               details={"field": key})
            try:
                value = float(raw)
            except (TypeError, ValueError):
                raise ApiError(400, "validation_error", f"{key} harus angka.",
                               details={"field": key})
            if not math.isfinite(value):
                raise ApiError(400, "validation_error", f"{key} harus angka terbatas.",
                               details={"field": key})
            values[key] = value
        try:
            info = module.page_info(path, page)
        except Exception as exc:
            raise ApiError(400, "invalid_page", str(exc))
        if values["x1"] <= values["x0"] or values["y1"] <= values["y0"]:
            raise ApiError(400, "validation_error", "Kotak tile tidak valid.")
        if (values["x0"] < 0 or values["y0"] < 0
                or values["x1"] > info["width"] or values["y1"] > info["height"]):
            raise ApiError(400, "validation_error", "Kotak tile di luar halaman.")
        area = (values["x1"] - values["x0"]) * (values["y1"] - values["y0"])
        if area < 4 or area > info["width"] * info["height"]:
            raise ApiError(400, "validation_error", "Area tile terlalu kecil atau terlalu besar.")
        try:
            rendered = module.render_crop_png(
                path, page, values, max_pixels=4_000_000
            )
        except Exception as exc:
            raise ApiError(400, "invalid_page", str(exc))
        return rendered["png"], {
            "width": rendered["width"], "height": rendered["height"],
            "scale": rendered["scale"], "box": rendered["box"],
            "page": page, "document_id": row["id"],
        }

    def drawing_scan(self, document_id: str, payload: dict) -> dict:
        page = self._page_number((payload or {}).get("page"))
        return self._drawing_page_data(document_id, page)

    @staticmethod
    def _json_list(raw, fallback=None):
        try:
            value = json.loads(raw or "[]")
        except (TypeError, ValueError):
            return fallback if fallback is not None else []
        return value if isinstance(value, list) else (fallback if fallback is not None else [])

    @classmethod
    def _crop_public(cls, row) -> dict:
        try:
            bbox = json.loads(row["bbox"] or "{}")
        except (TypeError, ValueError):
            bbox = {}
        return {
            "id": row["id"],
            "document_id": row["document_id"],
            "page": row["page"],
            "label": row["label"],
            "code": row["code"],
            "bbox": bbox,
            "coordinate_space": row["coordinate_space"],
            "page_width": row["page_width"],
            "page_height": row["page_height"],
            "method": row["method"],
            "crop_width": row["crop_width"],
            "crop_height": row["crop_height"],
            "ocr_text": row["ocr_text"],
            "candidates": cls._json_list(row["candidates"]),
            "observations": cls._json_list(row["observations"]),
            "patterns": cls._json_list(row["patterns"]),
            "warnings": cls._json_list(row["warnings"]),
            "status": row["status"],
            "reading_state": row["reading_state"],
            "url": f"/api/documents/{row['document_id']}/crop/{row['id']}.png",
            "page_url": f"/api/documents/{row['document_id']}/page.png?page={row['page']}",
            "created_at": row["created_at"],
        }

    @staticmethod
    def _map_local_box(box, crop: dict, bbox: dict) -> list[float] | None:
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            return None
        try:
            x0, y0, x1, y1 = (float(value) for value in box)
        except (TypeError, ValueError):
            return None
        if crop["width"] <= 0 or crop["height"] <= 0:
            return None
        area_width = bbox["x1"] - bbox["x0"]
        area_height = bbox["y1"] - bbox["y0"]
        return [
            round(bbox["x0"] + x0 / crop["width"] * area_width, 3),
            round(bbox["y0"] + y0 / crop["height"] * area_height, 3),
            round(bbox["x0"] + x1 / crop["width"] * area_width, 3),
            round(bbox["y0"] + y1 / crop["height"] * area_height, 3),
        ]

    def drawing_crop(self, document_id: str, payload: dict) -> dict:
        module = self._drawing_module()
        payload = payload if isinstance(payload, dict) else {}
        row, path = self._drawing_document(document_id)
        page = self._page_number(payload.get("page"))
        info = module.page_info(path, page)
        raw_box = payload.get("bbox")
        try:
            box = module.normalize_bbox(
                raw_box, info["width"], info["height"], max_area_ratio=0.9
            )
        except Exception as exc:
            raise ApiError(400, "invalid_bbox", str(exc), details={"field": "bbox"})
        if box.get("coordinate_space") == "relative_page":
            absolute = box.get("absolute") or {
                "x0": box["x0"] * info["width"], "y0": box["y0"] * info["height"],
                "x1": box["x1"] * info["width"], "y1": box["y1"] * info["height"],
            }
        else:
            absolute = box
        absolute = {
            "x0": float(absolute["x0"]), "y0": float(absolute["y0"]),
            "x1": float(absolute["x1"]), "y1": float(absolute["y1"]),
        }
        try:
            rendered = module.render_crop_png(path, page, absolute, max_pixels=4_000_000)
        except Exception as exc:
            raise ApiError(400, "invalid_bbox", f"Crop tidak dapat dirender: {exc}",
                           details={"field": "bbox"})
        crop_id = new_id("crop")
        crops_root = self.config.db_path.parent / "drawing_crops"
        crop_dir = crops_root / document_id
        crop_dir.mkdir(parents=True, exist_ok=True)
        crop_path = crop_dir / f"{crop_id}.png"
        crop_path.write_bytes(rendered["png"])

        warnings: list[str] = []
        words = []
        try:
            words = module.ocr_words(crop_path)
        except Exception as exc:
            warnings.append(f"OCR kata/koordinat gagal: {exc}")
        if not words:
            warnings.append(
                "Tidak ada kata dengan kotak koordinat dari OCR. Nilai hanya dapat "
                "ditampilkan tanpa sorotan sumber."
            )

        extractions = load_optional_module("extraction")
        extracted = None
        if extractions is None or not hasattr(extractions, "extract_document"):
            warnings.append("Modul ekstraksi tidak tersedia; crop tidak dibaca menjadi kandidat.")
        else:
            try:
                extracted = self._extract_with_deadline(
                    extractions, str(crop_path),
                    min(60.0, max(5.0, float(self.config.extraction_deadline_seconds))),
                )
            except Exception as exc:
                warnings.append(f"Ekstraksi crop gagal: {exc}")
                extracted = None
        if not isinstance(extracted, dict):
            extracted = {}

        text = extracted.get("text")
        text = text if isinstance(text, str) else ""
        if not text and words:
            lines: dict[tuple, list[dict]] = {}
            for word in words:
                lines.setdefault(word.get("line") or (0, 0, 0), []).append(word)
            text = "\n".join(
                " ".join(item["text"] for item in sorted(group, key=lambda item: item["x0"]))
                for _key, group in sorted(lines.items(), key=lambda pair: min(
                    (item["y0"] for item in pair[1]), default=0
                ))
            )
        candidates = extracted.get("candidates")
        candidates = candidates if isinstance(candidates, list) else []
        candidates = candidates[:50]
        page_bbox = {
            "x0": absolute["x0"], "y0": absolute["y0"],
            "x1": absolute["x1"], "y1": absolute["y1"],
        }
        public_candidates = []
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            fields = module.candidate_fields_local(candidate, words)
            for field in fields:
                local_box = field.pop("bbox_local", None)
                page_box = self._map_local_box(local_box, rendered, page_bbox)
                field["bbox"] = page_box
                field["bbox_local"] = local_box
                field["has_bbox"] = bool(page_box)
                if page_box:
                    field["crop_bbox"] = page_box
            code_box = next(
                (field["bbox"] for field in fields
                 if field["field"] == "code" and field.get("bbox")), None
            )
            evidence = candidate.get("evidence")
            evidence = dict(evidence) if isinstance(evidence, dict) else {}
            evidence.update({
                "file": row["name"],
                "page": page,
                "method": extracted.get("method") or ("ocr_tsv" if words else "ocr"),
                "excerpt": (text or "")[:500],
                "bbox": code_box,
                "coordinate_convention": getattr(module, "COORDINATE_CONVENTION", None),
                "crop_id": crop_id,
                "field_evidence": {
                    field["field"]: {
                        "bbox": field.get("bbox"),
                        "method": field.get("method"),
                        "status": field.get("status"),
                        "interpretation": field.get("interpretation"),
                        "excerpt": field.get("excerpt"),
                    }
                    for field in fields
                },
            })
            public_candidates.append({
                **candidate,
                "fields": fields,
                "bbox": code_box,
                "field_evidence": evidence["field_evidence"],
                "evidence": evidence,
            })

        observations, patterns = module.dimension_observations(words)
        for observation in observations:
            observation["bbox"] = self._map_local_box(
                observation.get("bbox"), rendered, page_bbox
            )
        for pattern in patterns:
            pattern["bbox"] = self._map_local_box(
                pattern.get("bbox"), rendered, page_bbox
            )

        complete = bool(public_candidates) and all(
            item.get("width_mm") is not None and item.get("height_mm") is not None
            for item in public_candidates
        )
        if not text.strip() and not public_candidates:
            status = "unreadable"
            reading_state = "partial"
        elif public_candidates and not complete:
            status = "partial"
            reading_state = "partial"
        elif public_candidates:
            status = "ok"
            reading_state = "complete"
        else:
            status = "partial"
            reading_state = "partial"
        warnings.extend(str(item) for item in (extracted.get("warnings") or [])
                        if isinstance(item, (str, int, float)))
        now = utc_now()
        stored_bbox = {
            **absolute,
            "coordinate_space": info["coordinate_space"],
            "page_width": info["width"],
            "page_height": info["height"],
            "relative": {
                "x0": absolute["x0"] / info["width"],
                "y0": absolute["y0"] / info["height"],
                "x1": absolute["x1"] / info["width"],
                "y1": absolute["y1"] / info["height"],
            },
            "convention": getattr(module, "COORDINATE_CONVENTION", None),
        }
        self._write(lambda connection: connection.execute(
            "INSERT INTO drawing_crops (id, project_id, document_id, page, label, code,"
            " bbox, coordinate_space, page_width, page_height, method, crop_path,"
            " crop_width, crop_height, crop_scale, ocr_text, candidates, observations,"
            " patterns, warnings, status, reading_state, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                crop_id, row["project_id"], document_id, page,
                self._optional_text(payload.get("label")),
                self._optional_text(payload.get("code")),
                _json_dumps(stored_bbox), info["coordinate_space"],
                info["width"], info["height"],
                self._optional_text(payload.get("method")) or "manual",
                str(crop_path.relative_to(crops_root)),
                rendered["width"], rendered["height"], rendered["scale"],
                text[:20000], _json_dumps(public_candidates),
                _json_dumps(observations), _json_dumps(patterns),
                _json_dumps(warnings), status, reading_state, now, now,
            ),
        ))
        crop_row = self._read(lambda connection: connection.execute(
            "SELECT * FROM drawing_crops WHERE id=?", (crop_id,)
        ).fetchone())
        return {
            "crop": self._crop_public(crop_row),
            "text": text,
            "candidates": public_candidates,
            "observations": observations,
            "patterns": patterns,
            "warnings": warnings,
            "status": status,
            "reading_state": reading_state,
            "method": extracted.get("method") or ("ocr_tsv" if words else "ocr"),
            "words": [
                {
                    "text": word["text"], "bbox": [word["x0"], word["y0"], word["x1"], word["y1"]],
                    "conf": word.get("conf"),
                }
                for word in words[:500]
            ],
            "ocr_available": bool(words),
            "coordinate_convention": getattr(module, "COORDINATE_CONVENTION", None),
        }

    def drawing_crop_file(self, document_id: str, crop_id: str):
        row = self._read(lambda connection: connection.execute(
            "SELECT * FROM drawing_crops WHERE id=? AND document_id=?",
            (crop_id, document_id),
        ).fetchone())
        if row is None:
            raise ApiError(404, "not_found", "Crop tidak ditemukan.")
        crops_root = (self.config.db_path.parent / "drawing_crops").resolve()
        try:
            path = (crops_root / row["crop_path"]).resolve()
        except OSError:
            raise ApiError(404, "not_found", "Crop tidak ditemukan.")
        if not (path == crops_root or crops_root in path.parents) or not path.is_file():
            raise ApiError(404, "not_found", "Crop tidak ditemukan.")
        return path, {
            "name": f"{row['code'] or row['label'] or 'crop'}-{row['id']}.png",
        }

    # -- schedule analysis (review-only drawing observations) --------------
    # -- AF scope (application form) defaults -----------------------------
    @staticmethod
    def _af_module():
        """Prefer a dedicated AF module, fall back to drawing_schedule.

        The AF module is intentionally optional so a separately owned parser can
        replace this one without changing the server contract.
        """
        module = load_optional_module("af_scope")
        if module is not None and any(
            hasattr(module, name)
            for name in ("inspect_document", "extract_scope", "extract_af_scope")
        ):
            return module
        return load_optional_module("drawing_schedule")

    @staticmethod
    def _af_scope_from_text(module, text: str, source_name: str) -> dict:
        if module is None:
            return {}
        for name in ("extract_scope", "extract_af_scope"):
            extractor = getattr(module, name, None)
            if callable(extractor):
                try:
                    scope = extractor(text, source_name=source_name)
                except TypeError:
                    scope = extractor(text)
                if isinstance(scope, dict):
                    return scope
        extractor = getattr(module, "inspect_document", None)
        if callable(extractor):
            result = extractor(source_name)
            if isinstance(result, dict):
                if isinstance(result.get("scope"), dict):
                    return result["scope"]
                return result
        return {}

    @staticmethod
    def _af_defaults_for_code(module, scope: dict, code: str) -> dict:
        for candidate in (module, load_optional_module("drawing_schedule")):
            resolver = getattr(candidate, "af_defaults_for_code", None) if candidate else None
            if not callable(resolver):
                continue
            try:
                result = resolver(scope, code)
                if isinstance(result, dict):
                    return result
            except Exception:
                LOGGER.debug("af_defaults_for_code gagal", exc_info=True)
        return {"applicability": "unknown", "defaults": {}, "evidence": None}

    @staticmethod
    def _af_scope_public(row) -> dict | None:
        if row is None:
            return None
        try:
            scope = json.loads(row["scope_json"] or "{}")
        except (TypeError, ValueError):
            scope = {}
        if not isinstance(scope, dict):
            scope = {}
        scope.setdefault("document_id", row["document_id"])
        scope.setdefault("source_file", row["source_file"])
        scope.setdefault("extracted_at", row["extracted_at"])
        return scope

    def _capture_af_scope(self, project_id: str, document_row, text: str) -> dict:
        scope = self._af_scope_from_path(document_row)
        from_text = self._af_scope_from_text(
            self._af_module(), text or "", document_row["name"]
        )
        if scope:
            # The structured PDF reader is authoritative; a plain-text fallback
            # may be missing table columns (e.g. the application quantity sits
            # inline with other cells). Only fill gaps, never degrade a richer
            # read, so re-extracting an AF cannot wipe an already captured scope.
            for key, value in (from_text or {}).items():
                if scope.get(key) in (None, "", [], {}):
                    scope[key] = value
        else:
            scope = from_text
        if not isinstance(scope, dict) or not scope:
            return {}
        return self._store_af_scope(project_id, document_row, scope)

    def _af_scope_from_path(self, document_row) -> dict:
        module = self._af_module()
        inspector = getattr(module, "inspect_af_document", None) if module else None
        if not callable(inspector):
            return {}
        try:
            path = self._resolve_document_path(document_row["path"])
        except ApiError:
            return {}
        if not path.is_file():
            return {}
        try:
            result = inspector(str(path))
        except Exception:
            LOGGER.debug("inspect_af_document gagal", exc_info=True)
            return {}
        scope = result.get("scope") if isinstance(result, dict) else None
        if not isinstance(scope, dict) or not scope:
            return {}
        scope.setdefault("source_file", document_row["name"])
        scope["document_id"] = document_row["id"]
        scope["source_path"] = document_row["path"]
        return scope

    def _capture_af_scope_from_path(self, project_id: str, document_row) -> dict:
        scope = self._af_scope_from_path(document_row)
        if not scope:
            return {}
        return self._store_af_scope(project_id, document_row, scope)


    def _store_af_scope(self, project_id: str, document_row, scope: dict) -> dict:
        scope = dict(scope)
        scope["source_file"] = document_row["name"]
        scope["document_id"] = document_row["id"]
        scope["source_path"] = document_row["path"]
        now = utc_now()

        def write(connection):
            connection.execute(
                "INSERT INTO project_af_profiles (project_id, document_id, source_file,"
                " scope_json, extracted_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(project_id) DO UPDATE SET document_id=excluded.document_id,"
                " source_file=excluded.source_file, scope_json=excluded.scope_json,"
                " extracted_at=excluded.extracted_at, updated_at=excluded.updated_at",
                (project_id, document_row["id"], scope["source_file"],
                 _json_dumps(scope), now, now),
            )
            quantity = scope.get("quantity")
            if isinstance(quantity, int) and quantity > 0:
                connection.execute(
                    "UPDATE projects SET af_quantity=COALESCE(af_quantity, ?),"
                    " af_quantity_unit=COALESCE(af_quantity_unit, ?), updated_at=?"
                    " WHERE id=?",
                    (quantity, scope.get("quantity_unit"), now, project_id),
                )
            summary = self._apply_af_defaults(connection, project_id, scope, now)
            self._refresh_af_issue(connection, project_id, scope, summary, now)
            return summary

        return self._write(write)

    @staticmethod
    def _same_af_value(left, right) -> bool:
        if left in (None, "") or right in (None, ""):
            return False
        return re.sub(r"\s+", " ", str(left)).strip().lower() == re.sub(
            r"\s+", " ", str(right)
        ).strip().lower()

    def _apply_af_defaults(self, connection, project_id: str, scope: dict, now: str) -> dict:
        """Merge AF defaults into matching door items without inventing data.

        Only core/substrate/finishing/scope are filled. Dimensions, quantities
        and prices are never touched. Existing values win and become conflicts.
        """
        module = self._af_module()
        rows = connection.execute(
            "SELECT * FROM items WHERE project_id=? ORDER BY position, rowid", (project_id,)
        ).fetchall()
        applied = 0
        conflicted = 0
        excluded = 0
        unknown = 0
        for row in rows:
            code = row["code"]
            if not code:
                continue
            result = self._af_defaults_for_code(module, scope, code)
            applicability = str(result.get("applicability") or "unknown")
            defaults = result.get("defaults") if isinstance(result.get("defaults"), dict) else {}
            try:
                previous = json.loads(row["af_json"] or "{}")
            except (TypeError, ValueError):
                previous = {}
            if not isinstance(previous, dict):
                previous = {}
            conflicts = []
            changes = {}
            if applicability == "excluded":
                excluded += 1
            elif applicability != "applicable":
                unknown += 1
            for field in ("core", "substrate", "finishing", "scope"):
                desired = defaults.get(field)
                if not desired:
                    continue
                current = row[field]
                if current in (None, ""):
                    changes[field] = desired
                elif not self._same_af_value(current, desired):
                    conflicts.append({
                        "field": field,
                        "item_value": current,
                        "af_value": desired,
                    })
            desired_series = defaults.get("series")
            if desired_series and not row["panel_series"]:
                canonical = mom_requirements.canonical_series(desired_series)
                if canonical:
                    changes["panel_series"] = canonical
                    changes["series_provenance"] = _json_dumps({
                        "source": "af", "raw": str(desired_series).strip()[:120],
                    })
            elif (desired_series and row["panel_series"]
                  and mom_requirements.canonical_series(row["panel_series"])
                  != mom_requirements.canonical_series(desired_series)):
                conflicts.append({
                    "field": "panel_series",
                    "item_value": row["panel_series"],
                    "af_value": desired_series,
                })
            if conflicts:
                conflicted += 1
            if changes:
                if "core" in changes or "substrate" in changes:
                    core_raw = changes.get("core", row["core"])
                    substrate_raw = changes.get("substrate", row["substrate"])
                    provenance = references.normalize_materials(core_raw, substrate_raw)
                    if "core" in changes:
                        changes["core"] = provenance["core"]["normalized"] or core_raw
                    if "substrate" in changes:
                        changes["substrate"] = (
                            provenance["substrate"]["normalized"] or substrate_raw
                        )
                    changes["material_provenance"] = _json_dumps(provenance)
                assignments = ", ".join(f"{field}=?" for field in changes)
                connection.execute(
                    f"UPDATE items SET {assignments} WHERE id=?",
                    (*changes.values(), row["id"]),
                )
                applied += len(changes)
            applied_fields = sorted(set(previous.get("applied_fields") or []) | set(changes))
            overrides = {}
            for override in scope.get("height_overrides") or []:
                if str(override.get("code") or "").upper() == str(code or "").upper():
                    overrides = override
            af = {
                "applicability": applicability,
                "defaults": defaults,
                "series": defaults.get("series"),
                "applied_fields": applied_fields,
                "conflicts": conflicts,
                "source_file": scope.get("source_file"),
                "document_id": scope.get("document_id"),
                "evidence": result.get("evidence"),
                "page": scope.get("page"),
                "section": scope.get("section"),
                "field_evidence": scope.get("field_evidence"),
                "coverage": scope.get("coverage"),
                "special_request": scope.get("special_request"),
                "height_override": overrides or None,
                "requires_review": True,
                "review_state": (
                    "conflict" if conflicts else
                    ("excluded" if applicability == "excluded" else
                     ("unmapped" if applicability != "applicable" else "default_applied"))
                ),
                "review_note": (
                    "AF hanya mengisi default material/lingkup; ukuran & jumlah dari gambar "
                    "tetap perlu direview."
                ),
                "updated_at": now,
            }
            connection.execute(
                "UPDATE items SET af_json=? WHERE id=?", (_json_dumps(af), row["id"])
            )
        return {
            "applied_fields": applied, "conflicted_items": conflicted,
            "excluded_items": excluded, "unknown_items": unknown,
            "item_count": len(rows),
        }

    def _refresh_af_issue(self, connection, project_id: str, scope: dict,
                          summary: dict, now: str) -> None:
        """Keep one project-level AF note, never per-item blockers.

        ``af_scope_review`` carries genuine scope decisions (exclusions,
        unknown coverage, height overrides) and stays a warning.  A quantity
        difference is only an allocation advisory: it is stored as an ``info``
        issue with ``advisory`` metadata so it never blocks review, QT export
        or commercial approval.  Estimator edits that differ from AF defaults
        are preserved on the item as evidence and are not repeated here.
        """
        scope_reasons = []
        if scope.get("coverage") in ("unknown", "exclusions_present", "code_groups"):
            scope_reasons.append(f"lingkup AF {scope.get('coverage')}")
        if scope.get("excluded_codes"):
            scope_reasons.append("kode dikecualikan: " + ", ".join(scope["excluded_codes"]))
        if scope.get("excluded_features"):
            scope_reasons.append("fitur dikecualikan: " + ", ".join(scope["excluded_features"]))
        if scope.get("height_overrides"):
            scope_reasons.append("ada override tinggi di AF")

        advisory_reasons = []
        af_quantity = scope.get("quantity")
        if isinstance(af_quantity, int) and af_quantity > 0:
            # Group by normalised code (P1 == P.1): a re-uploaded drawing can add
            # candidate rows for a code that already exists, and AF
            # reconciliation must not count the same door twice.
            drawing_total = connection.execute(
                "SELECT SUM(qty) FROM (SELECT UPPER(REPLACE(REPLACE(code, '.', ''), ' ', ''))"
                " AS norm, MAX(quantity) AS qty FROM items WHERE project_id=?"
                " AND code IS NOT NULL AND UPPER(code) NOT LIKE ? GROUP BY norm) AS distinct_codes",
                (project_id, "W%"),
            ).fetchone()[0]
            if drawing_total is not None and float(drawing_total) != float(af_quantity):
                advisory_reasons.append(
                    f"kuantitas AF {af_quantity} vs gambar {drawing_total:g} belum direkonsiliasi"
                )

        code = "af_scope_review"
        existing = connection.execute(
            "SELECT id, status FROM issues WHERE project_id=? AND code=? ORDER BY rowid DESC",
            (project_id, code),
        ).fetchone()
        if not scope_reasons and not advisory_reasons:
            if existing and existing["status"] == "open":
                connection.execute(
                    "UPDATE issues SET status='resolved', resolution=?, detail=?, updated_at=?"
                    " WHERE id=?",
                    ("Tidak ada perbedaan AF yang tersisa pada penerapan ulang.", "", now,
                     existing["id"]),
                )
            return

        advisory = not scope_reasons
        title = ("Rekonsiliasi jumlah AF (advisory)" if advisory
                 else "Review lingkup AF")
        severity = "info" if advisory else "warning"
        extra = _json_dumps({"advisory": True}) if advisory else "{}"
        detail = "; ".join(scope_reasons + advisory_reasons)
        if existing:
            connection.execute(
                "UPDATE issues SET title=?, detail=?, severity=?, extra=?, status='open',"
                " resolution=NULL, updated_at=? WHERE id=?",
                (title, detail, severity, extra, now, existing["id"]),
            )
        else:
            connection.execute(
                "INSERT INTO issues (id, project_id, code, title, detail, severity, status,"
                " extra, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?)",
                (new_id("iss"), project_id, code, title, detail, severity, extra, now, now),
            )

    def _reapply_af_profile(self, project_id: str) -> dict:
        def load(connection):
            return connection.execute(
                "SELECT * FROM project_af_profiles WHERE project_id=?", (project_id,)
            ).fetchone()

        row = self._read(load)
        if row is None:
            return {}
        scope = self._af_scope_public(row) or {}

        def write(connection):
            now = utc_now()
            summary = self._apply_af_defaults(connection, project_id, scope, now)
            self._refresh_af_issue(connection, project_id, scope, summary, now)
            return summary

        return self._write(write)

    @staticmethod
    def _schedule_module():
        module = load_optional_module("drawing_schedule")
        required = ("inspect_document", "analyze_document",
                    "observations_from_probe", "crop_name_valid")
        if module is None or any(not hasattr(module, name) for name in required):
            raise ApiError(503, "schedule_unavailable",
                           "Modul analisis jadwal gambar tidak tersedia.")
        return module

    @staticmethod
    def _schedule_public_run(row) -> dict:
        if row is None:
            return None
        try:
            pages = json.loads(row["pages"] or "[]")
        except (TypeError, ValueError):
            pages = []
        try:
            warnings = json.loads(row["warnings"] or "[]")
        except (TypeError, ValueError):
            warnings = []
        try:
            meta = json.loads(row["meta"] or "{}")
        except (TypeError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        return {
            "id": row["id"],
            "document_id": row["document_id"],
            "project_id": row["project_id"],
            "status": row["status"],
            "method": row["method"],
            "pages": pages if isinstance(pages, list) else [],
            "page_count": row["page_count"],
            "panel_count": row["panel_count"],
            "width_count": row["width_count"],
            "level_count": row["level_count"],
            "shared_cell_count": row["shared_cell_count"],
            "unit_total_single_type_cells": row["unit_total_single"],
            "unit_total_all_type_cells": row["unit_total_all"],
            "af_quantity": row["af_quantity"],
            "summary": meta.get("summary") or {},
            "warnings": warnings if isinstance(warnings, list) else [],
            "created_at": row["created_at"],
            "review_required": True,
            "writes_production_dimensions": False,
        }

    @staticmethod
    def _schedule_public_observation(row) -> dict:
        def parsed(key, fallback):
            try:
                value = json.loads(row[key] or fallback)
            except (TypeError, ValueError):
                return {} if fallback == "{}" else []
            return value

        return {
            "id": row["id"],
            "run_id": row["run_id"],
            "document_id": row["document_id"],
            "page": row["page"],
            "code": row["code"],
            "kind": row["kind"],
            "value_mm": row["value_mm"],
            "unit": row["unit"],
            "level_text": row["level_text"],
            "scope": row["scope"],
            "interpretation": row["interpretation"],
            "method": row["method"],
            "ocr_conf": row["ocr_conf"],
            "bbox": parsed("bbox", "{}"),
            "bbox_space": row["bbox_space"],
            "crop_url": row["crop_url"],
            "cell": row["cell"],
            "shared_cell": bool(row["shared_cell"]),
            "category": row["category"],
            "is_door": bool(row["is_door"]),
            "status": row["status"],
            "review_required": bool(row["review_required"]),
            "flags": parsed("flags", "[]"),
            "note": row["note"],
            "ocr_excerpt": row["ocr_excerpt"],
        }

    def _schedule_observations(self, document_id: str, page=None,
                               run_id=None, limit: int = 800):
        if run_id is not None and page is None:
            rows = self._read(lambda connection: connection.execute(
                "SELECT * FROM drawing_observations WHERE document_id=? AND run_id=?"
                " ORDER BY page, cell, code, kind, rowid LIMIT ?",
                (document_id, run_id, limit),
            ).fetchall())
        elif run_id is not None:
            rows = self._read(lambda connection: connection.execute(
                "SELECT * FROM drawing_observations WHERE document_id=? AND run_id=?"
                " AND page=? ORDER BY cell, code, kind, rowid LIMIT ?",
                (document_id, run_id, int(page), limit),
            ).fetchall())
        elif page is None:
            rows = self._read(lambda connection: connection.execute(
                "SELECT * FROM drawing_observations WHERE document_id=?"
                " ORDER BY page, cell, code, kind, rowid LIMIT ?",
                (document_id, limit),
            ).fetchall())
        else:
            rows = self._read(lambda connection: connection.execute(
                "SELECT * FROM drawing_observations WHERE document_id=? AND page=?"
                " ORDER BY cell, code, kind, rowid LIMIT ?",
                (document_id, int(page), limit),
            ).fetchall())
        return [self._schedule_public_observation(row) for row in rows]

    @staticmethod
    def _latest_schedule_row(connection, document_id: str):
        return connection.execute(
            "SELECT * FROM drawing_schedule_runs WHERE document_id=?"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (document_id,),
        ).fetchone()

    def _schedule_eligibility(self, row, path) -> dict:
        module = self._schedule_module()
        try:
            eligibility = module.inspect_document(str(path))
        except Exception as exc:
            eligibility = {
                "eligible": False,
                "reasons": [f"Pemeriksaan bentuk jadwal gagal: {exc}"],
                "pages": [],
                "page_count": None,
                "type_entries": 0,
                "method": "pdf_text_layer_type_row",
            }
        if self.document_role(row["name"], row["kind"]) == "af":
            eligibility["eligible"] = False
            eligibility["pages"] = []
            eligibility.setdefault("reasons", []).append(
                "Dokumen AF adalah metadata penawaran, bukan jadwal gambar."
            )
        return eligibility

    def _schedule_payload(self, document_id: str, page=None) -> dict:
        row, path = self._drawing_document(document_id)
        eligibility = self._schedule_eligibility(row, path)
        run_row = self._read(lambda connection: self._latest_schedule_row(
            connection, document_id))
        run_id = run_row["id"] if run_row is not None else None
        observations = (self._schedule_observations(
            document_id, page, run_id=run_id) if run_id else [])
        return {
            "document_id": document_id,
            "eligibility": eligibility,
            "run": self._schedule_public_run(run_row),
            "observations": observations,
            "method": "original_pdf_vector_grid_plus_bounded_ocr",
            "caveats": [
                "Observasi gambar, bukan nilai produksi: lebar tidak masuk "
                "width_mm/leaf_widths_mm item.",
                "Bukaan vs kusen belum dibedakan; review manusia wajib.",
                "H.+x.xxx adalah level elevasi, bukan tinggi terukur.",
                "Kode W adalah jendela, bukan pintu.",
                "Jumlah sel TYPE gabungan tidak dijumlahkan otomatis.",
                "Tidak ada harga otomatis.",
            ],
        }

    def schedule_get(self, document_id: str) -> dict:
        return self._schedule_payload(document_id)

    def schedule_analysis(self, document_id: str, payload: dict) -> dict:
        module = self._schedule_module()
        payload = payload if isinstance(payload, dict) else {}
        row, path = self._drawing_document(document_id)
        if path.suffix.lower() != ".pdf":
            raise ApiError(422, "schedule_not_eligible",
                           "Analisis jadwal hanya untuk PDF asli.",
                           details={"reasons": ["Bukan PDF."]})
        eligibility = self._schedule_eligibility(row, path)
        if not eligibility.get("eligible"):
            raise ApiError(
                422, "schedule_not_eligible",
                "Dokumen ini tidak berbentuk jadwal pintu/jendela yang didukung.",
                details={"reasons": eligibility.get("reasons") or []},
            )
        eligible_pages = [int(page) for page in eligibility.get("pages") or []]
        raw_pages = payload.get("pages")
        if raw_pages is None:
            pages = eligible_pages[:3]
        else:
            if not isinstance(raw_pages, list) or not raw_pages:
                raise ApiError(400, "validation_error",
                               "pages harus daftar halaman yang tidak kosong.",
                               details={"field": "pages"})
            if len(raw_pages) > 3:
                raise ApiError(400, "validation_error",
                               "pages maksimal 3 halaman per analisis.",
                               details={"field": "pages"})
            pages = []
            for value in raw_pages:
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ApiError(400, "validation_error",
                                   "pages harus bilangan bulat.",
                                   details={"field": "pages"})
                if value in pages:
                    raise ApiError(400, "validation_error",
                                   "pages tidak boleh berisi duplikat.",
                                   details={"field": "pages"})
                if value not in eligible_pages:
                    raise ApiError(
                        422, "schedule_page_not_eligible",
                        f"Halaman {value} tidak memiliki baris TYPE jadwal.",
                        details={"eligible_pages": eligible_pages},
                    )
                pages.append(value)
        if not pages:
            raise ApiError(422, "schedule_not_eligible",
                           "Tidak ada halaman jadwal yang dapat dianalisis.")

        run_id = new_id("run")
        crops_root = self.config.db_path.parent / "drawing_crops"
        crop_dir = crops_root / document_id / run_id
        crop_dir.mkdir(parents=True, exist_ok=True)
        analysis = module.analyze_document(
            str(path), pages, crop_dir,
            timeout=float(self.config.schedule_analysis_timeout_seconds),
        )
        results = analysis.get("results") or []
        failures = analysis.get("failures") or []
        converted = module.observations_from_probe(
            results,
            project_id=row["project_id"],
            document_id=document_id,
            run_id=run_id,
            crop_dir=f"{document_id}/{run_id}",
        )
        observations = converted["observations"]
        summary = converted["summary"]
        warnings = list(converted.get("warnings") or [])
        for failure in failures:
            warnings.append(
                f"Halaman {failure.get('page')}: {failure.get('error')}"
            )
        if analysis.get("timed_out"):
            warnings.append(
                "Anggaran waktu analisis habis; hasil parsial disimpan."
            )
        project_row = self._read(lambda connection: connection.execute(
            "SELECT af_quantity FROM projects WHERE id=?", (row["project_id"],)
        ).fetchone())
        af_quantity = project_row["af_quantity"] if project_row else None
        if af_quantity is not None:
            warnings.append(
                "AF quantity %s vs baris TYPE gambar: %s unit pada sel bertipe "
                "tunggal, %s unit pada semua sel termasuk sel gabungan. "
                "Rekonsiliasi cakupan AF-vs-gambar TIDAK otomatis."
                % (af_quantity, summary["unit_total_single_type_cells"],
                   summary["unit_total_all_type_cells"])
            )
        if results and failures:
            status = "partial"
        elif results:
            status = "completed"
        else:
            status = "failed"
        if summary.get("shared_cell_codes"):
            warnings.append(
                "Sel TYPE gabungan (%s) disimpan per kode; jangan menjumlahkan "
                "menjadi satu total pintu." % ", ".join(summary["shared_cell_codes"])
            )
        width_count = sum(1 for item in observations
                          if item["kind"] in ("width", "window_width")
                          and item["value_mm"] is not None)
        level_count = sum(1 for item in observations if item["kind"] == "level")
        shared_cell_count = sum(
            1 for item in observations
            if item["kind"] == "quantity" and item["shared_cell"]
        )
        now = utc_now()
        meta = {
            "summary": summary,
            "analysis": {
                "pages_done": analysis.get("pages_done") or [],
                "failures": failures,
                "timed_out": bool(analysis.get("timed_out")),
                "timeout_seconds": float(self.config.schedule_analysis_timeout_seconds),
            },
            "eligibility": eligibility,
        }
        self._write(lambda connection: self._insert_schedule_run(
            connection, run_id, row, status, pages, summary, warnings,
            af_quantity, max(0, width_count), level_count, shared_cell_count,
            meta, observations, now,
        ))
        run_row = self._read(lambda connection: connection.execute(
            "SELECT * FROM drawing_schedule_runs WHERE id=?", (run_id,)
        ).fetchone())
        return {
            "run": self._schedule_public_run(run_row),
            "eligibility": eligibility,
            "observations": self._schedule_observations(
                document_id, run_id=run_id),
            "summary": summary,
            "warnings": warnings,
            "review_required": True,
            "writes_production_dimensions": False,
        }

    @staticmethod
    def _insert_schedule_run(connection, run_id, document_row, status, pages,
                             summary, warnings, af_quantity, width_count,
                             level_count, shared_cell_count, meta,
                             observations, now):
        connection.execute(
            "INSERT INTO drawing_schedule_runs (id, project_id, document_id,"
            " status, method, pages, page_count, panel_count, width_count,"
            " level_count, shared_cell_count, unit_total_single, unit_total_all,"
            " af_quantity, warnings, meta, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                run_id, document_row["project_id"], document_row["id"], status,
                "original_pdf_vector_grid_plus_bounded_ocr",
                _json_dumps(sorted(int(page) for page in pages)),
                len(pages), int(summary.get("panel_count") or 0), width_count,
                level_count, shared_cell_count,
                summary.get("unit_total_single_type_cells"),
                summary.get("unit_total_all_type_cells"),
                af_quantity, _json_dumps(warnings), _json_dumps(meta), now,
            ),
        )
        for item in observations:
            connection.execute(
                "INSERT INTO drawing_observations (id, run_id, project_id,"
                " document_id, page, code, kind, value_mm, unit, level_text,"
                " scope, interpretation, method, ocr_conf, bbox, bbox_space,"
                " crop_path, crop_url, cell, shared_cell, category, is_door,"
                " status, review_required, flags, note, ocr_excerpt, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    new_id("obs"), run_id, item["project_id"],
                    item["document_id"], item["page"], item.get("code"),
                    item["kind"], item.get("value_mm"), item.get("unit"),
                    item.get("level_text"), item.get("scope"),
                    item.get("interpretation"), item.get("method"),
                    item.get("ocr_conf"),
                    _json_dumps(item.get("bbox") or {}),
                    item.get("bbox_space"), item.get("crop"),
                    item.get("crop_url"), item.get("cell"),
                    1 if item.get("shared_cell") else 0,
                    item.get("category"), 1 if item.get("is_door") else 0,
                    item.get("status") or "needs_review",
                    1 if item.get("review_required", True) else 0,
                    _json_dumps(item.get("flags") or []), item.get("note"),
                    item.get("ocr_excerpt"), now,
                ),
            )

    def schedule_crop_file(self, document_id: str, run_id: str, name: str):
        module = self._schedule_module()
        if not module.crop_name_valid(name):
            raise ApiError(404, "not_found", "Crop tidak ditemukan.")
        row = self._read(lambda connection: connection.execute(
            "SELECT * FROM drawing_schedule_runs WHERE id=? AND document_id=?",
            (run_id, document_id),
        ).fetchone())
        if row is None:
            raise ApiError(404, "not_found", "Crop tidak ditemukan.")
        crops_root = (self.config.db_path.parent / "drawing_crops").resolve()
        try:
            path = (crops_root / document_id / run_id / name).resolve()
        except OSError:
            raise ApiError(404, "not_found", "Crop tidak ditemukan.")
        if not (path == crops_root or crops_root in path.parents) or not path.is_file():
            raise ApiError(404, "not_found", "Crop tidak ditemukan.")
        return path, {"name": f"{document_id}-{name}"}

    # -- extraction --------------------------------------------------------
    def extract(self, project_id: str, payload: dict) -> dict:
        module = load_optional_module("extraction")
        if module is None or not hasattr(module, "extract_document"):
            raise ApiError(503, "extraction_unavailable", "Modul ekstraksi tidak tersedia.")
        document_id = payload.get("document_id") if isinstance(payload, dict) else None
        if document_id is not None and not isinstance(document_id, str):
            raise self._validation("document_id harus teks.", "document_id")
        document_ids = payload.get("document_ids") if isinstance(payload, dict) else None
        if document_ids is not None:
            if document_id:
                raise self._validation(
                    "Gunakan document_id atau document_ids, bukan keduanya.", "document_ids"
                )
            if not isinstance(document_ids, list) or not document_ids:
                raise self._validation("document_ids harus list tidak kosong.", "document_ids")
            if len(document_ids) > 50:
                raise self._validation("Maksimal 50 document_ids per permintaan.", "document_ids")
            cleaned = []
            for value in document_ids:
                if not isinstance(value, str) or not value.strip():
                    raise self._validation("Setiap document_ids harus teks.", "document_ids")
                if value not in cleaned:
                    cleaned.append(value)
            document_ids = cleaned
        if not self._extraction_semaphore.acquire(blocking=False):
            raise ApiError(
                409, "extraction_busy",
                "Ekstraksi lain masih berjalan. Coba lagi setelah selesai.",
            )
        try:
            return self._extract_locked(module, project_id, document_id, document_ids)
        finally:
            self._extraction_semaphore.release()

    def _extract_locked(self, module, project_id: str, document_id: str | None,
                        document_ids: list[str] | None = None) -> dict:
        def load(connection):
            self._require_project(connection, project_id)
            if document_ids:
                placeholders = ",".join("?" for _ in document_ids)
                found = connection.execute(
                    f"SELECT * FROM documents WHERE project_id=? AND id IN ({placeholders})",
                    (project_id, *document_ids),
                ).fetchall()
                by_id = {row["id"]: row for row in found}
                missing = [value for value in document_ids if value not in by_id]
                if missing:
                    raise ApiError(
                        404, "not_found", "Dokumen tidak ditemukan pada proyek ini.",
                        details={"document_ids": missing},
                    )
                rows = [by_id[value] for value in document_ids]
            elif document_id:
                rows = connection.execute(
                    "SELECT * FROM documents WHERE id=? AND project_id=?", (document_id, project_id)
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM documents WHERE project_id=? ORDER BY rowid", (project_id,)
                ).fetchall()
            existing = {
                row["fingerprint"] for row in connection.execute(
                    "SELECT fingerprint FROM items WHERE project_id=? AND fingerprint IS NOT NULL",
                    (project_id,),
                )
            }
            existing_codes = {
                self._normalise_code(row["code"]) for row in connection.execute(
                    "SELECT code FROM items WHERE project_id=?", (project_id,)
                )
            }
            existing_codes.discard("")
            existing_by_code = {}
            for row in connection.execute(
                "SELECT id, code, source_file, source_dimensions, evidence,"
                " width_mm, status, estimator_confirmed_at"
                " FROM items WHERE project_id=?",
                (project_id,),
            ):
                key = self._normalise_code(row["code"])
                if key and key not in existing_by_code:
                    existing_by_code[key] = row
            max_position = connection.execute(
                "SELECT COALESCE(MAX(position), -1) FROM items WHERE project_id=?", (project_id,)
            ).fetchone()[0]
            item_count = connection.execute(
                "SELECT COUNT(*) FROM items WHERE project_id=?", (project_id,)
            ).fetchone()[0]
            return rows, existing, existing_codes, existing_by_code, max_position, item_count

        (rows, existing_fingerprints, existing_codes, existing_by_code,
         max_position, item_count) = self._read(load)
        if document_id and not rows:
            raise ApiError(404, "not_found", "Dokumen tidak ditemukan pada proyek ini.")
        if not rows:
            return {"status": "empty", "added": [], "skipped_duplicates": 0,
                    "documents": [], "warnings": ["Proyek belum memiliki dokumen."]}

        results: list[dict] = []
        added: list[dict] = []
        warnings: list[str] = []
        skipped = 0
        position = max_position + 1
        truncated = 0
        pending_rows = []
        budget_exhausted = False
        items_capped = False
        budget_skipped_ids: list[str] = []

        if len(rows) > self.config.max_documents_per_extract:
            truncated = len(rows) - self.config.max_documents_per_extract
            pending_rows = list(rows[self.config.max_documents_per_extract:])
            rows = rows[: self.config.max_documents_per_extract]
            warning = (
                f"Dibatasi {self.config.max_documents_per_extract} dokumen per permintaan; "
                f"{truncated} dokumen menunggu batch berikutnya."
            )
            warnings.append(warning)

        deadline = time.monotonic() + max(0.1, float(self.config.extraction_deadline_seconds))

        def skipped_outcome(row, reason: str) -> dict:
            return {
                "document_id": row["id"], "name": row["name"], "status": "skipped",
                "method": None, "pages": row["pages"], "warnings": [reason],
            }

        for row_index, row in enumerate(rows):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                budget_exhausted = True
                for pending in rows[row_index:]:
                    budget_skipped_ids.append(pending["id"])
                    results.append(skipped_outcome(pending, "Batas waktu ekstraksi tercapai."))
                warnings.append(
                    f"Batas waktu ekstraksi {self.config.extraction_deadline_seconds}s tercapai; "
                    "sebagian dokumen tidak diproses."
                )
                break
            if items_capped:
                results.append(skipped_outcome(row, "Batas jumlah item proyek tercapai."))
                continue

            document_id_value = row["id"]
            document_source = self._document_public(row)
            outcome = {"document_id": document_id_value, "name": row["name"], "status": "ok",
                       "method": None, "pages": row["pages"], "warnings": []}
            try:
                path = self._resolve_document_path(row["path"])
                if not path.is_file():
                    raise FileNotFoundError(str(path))
                extracted = self._extract_with_deadline(
                    module, str(path), max(0.05, deadline - time.monotonic())
                )
                if not isinstance(extracted, dict):
                    raise ValueError("hasil ekstraksi bukan objek")
            except ApiError:
                # Capacity refusal is not a failed document parse.
                raise
            except Exception as exc:
                outcome["status"] = "error"
                outcome["error"] = f"{exc.__class__.__name__}: {exc}"
                outcome["warnings"].append(f"Ekstraksi gagal: {exc}")
                warnings.append(f"{row['name']}: ekstraksi gagal ({exc}).")
                failed_at = utc_now()
                self._write(lambda connection: connection.execute(
                    "UPDATE documents SET extraction_method=NULL, extraction_status='error',"
                    " extraction_chars=0, extraction_warnings=?, extracted_at=?"
                    " WHERE id=?",
                    (_json_dumps(outcome["warnings"]), failed_at, document_id_value),
                ))
                results.append(outcome)
                continue

            outcome["method"] = extracted.get("method")
            pages = extracted.get("pages")
            if isinstance(pages, int) and not isinstance(pages, bool) and pages >= 0:
                outcome["pages"] = pages
                self._write(lambda connection: connection.execute(
                    "UPDATE documents SET pages=? WHERE id=?", (pages, document_id_value)
                ))
            outcome_warnings = extracted.get("warnings") or []
            role = self.document_role(row["name"], row["kind"])
            outcome["role"] = role
            if isinstance(outcome_warnings, list):
                outcome_warnings = [str(warning) for warning in outcome_warnings]
                if role == "af":
                    filtered = [
                        warning for warning in outcome_warnings
                        if not self._looks_door_parser_warning(warning)
                    ]
                    if len(filtered) != len(outcome_warnings):
                        filtered.append(
                            "Dokumen AF dibaca sebagai metadata penawaran; kode pintu "
                            "tidak diharapkan dari dokumen ini."
                        )
                    outcome_warnings = filtered
                outcome["warnings"].extend(outcome_warnings)
                warnings.extend(f"{row['name']}: {warning}" for warning in outcome_warnings)

            candidates = extracted.get("candidates") or []
            if not isinstance(candidates, list):
                candidates = []
                outcome["warnings"].append("Kandidat bukan list; diabaikan.")
            if role == "drawing" and candidates:
                enhancer = getattr(self._af_module(), "attach_drawing_evidence", None)
                if callable(enhancer):
                    try:
                        enriched, geometry = enhancer(candidates, str(path))
                        if isinstance(enriched, list):
                            candidates = enriched
                        if isinstance(geometry, dict):
                            outcome["drawing_evidence"] = geometry
                            if geometry.get("error"):
                                outcome["warnings"].append(
                                    f"Bukti geometri gambar tidak terbaca: {geometry['error']}"
                                )
                    except Exception:
                        LOGGER.debug("attach_drawing_evidence gagal", exc_info=True)
                        outcome["warnings"].append(
                            "Bukti geometri gambar tidak dapat dilampirkan; "
                            "dimensi tetap dari teks gambar."
                        )
            if role == "drawing" and candidates:
                try:
                    dimension_module = self._dimension_module()
                    candidates, dimension_report = dimension_module.attach_dimension_evidence(
                        candidates, str(path)
                    )
                    if isinstance(dimension_report, dict):
                        outcome["dimension_evidence"] = dimension_report
                        for warning in dimension_report.get("warnings") or []:
                            outcome["warnings"].append(warning)
                except Exception:
                    LOGGER.debug("attach_dimension_evidence gagal", exc_info=True)
                    outcome["warnings"].append(
                        "Bukti garis dimensi tidak dapat dilampirkan; "
                        "dimensi tetap dari judul gambar."
                    )
            text_value = extracted.get("text")
            text_chars = len(text_value) if isinstance(text_value, str) else 0
            if text_chars == 0 and not candidates:
                reading_status = "unreadable"
            elif text_chars < 40:
                reading_status = "partial"
            else:
                reading_status = "ok"
            outcome["reading_status"] = reading_status
            if role == "af" and text_chars > 0:
                outcome["result_status"] = "metadata"
                try:
                    af_summary = self._capture_af_scope(
                        project_id, row, text_value if isinstance(text_value, str) else ""
                    )
                    outcome["af_scope"] = {
                        key: af_summary.get(key)
                        for key in ("item_count", "applied_fields",
                                    "conflicted_items", "excluded_items", "unknown_items")
                    }
                except Exception as exc:
                    LOGGER.exception("Ekstraksi lingkup AF gagal")
                    outcome["warnings"].append(f"Lingkup AF tidak terbaca: {exc}")
                # AF is quotation metadata, not a door schedule. Its product
                # summary repeats the same codes as the drawing, so inserting
                # candidates here would double Data Pintu. The AF still supplies
                # scope defaults and its own quantity above.
                if candidates:
                    candidates = []
                    note = (
                        "Kode pintu pada dokumen AF tidak dijadikan item Data Pintu; "
                        "AF hanya memasok default lingkup dan jumlah AF."
                    )
                    outcome["warnings"].append(note)
                    warnings.append(f"{row['name']}: {note}")
            elif reading_status == "unreadable":
                outcome["result_status"] = "unreadable"
            elif reading_status == "partial":
                outcome["result_status"] = "partial"
            else:
                outcome["result_status"] = "ok"
            outcome["text_chars"] = text_chars
            read_at = utc_now()
            self._write(lambda connection: connection.execute(
                "UPDATE documents SET extraction_method=?, extraction_status=?,"
                " extraction_chars=?, extraction_warnings=?, extracted_at=?"
                " WHERE id=?",
                (
                    outcome.get("method"), reading_status, text_chars,
                    _json_dumps(outcome["warnings"]), read_at, document_id_value,
                ),
            ))
            if len(candidates) > self.config.max_candidates_per_document:
                candidates = candidates[: self.config.max_candidates_per_document]
                warning = f"Dibatasi {self.config.max_candidates_per_document} kandidat per dokumen."
                outcome["warnings"].append(warning)
                warnings.append(f"{row['name']}: {warning}")

            document_added = 0
            for candidate in candidates:
                if item_count >= self.config.max_items:
                    if not items_capped:
                        warning = f"Dibatasi {self.config.max_items} item per proyek."
                        outcome["warnings"].append(warning)
                        warnings.append(warning)
                    items_capped = True
                    break
                item = self._candidate_to_item(candidate, document_source, position)
                if item is None:
                    continue
                code_key = self._normalise_code(item.get("code"))
                if code_key and code_key in existing_codes:
                    existing_row = existing_by_code.get(code_key)
                    if existing_row is not None:
                        self._write(lambda connection, existing_row=existing_row, item=item:
                                    self._enrich_existing_item(connection, existing_row, item, utc_now()))
                    skipped += 1
                    continue
                fingerprint = item.pop("fingerprint")
                if fingerprint in existing_fingerprints:
                    skipped += 1
                    continue
                try:
                    self._write(lambda connection, item=item, fingerprint=fingerprint: self._insert_item(
                        connection, project_id, position, {**item, "fingerprint": fingerprint}, utc_now()
                    ))
                except sqlite3.IntegrityError:
                    skipped += 1
                    existing_fingerprints.add(fingerprint)
                    continue
                existing_fingerprints.add(fingerprint)
                if code_key:
                    existing_codes.add(code_key)
                position += 1
                item_count += 1
                document_added += 1
                added.append({**item, "id": item["id"]})

            outcome["added"] = document_added
            results.append(outcome)

        # AF may be extracted before or after the drawings in the same request.
        # Re-apply the latest scope so order does not decide whether defaults
        # reach Data Pintu; values are only filled when the item field is empty.
        try:
            self._reapply_af_profile(project_id)
        except Exception:
            LOGGER.exception("Penerapan ulang default AF gagal")

        if added:
            now = utc_now()
            self._write(lambda connection: self._invalidate_approval(connection, project_id, now))
        if results:
            review_now = utc_now()
            self._write(lambda connection: self._invalidate_review(connection, project_id, review_now))

        errors = [result for result in results if result["status"] == "error"]
        unreadable = [
            result for result in results if result.get("result_status") == "unreadable"
        ]
        pending_document_ids = [
            row["id"] for row in pending_rows
        ] + budget_skipped_ids
        pending_documents = [
            {"document_id": row["id"], "name": row["name"]}
            for row in pending_rows
        ]
        if not errors and not unreadable and not pending_document_ids:
            status = "partial" if items_capped else "ok"
        elif errors and len(errors) == len(results) and not pending_document_ids:
            status = "error"
        else:
            status = "partial"
        summary = {
            "processed": len([item for item in results if item["status"] != "skipped"]),
            "ok": len([item for item in results if item.get("result_status") == "ok"]),
            "partial": len([item for item in results if item.get("result_status") == "partial"]),
            "unreadable": len(unreadable),
            "metadata": len([item for item in results if item.get("result_status") == "metadata"]),
            "errors": len(errors),
            "pending": len(pending_document_ids),
        }
        return {
            "status": status,
            "added": added,
            "skipped_duplicates": skipped,
            "documents": results,
            "warnings": warnings,
            "pending_document_ids": pending_document_ids,
            "pending_documents": pending_documents,
            "processed_document_ids": [item["document_id"] for item in results],
            "batch": {
                "limit": self.config.max_documents_per_extract,
                "processed": len([item for item in results if item["status"] != "skipped"]),
                "pending": len(pending_document_ids),
                "total": len(results) + len(pending_rows),
            },
            "summary": summary,
        }

    def _extract_with_deadline(self, module, path: str, timeout: float):
        """Run one extractor call without letting it exceed the request budget."""
        box: dict[str, Any] = {}
        finished = threading.Event()

        def target():
            try:
                box["value"] = module.extract_document(path)
            except BaseException as exc:  # pass the original failure to the caller
                box["error"] = exc
            finally:
                pass  # completion is published after releasing parser capacity

        if not self._parser_capacity.acquire(blocking=False):
            raise ApiError(409, "parser_busy", "Pemrosesan dokumen sebelumnya masih berjalan.")
        def guarded_target():
            try:
                target()
            finally:
                self._parser_capacity.release()
                finished.set()
        worker = threading.Thread(target=guarded_target, name="daiken-extract", daemon=True)
        try:
            worker.start()
        except BaseException:
            self._parser_capacity.release()
            raise
        if not finished.wait(max(0.01, timeout)):
            raise TimeoutError("Batas waktu ekstraksi dokumen tercapai.")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _candidate_to_item(self, candidate, document: dict, position: int):
        if not isinstance(candidate, dict):
            return None
        evidence = candidate.get("evidence")
        evidence = evidence if isinstance(evidence, dict) else {}
        candidate_source = candidate.get("source")
        candidate_source = candidate_source if isinstance(candidate_source, dict) else {}
        source_file = self._optional_text(evidence.get("file")) or self._optional_text(
            candidate_source.get("file")
        ) or self._optional_text(candidate.get("source_file")) or document["name"]
        document_name = self._optional_text(document.get("name"))
        if document_name and re.fullmatch(
            r"[0-9a-f]{32}\.(?:pdf|png|jpe?g|tiff?|webp)", str(source_file or ""), re.I
        ):
            source_file = document_name
        source_page = (
            self._seed_integer(evidence.get("page"))
            or self._seed_integer(candidate_source.get("page"))
            or self._seed_integer(candidate.get("page"))
        )
        source_dimensions = self._clean_source_dimensions(candidate.get("source_dimensions"))
        if source_dimensions.get("source") and document_name:
            source_dimensions["source"]["file"] = document_name
        item = {
            "id": new_id("itm"),
            "code": self._optional_text(candidate.get("code")),
            "description": self._optional_text(candidate.get("description")),
            "quantity": self._seed_number(candidate.get("quantity")),
            "quantity_unit": self._clean_quantity_unit(candidate.get("quantity_unit")),
            "width_mm": self._seed_number(candidate.get("width_mm")),
            "height_mm": self._seed_number(candidate.get("height_mm")),
            "thickness_mm": self._seed_number(candidate.get("thickness_mm")),
            "leaf_widths_mm": [
                value for value in (candidate.get("leaf_widths_mm") or [])
                if _is_number(value) and value > 0
            ],
            "core": self._optional_text(candidate.get("core")),
            "substrate": self._optional_text(candidate.get("substrate")),
            "finishing": self._optional_text(candidate.get("finishing")),
            "scope": self._optional_text(candidate.get("scope")),
            "status": ITEM_STATUS_CANDIDATE,
            "source": {**candidate_source, "file": source_file, "page": source_page},
            "source_dimensions": source_dimensions,
            "evidence": self._clean_evidence({
                **evidence,
                "file": source_file,
                "page": evidence.get("page") or source_page,
            }),
            "historical": {"unit_price": None, "total_price": None},
            "components": [],
        }
        # Reading completeness is derived from actual values, never from a
        # confidence score.  The extract response keeps it so the UI can show
        # partial rows immediately after extraction.
        incomplete_fields = [
            field for field in ("code", "quantity", "width_mm", "height_mm")
            if item.get(field) in (None, "")
        ]
        item["reading_state"] = "partial" if incomplete_fields else "complete"
        item["incomplete_fields"] = incomplete_fields
        item["fingerprint"] = self._fingerprint(item)
        return item

    @staticmethod
    def _optional_text(value):
        if value is None:
            return None
        text = str(value).strip()
        return text[:300] or None

    # -- rules -------------------------------------------------------------
    def rules_payload(self) -> dict:
        def run(connection):
            rules = self._load_rules(connection)
            return rules
        rules = self._read(run)
        approved = sum(1 for rule in rules if rule.get("status") == "approved")
        notice = (
            "Menyetujui aturan tidak otomatis menyetujui komponen harga. "
            "Setiap komponen tetap harus disetujui eksplisit sebelum harga dihitung."
        )
        return {
            "rules": rules,
            "approved_count": approved,
            "draft_count": len(rules) - approved,
            "count": len(rules),
            "pricing": {"auto_applied": False, "notice": notice},
            "notice": notice,
        }

    def update_rules(self, payload: dict) -> dict:
        if not isinstance(payload, dict) or not isinstance(payload.get("rules"), list):
            raise self._validation("Body harus berisi 'rules' berupa list.", "rules")
        incoming = payload["rules"]
        if not incoming:
            raise self._validation("'rules' tidak boleh kosong.", "rules")
        try:
            raw_size = len(
                json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            )
        except (TypeError, ValueError) as exc:
            raise self._validation(f"Payload rules bukan JSON valid: {exc}", "rules") from exc
        if raw_size > RULES_PAYLOAD_BYTES_LIMIT:
            raise self._validation(
                f"Payload rules melebihi {RULES_PAYLOAD_BYTES_LIMIT} byte.",
                "rules",
            )
        if _has_unsafe_number(payload):
            raise self._validation(
                "Payload rules memuat angka non-finite atau melebihi batas 53 bit.",
                "rules",
            )
        if _json_depth(payload, RULE_NESTING_DEPTH_LIMIT) > RULE_NESTING_DEPTH_LIMIT:
            raise self._validation(
                f"Payload rules maksimal {RULE_NESTING_DEPTH_LIMIT} level bersarang.",
                "rules",
            )

        def run(connection):
            states = {
                row["id"]: {"id": row["id"], "key": row["key"], "status": row["status"], "data": row["data"]}
                for row in connection.execute("SELECT * FROM rules")
            }
            by_key = {state["key"]: rule_id for rule_id, state in states.items()}
            total = len(states)
            updated: list[str] = []
            for index, raw in enumerate(incoming):
                field_prefix = f"rules[{index}]"
                if not isinstance(raw, dict):
                    raise self._validation(f"{field_prefix} harus objek.", field_prefix)
                rule_id = raw.get("id")
                key = raw.get("key")
                existing = states.get(rule_id) if isinstance(rule_id, str) else None
                if existing is None and isinstance(key, str) and key.strip():
                    existing = states.get(by_key.get(key.strip()))
                if existing is not None:
                    rule_id = existing["id"]
                    key = key.strip() if isinstance(key, str) and key.strip() else existing["key"]
                else:
                    if not isinstance(key, str) or not key.strip():
                        raise self._validation(f"{field_prefix}.key wajib diisi.", f"{field_prefix}.key")
                    rule_id = str(rule_id or new_id("rule"))
                    total += 1
                if total > self.config.max_rules:
                    raise self._validation(f"Maksimal {self.config.max_rules} aturan.", "rules")
                key = key.strip()
                if len(key) > 100:
                    raise self._validation(f"{field_prefix}.key terlalu panjang.", f"{field_prefix}.key")
                owner = by_key.get(key)
                if owner is not None and owner != rule_id:
                    raise self._validation(f"key aturan duplikat: {key}", f"{field_prefix}.key")
                if len(rule_id) > 100 or any(ch in rule_id for ch in "\r\n/\\\x00"):
                    raise self._validation(f"{field_prefix}.id tidak valid.", f"{field_prefix}.id")

                status = raw.get("status")
                if status is None:
                    status = existing["status"] if existing is not None else "draft"
                else:
                    status = str(status).strip().casefold()
                if status not in RULE_STATUSES:
                    raise self._validation(
                        f"{field_prefix}.status harus 'draft' atau 'approved'.", f"{field_prefix}.status"
                    )
                data = {}
                if existing is not None:
                    try:
                        data = json.loads(existing["data"])
                    except ValueError:
                        data = {}
                    if not isinstance(data, dict):
                        data = {}
                for field_name, value in raw.items():
                    if field_name in ("id", "key", "status", "updated_at"):
                        continue
                    data[field_name] = value
                data.update({"id": rule_id, "key": key, "status": status})
                if _json_depth(data, RULE_NESTING_DEPTH_LIMIT) > RULE_NESTING_DEPTH_LIMIT:
                    raise self._validation(
                        f"{field_prefix} maksimal {RULE_NESTING_DEPTH_LIMIT} level bersarang.",
                        field_prefix,
                    )
                component_count = _count_rule_components(data)
                if component_count > RULE_COMPONENTS_PER_RULE_LIMIT:
                    raise self._validation(
                        f"{field_prefix}.components maksimal "
                        f"{RULE_COMPONENTS_PER_RULE_LIMIT} komponen.",
                        f"{field_prefix}.components",
                    )
                try:
                    encoded = _json_dumps(data)
                except (TypeError, ValueError) as exc:
                    raise self._validation(f"{field_prefix} bukan JSON valid: {exc}", field_prefix) from exc
                if len(encoded.encode("utf-8")) > RULES_PAYLOAD_BYTES_LIMIT:
                    raise self._validation(
                        f"{field_prefix} melebihi {RULES_PAYLOAD_BYTES_LIMIT} byte.",
                        field_prefix,
                    )
                now = utc_now()
                connection.execute(
                    "INSERT INTO rules (id, key, status, data, updated_at) VALUES (?, ?, ?, ?, ?)"
                    " ON CONFLICT(id) DO UPDATE SET key=excluded.key, status=excluded.status,"
                    " data=excluded.data, updated_at=excluded.updated_at",
                    (rule_id, key, status, encoded, now),
                )
                states[rule_id] = {"id": rule_id, "key": key, "status": status, "data": encoded}
                by_key[key] = rule_id
                updated.append(rule_id)

            total_components = 0
            for state in states.values():
                try:
                    stored = json.loads(state["data"])
                except (TypeError, ValueError):
                    stored = {}
                total_components += _count_rule_components(stored)
            if total_components > RULE_COMPONENTS_TOTAL_LIMIT:
                raise self._validation(
                    f"Total komponen seluruh aturan maksimal {RULE_COMPONENTS_TOTAL_LIMIT}.",
                    "rules",
                )
            if updated:
                self._invalidate_all_approvals(connection, utc_now())
                self._invalidate_all_reviews(connection, utc_now())
            return updated

        updated = self._write(run)
        result = self.rules_payload()
        result["updated"] = updated
        return result

    # -- pricelist catalog -------------------------------------------------
    PRICELIST_STATUSES = ("extracted", "reviewed")
    PRICELIST_ISSUE_ID = "ISS-GLOBAL-PRICELIST"

    @staticmethod
    def _pricelist_public(row) -> dict:
        meta = _json_dict_or_empty(row["meta"])
        counts = meta.get("counts") or {}
        return {
            "id": row["id"],
            "title": row["title"],
            "issuer": row["issuer"],
            "ref": row["ref"],
            "status": row["status"],
            "issue_date": row["issue_date"],
            "valid_from": row["valid_from"],
            "valid_to": row["valid_to"],
            "source_file": row["source_file"],
            "page_count": row["page_count"],
            "method": row["method"],
            "file_sha256": row["file_sha256"],
            "raw_sha256": row["raw_sha256"],
            "counts": counts,
            "notes": meta.get("notes") or [],
            "warnings": meta.get("warnings") or [],
            "policy": meta.get("policy") or {},
            "reviewed_at": row["reviewed_at"],
            "reviewed_by": row["reviewed_by"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "source_url": f"/api/pricelists/{quote(row['id'])}/file",
            "internal_id_prefix": "KAT-2027-",
        }

    @staticmethod
    def _pricelist_entry_public(row) -> dict:
        data = _json_dict_or_empty(row["data"])
        if not data:
            data = {
                "id": row["id"],
                "category": row["category"],
                "section": row["section"],
                "page": row["page"],
                "label": row["label"],
                "unit": row["unit"],
                "rate": row["rate"],
                "rates": json.loads(row["rates"] or "[]"),
                "status": row["status"],
                "needs_review": bool(row["needs_review"]),
                "review_note": row["review_note"],
                "raw_text": row["raw_text"],
            }
        return data

    def list_pricelists(self) -> dict:
        def run(connection):
            rows = connection.execute(
                "SELECT * FROM pricelists ORDER BY created_at DESC, rowid DESC"
            ).fetchall()
            items = []
            for row in rows:
                public = self._pricelist_public(row)
                public["entry_count"] = connection.execute(
                    "SELECT COUNT(*) FROM pricelist_entries WHERE pricelist_id=?",
                    (row["id"],),
                ).fetchone()[0]
                items.append(public)
            return {"pricelists": items, "count": len(items)}

        return self._read(run)

    def get_pricelist(self, pricelist_id: str) -> dict:
        if not isinstance(pricelist_id, str) or not pricelist_id:
            raise ApiError(404, "not_found", "Pricelist tidak ditemukan.")
        row, entry_rows = self._read(lambda connection: (
            connection.execute(
                "SELECT * FROM pricelists WHERE id=?", (pricelist_id,)
            ).fetchone(),
            connection.execute(
                "SELECT * FROM pricelist_entries WHERE pricelist_id=? ORDER BY position",
                (pricelist_id,),
            ).fetchall(),
        ))
        if row is None:
            raise ApiError(404, "not_found", "Pricelist tidak ditemukan.")
        public = self._pricelist_public(row)
        pages = _json_list_or_empty(row["raw_text"])
        entries = [self._pricelist_entry_public(entry) for entry in entry_rows]
        return {
            "pricelist": {**public, "pages": pages, "raw_text": pages},
            "entries": entries,
            "entry_count": len(entries),
        }

    def import_pricelist(self, content_type: str, body: bytes) -> tuple[int, dict]:
        module = load_optional_module("pricelist")
        if module is None or not hasattr(module, "extract_pricelist"):
            raise ApiError(
                503, "pricelist_unavailable", "Modul impor pricelist tidak tersedia."
            )
        if "multipart/form-data" not in (content_type or "").lower():
            raise ApiError(
                415, "unsupported_media_type", "Impor pricelist harus multipart/form-data."
            )
        parts = self._parse_multipart(content_type, body)
        files = [(filename, payload, part_type) for filename, payload, part_type in parts if filename]
        if not files:
            raise ApiError(400, "invalid_multipart", "Tidak ada berkas pada unggahan.")
        if len(files) > 1:
            raise ApiError(
                400, "too_many_files",
                "Impor pricelist menerima satu berkas PDF per permintaan.",
                details={"received": len(files)},
            )
        filename, payload, part_type = files[0]
        if not payload:
            raise ApiError(400, "validation_error", "Berkas pricelist kosong.", details={"field": "file"})
        if len(payload) > self.config.max_upload_file_bytes:
            raise ApiError(
                413, "payload_too_large",
                "Berkas pricelist melebihi batas ukuran.",
                details={"max_upload_file_bytes": self.config.max_upload_file_bytes},
            )
        limit = getattr(module, "PRICELIST_MAX_BYTES", self.config.max_upload_file_bytes)
        if len(payload) > limit:
            raise ApiError(
                413, "payload_too_large",
                "Berkas pricelist melebihi batas modul impor.",
                details={"max_pricelist_bytes": limit},
            )
        detected = self._detect_kind(filename, payload, part_type)
        if detected is None or detected[0] != "pdf":
            raise ApiError(
                415, "unsupported_media_type",
                "Pricelist harus berupa berkas PDF yang valid.",
                details={"file": sanitize_display_name(filename)},
            )
        display_name = sanitize_display_name(filename)
        file_sha = hashlib.sha256(payload).hexdigest()

        existing = self._read(lambda connection: connection.execute(
            "SELECT * FROM pricelists WHERE file_sha256=?", (file_sha,)
        ).fetchone())
        if existing is not None:
            return 200, {
                "pricelist": self._pricelist_public(existing),
                "duplicate": True,
                "message": "Pricelist ini sudah pernah diimpor; katalog tersimpan dipakai ulang.",
            }

        stored_name = f"{uuid.uuid4().hex}.pdf"
        destination = self.config.uploads_dir / stored_name
        self._write_file(destination, payload)
        try:
            catalog = self._call_pricelist_extract(module, destination, display_name)
        except BaseException:
            destination.unlink(missing_ok=True)
            raise

        counts = catalog.get("counts") or {}
        notes = catalog.get("notes") or []
        warnings = catalog.get("warnings") or []
        policy = catalog.get("policy") or {}
        pricelist_id = new_id("pls")
        now = utc_now()

        def run(connection):
            connection.execute(
                "INSERT INTO pricelists (id, title, issuer, ref, status, issue_date,"
                " valid_from, valid_to, source_file, source_path, page_count, file_sha256,"
                " raw_sha256, method, raw_text, meta, reviewed_at, reviewed_by, created_at,"
                " updated_at) VALUES (?, ?, ?, ?, 'extracted', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL,"
                " NULL, ?, ?)",
                (
                    pricelist_id,
                    str(catalog.get("title") or display_name)[:200],
                    self._optional_text(catalog.get("issuer")),
                    self._optional_text(catalog.get("ref")),
                    catalog.get("issue_date"),
                    catalog.get("valid_from"),
                    catalog.get("valid_to"),
                    display_name,
                    str(destination.resolve()),
                    int(catalog.get("page_count") or 0),
                    file_sha,
                    catalog.get("raw_sha256"),
                    self._optional_text(catalog.get("method")),
                    _json_dumps(catalog.get("pages") or []),
                    _json_dumps({
                        "counts": counts,
                        "notes": notes,
                        "warnings": warnings,
                        "policy": policy,
                    }),
                    now,
                    now,
                ),
            )
            for entry in catalog.get("entries") or []:
                connection.execute(
                    "INSERT INTO pricelist_entries (pricelist_id, id, position, category,"
                    " section, page, label, unit, rate, rates, status, needs_review,"
                    " review_note, raw_text, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        pricelist_id,
                        entry["id"],
                        int(entry.get("position") or 0),
                        entry["category"],
                        entry.get("section"),
                        int(entry.get("page") or 0),
                        entry["label"],
                        entry.get("unit"),
                        entry.get("rate"),
                        _json_dumps(entry.get("rates") or []),
                        entry.get("status") or "extracted",
                        1 if entry.get("needs_review") else 0,
                        entry.get("review_note"),
                        entry.get("raw_text"),
                        _json_dumps(entry),
                    ),
                )
            return pricelist_id

        try:
            self._write(run)
        except BaseException:
            destination.unlink(missing_ok=True)
            raise
        created = self._read(lambda connection: connection.execute(
            "SELECT * FROM pricelists WHERE id=?", (pricelist_id,)
        ).fetchone())
        return 201, {
            "pricelist": self._pricelist_public(created),
            "duplicate": False,
            "message": (
                f"Pricelist diimpor: {counts.get('entries', 0)} entri, "
                f"{counts.get('priced_alternatives', 0)} harga alternatif."
            ),
        }

    def _call_pricelist_extract(self, module, path: Path, display_name: str) -> dict:
        box: dict[str, Any] = {}
        finished = threading.Event()

        def target():
            try:
                box["value"] = module.extract_pricelist(str(path), source_name=display_name)
            except BaseException as exc:  # surface the original failure
                box["error"] = exc
            finally:
                pass  # completion is published after releasing parser capacity

        if not self._parser_capacity.acquire(blocking=False):
            raise ApiError(409, "parser_busy", "Pemrosesan dokumen sebelumnya masih berjalan.")
        def guarded_target():
            try:
                target()
            finally:
                self._parser_capacity.release()
                finished.set()
        worker = threading.Thread(target=guarded_target, name="daiken-pricelist", daemon=True)
        try:
            worker.start()
        except BaseException:
            self._parser_capacity.release()
            raise
        if not finished.wait(max(1.0, float(self.config.extraction_deadline_seconds))):
            raise ApiError(
                504, "pricelist_timeout", "Ekstraksi pricelist melebihi batas waktu."
            )
        if "error" in box:
            error = box["error"]
            code = getattr(error, "code", "pricelist_invalid")
            message = getattr(error, "message", str(error))
            details = getattr(error, "details", None)
            if code in ("pricelist_too_large",):
                raise ApiError(413, code, message, details=details)
            if code in ("pricelist_unreadable", "pricelist_missing", "pricelist_empty"):
                raise ApiError(422, code, message, details=details)
            raise ApiError(422, code, message, details=details)
        catalog = box.get("value")
        if not isinstance(catalog, dict) or not isinstance(catalog.get("entries"), list):
            raise ApiError(
                422, "pricelist_invalid", "Hasil ekstraksi pricelist tidak valid."
            )
        if hasattr(module, "validate_catalog"):
            module.validate_catalog(catalog)
        return catalog

    def update_pricelist(self, pricelist_id: str, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        if "status" not in payload:
            raise self._validation("status wajib diisi (extracted/reviewed).", "status")
        status = payload.get("status")
        if status not in self.PRICELIST_STATUSES:
            raise self._validation(
                "status harus 'extracted' atau 'reviewed'.", "status"
            )
        reviewed_by = self._text(payload.get("reviewed_by"), "reviewed_by", max_length=200)
        now = utc_now()

        def run(connection):
            row = connection.execute(
                "SELECT * FROM pricelists WHERE id=?", (pricelist_id,)
            ).fetchone()
            if row is None:
                raise ApiError(404, "not_found", "Pricelist tidak ditemukan.")
            connection.execute(
                "UPDATE pricelists SET status=?, reviewed_at=?, reviewed_by=?, updated_at=?"
                " WHERE id=?",
                (
                    status,
                    now if status == "reviewed" else None,
                    reviewed_by if status == "reviewed" else None,
                    now,
                    pricelist_id,
                ),
            )
            return True

        self._write(run)
        result = self.get_pricelist(pricelist_id)
        return {"pricelist": result["pricelist"], "entries": result["entries"],
                "entry_count": result["entry_count"]}

    def pricelist_component(self, pricelist_id: str, payload: dict) -> dict:
        """Build one *draft, unapproved* component from a catalog entry.

        The server never approves or applies a catalog price by itself; the
        estimator still has to save and tick the component in the editor.
        """
        module = load_optional_module("pricelist")
        if module is None or not hasattr(module, "entry_component"):
            raise ApiError(
                503, "pricelist_unavailable", "Modul impor pricelist tidak tersedia."
            )
        if not isinstance(payload, dict):
            raise self._validation("Body harus objek JSON.", "body")
        entry_id = payload.get("entry_id")
        if not isinstance(entry_id, str) or not entry_id.strip():
            raise self._validation("entry_id wajib diisi.", "entry_id")
        quantity = payload.get("quantity", 1)
        if isinstance(quantity, bool) or not isinstance(quantity, (int, float)) \
                or not math.isfinite(quantity) or quantity <= 0 or quantity > 100000:
            raise self._validation(
                "quantity harus angka lebih dari 0 (maks. 100000).", "quantity"
            )
        rate = payload.get("rate")
        if rate is not None and (isinstance(rate, bool) or not isinstance(rate, int)):
            raise self._validation(
                "rate harus bilangan bulat rupiah atau dikosongkan.", "rate"
            )

        row = self._read(lambda connection: connection.execute(
            "SELECT data FROM pricelist_entries WHERE pricelist_id=? AND id=?",
            (pricelist_id, entry_id.strip()),
        ).fetchone())
        if row is None:
            raise ApiError(404, "not_found", "Entri katalog tidak ditemukan.")
        entry = _json_dict_or_empty(row["data"])
        error_type = getattr(module, "PricelistError", None)
        try:
            component = module.entry_component(entry, quantity=quantity, rate=rate)
        except error_type as exc:  # type: ignore[misc]
            code = getattr(exc, "code", "pricelist_invalid_entry")
            status = 409 if code == "pricelist_unresolved" else 400
            raise ApiError(status, code, str(exc)) from exc
        return {
            "pricelist_id": pricelist_id,
            "entry": entry,
            "component": component,
            "approved": False,
            "requires_approval": True,
            "message": "Komponen katalog berupa draf; setujui manual sebelum dihitung.",
        }

    def pricelist_file(self, pricelist_id: str) -> tuple[Path, dict]:
        row = self._read(lambda connection: connection.execute(
            "SELECT * FROM pricelists WHERE id=?", (pricelist_id,)
        ).fetchone())
        if row is None:
            raise ApiError(404, "not_found", "Pricelist tidak ditemukan.")
        path = self._resolve_document_path(row["source_path"])
        if path.suffix.lower() != ".pdf" or not path.is_file():
            raise ApiError(404, "not_found", "Berkas pricelist tidak ditemukan.")
        return path, {
            "name": row["source_file"] or path.name,
            "id": row["id"],
        }

    def acknowledge_pricelist_issue(self, pricelist_id: str) -> dict:
        """Mark ONLY the global "pricelist not received" issue as received.

        Every other global ambiguity stays exactly as it was: this method never
        resolves a list of issues, it resolves one known id with evidence.
        """
        catalog = self.get_pricelist(pricelist_id)["pricelist"]
        ambiguities = [entry for entry in self.get_pricelist(pricelist_id)["entries"]
                       if entry.get("needs_review")]
        unresolved = [entry for entry in ambiguities if entry.get("rate") is None]
        resolution = (
            f"Pricelist resmi diterima: {catalog.get('source_file')} "
            f"(sha256 {str(catalog.get('file_sha256'))[:16]}…, "
            f"{catalog.get('page_count')} hlm, {catalog['counts'].get('entries')} entri, "
            f"{catalog['counts'].get('priced_alternatives')} harga alternatif; berlaku "
            f"{catalog.get('valid_from')} s.d. {catalog.get('valid_to')} menurut tanggal PO). "
            f"Ambiguitas pemetaan tetap terbuka: {len(ambiguities)} entri perlu review"
            + (f", termasuk {unresolved[0]['label']} (dua harga, belum dipetakan)" if unresolved else "")
            + ". Harga tidak diterapkan otomatis ke penawaran 2026."
        )

        def run(connection):
            row = connection.execute(
                "SELECT * FROM issues WHERE id=? AND project_id IS NULL",
                (self.PRICELIST_ISSUE_ID,),
            ).fetchone()
            if row is None:
                raise ApiError(
                    409, "issue_not_found",
                    "Isu global pricelist tidak ada; tidak ada yang ditandai.",
                )
            extra = self._json_dict(row["extra"])
            extra["evidence"] = {
                "pricelist_id": catalog.get("id"),
                "source_file": catalog.get("source_file"),
                "file_sha256": catalog.get("file_sha256"),
                "raw_sha256": catalog.get("raw_sha256"),
                "page_count": catalog.get("page_count"),
                "entries": catalog["counts"].get("entries"),
                "priced_alternatives": catalog["counts"].get("priced_alternatives"),
                "needs_review": len(ambiguities),
                "acknowledged_at": utc_now(),
            }
            now = utc_now()
            connection.execute(
                "UPDATE issues SET status='resolved', resolution=?, extra=?, updated_at=?"
                " WHERE id=? AND project_id IS NULL",
                (resolution[:2000], _json_dumps(extra), now, self.PRICELIST_ISSUE_ID),
            )
            self._invalidate_all_approvals(connection, now)
            return connection.execute(
                "SELECT * FROM issues WHERE id=?", (self.PRICELIST_ISSUE_ID,)
            ).fetchone()

        row = self._write(run)
        issue = self._row_to_issue(row)
        return {
            "issue": issue,
            "pricelist_id": pricelist_id,
            "other_issues_untouched": True,
            "message": "Isu pricelist global ditandai diterima; isu global lain tidak diubah.",
        }

    # -- export ------------------------------------------------------------
    def export_project(self, project_id: str, revision: str | None = None) -> tuple[str, bytes]:
        """Build the draft QT workbook through the pricing exporter.

        ``revision`` selects the layout: ``1`` legacy 11-column QT, ``2``
        template QT with per-design BREAK DOWN blocks, ``3`` (default) the
        template QT plus the first-draft 9-column BREAK DOWN.
        """
        if revision is not None:
            module_revisions = getattr(load_optional_module("qt_export_template"),
                                       "REVISIONS", {})
            if revision not in module_revisions:
                raise ApiError(
                    400, "invalid_revision",
                    "Revisi QT tidak dikenal. Pilihan: "
                    + ", ".join(sorted(module_revisions)) + ".",
                    details={"revision": revision,
                             "allowed": sorted(module_revisions)},
                )

        def load(connection):
            project = self._load_project(connection, project_id)
            rules = self._load_rules(connection)
            approved_rules = [rule for rule in rules if rule.get("status") == "approved"]
            pricing = self._calculate_project_pricing(project, rules)
            review = self._build_review(connection, project, pricing)
            return project, approved_rules, review, self._catalog_entries(connection)

        project, approved_rules, review, catalog_entries = self._read(load)
        if not review.get("accepted"):
            raise ApiError(
                409, "review_required",
                "Review Pembacaan harus disimpan dan diterima sebelum QT dibuat.",
                details={
                    "status": review.get("status"),
                    "can_accept": review.get("can_accept"),
                    "blockers": review.get("acceptance_blockers") or [],
                    "fields": [
                        entry.get("field_path")
                        for entry in (review.get("acceptance_blockers") or [])
                    ],
                    "review_url": f"#/p/{project_id}/review",
                },
            )
        final_qt = review.get("final_qt") or {}
        if not final_qt.get("ready"):
            blockers = final_qt.get("blockers") or []
            raise ApiError(
                409, "mandatory_fields_missing",
                "QT final diblokir: lengkapi item wajib pada Item quotation "
                "(tebal/lebar/tinggi, finishing, substrate, core, design, edging).",
                details={
                    "blockers": blockers,
                    "fields": sorted({entry.get("field") for entry in blockers
                                      if entry.get("field")}),
                    "items": final_qt.get("blocked_items") or [],
                    "policy": final_qt.get("policy"),
                },
            )
        module = load_optional_module("pricing")
        if module is None or not hasattr(module, "export_workbook"):
            raise ApiError(503, "pricing_unavailable", "Modul pricing/export tidak tersedia.")
        filename = f"Draft-QT-{slugify(project['name'])}.xlsx"
        try:
            export_dir = None if getattr(self.config, "cloud_mode", False) else str(self.config.uploads_dir)
            with tempfile.TemporaryDirectory(dir=export_dir) as temporary:
                destination = Path(temporary) / filename
                options: dict[str, Any] = {"rules": approved_rules}
                try:
                    parameters = inspect.signature(
                        module.export_workbook
                    ).parameters
                except (TypeError, ValueError):
                    parameters = {}
                if "layout" in parameters:
                    # Template mode reproduces the supplied Daiken QT workbook
                    # (per-design QT lines, BREAK DOWN blocks, Sheet1).
                    options["layout"] = "template"
                if revision is not None and "revision" in parameters:
                    options["revision"] = revision
                module.export_workbook(
                    {**project, "catalog_entries": catalog_entries},
                    str(destination),
                    **options,
                )
                if not destination.is_file():
                    raise ApiError(500, "export_failed", "export_workbook tidak menghasilkan file.")
                data = destination.read_bytes()
        except ApiError:
            raise
        except Exception as exc:
            LOGGER.exception("Export gagal")
            raise ApiError(500, "export_failed", f"Export XLSX gagal: {exc}") from exc
        if len(data) > 100 * 1024 * 1024:
            raise ApiError(500, "export_failed", "File export terlalu besar.")
        return filename, data


# ---------------------------------------------------------------------------
# HTTP layer
# ---------------------------------------------------------------------------

class WorkspaceHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, service: WorkspaceService):
        self.service = service
        super().__init__(address, handler)


class Handler(BaseHTTPRequestHandler):
    server_version = "DaikenWorkspace/1.0"
    protocol_version = "HTTP/1.1"
    timeout = 60

    def version_string(self):
        return "VERA"

    def end_headers(self):
        # Apply to files, APIs and stdlib-generated error responses alike.
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; "
                         "frame-src 'self' blob:; object-src 'none'; base-uri 'none'; "
                         "form-action 'self'; frame-ancestors 'self'")
        super().end_headers()

    # -- plumbing ----------------------------------------------------------
    @property
    def service(self) -> WorkspaceService:
        return self.server.service

    # -- authentication / authorization ------------------------------------
    def _cookie_value(self, name: str) -> str | None:
        raw = getattr(self, "headers", None)
        if raw is None:
            return None
        for chunk in (raw.get("Cookie") or "").split(";"):
            key, _, value = chunk.strip().partition("=")
            if key == name:
                return value
        return None

    @staticmethod
    def _session_cookie(token: str) -> str:
        base = (
            f"{auth_module.SESSION_COOKIE}={token}; Path=/; Max-Age=86400; "
            "HttpOnly; SameSite=Strict"
        )
        # Cloud is always HTTPS; the local loopback server is plain HTTP.
        if cloud_mode_enabled():
            base += "; Secure"
        return base

    @staticmethod
    def _clear_session_cookie() -> str:
        base = (
            f"{auth_module.SESSION_COOKIE}=deleted; Path=/; Max-Age=0; "
            "HttpOnly; SameSite=Strict"
        )
        if cloud_mode_enabled():
            base += "; Secure"
        return base

    # Endpoints that depend on the local writable filesystem (uploads, local
    # OCR/extraction, drawing crops) or on downloading stored files.  In cloud
    # mode these are explicitly unsupported instead of failing obscurely or
    # silently persisting files somewhere ephemeral.
    _CLOUD_BLOCKED = (
        (("POST",), ("api", "projects", "*", "upload")),
        (("POST",), ("api", "projects", "*", "extract")),
        (("POST",), ("api", "pricelists", "import")),
        (("GET",), ("api", "pricelists", "*", "file")),
        (("GET",), ("api", "documents", "*", "file")),
        (("GET",), ("api", "documents", "*", "page")),
        (("GET",), ("api", "documents", "*", "page.png")),
        (("GET",), ("api", "documents", "*", "tile.png")),
        (("POST",), ("api", "documents", "*", "scan")),
        (("GET", "POST"), ("api", "documents", "*", "schedule")),
        (("GET",), ("api", "documents", "*", "schedule", "*", "crop", "*")),
        (("POST",), ("api", "documents", "*", "crop")),
        (("GET",), ("api", "documents", "*", "crop", "*.png")),
    )

    @classmethod
    def _cloud_blocked(cls, method: str, segments: list[str]) -> bool:
        if not cloud_mode_enabled():
            return False
        for methods, pattern in cls._CLOUD_BLOCKED:
            if method not in methods or len(pattern) != len(segments):
                continue
            matched = True
            for want, got in zip(pattern, segments):
                if want == "*":
                    continue
                if want.startswith("*."):
                    suffix = want[1:]
                    if not got.endswith(suffix):
                        matched = False
                        break
                    continue
                if want != got:
                    matched = False
                    break
            if matched:
                return True
        return False

    def _require_supported_cloud_route(self, method: str, segments: list[str]) -> None:
        if self._cloud_blocked(method, segments):
            raise ApiError(
                501, "unsupported_in_cloud",
                "Endpoint ini belum didukung di hosting cloud (butuh penyimpanan "
                "file lokal / OCR lokal). Gunakan server lokal untuk upload dan "
                "ekstraksi dokumen.",
                headers={"X-VERA-Supported": "projects,rules,references,users,auth,export"},
            )

    @staticmethod
    def _session_user(session: dict | None) -> dict | None:
        if not session:
            return None
        return {
            "id": session["id"], "username": session["username"],
            "display_name": session["display_name"], "role": session["role"],
            "role_label": auth_module.role_label(session["role"]),
        }

    @staticmethod
    def _master_required(method: str, segments: list[str]) -> bool:
        if segments[:2] == ["api", "global-issues"] and method != "GET":
            return True
        if segments[:2] == ["api", "rules"] and method != "GET":
            return True
        if segments[:2] == ["api", "pricelists"] and method != "GET":
            return True
        if segments[:3] == ["api", "auth", "users"]:
            return True
        if segments == ["api", "auth", "audit"]:
            return True
        if segments[:2] == ["api", "master"] and method != "GET":
            return True
        return False

    def _authorize_api(self, method: str, segments: list[str]) -> None:
        self._session = None
        public = (
            segments == ["api", "health"]
            or segments in (["api", "auth", "status"], ["api", "auth", "setup"],
                            ["api", "auth", "login"])
        )
        token = self._cookie_value(auth_module.SESSION_COOKIE)
        session = self.service.resolve_session(token)
        if session:
            self._session = session
        if public:
            return
        if not session:
            raise ApiError(401, "auth_required", "Silakan masuk terlebih dahulu.")
        if method in WRITE_METHODS:
            supplied = self.headers.get("X-CSRF-Token") or ""
            if not supplied or not hmac.compare_digest(supplied, session["csrf_token"]):
                raise ApiError(403, "csrf_required",
                               "Token CSRF tidak valid; muat ulang halaman.")
        if self._master_required(method, segments) and session["role"] != "master":
            raise ApiError(403, "master_required",
                           "Hanya Master Admin yang boleh mengubah referensi, katalog "
                           "atau akun.")

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        LOGGER.info("%s - %s", self.address_string(), format % args)

    # -- same-origin / loopback guards ------------------------------------
    def _server_port(self) -> int:
        return int(self.server.server_address[1])

    @staticmethod
    def _is_loopback_host(host: str) -> bool:
        name = (host or "").strip().casefold()
        if name in ("localhost", "ip6-localhost"):
            return True
        try:
            return ipaddress.ip_address(name).is_loopback
        except ValueError:
            return False

    @staticmethod
    def _split_authority(raw: str, default_port: int) -> tuple[str, int]:
        text = (raw or "").strip()
        if not text or any(ch in text for ch in "/\\@\x00") or "," in text:
            raise ApiError(403, "invalid_host", "Header Host tidak valid.")
        if text.startswith("["):
            end = text.find("]")
            if end < 0:
                raise ApiError(403, "invalid_host", "Header Host tidak valid.")
            host = text[1:end]
            remainder = text[end + 1:]
            if remainder and not remainder.startswith(":"):
                raise ApiError(403, "invalid_host", "Header Host tidak valid.")
            port_text = remainder[1:] if remainder else ""
        else:
            if text.count(":") > 1:
                raise ApiError(403, "invalid_host", "Header Host tidak valid.")
            host, _separator, port_text = text.partition(":")
        host = host.strip()
        if not host:
            raise ApiError(403, "invalid_host", "Header Host tidak valid.")
        if port_text:
            if not port_text.isdigit():
                raise ApiError(403, "invalid_host", "Header Host tidak valid.")
            port = int(port_text)
        else:
            port = default_port
        if not 0 < port <= 65535:
            raise ApiError(403, "invalid_host", "Header Host tidak valid.")
        return host, port

    def _validate_host_header(self) -> None:
        raw = self.headers.get("Host")
        if raw is None:
            raise ApiError(400, "invalid_host", "Header Host wajib diisi.")
        host, port = self._split_authority(raw, 80)
        if cloud_mode_enabled():
            # Behind Vercel the public host is the deployment domain; loopback
            # checks and port equality do not apply.  Reject empty/odd hosts
            # only (already done by _split_authority).
            if not host:
                raise ApiError(400, "invalid_host", "Header Host tidak valid.")
            return
        if port != self._server_port() or not self._is_loopback_host(host):
            raise ApiError(
                403, "invalid_host",
                "Host tidak diizinkan. Server lokal hanya menerima loopback pada port ini.",
            )

    def _same_origin(self, raw_value: str, host_header: str, host_port: int) -> bool:
        value = (raw_value or "").strip()
        if not value or "," in value or value.casefold() == "null":
            return False
        try:
            parsed = urlsplit(value)
            origin_port = parsed.port if parsed.port is not None else 80
        except ValueError:
            return False
        if parsed.username or parsed.password:
            return False
        origin_host = (parsed.hostname or "").strip()
        if cloud_mode_enabled():
            if parsed.scheme.casefold() not in ("http", "https"):
                return False
            if not origin_host:
                return False
            # Same host as the deployment; port is meaningless behind the
            # platform proxy (usually absent / 443).
            return origin_host.casefold() == host_header.casefold()
        if parsed.scheme.casefold() != "http":
            return False
        if not self._is_loopback_host(origin_host) or origin_port != host_port:
            return False
        return origin_host.casefold() == host_header.casefold()

    def _validate_write_request(self) -> None:
        fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().casefold()
        if fetch_site == "cross-site":
            raise ApiError(
                403, "cross_site_rejected",
                "Permintaan lintas situs ditolak untuk operasi tulis.",
            )

        host_raw = self.headers.get("Host") or ""
        host_header, host_port = self._split_authority(host_raw, 80)
        origin = self.headers.get("Origin")
        referer = self.headers.get("Referer")
        if origin is not None:
            if not self._same_origin(origin, host_header, host_port):
                raise ApiError(
                    403, "cross_site_rejected",
                    "Origin tidak sama dengan server lokal ini.",
                )
            if referer and not self._same_origin(referer, host_header, host_port):
                raise ApiError(
                    403, "cross_site_rejected",
                    "Referer lintas situs ditolak untuk operasi tulis.",
                )
            return

        if referer and not self._same_origin(referer, host_header, host_port):
            raise ApiError(
                403, "cross_site_rejected",
                "Referer lintas situs ditolak untuk operasi tulis.",
            )

        content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().casefold()
        is_form = content_type in ("multipart/form-data", "application/x-www-form-urlencoded")
        if not is_form:
            return  # CLI/desktop clients send JSON without Origin
        token = self.headers.get("X-CSRF-Token") or ""
        session = getattr(self, "_session", None)
        if session is None:
            session = self.service.resolve_session(
                self._cookie_value(auth_module.SESSION_COOKIE)
            )
        session_token = session.get("csrf_token") if session else ""
        valid = bool(token) and bool(session_token) and hmac.compare_digest(
            token, session_token
        )
        if not valid:
            raise ApiError(
                403, "csrf_required",
                "Permintaan form tanpa Origin harus menyertakan token CSRF sesi.",
            )

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def do_POST(self):
        self._dispatch("POST")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        self.close_connection = False
        self._body_consumed = False
        try:
            self._validate_host_header()
            if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) > 1:
                raise ApiError(400, "invalid_request", "Framing body ambigu atau tidak didukung.", close=True)
            if len(self.headers.get_all("Host", [])) != 1:
                raise ApiError(400, "invalid_host", "Header Host harus tunggal.", close=True)
            raw_length = self.headers.get("Content-Length")
            if raw_length not in (None, ""):
                # Reject an oversized body before authentication or routing so
                # an unauthenticated client cannot make the server read a huge
                # payload first (and so the declared limit is enforced even for
                # requests that would otherwise fail authorization).
                try:
                    declared = int(raw_length)
                except (TypeError, ValueError):
                    raise ApiError(400, "invalid_request",
                                   "Content-Length tidak valid.", close=True)
                if declared < 0:
                    raise ApiError(400, "invalid_request",
                                   "Content-Length tidak valid.", close=True)
                if declared > self.service.config.max_body_bytes:
                    raise ApiError(
                        413, "payload_too_large",
                        f"Body melebihi batas {self.service.config.max_body_bytes} byte.",
                        details={"max_body_bytes": self.service.config.max_body_bytes},
                        close=True,
                    )
            if method in WRITE_METHODS:
                self._validate_write_request()
            self._route(method)
        except ApiError as exc:
            raw_length = self.headers.get("Content-Length")
            has_unread_body = raw_length not in (None, "", "0") and not self._body_consumed
            close = exc.close or has_unread_body
            self._send_json(exc.status, exc.payload(), headers=exc.headers, close=close)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except TimeoutError:
            self.close_connection = True
        except Exception:
            LOGGER.error("Kesalahan internal:\n%s", traceback.format_exc())
            try:
                self._send_json(
                    500,
                    {"error": {"code": "internal_error", "message": "Kesalahan internal server."}},
                    close=True,
                )
            except OSError:
                self.close_connection = True

    # -- responses ---------------------------------------------------------
    def _send_bytes(self, status: int, data: bytes, content_type: str | None,
                    headers: dict[str, str] | None = None, close: bool = False,
                    cache_control: str = "no-store") -> None:
        self.send_response(status)
        if content_type:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", cache_control)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command != "HEAD" and data:
            self.wfile.write(data)

    def _send_json(self, status: int, payload: dict, headers: dict[str, str] | None = None,
                   close: bool = False) -> None:
        try:
            body = json.dumps(_json_safe(payload), ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            LOGGER.error("Payload JSON tidak dapat diserialisasi", exc_info=True)
            status = 500
            body = b'{"error":{"code":"internal_error","message":"Kesalahan internal server."}}'
        self._send_bytes(status, body, "application/json; charset=utf-8", headers=headers, close=close)

    def _send_file(self, path: Path, document: dict, inline: bool = True) -> None:
        try:
            size = path.stat().st_size
            handle = path.open("rb")
        except OSError:
            raise ApiError(404, "not_found", "Dokumen tidak ditemukan.")
        content_type = CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream")
        try:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", content_disposition(document["name"], inline=inline))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "private, max-age=0, no-store")
            self.end_headers()
            if self.command == "HEAD":
                return
            while True:
                chunk = handle.read(64 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)
        finally:
            handle.close()

    # -- request body ------------------------------------------------------
    def _read_body(self) -> bytes:
        transfer_encoding = self.headers.get("Transfer-Encoding")
        if transfer_encoding:
            raise ApiError(400, "invalid_request", "Transfer-Encoding tidak didukung.", close=True)
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self._body_consumed = True
            return b""
        try:
            length = int(raw_length)
        except (TypeError, ValueError):
            raise ApiError(400, "invalid_request", "Content-Length tidak valid.", close=True)
        if length < 0:
            raise ApiError(400, "invalid_request", "Content-Length tidak valid.", close=True)
        if length > self.service.config.max_body_bytes:
            raise ApiError(
                413, "payload_too_large",
                f"Body melebihi batas {self.service.config.max_body_bytes} byte.",
                details={"max_body_bytes": self.service.config.max_body_bytes},
                close=True,
            )
        body = self.rfile.read(length) if length else b""
        self._body_consumed = True
        if len(body) != length:
            raise ApiError(400, "invalid_request", "Body terpotong.", close=True)
        return body

    def _json_body(self) -> dict:
        body = self._read_body()
        if not body:
            return {}
        content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if content_type != "application/json" and not content_type.endswith("+json"):
            raise ApiError(415, "unsupported_media_type", "Content-Type harus application/json.")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise ApiError(400, "invalid_json", "Body bukan JSON yang valid.")
        if not isinstance(payload, dict):
            raise ApiError(400, "validation_error", "Body harus objek JSON.",
                           details={"field": "body"})
        return payload

    # -- routing -----------------------------------------------------------
    def _require(self, method: str, *allowed: str) -> None:
        if method in allowed:
            return
        if method == "HEAD" and "GET" in allowed:
            return
        raise ApiError(
            405, "method_not_allowed",
            f"Metode {method} tidak diizinkan untuk endpoint ini.",
            headers={"Allow": ", ".join(allowed)},
        )

    def _route(self, method: str) -> None:
        parsed = urlsplit(self.path)
        segments: list[str] = []
        for raw in parsed.path.split("/"):
            if not raw:
                continue
            segment = unquote(raw)
            if segment in (".", "..") or "/" in segment or "\\" in segment or "\x00" in segment:
                raise ApiError(404, "not_found", "Alamat tidak ditemukan.")
            segments.append(segment)

        if segments and segments[0] == "api":
            self._api_route(method, segments)
            return
        self._static_route(method, segments)

    def _api_route(self, method: str, segments: list[str]) -> None:
        self._require_supported_cloud_route(method, segments)
        self._authorize_api(method, segments)
        if segments == ["api", "auth", "status"]:
            self._require(method, "GET")
            session = getattr(self, "_session", None)
            self._send_json(200, {
                "setup_required": self.service.setup_required(),
                "authenticated": bool(session),
                "cloud_mode": self.service.config.cloud_mode,
                "user": self._session_user(session),
                "csrf_token": session.get("csrf_token") if session else None,
            })
            return
        if segments == ["api", "auth", "setup"]:
            self._require(method, "POST")
            if cloud_mode_enabled():
                raise ApiError(
                    403, "setup_local_only",
                    "Setup Master Admin pertama tidak tersedia di cloud. "
                    "Jalankan provision-admin lokal dengan DATABASE_URL yang sama.",
                )
            remote = (self.client_address or ("",))[0]
            if self.service.setup_required() and not _is_loopback_address(remote):
                raise ApiError(403, "setup_local_only",
                               "Setup Master Admin pertama hanya dapat dilakukan dari mesin lokal.")
            body = self._json_body()
            result = self.service.setup_master(
                body.get("username"), body.get("password"),
                self.headers.get("User-Agent"),
            )
            self._send_json(201, {
                "user": result["user"], "csrf_token": result["csrf_token"],
            }, headers={"Set-Cookie": self._session_cookie(result["token"])})
            return
        if segments == ["api", "auth", "login"]:
            self._require(method, "POST")
            body = self._json_body()
            result = self.service.login(
                body.get("username"), body.get("password"),
                self.headers.get("User-Agent"), self.client_address[0],
            )
            self._send_json(200, {
                "user": result["user"], "csrf_token": result["csrf_token"],
            }, headers={"Set-Cookie": self._session_cookie(result["token"])})
            return
        if segments == ["api", "auth", "logout"]:
            self._require(method, "POST")
            self._read_body()
            self.service.logout(self._cookie_value(auth_module.SESSION_COOKIE))
            self._send_json(200, {"ok": True}, headers={
                "Set-Cookie": self._clear_session_cookie()
            })
            return
        if segments == ["api", "auth", "me"]:
            self._require(method, "GET")
            session = getattr(self, "_session", None)
            if not session:
                raise ApiError(401, "auth_required", "Silakan masuk terlebih dahulu.")
            self._send_json(200, {
                "user": self._session_user(session),
                "csrf_token": session["csrf_token"],
            }, headers={"Set-Cookie": self._session_cookie(
                self._cookie_value(auth_module.SESSION_COOKIE)
            )})
            return
        if segments[:3] == ["api", "auth", "users"]:
            session = self._session
            if segments == ["api", "auth", "users"]:
                if method == "GET":
                    self._send_json(200, self.service.list_users())
                    return
                if method == "POST":
                    self._send_json(201, self.service.create_user(self._json_body(), session))
                    return
                self._require(method, "GET", "POST")
                return
            user_id = segments[3]
            if len(segments) == 4:
                self._require(method, "PATCH")
                self._send_json(200, self.service.update_user(
                    user_id, self._json_body(), session
                ))
                return
            if len(segments) == 5 and segments[4] == "reset-password":
                self._require(method, "POST")
                self._send_json(200, self.service.reset_password(
                    user_id, self._json_body(), session
                ))
                return
            raise ApiError(404, "not_found", "Endpoint tidak ditemukan.")
        if segments == ["api", "auth", "audit"]:
            self._require(method, "GET")
            query = parse_qs(urlsplit(self.path).query)
            self._send_json(200, self.service.list_audit(
                int((query.get("limit") or ["100"])[0] or 100)
            ))
            return
        if segments[:2] == ["api", "master"]:
            if segments == ["api", "master", "references"]:
                if method == "GET":
                    self._send_json(200, self.service.list_master_references())
                    return
                if method == "POST":
                    self._send_json(201, self.service.create_master_reference(
                        self._json_body(), self._session
                    ))
                    return
                self._require(method, "GET", "POST")
                return
            if segments == ["api", "master", "options"]:
                self._require(method, "GET")
                self._send_json(200, self.service.master_options())
                return
            if segments == ["api", "master", "rules"]:
                if method == "GET":
                    self._send_json(200, self.service.list_master_rules())
                    return
                if method in ("PUT", "PATCH"):
                    self._send_json(200, self.service.update_master_rules(
                        self._json_body(), self._session
                    ))
                    return
                self._require(method, "GET", "PUT", "PATCH")
                return
            if len(segments) == 4 and segments[2] == "rules" and method == "PATCH":
                self._send_json(200, self.service.update_master_rule(
                    segments[3], self._json_body(), self._session
                ))
                return
            if len(segments) == 4 and segments[2] == "references":
                if method == "PATCH":
                    self._send_json(200, self.service.update_master_reference(
                        segments[3], self._json_body(), self._session
                    ))
                    return
                if method == "DELETE":
                    self._read_body()
                    self._send_json(200, self.service.delete_master_reference(
                        segments[3], self._session
                    ))
                    return
                self._require(method, "PATCH", "DELETE")
                return
            raise ApiError(404, "not_found", "Endpoint tidak ditemukan.")
        if segments == ["api", "health"]:
            self._require(method, "GET")
            health = self.service.health()
            if not getattr(self, "_session", None):
                health = {key: health[key] for key in ("status", "time")}
            self._send_json(200, health)
            return

        if segments == ["api", "global-issues"]:
            if method == "GET":
                self._send_json(200, self.service.list_global_issues())
                return
            if method == "PATCH":
                self._send_json(200, self.service.update_global_issues(self._json_body()))
                return
            self._require(method, "GET", "PATCH")
            return

        if segments == ["api", "catalog", "eligibility"]:
            self._require(method, "GET")
            query = parse_qs(urlsplit(self.path).query)
            project_id = (query.get("project_id") or [""])[0]
            item_id = (query.get("item_id") or [""])[0]
            role = (query.get("role") or ["panel"])[0]
            if not project_id or not item_id:
                raise self._validation(
                    "project_id dan item_id wajib diisi.", "project_id")
            self._send_json(200, self.service.catalog_eligibility(
                project_id, item_id, role))
            return

        if segments[:2] == ["api", "projects"]:
            rest = segments[2:]
            if not rest:
                if method == "GET":
                    self._send_json(200, self.service.list_projects())
                    return
                if method == "POST":
                    self._send_json(201, self.service.create_project(self._json_body()))
                    return
                self._require(method, "GET", "POST")
                return
            project_id = rest[0]
            if len(rest) == 1:
                if method == "GET":
                    self._send_json(200, self.service.get_project(project_id))
                    return
                if method == "PATCH":
                    self._send_json(200, self.service.update_project(project_id, self._json_body()))
                    return
                if method == "DELETE":
                    self._send_json(
                        200, self.service.delete_project(project_id, self._json_body())
                    )
                    return
                self._require(method, "GET", "PATCH", "DELETE")
                return
            action = rest[1]
            if len(rest) == 4 and action == "items" and rest[3] == "pricelist-component":
                self._require(method, "POST")
                self._send_json(
                    200,
                    self.service.set_catalog_component(
                        project_id, rest[2], self._json_body()
                    ),
                )
                return
            if len(rest) == 4 and action == "items" and rest[3] == "catalog-proposals":
                self._require(method, "POST")
                self._send_json(
                    200,
                    self.service.apply_catalog_proposals(
                        project_id, rest[2], self._json_body()
                    ),
                )
                return
            if len(rest) == 3 and action == "review" and rest[2] in (
                "save", "accept", "document", "conflict"
            ):
                self._require(method, "POST")
                body = self._json_body()
                if rest[2] == "save":
                    self._send_json(200, self.service.save_review(project_id, body))
                elif rest[2] == "accept":
                    self._send_json(200, self.service.accept_review(project_id, body))
                elif rest[2] == "conflict":
                    self._send_json(200, self.service.acknowledge_conflict(project_id, body))
                else:
                    self._send_json(200, self.service.acknowledge_document(project_id, body))
                return
            if len(rest) != 2:
                raise ApiError(404, "not_found", "Endpoint tidak ditemukan.")
            if action == "completion":
                self._require(method, "POST")
                self._send_json(200, self.service.complete_fields(project_id, self._json_body()))
                return
            if action == "diagnostics":
                self._require(method, "GET")
                self._send_json(200, self.service.get_diagnostics(project_id))
                return
            if action == "review":
                self._require(method, "GET")
                self._send_json(200, self.service.get_review(project_id))
                return
            if action == "upload":
                self._require(method, "POST")
                content_type = self.headers.get("Content-Type") or ""
                body = self._read_body()
                self._send_json(201, self.service.add_upload(project_id, content_type, body))
                return
            if action == "extract":
                self._require(method, "POST")
                self._send_json(200, self.service.extract(project_id, self._json_body()))
                return
            if action == "export":
                self._require(method, "GET")
                query = parse_qs(urlsplit(self.path).query)
                revision = (query.get("revision") or [None])[0]
                filename, data = self.service.export_project(project_id, revision)
                if revision:
                    stem, suffix = filename.rsplit(".", 1)
                    filename = f"{stem}-REV{revision}.{suffix}"
                self._send_bytes(
                    200, data, XLSX_CONTENT_TYPE,
                    headers={
                        "Content-Disposition": content_disposition(filename, inline=False),
                        "X-Document-Status": "draft",
                    },
                    cache_control="no-store",
                )
                return
            if action == "approve":
                self._require(method, "POST")
                self._read_body()  # approvals carry no body; drain it if any
                self._send_json(200, self.service.approve_project(project_id))
                return
            raise ApiError(404, "not_found", "Endpoint tidak ditemukan.")

        if segments[:2] == ["api", "pricelists"]:
            rest = segments[2:]
            if not rest:
                if method == "GET":
                    self._send_json(200, self.service.list_pricelists())
                    return
                self._require(method, "GET")
                return
            if rest == ["import"]:
                self._require(method, "POST")
                content_type = self.headers.get("Content-Type") or ""
                body = self._read_body()
                status, payload = self.service.import_pricelist(content_type, body)
                self._send_json(status, payload)
                return
            pricelist_id = rest[0]
            if len(rest) == 1:
                if method == "GET":
                    self._send_json(200, self.service.get_pricelist(pricelist_id))
                    return
                if method == "PATCH":
                    self._send_json(
                        200, self.service.update_pricelist(pricelist_id, self._json_body())
                    )
                    return
                self._require(method, "GET", "PATCH")
                return
            if len(rest) != 2:
                raise ApiError(404, "not_found", "Endpoint tidak ditemukan.")
            action = rest[1]
            if action == "component":
                self._require(method, "POST")
                self._send_json(
                    200,
                    self.service.pricelist_component(pricelist_id, self._json_body()),
                )
                return
            if action == "file":
                self._require(method, "GET")
                path, document = self.service.pricelist_file(pricelist_id)
                self._send_file(path, document)
                return
            if action == "acknowledge":
                self._require(method, "POST")
                self._read_body()  # acknowledgement carries no body
                self._send_json(
                    200, self.service.acknowledge_pricelist_issue(pricelist_id)
                )
                return
            raise ApiError(404, "not_found", "Endpoint tidak ditemukan.")

        if len(segments) == 4 and segments[:2] == ["api", "documents"] and segments[3] == "file":
            self._require(method, "GET")
            path, document = self.service.document_file(segments[2])
            self._send_file(path, document)
            return

        if segments[:2] == ["api", "documents"] and len(segments) >= 4:
            document_id = segments[2]
            action = segments[3]
            query = parse_qs(urlsplit(self.path).query)
            if action == "page" and len(segments) == 4:
                self._require(method, "GET")
                self._send_json(200, self.service.drawing_page(
                    document_id, (query.get("page") or [None])[0]
                ))
                return
            if action == "page.png" and len(segments) == 4:
                self._require(method, "GET")
                png, meta = self.service.drawing_page_png(
                    document_id, (query.get("page") or [None])[0],
                    (query.get("width") or [None])[0],
                )
                self._send_bytes(200, png, "image/png")
                return
            if action == "tile.png" and len(segments) == 4:
                self._require(method, "GET")
                png, meta = self.service.drawing_tile(
                    document_id, (query.get("page") or [None])[0], query
                )
                self._send_bytes(200, png, "image/png")
                return
            if action == "scan" and len(segments) == 4:
                self._require(method, "POST")
                self._send_json(200, self.service.drawing_scan(
                    document_id, self._json_body()
                ))
                return
            if action == "schedule" and len(segments) == 4:
                if method == "GET":
                    self._send_json(200, self.service.schedule_get(document_id))
                    return
                if method == "POST":
                    self._send_json(201, self.service.schedule_analysis(
                        document_id, self._json_body()
                    ))
                    return
                self._require(method, "GET", "POST")
                return
            if (
                action == "schedule" and len(segments) == 7
                and segments[5] == "crop"
            ):
                self._require(method, "GET")
                path, document = self.service.schedule_crop_file(
                    document_id, segments[4], segments[6]
                )
                self._send_file(path, document)
                return
            if action == "crop" and len(segments) == 4:
                self._require(method, "POST")
                self._send_json(201, self.service.drawing_crop(
                    document_id, self._json_body()
                ))
                return
            if (
                action == "crop" and len(segments) == 5
                and segments[4].endswith(".png")
            ):
                self._require(method, "GET")
                crop_id = segments[4][:-4]
                path, document = self.service.drawing_crop_file(document_id, crop_id)
                self._send_file(path, document)
                return

        if segments == ["api", "rules"]:
            if method == "GET":
                self._send_json(200, self.service.rules_payload())
                return
            if method == "PATCH":
                self._send_json(200, self.service.update_rules(self._json_body()))
                return
            self._require(method, "GET", "PATCH")
            return

        raise ApiError(404, "not_found", "Endpoint tidak ditemukan.")

    def _static_route(self, method: str, segments: list[str]) -> None:
        self._require(method, "GET")
        if any(segment.startswith(".") for segment in segments):
            raise ApiError(404, "not_found", "Berkas tidak ditemukan.")
        relative = Path(*segments) if segments else Path("index.html")
        static_root = self.service.config.static_dir.resolve()
        try:
            target = (static_root / relative).resolve()
        except OSError:
            raise ApiError(404, "not_found", "Berkas tidak ditemukan.")
        if not (target == static_root or static_root in target.parents):
            raise ApiError(404, "not_found", "Berkas tidak ditemukan.")
        if target.is_dir():
            target = target / "index.html"
        if target.suffix.lower() not in STATIC_SUFFIXES or not target.is_file():
            raise ApiError(404, "not_found", "Berkas tidak ditemukan.")
        try:
            data = target.read_bytes()
        except OSError:
            raise ApiError(404, "not_found", "Berkas tidak ditemukan.")
        content_type = CONTENT_TYPES.get(target.suffix.lower())
        if content_type is None:
            content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        self._send_bytes(200, data, content_type, cache_control="no-cache")


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def _provision_master(config: Config, username: str, password: str) -> dict:
    """Create the first Master Admin from a trusted local terminal.

    This is the *only* way to create the first account for a cloud
    (Postgres) deployment: it requires shell access to an environment that
    already has DATABASE_URL, so it can never be triggered unauthenticated
    over HTTP.  It refuses to run when any user already exists.
    """
    service = WorkspaceService(config)
    result = service.setup_master(username, password, allow_cloud=True)
    return {"user": result["user"]}


def build_server(config: Config, host: str = "127.0.0.1", port: int = 8765) -> WorkspaceHTTPServer:
    service = WorkspaceService(config)
    server_class = WorkspaceHTTPServer
    if ":" in host:
        import socket

        class IPv6WorkspaceHTTPServer(WorkspaceHTTPServer):
            address_family = socket.AF_INET6

        server_class = IPv6WorkspaceHTTPServer
    return server_class((host, port), Handler, service)


def main(argv: list[str] | None = None) -> int:
    raw_arguments = list(sys.argv[1:] if argv is None else argv)
    if raw_arguments and raw_arguments[0] == "provision-admin":
        parser = argparse.ArgumentParser(
            description="Buat Master Admin pertama (hanya terminal lokal tepercaya)."
        )
        parser.add_argument("--username", required=True)
        parser.add_argument(
            "--password-env", default="VERA_ADMIN_PASSWORD",
            help="Nama env var berisi kata sandi (default VERA_ADMIN_PASSWORD).",
        )
        parser.add_argument("--database-url", default=None,
                            help="Override DATABASE_URL (default: dari environment).")
        parser.add_argument("--seed", default=None)
        parsed = parser.parse_args(raw_arguments[1:])
        password = os.environ.get(parsed.password_env, "")
        if not password:
            parser.error(f"env var {parsed.password_env} harus terisi")
        overrides: dict[str, Any] = {}
        if parsed.database_url:
            overrides["database_url"] = parsed.database_url
            overrides["cloud_mode"] = True
        if parsed.seed:
            overrides["seed_path"] = Path(parsed.seed).expanduser()
        config = Config.defaults(**overrides)
        if not config.database_url and overrides.get("cloud_mode"):
            parser.error("DATABASE_URL wajib untuk provision-admin cloud")
        result = _provision_master(config, parsed.username, password)
        print(f"Master Admin dibuat: {result['user']['username']} ({result['user']['id']})")
        return 0

    parser = argparse.ArgumentParser(description="Daiken quotation workspace API (lokal).")
    subparsers = parser.add_subparsers(dest="command")
    run = subparsers.add_parser("run", help="Jalankan server HTTP lokal.")
    run.add_argument("--host", default=os.environ.get("DAIKEN_HOST", "127.0.0.1"))
    run.add_argument("--port", type=int, default=int(os.environ.get("DAIKEN_PORT", "8765")))
    run.add_argument("--db", default=None, help="Lokasi SQLite (default app/data/workspace.db).")
    run.add_argument("--seed", default=None, help="Lokasi seed.json (default app/data/seed.json).")
    run.add_argument("--uploads", default=None, help="Direktori upload.")
    run.add_argument("--static", default=None, help="Direktori frontend statis.")
    run.add_argument("--reseed", action="store_true", help="Hapus database lalu seed ulang.")
    if not raw_arguments or raw_arguments[0] != "run":
        raw_arguments = ["run", *raw_arguments]
    arguments = parser.parse_args(raw_arguments)

    _validate_host(arguments.host)

    overrides = {}
    if arguments.db:
        overrides["db_path"] = Path(arguments.db).expanduser()
    if arguments.seed:
        overrides["seed_path"] = Path(arguments.seed).expanduser()
    if arguments.uploads:
        overrides["uploads_dir"] = Path(arguments.uploads).expanduser()
    if arguments.static:
        overrides["static_dir"] = Path(arguments.static).expanduser()
    config = Config.defaults(**overrides)

    if arguments.reseed and not config.cloud_mode:
        for suffix in ("", "-wal", "-shm"):
            Path(str(config.db_path) + suffix).unlink(missing_ok=True)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    server = build_server(config, host=arguments.host, port=arguments.port)
    service = server.service
    host, port = server.server_address[0], server.server_address[1]
    print(f"Daiken workspace berjalan di http://{host}:{port}", flush=True)
    print(f"Database : {'postgres (cloud)' if config.cloud_mode else config.db_path}", flush=True)
    print(f"Seed     : {config.seed_path} ({'dimuat' if service.seed_status.get('loaded') else 'belum dimuat'})", flush=True)
    if service.seed_status.get("error"):
        print(f"PERINGATAN seed: {service.seed_status['error']}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer dihentikan.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
