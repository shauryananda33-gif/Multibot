import io
import json
from dataclasses import replace

import main


def _call_route(app, method, path, payload=None, headers=None):
    body = json.dumps(payload or {}).encode("utf-8") if method == "POST" else b""
    env = {
        "PATH_INFO": path,
        "REQUEST_METHOD": method,
        "HTTP_HOST": "localhost:8000",
        "CONTENT_LENGTH": str(len(body)),
        "wsgi.input": io.BytesIO(body),
    }
    if headers:
        env.update(headers)
    captured = {}
    raw = b"".join(app(env, lambda st, hdrs: captured.update(status=st, headers=dict(hdrs))))
    return captured["status"], json.loads(raw.decode("utf-8"))


def test_all_protected_endpoints_fail_closed(monkeypatch):
    app = main.build_app()
    protected = [
        ("POST", "/api/pylab/run"),
        ("POST", "/api/pylab/save"),
        ("POST", "/api/pylab/delete"),
        ("POST", "/api/builder/run"),
        ("POST", "/api/builder/save"),
        ("GET", "/api/backtest"),
        ("POST", "/api/telegram/test"),
    ]

    # 1. Missing ADMIN_API_TOKEN env var -> all fail closed 401
    monkeypatch.delenv("ADMIN_API_TOKEN", raising=False)
    for method, path in protected:
        status, data = _call_route(app, method, path, headers={"HTTP_AUTHORIZATION": "Bearer anything"})
        assert status == "401 Unauthorized", (path, status)
        assert data["ok"] is False

    # 2. Missing or wrong token when ADMIN_API_TOKEN is set -> all fail closed 401
    monkeypatch.setenv("ADMIN_API_TOKEN", "secret-test-token")
    monkeypatch.setenv("ENABLE_PY_SANDBOX", "true")
    for method, path in protected:
        st_missing, _ = _call_route(app, method, path)
        assert st_missing == "401 Unauthorized", (path, st_missing)
        st_wrong, _ = _call_route(app, method, path, headers={"HTTP_X_ADMIN_TOKEN": "wrong-token"})
        assert st_wrong == "401 Unauthorized", (path, st_wrong)

    # 3. Valid token passes auth guard (never 401)
    monkeypatch.setattr(main, "ensure_runtime", lambda: None)
    for method, path in protected:
        st_ok, _ = _call_route(app, method, path, headers={"HTTP_AUTHORIZATION": "Bearer secret-test-token"})
        assert st_ok != "401 Unauthorized", (path, st_ok)


def test_sandbox_disabled_in_production_even_with_valid_token(monkeypatch):
    monkeypatch.setenv("ADMIN_API_TOKEN", "secret-test-token")
    monkeypatch.setenv("ENABLE_PY_SANDBOX", "false")
    app = main.build_app()
    status, data = _call_route(
        app, "POST", "/api/pylab/run", {"code": "def on_bar(c,b,h): pass"},
        {"HTTP_AUTHORIZATION": "Bearer secret-test-token"},
    )
    assert status == "403 Forbidden"
    assert data["code"] == "SANDBOX_DISABLED"


def test_telegram_commands_reject_non_admin_sender_ids(monkeypatch):
    monkeypatch.setenv("ADMIN_USER_IDS", "999001")
    monkeypatch.setattr(main, "settings", replace(main.settings, telegram_chat_id="-100123"))
    monkeypatch.setattr(main.DB, "claim_telegram_update", lambda *a, **kw: True)
    monkeypatch.setattr(main.DB, "complete_telegram_update", lambda *a, **kw: None)
    called = []
    monkeypatch.setattr(main, "_handle_command", lambda cid, cmd: called.append((cid, cmd)))

    main._process_telegram_update({
        "update_id": 101,
        "message": {"chat": {"id": -100123}, "from": {"id": 111222}, "text": "/newspause"},
    })
    assert called == []

    main._process_telegram_update({
        "update_id": 102,
        "message": {"chat": {"id": -100123}, "from": {"id": 999001}, "text": "/newspause"},
    })
    assert called == [("-100123", "/newspause")]
