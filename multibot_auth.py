"""Operator accounts for MULTIBOT2.

Session-cookie login modelled on OpenAlgo's auth (username + password, hashed
at rest, server-side sessions that can be revoked) implemented with the
standard library only, because the runtime is a bare WSGI app with no Flask.

Machine callers keep working through API tokens (`ADMIN_API_TOKEN`,
`DASHBOARD_API_TOKEN`, `MULTIBOT_API_TOKENS`); humans use the login form.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

SESSION_COOKIE = "mb_session"
SESSION_TTL_HOURS = 12
REMEMBER_TTL_DAYS = 30
_FAIL_WINDOW = 900
_FAIL_LIMIT = 6

DB_PATH = os.getenv("MULTIBOT_AUTH_DB") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "data", "multibot_auth.db"
)

_LOCK = threading.Lock()
_FAILURES: dict[str, list[float]] = {}

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{3,64}$")


class AuthError(ValueError):
    """Raised for invalid credentials, disabled accounts or weak passwords."""


# ---------------------------------------------------------------- storage


def _connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db() -> None:
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                account_id TEXT NOT NULL,
                is_admin INTEGER NOT NULL DEFAULT 1,
                is_active INTEGER NOT NULL DEFAULT 1,
                must_change_password INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                last_login_at TEXT
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                user_agent TEXT,
                ip TEXT,
                revoked INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
            """
        )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- passwords


def hash_password(password: str) -> str:
    """scrypt hash: ``scrypt$n$r$p$salt_hex$hash_hex``."""
    if not isinstance(password, str) or len(password) < 8:
        raise AuthError("Password must be at least 8 characters.")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_hex, hash_hex = str(stored).split("$")
        if scheme != "scrypt":
            return False
        digest = hashlib.scrypt(
            str(password).encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n), r=int(r), p=int(p), dklen=len(hash_hex) // 2,
        )
        return hmac.compare_digest(digest.hex(), hash_hex)
    except Exception:
        return False


def _validate_username(username: str) -> str:
    name = str(username or "").strip()
    if not _USERNAME_RE.match(name):
        raise AuthError("Username must be 3-64 characters: letters, digits, . _ @ -")
    return name


# ---------------------------------------------------------------- accounts


def create_user(username: str, password: str, *, account_id: str | None = None,
                is_admin: bool = True, must_change_password: bool = False) -> dict:
    name = _validate_username(username)
    init_db()
    with _connect() as conn:
        existing = conn.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()
        if existing:
            raise AuthError(f"User {name!r} already exists.")
        conn.execute(
            "INSERT INTO users (username, password_hash, account_id, is_admin, is_active,"
            " must_change_password, created_at) VALUES (?,?,?,?,1,?,?)",
            (name, hash_password(password), str(account_id or name), int(bool(is_admin)),
             int(bool(must_change_password)), _iso(_now())),
        )
    return get_user(name) or {}


def set_password(username: str, password: str, *, must_change: bool = False) -> None:
    name = _validate_username(username)
    init_db()
    with _connect() as conn:
        row = conn.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()
        if not row:
            raise AuthError(f"Unknown user {name!r}.")
        conn.execute(
            "UPDATE users SET password_hash = ?, must_change_password = ? WHERE id = ?",
            (hash_password(password), int(bool(must_change)), row["id"]),
        )
        conn.execute("UPDATE sessions SET revoked = 1 WHERE user_id = ?", (row["id"],))


def set_active(username: str, active: bool) -> None:
    name = _validate_username(username)
    init_db()
    with _connect() as conn:
        row = conn.execute("SELECT id, is_admin, is_active FROM users WHERE username = ?", (name,)).fetchone()
        if not row:
            raise AuthError(f"Unknown user {name!r}.")
        if not active:
            _guard_last_admin(conn, row, action="deactivate")
        conn.execute("UPDATE users SET is_active = ? WHERE id = ?", (int(bool(active)), row["id"]))
        if not active:
            conn.execute("UPDATE sessions SET revoked = 1 WHERE user_id = ?", (row["id"],))


def _guard_last_admin(conn, row, *, action: str) -> None:
    """Refuse to remove the only remaining way in.

    Demoting, deactivating or deleting the last active admin would lock every
    operator out of a dashboard that has no signup page and no email reset.
    """
    if not (row["is_admin"] and row["is_active"]):
        return
    others = int(conn.execute(
        "SELECT COUNT(*) FROM users WHERE is_admin = 1 AND is_active = 1 AND id != ?",
        (row["id"],),
    ).fetchone()[0])
    if others == 0:
        raise AuthError(
            f"Refusing to {action} the last active admin. Create or promote another admin first."
        )


def count_admins(*, active_only: bool = True) -> int:
    init_db()
    sql = "SELECT COUNT(*) FROM users WHERE is_admin = 1"
    if active_only:
        sql += " AND is_active = 1"
    with _connect() as conn:
        return int(conn.execute(sql).fetchone()[0])


