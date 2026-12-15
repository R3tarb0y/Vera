"""Password, role and session primitives for the local LINTEL server.

No default account and no shared password: the first Master Admin is created by
an interactive loopback CLI command or the one-time loopback setup endpoint.
Only salted scrypt hashes are persisted; plaintext never reaches the database,
logs or audit trail.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
from datetime import datetime, timedelta, timezone

ROLES = ("master", "admin")
ROLE_LABELS = {"master": "Master Admin", "admin": "Admin"}
USER_STATUSES = ("active", "disabled")
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")
MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 1024
SESSION_COOKIE = "lintel_session"
SESSION_IDLE_HOURS = 12
SESSION_ABSOLUTE_HOURS = 24

# OWASP's scrypt baseline (N=2^17, r=8, p=1) needs 128 MiB per login; the
# local server uses 2^16 (64 MiB) so a login stays well under a second on
# ordinary laptops while remaining far above the 2^14 floor that old tooling
# assumed.  Parameters are stored per hash, so older hashes keep verifying.
_SCRYPT_N = 2 ** 16
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def hash_password(password: str) -> dict:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Kata sandi minimal {MIN_PASSWORD_LENGTH} karakter.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"Kata sandi maksimal {MAX_PASSWORD_LENGTH} karakter.")
    salt = secrets.token_bytes(16)
    try:
        derived = hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R,
            p=_SCRYPT_P, dklen=_SCRYPT_DKLEN, maxmem=128 * 1024 * 1024,
        )
        params = {"algo": "scrypt", "n": _SCRYPT_N, "r": _SCRYPT_R, "p": _SCRYPT_P,
                  "dklen": _SCRYPT_DKLEN}
    except (AttributeError, ValueError):  # pragma: no cover - old OpenSSL
        derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 600000)
        params = {"algo": "pbkdf2_sha256", "iterations": 600000, "dklen": 32}
    return {
        "password_hash": base64.b64encode(derived).decode("ascii"),
        "password_salt": base64.b64encode(salt).decode("ascii"),
        "password_params": json.dumps(params, sort_keys=True),
    }


def verify_password(password: str, password_hash: str, password_salt: str,
                    password_params: str) -> bool:
    if not isinstance(password, str) or len(password) > MAX_PASSWORD_LENGTH:
        return False
    try:
        params = json.loads(password_params or "{}")
        salt = base64.b64decode(password_salt or "")
        expected = base64.b64decode(password_hash or "")
    except (ValueError, TypeError):
        return False
    if not expected or not salt:
        return False
    algo = params.get("algo")
    try:
        if algo == "scrypt":
            derived = hashlib.scrypt(
                str(password).encode("utf-8"), salt=salt,
                n=int(params.get("n", _SCRYPT_N)), r=int(params.get("r", _SCRYPT_R)),
                p=int(params.get("p", _SCRYPT_P)), dklen=int(params.get("dklen", 32)),
                maxmem=128 * 1024 * 1024,
            )
        elif algo == "pbkdf2_sha256":
            derived = hashlib.pbkdf2_hmac(
                "sha256", str(password).encode("utf-8"), salt,
                int(params.get("iterations", 600000)), dklen=int(params.get("dklen", 32)),
            )
        else:
            return False
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(derived, expected)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_digest(token: str) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def session_expiry(now: datetime | None = None) -> tuple[str, str]:
    current = now or datetime.now(timezone.utc)
    absolute = current + timedelta(hours=SESSION_ABSOLUTE_HOURS)
    idle = current + timedelta(hours=SESSION_IDLE_HOURS)
    return idle.replace(microsecond=0).isoformat(), absolute.replace(microsecond=0).isoformat()


def validate_username(username) -> str:
    value = str(username or "").strip()
    if not USERNAME_RE.match(value):
        raise ValueError(
            "Username 3-64 karakter: huruf, angka, titik, garis bawah atau tanda hubung."
        )
    return value


def role_label(role: str) -> str:
    return ROLE_LABELS.get(role, role)
