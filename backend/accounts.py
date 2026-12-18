"""Optional user accounts. Only the admin account (set in the environment) may write
to the Navidrome library or change server state; everyone else can search and
download to their browser.

Users and sessions live in the same SQLite file as the download jobs. Passwords are
hashed with scrypt (a random salt each); a session cookie holds a random token and
only its SHA-256 is stored."""

import hashlib
import hmac
import re
import secrets
import threading
import time
from typing import Dict, Optional

from fastapi import HTTPException, Request, Response

import config
from utils.job_store import _db

COOKIE_NAME = "musikat_session"
SESSION_DAYS = 30
USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")
MIN_PASSWORD_CHARS = 10
MAX_PASSWORD_CHARS = 200  # scrypt on a huge string is a cheap way to burn CPU
ADMIN_ONLY_MESSAGE = "Only the admin account can add music to the Navidrome library"

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2 ** 14, 8, 1
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SEC = 10 * 60
REGISTER_MAX_PER_HOUR = 10


def init_accounts_db() -> None:
    conn = _db()
    with conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            is_admin INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        )
        """)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL
        )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)")


# ---------- passwords ----------

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(bytes.fromhex(digest)))
        return hmac.compare_digest(got, bytes.fromhex(digest))
    except (ValueError, TypeError):
        return False


_DUMMY_HASH = hash_password("not-a-real-password")  # so unknown usernames cost the same time


# ---------- users ----------

def _admin_username() -> str:
    return config.ADMIN_USERNAME.strip().lower()


def seed_admin() -> None:
    """Admin rights come only from the environment: the configured user is created or
    updated, and nobody else keeps them (also none at all when it is not set)."""
    conn = _db()
    username, password = _admin_username(), config.ADMIN_PASSWORD
    with conn:
        if not (username and password):
            conn.execute("UPDATE users SET is_admin = 0 WHERE is_admin != 0")
            return
        if len(password) < MIN_PASSWORD_CHARS:
            print(f"Warning: MUSIKAT_ADMIN_PASSWORD is shorter than {MIN_PASSWORD_CHARS} characters")
        row = conn.execute("SELECT id, password_hash FROM users WHERE username = ?", (username,)).fetchone()
        if row is None:
            conn.execute("INSERT INTO users (username, password_hash, is_admin, created_at) VALUES (?, ?, 1, ?)",
                         (username, hash_password(password), int(time.time())))
        else:
            if not verify_password(password, row["password_hash"]):
                # A changed password also ends the sessions made with the old one
                conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), row["id"]))
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
            conn.execute("UPDATE users SET is_admin = 1 WHERE id = ?", (row["id"],))
        conn.execute("UPDATE users SET is_admin = 0 WHERE is_admin != 0 AND username != ?", (username,))


def validate_credentials(username: str, password: str) -> str:
    """The normalised username, or 400."""
    username = (username or "").strip().lower()
    if not USERNAME_RE.match(username):
        raise HTTPException(status_code=400, detail="Username must be 3-32 characters: letters, digits, _ . -")
    if len(password or "") < MIN_PASSWORD_CHARS:
        raise HTTPException(status_code=400, detail=f"Password must be at least {MIN_PASSWORD_CHARS} characters")
    if len(password) > MAX_PASSWORD_CHARS:
        raise HTTPException(status_code=400, detail="Password is too long")
    return username


def create_user(username: str, password: str) -> Dict:
    if not config.ALLOW_SIGNUP:
        raise HTTPException(status_code=403, detail="Registration is closed")
    username = validate_credentials(username, password)
    if username == _admin_username():
        raise HTTPException(status_code=409, detail="That username is taken")
    conn = _db()
    try:
        with conn:
            cur = conn.execute("INSERT INTO users (username, password_hash, is_admin, created_at) VALUES (?, ?, 0, ?)",
                               (username, hash_password(password), int(time.time())))
    except Exception as e:
        if "UNIQUE" in str(e).upper():
            raise HTTPException(status_code=409, detail="That username is taken") from e
        raise
    return {"id": cur.lastrowid, "username": username, "is_admin": False}


def authenticate(username: str, password: str) -> Optional[Dict]:
    row = _db().execute("SELECT * FROM users WHERE username = ?", ((username or "").strip().lower(),)).fetchone()
    ok = verify_password(password or "", row["password_hash"] if row else _DUMMY_HASH)
    if not (row and ok):
        return None
    return {"id": row["id"], "username": row["username"], "is_admin": bool(row["is_admin"])}


# ---------- sessions ----------

def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _is_https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"


def start_session(response: Response, request: Request, user_id: int) -> None:
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    conn = _db()
    with conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        conn.execute("INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                     (_token_hash(token), user_id, now, now + SESSION_DAYS * 86400))
    response.set_cookie(COOKIE_NAME, token, max_age=SESSION_DAYS * 86400, httponly=True,
                        secure=_is_https(request), samesite="lax", path="/")


def end_session(response: Response, request: Request) -> None:
    token = request.cookies.get(COOKIE_NAME)
    if token:
        conn = _db()
        with conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, secure=_is_https(request), samesite="lax")


def current_user(request: Request) -> Optional[Dict]:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    row = _db().execute(
        "SELECT u.id, u.username, u.is_admin FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token_hash = ? AND s.expires_at > ?", (_token_hash(token), int(time.time()))).fetchone()
    if not row:
        return None
    return {"id": row["id"], "username": row["username"], "is_admin": bool(row["is_admin"])}


# ---------- admin check ----------

def is_admin(request: Request) -> bool:
    """The site login (AUTH_PASSWORD, checked by the middleware) counts as admin,
    and so does a logged-in admin account."""
    if getattr(request.state, "site_login", False):
        return True
    user = current_user(request)
    return bool(user and user["is_admin"])


def require_admin(request: Request) -> None:
    if not is_admin(request):
        raise HTTPException(status_code=403, detail=ADMIN_ONLY_MESSAGE)


def require_admin_for_library(request: Request, location: Optional[str], navidrome_library: Optional[str] = None) -> None:
    """Downloads to the browser are open to everyone; into a Navidrome library, admin only."""
    if location == "navidrome" or navidrome_library:
        require_admin(request)


# ---------- rate limits (in memory, per process) ----------

_attempts: Dict[tuple, list] = {}
_attempts_lock = threading.Lock()


def _recent(key: tuple, window: float) -> list:
    now = time.time()
    hits = [t for t in _attempts.get(key, []) if now - t < window]
    if hits:
        _attempts[key] = hits
    else:
        _attempts.pop(key, None)
    return hits


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def check_login_allowed(request: Request, username: str) -> None:
    with _attempts_lock:
        if len(_recent(("login", client_ip(request), (username or "").strip().lower()), LOGIN_WINDOW_SEC)) >= LOGIN_MAX_FAILURES:
            raise HTTPException(status_code=429, detail="Too many failed attempts. Try again in a few minutes.")


def record_login_failure(request: Request, username: str) -> None:
    with _attempts_lock:
        key = ("login", client_ip(request), (username or "").strip().lower())
        _recent(key, LOGIN_WINDOW_SEC)
        _attempts.setdefault(key, []).append(time.time())


def clear_login_failures(request: Request, username: str) -> None:
    with _attempts_lock:
        _attempts.pop(("login", client_ip(request), (username or "").strip().lower()), None)


def check_register_allowed(request: Request) -> None:
    with _attempts_lock:
        key = ("register", client_ip(request))
        if len(_recent(key, 3600)) >= REGISTER_MAX_PER_HOUR:
            raise HTTPException(status_code=429, detail="Too many registrations from this address. Try again later.")
        _attempts.setdefault(key, []).append(time.time())


def reset_rate_limits() -> None:
    with _attempts_lock:
        _attempts.clear()