def set_admin(username: str, is_admin: bool) -> None:
    """Grant or revoke the admin role, never leaving zero active admins."""
    name = _validate_username(username)
    init_db()
    with _connect() as conn:
        row = conn.execute("SELECT id, is_admin, is_active FROM users WHERE username = ?", (name,)).fetchone()
        if not row:
            raise AuthError(f"Unknown user {name!r}.")
        if not is_admin:
            _guard_last_admin(conn, row, action="demote")
        conn.execute("UPDATE users SET is_admin = ? WHERE id = ?", (int(bool(is_admin)), row["id"]))


def rename_user(username: str, new_username: str) -> dict:
    """Rename in place, keeping the row id and account ownership.

    Sessions are revoked: the cookie is bound to the user id, but an operator
    who no longer exists under the old name should not keep browsing silently.
    """
    name = _validate_username(username)
    new_name = _validate_username(new_username)
    if name.lower() == new_name.lower():
        return get_user(name) or {}
    init_db()
    with _connect() as conn:
        row = conn.execute("SELECT id, is_admin, is_active FROM users WHERE username = ?", (name,)).fetchone()
        if not row:
            raise AuthError(f"Unknown user {name!r}.")
        taken = conn.execute("SELECT id FROM users WHERE username = ?", (new_name,)).fetchone()
        if taken:
            raise AuthError(f"User {new_name!r} already exists.")
        conn.execute("UPDATE users SET username = ? WHERE id = ?", (new_name, row["id"]))
        conn.execute("UPDATE sessions SET revoked = 1 WHERE user_id = ?", (row["id"],))
    return get_user(new_name) or {}


def delete_user(username: str) -> None:
    name = _validate_username(username)
    init_db()
    with _connect() as conn:
        row = conn.execute("SELECT id, is_admin, is_active FROM users WHERE username = ?", (name,)).fetchone()
        if not row:
            raise AuthError(f"Unknown user {name!r}.")
        _guard_last_admin(conn, row, action="delete")
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
        conn.execute("DELETE FROM users WHERE id = ?", (row["id"],))


def get_user(username: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    return dict(row) if row else None


def list_users() -> list[dict]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, username, account_id, is_admin, is_active, created_at, last_login_at"
            " FROM users ORDER BY id"
        ).fetchall()
    return [dict(r) for r in rows]


def user_count() -> int:
    init_db()
    with _connect() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])


# ---------------------------------------------------------------- login


def _fail_key(username: str, ip: str) -> str:
    return f"{username.strip().lower()}|{ip}"


def _recent_failures(key: str) -> int:
    cutoff = time.time() - _FAIL_WINDOW
    with _LOCK:
        stamps = [t for t in _FAILURES.get(key, []) if t >= cutoff]
        _FAILURES[key] = stamps
        return len(stamps)


def _record_failure(key: str) -> None:
    with _LOCK:
        _FAILURES.setdefault(key, []).append(time.time())


def _clear_failures(key: str) -> None:
    with _LOCK:
        _FAILURES.pop(key, None)


def authenticate(username: str, password: str, *, ip: str = "") -> dict:
    """Return the user row on success. Raises AuthError otherwise.

    Comparison is constant-time on the password hash. Failed attempts are
    rate limited per username+IP so a login form cannot be brute forced.
    """
    name = str(username or "").strip()
    key = _fail_key(name, ip)
    if _recent_failures(key) >= _FAIL_LIMIT:
        raise AuthError("Too many failed attempts. Try again later.")

    row = get_user(name) if name else None
    stored = row["password_hash"] if row else hash_password("invalid-placeholder")
    ok = verify_password(password, stored)
    if not row or not ok:
        _record_failure(key)
        raise AuthError("Invalid username or password.")
    if not int(row["is_active"]):
        raise AuthError("This account is disabled.")

    _clear_failures(key)
    with _connect() as conn:
        conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (_iso(_now()), row["id"]))
    row["last_login_at"] = _iso(_now())
    return row


# ---------------------------------------------------------------- sessions


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(user: dict, *, ip: str = "", user_agent: str = "",
                   remember: bool = False) -> tuple[str, int]:
    init_db()
    token = secrets.token_urlsafe(32)
    ttl = timedelta(days=REMEMBER_TTL_DAYS) if remember else timedelta(hours=SESSION_TTL_HOURS)
    now = _now()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, expires_at, last_seen_at,"
            " user_agent, ip) VALUES (?,?,?,?,?,?,?)",
            (_hash_token(token), user["id"], _iso(now), _iso(now + ttl), _iso(now),
             str(user_agent)[:255], str(ip)[:64]),
        )
    return token, int(ttl.total_seconds())


def resolve_session(token: str) -> dict | None:
    """Return {user fields, session_expires_at} for a live session token."""
    if not token:
        return None
    init_db()
    now = _now()
    with _connect() as conn:
        row = conn.execute(
            "SELECT s.expires_at, s.revoked, u.id, u.username, u.account_id, u.is_admin,"
            " u.is_active, u.must_change_password, u.last_login_at"
            " FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?",
            (_hash_token(token),),
        ).fetchone()
        if not row:
            return None
        if int(row["revoked"]) or not int(row["is_active"]):
            return None
        try:
            expires = datetime.fromisoformat(str(row["expires_at"]))
        except ValueError:
            return None
        if expires <= now:
            conn.execute("UPDATE sessions SET revoked = 1 WHERE token_hash = ?", (_hash_token(token),))
            return None
        conn.execute("UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?",
                     (_iso(now), _hash_token(token)))
    data = dict(row)
    data.pop("revoked", None)
    data.pop("is_active", None)
    data["session_expires_at"] = data.pop("expires_at")
    data["is_admin"] = bool(data["is_admin"])
    data["must_change_password"] = bool(data["must_change_password"])
    return data


