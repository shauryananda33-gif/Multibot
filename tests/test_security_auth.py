import io
import json
from dataclasses import replace

import main


def _call_post(app, path, payload, headers=None):
    body = json.dumps(payload).encode("utf-8")
    env = {
        "PATH_INFO": path,
        "REQUEST_METHOD": "POST",
        "HTTP_HOST": "localhost:8000",
        "CONTENT_LENGTH": str(len(body)),
        "wsgi.input": io.BytesIO(body),
    }
    if headers:
        env.update(headers)
    captured = {}
    raw = b"".join(app(env, lambda st, hdrs: captured.update(status=st, headers=dict(hdrs))))
    return captured["status"], json.loads(raw.decode("utf-8"))


def test_mutating_and_sandbox_routes_fail_closed_without_admin_token(monkeypatch):
    monkeypatch.setenv("ADMIN_API_TOKEN", "secret-test-token")
    monkeypatch.setenv("ENABLE_PY_SANDBOX", "true")
    app = main.build_app()

    for path in ("/api/pylab/run", "/api/pylab/save", "/api/pylab/delete", "/api/builder/run", "/api/builder/save"):
        status, data = _call_post(app, path, {})
        assert status == "401 Unauthorized", f"{path} returned {status}"
        assert data["ok"] is False

        status2, _ = _call_post(app, path, {}, {"HTTP_X_ADMIN_TOKEN": "wrong-token"})
        assert status2 == "401 Unauthorized"


def test_sandbox_disabled_in_production_even_with_valid_token(monkeypatch):
    monkeypatch.setenv("ADMIN_API_TOKEN", "secret-test-token")
    monkeypatch.setenv("ENABLE_PY_SANDBOX", "false")
    app = main.build_app()
    status, data = _call_post(
        app, "/api/pylab/run", {"code": "def on_bar(c,b,h): pass"},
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
