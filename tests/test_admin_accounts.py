"""Owner-only account management.

The dashboard has no signup page on purpose: accounts exist because the owner
created them. These tests pin the two halves of that contract -- the owner can
create, promote, reset, disable and delete; a created account can do none of it
and cannot even change its own password.
"""
from __future__ import annotations

import io
import json

import pytest

import main as app_main
import multibot_auth as auth

OWNER = "shaurya"
OWNER_PASSWORD = "owner-secret-pass"


@pytest.fixture()
def auth_db(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "DB_PATH", str(tmp_path / "auth.db"))
    auth._FAILURES.clear()
    auth.init_db()
    monkeypatch.delenv("ADMIN_API_TOKEN", raising=False)
    monkeypatch.delenv("DASHBOARD_API_TOKEN", raising=False)
    monkeypatch.delenv("MULTIBOT_API_TOKEN", raising=False)
    return auth


@pytest.fixture()
def owner(auth_db):
    user = auth.create_user(OWNER, OWNER_PASSWORD, is_admin=True)
    token, _ = auth.create_session(user)
    return {"user": user, "token": token}


def _call(method, path, *, cookie=None, token=None, payload=None, host="localhost:10000"):
    app = app_main.build_app()
    body = json.dumps(payload).encode("utf-8") if isinstance(payload, dict) else (payload or b"")
    captured = {}
    env = {
        "PATH_INFO": path, "QUERY_STRING": "", "REQUEST_METHOD": method,
        "HTTP_HOST": host, "CONTENT_LENGTH": str(len(body)),
        "CONTENT_TYPE": "application/json", "wsgi.input": io.BytesIO(body),
    }
    if cookie:
        env["HTTP_COOKIE"] = f"mb_session={cookie}"
    if token:
        env["HTTP_X_ADMIN_TOKEN"] = token
    raw = b"".join(app(env, lambda status, headers: captured.update(status=status, headers=dict(headers))))
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        parsed = {"raw": raw.decode("utf-8", "replace")}
    return captured.get("status", ""), parsed


# ------------------------------------------------------------------ creation


def test_owner_creates_a_plain_account(auth_db, owner):
    status, body = _call("POST", "/api/admin/users", cookie=owner["token"],
                         payload={"username": "ravi", "password": "ravi-secret-pass"})
    assert status == "201 Created", body
    assert body["user"]["username"] == "ravi"
    assert body["user"]["is_admin"] is False
    row = auth.get_user("ravi")
    assert row["is_admin"] == 0
    assert row["is_active"] == 1
    assert row["must_change_password"] == 0
    assert row["password_hash"].startswith("scrypt$")
    assert "ravi-secret-pass" not in row["password_hash"]


def test_duplicate_username_is_rejected(auth_db, owner):
    auth.create_user("ravi", "ravi-secret-pass", is_admin=False)
    status, body = _call("POST", "/api/admin/users", cookie=owner["token"],
                         payload={"username": "RAVI", "password": "another-secret"})
    assert status == "400 Bad Request"
    assert "already exists" in body["error"]


def test_owner_can_create_an_admin(auth_db, owner):
    status, body = _call("POST", "/api/admin/users", cookie=owner["token"],
                         payload={"username": "deputy", "password": "deputy-secret-pass", "is_admin": True})
    assert status == "201 Created", body
    assert body["user"]["is_admin"] is True
    assert auth.count_admins() == 2


def test_short_password_is_refused(auth_db, owner):
    status, body = _call("POST", "/api/admin/users", cookie=owner["token"],
                         payload={"username": "tiny", "password": "short"})
    assert status == "400 Bad Request"
    assert "8 characters" in body["error"]
    assert auth.get_user("tiny") is None


# ------------------------------------------------------------------- listing


def test_listing_never_returns_password_hashes(auth_db, owner):
    auth.create_user("ravi", "ravi-secret-pass", is_admin=False)
    status, body = _call("GET", "/api/admin/users", cookie=owner["token"])
    assert status == "200 OK"
    assert {u["username"] for u in body["users"]} == {OWNER, "ravi"}
    assert body["you"] == OWNER
    assert body["admin_count"] == 1
    for user in body["users"]:
        assert "password_hash" not in user