def revoke_session(token: str) -> None:
    if not token:
        return
    init_db()
    with _connect() as conn:
        conn.execute("UPDATE sessions SET revoked = 1 WHERE token_hash = ?", (_hash_token(token),))


def revoke_user_sessions(user_id: int, *, keep_token: str = "") -> int:
    init_db()
    keep = _hash_token(keep_token) if keep_token else ""
    with _connect() as conn:
        if keep:
            cur = conn.execute(
                "UPDATE sessions SET revoked = 1 WHERE user_id = ? AND token_hash != ?",
                (int(user_id), keep),
            )
        else:
            cur = conn.execute("UPDATE sessions SET revoked = 1 WHERE user_id = ?", (int(user_id),))
        return int(cur.rowcount or 0)


# ---------------------------------------------------------------- cookies


def parse_cookie(env, name: str = SESSION_COOKIE) -> str:
    raw = str(env.get("HTTP_COOKIE") or "")
    for part in raw.split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value.strip()
    return ""


def _is_https(env) -> bool:
    proto = str(env.get("HTTP_X_FORWARDED_PROTO") or "").split(",")[0].strip().lower()
    if proto:
        return proto == "https"
    return str(env.get("wsgi.url_scheme") or "").lower() == "https"


def session_cookie(env, token: str, max_age: int) -> tuple[str, str]:
    parts = [
        f"{SESSION_COOKIE}={token}",
        "Path=/",
        "HttpOnly",
        "SameSite=Lax",
        f"Max-Age={int(max_age)}",
    ]
    if _is_https(env):
        parts.append("Secure")
    return ("Set-Cookie", "; ".join(parts))


def clear_cookie(env) -> tuple[str, str]:
    parts = [f"{SESSION_COOKIE}=", "Path=/", "HttpOnly", "SameSite=Lax", "Max-Age=0"]
    if _is_https(env):
        parts.append("Secure")
    return ("Set-Cookie", "; ".join(parts))


def session_from_env(env) -> dict | None:
    return resolve_session(parse_cookie(env))


# ---------------------------------------------------------------- cli


def _cli(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="multibot_auth", description="MULTIBOT2 operator accounts")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_create = sub.add_parser("create", help="create an operator account")
    p_create.add_argument("username")
    p_create.add_argument("--password", default="")
    p_create.add_argument("--account-id", default="")
    p_create.add_argument("--no-admin", action="store_true")

    p_pass = sub.add_parser("set-password", help="set a password and revoke sessions")
    p_pass.add_argument("username")
    p_pass.add_argument("--password", default="")

    p_del = sub.add_parser("delete", help="delete an account")
    p_del.add_argument("username")

    p_off = sub.add_parser("disable", help="disable an account")
    p_off.add_argument("username")

    p_on = sub.add_parser("enable", help="enable an account")
    p_on.add_argument("username")

    p_rename = sub.add_parser("rename", help="rename an account in place")
    p_rename.add_argument("username")
    p_rename.add_argument("new_username")

    p_role = sub.add_parser("set-admin", help="grant or revoke the admin role")
    p_role.add_argument("username")
    p_role.add_argument("value", choices=["true", "false"])

    sub.add_parser("list", help="list accounts")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "create":
            password = args.password or secrets.token_urlsafe(12)
            user = create_user(args.username, password, account_id=args.account_id or None,
                               is_admin=not args.no_admin)
            print(f"created {user['username']} (account={user['account_id']}, admin={user['is_admin']})")
            if not args.password:
                print(f"generated password: {password}")
                print("change it after first login: python -m multibot_auth set-password <user>")
        elif args.cmd == "set-password":
            password = args.password or secrets.token_urlsafe(12)
            set_password(args.username, password)
            print(f"password updated for {args.username}; all sessions revoked")
            if not args.password:
                print(f"generated password: {password}")
        elif args.cmd == "delete":
            delete_user(args.username)
            print(f"deleted {args.username}")
        elif args.cmd == "rename":
            user = rename_user(args.username, args.new_username)
            print(f"renamed to {user.get('username')}; sessions revoked")
        elif args.cmd == "set-admin":
            set_admin(args.username, args.value == "true")
            print(f"{args.username} admin={args.value}")
        elif args.cmd == "disable":
            set_active(args.username, False)
            print(f"disabled {args.username}")
        elif args.cmd == "enable":
            set_active(args.username, True)
            print(f"enabled {args.username}")
        else:
            for u in list_users():
                print(json.dumps(u, default=str))
    except AuthError as exc:
        print(f"error: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli(__import__("sys").argv[1:]))
