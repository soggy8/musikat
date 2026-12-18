"""Optional accounts: register/login/logout, the admin from the environment, and the
server-side rule that only the admin writes to the Navidrome library."""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

import accounts
import app as app_module
import config
from utils.job_store import _db

ADMIN_PW = "correct horse battery"
USER_PW = "another long password"
DENIED = "Only the admin account can add music to the Navidrome library"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    """Empty accounts, no admin, signup open, no rate-limit history."""
    conn = _db()
    with conn:
        conn.execute("DELETE FROM sessions")
        conn.execute("DELETE FROM users")
        conn.execute("DELETE FROM download_jobs")
    accounts.reset_rate_limits()
    monkeypatch.setattr(config, "ADMIN_USERNAME", "")
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "")
    monkeypatch.setattr(config, "ALLOW_SIGNUP", True)
    monkeypatch.setattr(config, "AUTH_PASSWORD", "")
    monkeypatch.setattr(app_module, "submit_download", lambda *a, **k: None)
    yield


def new_client() -> TestClient:
    return TestClient(app_module.app)


def register(c, name="alice", pw=USER_PW):
    return c.post("/api/auth/register", json={"username": name, "password": pw})


def make_admin(monkeypatch, name="boss"):
    monkeypatch.setattr(config, "ADMIN_USERNAME", name)
    monkeypatch.setattr(config, "ADMIN_PASSWORD", ADMIN_PW)
    accounts.seed_admin()


def login_admin(monkeypatch, name="boss") -> TestClient:
    make_admin(monkeypatch, name)
    c = new_client()
    assert c.post("/api/auth/login", json={"username": name, "password": ADMIN_PW}).status_code == 200
    return c


# ---------- basics ----------

def test_register_login_logout_me():
    c = new_client()
    assert c.get("/api/auth/me").json()["user"] is None

    r = register(c, "Alice")
    assert r.status_code == 200
    assert r.json()["user"] == {"username": "alice", "is_admin": False}
    assert c.get("/api/auth/me").json()["user"] == {"username": "alice", "is_admin": False}

    assert c.post("/api/auth/logout").status_code == 200
    assert c.get("/api/auth/me").json()["user"] is None

    r = c.post("/api/auth/login", json={"username": "ALICE", "password": USER_PW})
    assert r.status_code == 200
    assert c.get("/api/auth/me").json()["user"]["username"] == "alice"


def test_cookie_flags_and_server_side_logout():
    c = new_client()
    r = register(c)
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "secure" not in cookie
    assert "max-age=2592000" in cookie
    token = c.cookies.get("musikat_session")

    # Only a hash is stored
    stored = [row["token_hash"] for row in _db().execute("SELECT token_hash FROM sessions")]
    assert stored and token not in stored

    c.post("/api/auth/logout")
    other = new_client()
    other.cookies.set("musikat_session", token)  # the old token no longer works
    assert other.get("/api/auth/me").json()["user"] is None


def test_cookie_is_secure_behind_https_proxy():
    r = new_client().post(
        "/api/auth/register", json={"username": "bob_1", "password": USER_PW},
        headers={"X-Forwarded-Proto": "https"})
    assert "secure" in r.headers["set-cookie"].lower()


def test_validation_and_duplicates():
    c = new_client()
    assert register(c, "ab").status_code == 400
    assert register(c, "bad name!").status_code == 400
    assert register(c, "alice", "short").status_code == 400
    assert register(c, "alice").status_code == 200
    assert register(new_client(), "ALICE").status_code == 409


def test_passwords_are_hashed_with_scrypt_and_salt():
    register(new_client(), "alice")
    register(new_client(), "carol")
    rows = [r["password_hash"] for r in _db().execute("SELECT password_hash FROM users")]
    assert all(h.startswith("scrypt$") and USER_PW not in h for h in rows)
    assert rows[0] != rows[1]


def test_signup_can_be_closed(monkeypatch):
    monkeypatch.setattr(config, "ALLOW_SIGNUP", False)
    assert register(new_client()).status_code == 403


# ---------- admin from the environment ----------

def test_admin_is_seeded_and_username_is_reserved(monkeypatch):
    make_admin(monkeypatch, "Boss")
    row = _db().execute("SELECT username, is_admin FROM users").fetchone()
    assert (row["username"], row["is_admin"]) == ("boss", 1)

    assert register(new_client(), "BOSS").status_code == 409

    c = new_client()
    r = c.post("/api/auth/login", json={"username": "boss", "password": ADMIN_PW})
    assert r.json()["user"] == {"username": "boss", "is_admin": True}
    assert c.get("/api/auth/me").json()["is_admin"] is True


def test_admin_password_change_and_demotion(monkeypatch):
    make_admin(monkeypatch)
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "a brand new password")
    accounts.seed_admin()
    c = new_client()
    assert c.post("/api/auth/login", json={"username": "boss", "password": ADMIN_PW}).status_code == 401
    assert c.post("/api/auth/login", json={"username": "boss", "password": "a brand new password"}).status_code == 200

    # A different admin name in the environment: the old account loses its rights
    make_admin(monkeypatch, "chief")
    flags = {r["username"]: r["is_admin"] for r in _db().execute("SELECT username, is_admin FROM users")}
    assert flags == {"boss": 0, "chief": 1}

    # Nothing set: nobody is admin
    monkeypatch.setattr(config, "ADMIN_USERNAME", "")
    accounts.seed_admin()
    assert _db().execute("SELECT COUNT(*) FROM users WHERE is_admin = 1").fetchone()[0] == 0


# ---------- wrong password and rate limit ----------

