import hmac
import secrets
import threading
import time
from collections import deque
from functools import wraps

from flask import current_app, g, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from khata_app.db import get_db


def hash_password(password: str) -> str:
    """Hash a plaintext password using PBKDF2-SHA256."""
    return generate_password_hash(password, method="pbkdf2:sha256", salt_length=16)


def verify_password(password_hash: str, password: str) -> bool:
    """Verify a password against its stored hash."""
    if not password_hash or not password:
        return False
    return check_password_hash(password_hash, password)


def get_or_create_csrf_token() -> str:
    """Return the session's CSRF token, creating one if absent."""
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def validate_csrf() -> bool:
    """Validate X-CSRF-Token header against the active session token."""
    expected = session.get("csrf_token")
    provided = request.headers.get("X-CSRF-Token", "")
    if not expected or not provided:
        return False
    return hmac.compare_digest(expected, provided)


def csrf_protected(fn):
    """Decorator rejecting state-changing requests without a valid CSRF token."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if not validate_csrf():
                return (
                    jsonify(
                        {
                            "error": "Security token expired or missing. Please refresh the page.",
                            "code": "csrf_invalid",
                        }
                    ),
                    403,
                )
        return fn(*args, **kwargs)

    return wrapper


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding window rate limiter."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str], deque[float]] = {}

    def check(self, scope: str, identifier: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        key = (scope, identifier)
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(bucket[0] + window_seconds - now) + 1)
                return False, retry_after
            bucket.append(now)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


rate_limiter = SlidingWindowRateLimiter()


def get_client_ip() -> str:
    """Extract client IP, respecting X-Forwarded-For only if configured."""
    if current_app.config.get("TRUST_PROXY", False):
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.remote_addr or "unknown"


def rate_limited(scope: str, limit_key: str, window_key: str):
    """Decorator applying sliding-window rate limiting to an endpoint."""

    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            limit = int(current_app.config.get(limit_key, 10))
            window = int(current_app.config.get(window_key, 60))
            allowed, retry_after = rate_limiter.check(scope, get_client_ip(), limit, window)
            if not allowed:
                resp = jsonify(
                    {
                        "error": f"Too many attempts. Please wait {retry_after} seconds and try again.",
                        "code": "rate_limited",
                        "retry_after": retry_after,
                    }
                )
                resp.status_code = 429
                resp.headers["Retry-After"] = str(retry_after)
                return resp
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def login_required(fn):
    """Ensure the request has an authenticated shop user and load g.shop_id."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        user_id = session.get("user_id")
        if not user_id:
            return jsonify({"error": "Authentication required.", "code": "auth_required"}), 401

        db = get_db()
        row = db.execute(
            """
            SELECT
                u.id AS user_id,
                u.shop_id,
                u.username,
                u.full_name,
                u.role,
                u.preferred_lang,
                u.is_active,
                s.shop_name,
                s.owner_name,
                s.city,
                s.phone,
                sub.plan_name,
                sub.payment_status,
                sub.shop_status,
                sub.last_payment_at,
                sub.updated_at AS sub_updated_at
            FROM users u
            JOIN shops s ON s.id = u.shop_id
            LEFT JOIN subscriptions sub ON sub.shop_id = s.id
            WHERE u.id = ?
            """,
            (user_id,),
        ).fetchone()

        if not row or row["is_active"] != 1:
            session.clear()
            return jsonify({"error": "Authentication required.", "code": "auth_required"}), 401

        g.user = dict(row)
        g.shop_id = row["shop_id"]
        g.user_id = row["user_id"]
        g.shop_status = row["shop_status"] or "Open"
        g.payment_status = row["payment_status"] or "Paid"
        return fn(*args, **kwargs)

    return wrapper


def shop_open_required(fn):
    """Block shop data reads and writes if the shop is locked/closed (server-enforced)."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        if getattr(g, "shop_status", "Open") == "Closed":
            code = "shop_closed_unpaid" if getattr(g, "payment_status", "Paid") == "Unpaid" else "shop_closed"
            msg = (
                "Shop is closed due to unpaid subscription."
                if code == "shop_closed_unpaid"
                else "Shop is currently closed by administrator."
            )
            return jsonify({"error": msg, "code": code}), 403
        return fn(*args, **kwargs)

    return wrapper


def sync_supreme_admin_account(app) -> None:
    """
    Hash SUPREME_ADMIN_PASS into admin_accounts and discard plaintext password.
    If SUPREME_ADMIN_USER or SUPREME_ADMIN_PASS is missing, disable admin login.
    """
    from khata_app.db import _connect
    from khata_app.utils import karachi_now_iso

    admin_user = str(app.config.get("SUPREME_ADMIN_USER") or "").strip()
    admin_pass = str(app.config.pop("SUPREME_ADMIN_PASS", "") or "")

    if not admin_user or not admin_pass:
        app.config["SUPREME_ADMIN_ENABLED"] = False
        app.config["SUPREME_ADMIN_USER"] = ""
        app.config["SUPREME_ADMIN_PASS_HASH"] = None
        return

    pass_hash = hash_password(admin_pass)
    app.config["SUPREME_ADMIN_ENABLED"] = True
    app.config["SUPREME_ADMIN_USER"] = admin_user
    app.config["SUPREME_ADMIN_PASS_HASH"] = pass_hash

    conn = _connect(app.config["DATABASE_PATH"])
    try:
        now = karachi_now_iso()
        conn.execute("DELETE FROM admin_accounts WHERE lower(username) != lower(?)", (admin_user,))
        conn.execute(
            """
            INSERT INTO admin_accounts (username, password_hash, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(username) DO UPDATE SET password_hash = excluded.password_hash, updated_at = excluded.updated_at
            """,
            (admin_user, pass_hash, now),
        )
        conn.commit()
    finally:
        conn.close()


def supreme_admin_required(fn):
    """Ensure the request belongs to an authenticated Supreme Admin session."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_app.config.get("SUPREME_ADMIN_ENABLED"):
            return jsonify({"error": "Supreme Admin login is disabled.", "code": "admin_disabled"}), 403

        if not session.get("is_supreme_admin") or session.get("role") != "supreme_admin":
            if session.get("user_id"):
                return jsonify({"error": "Supreme Admin access required.", "code": "admin_required"}), 403
            return jsonify({"error": "Supreme Admin authentication required.", "code": "admin_auth_required"}), 401

        username = session.get("supreme_admin_user", "")
        db = get_db()
        row = db.execute(
            "SELECT id, username FROM admin_accounts WHERE lower(username) = lower(?)",
            (username,),
        ).fetchone()
        if not row:
            session.clear()
            return jsonify({"error": "Supreme Admin authentication required.", "code": "admin_auth_required"}), 401

        g.supreme_admin = dict(row)
        return fn(*args, **kwargs)

    return wrapper
