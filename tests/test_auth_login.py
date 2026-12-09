"""Operator login, session cookie and builder-save validation.

These tests are deterministic: no network, no real data, no time dependence
beyond a short expiry window.
"""
from __future__ import annotations

import json

import pytest

import main as app_main
import multibot_auth as auth


@pytest.fixture()
def auth_db(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "DB_PATH", str(tmp_path / "auth.db"))
    auth._FAILURES.clear()
    auth.init_db()
    return auth


def _capture_start():
    calls = {}

    def start(status, headers):
        calls["status"] = status
        calls["headers"] = list(headers)

    return start, calls


# ---------------------------------------------------------------- passwords


def test_password_hash_roundtrip():
    stored = auth.hash_password("correct horse battery")
    assert stored.startswith("scrypt$")
    assert auth.verify_password("correct horse battery", stored) is True
    assert auth.verify_password("wrong password", stored) is False


def test_password_hash_is_salted():
    assert auth.hash_password("same-password") != auth.hash_password("same-password")


def test_short_password_rejected():
    with pytest.raises(auth.AuthError):
        auth.hash_password("short")


def test_no_plaintext_password_in_store(auth_db, tmp_path):
    auth.create_user("alice", "sup3r-secret-pass")
    raw = (tmp_path / "auth.db").read_bytes()
    assert b"sup3r-secret-pass" not in raw


# ---------------------------------------------------------------- accounts


def test_create_and_authenticate(auth_db):
    auth.create_user("alice", "sup3r-secret-pass")
    assert auth.authenticate("alice", "sup3r-secret-pass")["username"] == "alice"
    with pytest.raises(auth.AuthError):
        auth.authenticate("alice", "nope-nope-nope")
    with pytest.raises(auth.AuthError):
        auth.authenticate("ghost", "sup3r-secret-pass")


def test_duplicate_username_rejected(auth_db):
    auth.create_user("bob", "sup3r-secret-pass")
    with pytest.raises(auth.AuthError):
        auth.create_user("BOB", "another-secret-pass")


def test_invalid_username_rejected(auth_db):
    with pytest.raises(auth.AuthError):
        auth.create_user("a", "sup3r-secret-pass")
    with pytest.raises(auth.AuthError):
        auth.create_user("has space", "sup3r-secret-pass")


def test_disabled_account_cannot_login(auth_db):
    # Disabling is refused for the last active admin, so keep a second one.
    auth.create_user("root", "sup3r-secret-pass")
    auth.create_user("carol", "sup3r-secret-pass")
    auth.set_active("carol", False)
    with pytest.raises(auth.AuthError):
        auth.authenticate("carol", "sup3r-secret-pass")


def test_login_rate_limit_after_repeated_failures(auth_db):
    auth.create_user("dave", "sup3r-secret-pass")
    for _ in range(auth._FAIL_LIMIT):
        with pytest.raises(auth.AuthError):
            auth.authenticate("dave", "wrong-password", ip="1.2.3.4")
    # Even the correct password is refused while the window is saturated.
    with pytest.raises(auth.AuthError) as excinfo:
        auth.authenticate("dave", "sup3r-secret-pass", ip="1.2.3.4")
    assert "Too many failed attempts" in str(excinfo.value)


# ---------------------------------------------------------------- sessions


def test_session_lifecycle(auth_db):
    user = auth.create_user("erin", "sup3r-secret-pass")
    token, max_age = auth.create_session(user)
    assert max_age > 0
    resolved = auth.resolve_session(token)
    assert resolved["username"] == "erin"
    assert resolved["is_admin"] is True

    auth.revoke_session(token)
    assert auth.resolve_session(token) is None


def test_password_change_revokes_sessions(auth_db):
    user = auth.create_user("frank", "sup3r-secret-pass")
    token, _ = auth.create_session(user)
    assert auth.resolve_session(token) is not None
    auth.set_password("frank", "brand-new-secret")
    assert auth.resolve_session(token) is None
    assert auth.authenticate("frank", "brand-new-secret")["username"] == "frank"


def test_unknown_session_token_is_rejected(auth_db):
    assert auth.resolve_session("") is None
    assert auth.resolve_session("not-a-real-token") is None


def test_cookie_parsing():
    env = {"HTTP_COOKIE": "theme=dark; mb_session=abc123; other=1"}
    assert auth.parse_cookie(env) == "abc123"
    assert auth.parse_cookie({"HTTP_COOKIE": ""}) == ""


def test_cookie_hardening_flags():
    http = dict([auth.session_cookie({"wsgi.url_scheme": "http"}, "tok", 60)])
    assert http["Set-Cookie"].startswith("mb_session=tok")
    assert "HttpOnly" in http["Set-Cookie"]
    assert "SameSite=Lax" in http["Set-Cookie"]
    assert "Secure" not in http["Set-Cookie"]

    secure = dict([auth.session_cookie({"HTTP_X_FORWARDED_PROTO": "https"}, "tok", 60)])
    assert "Secure" in secure["Set-Cookie"]

    cleared = dict([auth.clear_cookie({})])
    assert "Max-Age=0" in cleared["Set-Cookie"]


# ---------------------------------------------------------------- guards


def test_guard_allows_session_operator(auth_db, monkeypatch):
    monkeypatch.delenv("ADMIN_API_TOKEN", raising=False)
    monkeypatch.delenv("DASHBOARD_API_TOKEN", raising=False)
    user = auth.create_user("grace", "sup3r-secret-pass")
    token, _ = auth.create_session(user)
    start, calls = _capture_start()
    env = {"PATH_INFO": "/api/builder/run", "HTTP_COOKIE": f"mb_session={token}"}
    assert app_main._admin_api_guard(env, start) is None
    assert calls == {}