# -------------------------------------------------------------------- resets


def test_reset_password_revokes_the_target_sessions(auth_db, owner):
    ravi = auth.create_user("ravi", "ravi-secret-pass", is_admin=False)
    ravi_token, _ = auth.create_session(ravi)
    assert auth.resolve_session(ravi_token) is not None

    status, body = _call("POST", "/api/admin/users/ravi/password", cookie=owner["token"],
                         payload={"password": "brand-new-secret"})
    assert status == "200 OK", body
    assert body["sessions_revoked"] is True
    assert auth.resolve_session(ravi_token) is None
    auth.authenticate("ravi", "brand-new-secret")


def test_reset_unknown_user_is_404(auth_db, owner):
    status, body = _call("POST", "/api/admin/users/ghost/password", cookie=owner["token"],
                         payload={"password": "whatever-secret"})
    assert status == "404 Not Found"
    assert body["code"] == "NOT_FOUND"


# ------------------------------------------------------- disable and delete


def test_disabled_account_cannot_log_in_and_its_session_dies(auth_db, owner):
    auth.create_user("deputy", "deputy-secret-pass", is_admin=True)  # keeps an active admin
    ravi = auth.create_user("ravi", "ravi-secret-pass", is_admin=False)
    ravi_token, _ = auth.create_session(ravi)

    status, body = _call("PATCH", "/api/admin/users/ravi", cookie=owner["token"],
                         payload={"is_active": False})
    assert status == "200 OK", body
    assert body["user"]["is_active"] is False
    assert auth.resolve_session(ravi_token) is None
    with pytest.raises(auth.AuthError):
        auth.authenticate("ravi", "ravi-secret-pass")


def test_delete_removes_the_account_and_its_sessions(auth_db, owner):
    ravi = auth.create_user("ravi", "ravi-secret-pass", is_admin=False)
    ravi_token, _ = auth.create_session(ravi)
    status, body = _call("DELETE", "/api/admin/users/ravi", cookie=owner["token"])
    assert status == "200 OK", body
    assert auth.get_user("ravi") is None
    assert auth.resolve_session(ravi_token) is None
    with pytest.raises(auth.AuthError):
        auth.authenticate("ravi", "ravi-secret-pass")


def test_owner_cannot_delete_itself(auth_db, owner):
    status, body = _call("DELETE", f"/api/admin/users/{OWNER}", cookie=owner["token"])
    assert status == "400 Bad Request"
    assert body["code"] == "SELF_DELETE"
    assert auth.get_user(OWNER) is not None


# ------------------------------------------------------------- last admin


def test_last_admin_cannot_be_demoted(auth_db, owner):
    status, body = _call("PATCH", f"/api/admin/users/{OWNER}", cookie=owner["token"],
                         payload={"is_admin": False})
    assert status == "400 Bad Request"
    assert "last active admin" in body["error"]
    assert auth.get_user(OWNER)["is_admin"] == 1


def test_last_admin_cannot_be_disabled(auth_db, owner):
    status, body = _call("PATCH", f"/api/admin/users/{OWNER}", cookie=owner["token"],
                         payload={"is_active": False})
    assert status == "400 Bad Request"
    assert "last active admin" in body["error"]
    assert auth.get_user(OWNER)["is_active"] == 1


def test_demotion_is_allowed_once_another_admin_exists(auth_db, owner):
    auth.create_user("deputy", "deputy-secret-pass", is_admin=True)
    status, body = _call("PATCH", f"/api/admin/users/{OWNER}", cookie=owner["token"],
                         payload={"is_admin": False})
    assert status == "200 OK", body
    assert body["user"]["is_admin"] is False
    assert auth.count_admins() == 1


# --------------------------------------------------------------- role gates

ADMIN_ROUTES = (
    ("GET", "/api/admin/users", None),
    ("POST", "/api/admin/users", {"username": "x", "password": "xxxxxxxxx"}),
    ("PATCH", "/api/admin/users/ravi", {"is_active": False}),
    ("POST", "/api/admin/users/ravi/password", {"password": "xxxxxxxxx"}),
    ("DELETE", "/api/admin/users/ravi", None),
    ("POST", "/api/telegram/discover", {}),
)