def test_wrong_password_is_generic_and_rate_limited():
    register(new_client(), "alice")
    c = new_client()
    for _ in range(5):
        r = c.post("/api/auth/login", json={"username": "alice", "password": "nope nope nope"})
        assert r.status_code == 401 and r.json()["detail"] == "Wrong username or password"
    unknown = c.post("/api/auth/login", json={"username": "nobody", "password": "nope nope nope"})
    assert unknown.json()["detail"] == "Wrong username or password"

    # Sixth try is blocked, even with the right password
    r = c.post("/api/auth/login", json={"username": "alice", "password": USER_PW})
    assert r.status_code == 429
    # Another username is not affected
    assert c.post("/api/auth/login", json={"username": "nobody", "password": "x"}).status_code == 401


def test_successful_login_clears_failures():
    register(new_client(), "alice")
    c = new_client()
    for _ in range(4):
        c.post("/api/auth/login", json={"username": "alice", "password": "nope nope nope"})
    assert c.post("/api/auth/login", json={"username": "alice", "password": USER_PW}).status_code == 200
    for _ in range(4):
        assert c.post("/api/auth/login", json={"username": "alice", "password": "wrong wrong"}).status_code == 401


# ---------- authorization ----------

def test_anonymous_and_normal_user_cannot_use_navidrome():
    for c in (new_client(), _registered()):
        r = c.post("/api/download", json={"track_id": "1", "location": "navidrome"})
        assert r.status_code == 403 and r.json()["detail"] == DENIED
        r = c.post("/api/download", json={"track_id": "1", "location": "local", "navidrome_library": "/x"})
        assert r.status_code == 403


def _registered() -> TestClient:
    c = new_client()
    register(c, "alice")
    return c


def test_local_download_is_open_to_everyone():
    for i, c in enumerate((new_client(), _registered())):
        r = c.post("/api/download", json={"track_id": f"loc{i}a", "location": "local"})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "queued"
        r = c.post("/api/download", json={"track_id": f"loc{i}b"})  # location defaults to local
        assert r.status_code == 200, r.text


def test_admin_can_download_into_navidrome(monkeypatch):
    c = login_admin(monkeypatch)
    r = c.post("/api/download", json={"track_id": "9", "location": "navidrome"})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("method,path,body", [
    ("post", "/api/download", {"track_id": "1", "location": "navidrome"}),
    ("post", "/api/download/album", {"album_id": "1", "location": "navidrome"}),
    ("post", "/api/download/artist", {"artist_id": "1", "location": "navidrome"}),
    ("post", "/api/download/playlist", {"playlist_id": "1", "location": "navidrome"}),
    ("post", "/api/import/abc/download", {"track_ids": ["1"], "location": "navidrome"}),
    ("post", "/api/reverse/download",
     {"youtube_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "spotify_track_id": "1", "location": "navidrome"}),
    ("post", "/api/upload", None),
    ("post", "/api/subscriptions", {"kind": "artist", "ref": "1"}),
    ("post", "/api/subscriptions/abc/check", None),
    ("delete", "/api/subscriptions/abc", None),
    ("post", "/api/wanted/retry", {}),
    ("delete", "/api/wanted/deezer/1", None),
    ("post", "/api/upgrade", {"paths": ["a.mp3"]}),
    ("post", "/api/library/reindex", None),
    ("put", "/api/settings", {"download_source": "youtube"}),
])
def test_admin_only_endpoints_refuse_non_admins(method, path, body):
    for c in (new_client(), _registered()):
        kwargs = {"json": body} if body is not None else {}
        if path == "/api/upload":
            kwargs = {"files": {"file": ("a.mp3", b"x", "audio/mpeg")}}
        r = getattr(c, method)(path, **kwargs)
        assert r.status_code == 403, (path, r.status_code, r.text)
        assert r.json()["detail"] == DENIED


def test_upload_admin_ok_and_non_admin_refused(monkeypatch):
    monkeypatch.setattr(app_module.uploads, "accept_upload", lambda *a: {"job_id": "upload-1"})
    files = {"file": ("a.mp3", b"x", "audio/mpeg")}
    assert new_client().post("/api/upload", files=files).status_code == 403
    assert _registered().post("/api/upload", files=files).status_code == 403
    c = login_admin(monkeypatch)
    r = c.post("/api/upload", files=files)
    assert r.status_code == 200 and r.json() == {"job_id": "upload-1"}


def test_search_stays_open_to_anonymous():
    assert new_client().get("/api/metadata/providers").status_code == 200
    assert new_client().get("/api/formats").status_code == 200


# ---------- AUTH_PASSWORD (lock the whole site) ----------

def test_site_lock_still_works_and_counts_as_admin(monkeypatch):
    monkeypatch.setattr(config, "AUTH_PASSWORD", "sitepass")
    monkeypatch.setattr(config, "AUTH_USERNAME", "admin")
    c = new_client()
    assert c.get("/api/formats").status_code == 401
    assert c.get("/api/health").json() == {"status": "healthy"}

    basic = {"Authorization": "Basic " + base64.b64encode(b"admin:sitepass").decode()}
    assert c.get("/api/formats", headers=basic).status_code == 200
    assert c.get("/api/formats", headers={"Authorization": "Bearer sitepass"}).status_code == 200
    assert c.get("/api/formats", headers={"Authorization": "Bearer wrong"}).status_code == 401

    r = c.post("/api/download", json={"track_id": "1", "location": "navidrome"}, headers=basic)
    assert r.status_code == 200, r.text
    me = c.get("/api/auth/me", headers=basic).json()
    assert me["is_admin"] is True and me["site_login"] is True and me["user"] is None
    assert c.post("/api/download", json={"track_id": "1", "location": "navidrome"}).status_code == 401