def test_guard_rejects_anonymous(auth_db, monkeypatch):
    monkeypatch.delenv("ADMIN_API_TOKEN", raising=False)
    monkeypatch.delenv("DASHBOARD_API_TOKEN", raising=False)
    start, calls = _capture_start()
    response = app_main._admin_api_guard({"PATH_INFO": "/api/builder/run"}, start)
    assert response is not None
    assert calls["status"].startswith("401")


def test_guard_accepts_documented_env_name(auth_db, monkeypatch):
    """The deployment names the secret DASHBOARD_API_TOKEN; that must work."""
    monkeypatch.delenv("ADMIN_API_TOKEN", raising=False)
    monkeypatch.setenv("DASHBOARD_API_TOKEN", "deployment-secret")
    start, _ = _capture_start()
    env = {"PATH_INFO": "/api/builder/run", "HTTP_X_ADMIN_TOKEN": "deployment-secret"}
    assert app_main._admin_api_guard(env, start) is None


def test_guard_accepts_legacy_env_name(auth_db, monkeypatch):
    monkeypatch.setenv("ADMIN_API_TOKEN", "legacy-secret")
    monkeypatch.delenv("DASHBOARD_API_TOKEN", raising=False)
    start, _ = _capture_start()
    env = {"PATH_INFO": "/api/builder/run", "HTTP_AUTHORIZATION": "Bearer legacy-secret"}
    assert app_main._admin_api_guard(env, start) is None


def test_guard_rejects_wrong_token(auth_db, monkeypatch):
    monkeypatch.setenv("ADMIN_API_TOKEN", "legacy-secret")
    monkeypatch.delenv("DASHBOARD_API_TOKEN", raising=False)
    start, calls = _capture_start()
    env = {"PATH_INFO": "/api/builder/run", "HTTP_X_ADMIN_TOKEN": "guess"}
    assert app_main._admin_api_guard(env, start) is not None
    assert calls["status"].startswith("401")


def test_guard_rejects_session_of_disabled_account(auth_db, monkeypatch):
    monkeypatch.delenv("ADMIN_API_TOKEN", raising=False)
    monkeypatch.delenv("DASHBOARD_API_TOKEN", raising=False)
    auth.create_user("root", "sup3r-secret-pass")
    user = auth.create_user("heidi", "sup3r-secret-pass")
    token, _ = auth.create_session(user)
    auth.set_active("heidi", False)
    start, calls = _capture_start()
    env = {"PATH_INFO": "/api/builder/run", "HTTP_COOKIE": f"mb_session={token}"}
    assert app_main._admin_api_guard(env, start) is not None
    assert calls["status"].startswith("401")


def test_authenticate_principal_from_session(auth_db):
    user = auth.create_user("ivan", "sup3r-secret-pass")
    token, _ = auth.create_session(user)
    start, _ = _capture_start()
    principal, error = app_main._authenticate_principal(
        {"PATH_INFO": "/api/chart/candles", "HTTP_COOKIE": f"mb_session={token}"}, start)
    assert error is None
    assert principal == ("ivan", True)


# ---------------------------------------------------------------- builder save


@pytest.fixture()
def builder_store(tmp_path, monkeypatch):
    import fno_builder

    path = tmp_path / "builder_strategies.json"
    monkeypatch.setattr(fno_builder, "SAVED_STRATEGIES_PATH", str(path))
    return fno_builder, path


def test_save_rejects_strategy_without_legs(builder_store):
    builder, _ = builder_store
    with pytest.raises(ValueError):
        builder.save_custom_strategy({"name": "Empty", "legs": []})
    with pytest.raises(ValueError):
        builder.save_custom_strategy({"name": "Missing"})


def test_save_rejects_strategy_without_name(builder_store):
    builder, _ = builder_store
    with pytest.raises(ValueError):
        builder.save_custom_strategy({"name": "   ", "legs": [{"side": "SELL", "option_type": "CE"}]})


def test_save_persists_named_strategy_with_legs(builder_store):
    builder, path = builder_store
    entry = builder.save_custom_strategy({
        "name": "My Straddle",
        "legs": [{"side": "SELL", "option_type": "CE", "offset": 0, "lots": 1}],
    })
    assert entry["name"] == "My Straddle"
    assert len(entry["legs"]) == 1
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored[0]["name"] == "My Straddle"


def test_delete_removes_saved_strategy(builder_store):
    builder, path = builder_store
    entry = builder.save_custom_strategy({"name": "Temp", "legs": [{"side": "BUY", "option_type": "PE"}]})
    assert builder.delete_custom_strategy(entry["id"]) is True
    assert json.loads(path.read_text(encoding="utf-8")) == []
    assert builder.delete_custom_strategy(entry["id"]) is False


def test_delete_requires_id(builder_store):
    builder, _ = builder_store
    with pytest.raises(ValueError):
        builder.delete_custom_strategy("")


def test_purge_drops_only_empty_saved_strategies(tmp_path, monkeypatch):
    import fno_builder

    path = tmp_path / "builder_strategies.json"
    path.write_text(json.dumps([
        {"id": "custom_1", "name": "custom_1", "legs": []},
        {"id": "custom_2", "name": "Keep me", "legs": [{"side": "SELL", "option_type": "CE"}]},
    ]), encoding="utf-8")
    monkeypatch.setattr(fno_builder, "SAVED_STRATEGIES_PATH", str(path))
    removed = fno_builder.purge_empty_strategies()
    assert removed == 1
    remaining = json.loads(path.read_text(encoding="utf-8"))
    assert [x["id"] for x in remaining] == ["custom_2"]