@pytest.mark.parametrize("method,path,payload", ADMIN_ROUTES)
def test_a_created_account_is_forbidden_everywhere(auth_db, owner, method, path, payload):
    ravi = auth.create_user("ravi", "ravi-secret-pass", is_admin=False)
    token, _ = auth.create_session(ravi)
    status, body = _call(method, path, cookie=token, payload=payload)
    assert status == "403 Forbidden", (method, path, status, body)
    assert body["code"] == "ADMIN_ONLY"
    # Nothing changed.
    assert auth.get_user("ravi")["is_active"] == 1


@pytest.mark.parametrize("method,path,payload", ADMIN_ROUTES)
def test_anonymous_is_unauthorized_everywhere(auth_db, owner, method, path, payload):
    status, body = _call(method, path, payload=payload)
    assert status == "401 Unauthorized", (method, path, status, body)
    assert body["code"] == "UNAUTHORIZED"


def test_a_created_account_cannot_promote_itself(auth_db, owner):
    ravi = auth.create_user("ravi", "ravi-secret-pass", is_admin=False)
    token, _ = auth.create_session(ravi)
    status, body = _call("PATCH", "/api/admin/users/ravi", cookie=token, payload={"is_admin": True})
    assert status == "403 Forbidden"
    assert auth.get_user("ravi")["is_admin"] == 0


def test_a_machine_token_cannot_manage_accounts(auth_db, owner, monkeypatch):
    """A shared secret in a shell history must not be able to delete an operator."""
    monkeypatch.setenv("ADMIN_API_TOKEN", "machine-secret")
    ravi = auth.create_user("ravi", "ravi-secret-pass", is_admin=False)
    status, body = _call("DELETE", "/api/admin/users/ravi", token="machine-secret")
    assert status == "401 Unauthorized", body
    assert auth.get_user("ravi") is not None
    # Reading the account list is owner-session only too: the manage surface has
    # no machine-token path at all, so a leaked token exposes nothing here.
    status, _ = _call("GET", "/api/admin/users", token="machine-secret")
    assert status == "401 Unauthorized"


def test_a_created_account_cannot_change_its_own_password(auth_db, owner):
    ravi = auth.create_user("ravi", "ravi-secret-pass", is_admin=False)
    token, _ = auth.create_session(ravi)
    status, body = _call("POST", "/api/auth/password", cookie=token,
                         payload={"current_password": "ravi-secret-pass", "new_password": "sneaky-secret"})
    assert status == "403 Forbidden"
    assert body["code"] == "ADMIN_ONLY"
    auth.authenticate("ravi", "ravi-secret-pass")
    with pytest.raises(auth.AuthError):
        auth.authenticate("ravi", "sneaky-secret")


def test_the_owner_can_change_its_own_password(auth_db, owner):
    status, body = _call("POST", "/api/auth/password", cookie=owner["token"],
                         payload={"current_password": OWNER_PASSWORD, "new_password": "rotated-secret"})
    assert status == "200 OK", body
    auth.authenticate(OWNER, "rotated-secret")
    with pytest.raises(auth.AuthError):
        auth.authenticate(OWNER, OWNER_PASSWORD)


def test_a_created_account_still_reads_the_dashboard(auth_db, owner):
    """Role gates administration, not the trading view the owner shared."""
    ravi = auth.create_user("ravi", "ravi-secret-pass", is_admin=False)
    token, _ = auth.create_session(ravi)
    status, _ = _call("GET", "/api/builder/templates", cookie=token)
    assert status == "200 OK"


# ------------------------------------------------------------------- rename


def test_rename_keeps_the_account_and_revokes_sessions(auth_db, owner):
    ravi = auth.create_user("ravi", "ravi-secret-pass", is_admin=False)
    token, _ = auth.create_session(ravi)
    auth.rename_user("ravi", "ravi_k")
    assert auth.get_user("ravi") is None
    renamed = auth.get_user("ravi_k")
    assert renamed is not None
    assert renamed["id"] == ravi["id"]
    assert auth.resolve_session(token) is None
    auth.authenticate("ravi_k", "ravi-secret-pass")
