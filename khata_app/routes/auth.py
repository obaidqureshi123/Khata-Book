import re
import secrets
import sqlite3

from flask import Blueprint, g, jsonify, request, session

from khata_app.db import get_db
from khata_app.security import (
    csrf_protected,
    get_or_create_csrf_token,
    hash_password,
    login_required,
    rate_limited,
    verify_password,
)
from khata_app.utils import karachi_now_iso, karachi_today_str, write_audit_log

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")

_USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")


def _serialize_session_user(user_row: dict) -> dict:
    return {
        "id": user_row["user_id"],
        "username": user_row["username"],
        "full_name": user_row["full_name"],
        "role": user_row["role"],
        "preferred_lang": user_row["preferred_lang"],
        "shop": {
            "id": user_row["shop_id"],
            "shop_name": user_row["shop_name"],
            "owner_name": user_row["owner_name"],
            "city": user_row["city"],
            "phone": user_row["phone"],
            "plan_name": user_row["plan_name"] or "Monthly Basic",
            "payment_status": user_row["payment_status"] or "Paid",
            "shop_status": user_row["shop_status"] or "Open",
        },
    }


@auth_bp.get("/me")
def me():
    """Return current session state, CSRF token, and Asia/Karachi today date."""
    csrf_token = get_or_create_csrf_token()
    user_id = session.get("user_id")
    if not user_id:
        return jsonify(
            {
                "authenticated": False,
                "csrf_token": csrf_token,
                "karachi_today": karachi_today_str(),
            }
        )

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
            sub.shop_status
        FROM users u
        JOIN shops s ON s.id = u.shop_id
        LEFT JOIN subscriptions sub ON sub.shop_id = s.id
        WHERE u.id = ?
        """,
        (user_id,),
    ).fetchone()

    if not row or row["is_active"] != 1:
        session.clear()
        csrf_token = get_or_create_csrf_token()
        return jsonify(
            {
                "authenticated": False,
                "csrf_token": csrf_token,
                "karachi_today": karachi_today_str(),
            }
        )

    return jsonify(
        {
            "authenticated": True,
            "csrf_token": csrf_token,
            "karachi_today": karachi_today_str(),
            "user": _serialize_session_user(dict(row)),
        }
    )


@auth_bp.post("/register")
@rate_limited("register", "REGISTER_RATE_LIMIT", "REGISTER_RATE_WINDOW")
@csrf_protected
def register():
    """Register a new shop and its owner account."""
    data = request.get_json(silent=True) or {}
    shop_name = str(data.get("shop_name", "")).strip()
    owner_name = str(data.get("owner_name", "")).strip()
    city = str(data.get("city", "")).strip()
    phone = str(data.get("phone", "")).strip()
    username = str(data.get("username", "")).strip().lower()
    password = str(data.get("password", ""))
    preferred_lang = str(data.get("preferred_lang", "en")).strip().lower()
    if preferred_lang not in ("en", "ur"):
        preferred_lang = "en"

    if len(shop_name) < 2:
        return jsonify({"error": "Shop name must be at least 2 characters.", "code": "invalid_shop_name"}), 400
    if len(owner_name) < 2:
        return jsonify({"error": "Owner name must be at least 2 characters.", "code": "invalid_owner_name"}), 400
    if not _USERNAME_RE.match(username):
        return (
            jsonify(
                {
                    "error": "Username must be 3-32 characters (letters, numbers, _, -, .).",
                    "code": "invalid_username",
                }
            ),
            400,
        )
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters.", "code": "weak_password"}), 400

    db = get_db()
    now = karachi_now_iso()
    pw_hash = hash_password(password)

    try:
        cur = db.execute(
            """
            INSERT INTO shops (shop_name, owner_name, city, phone, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (shop_name, owner_name, city, phone, now, now),
        )
        shop_id = cur.lastrowid

        from datetime import timedelta
        from khata_app.utils import karachi_now

        due_date = (karachi_now() + timedelta(days=30)).strftime("%Y-%m-%d")
        db.execute(
            """
            INSERT INTO subscriptions (
                shop_id, plan_name, monthly_fee_paisa, payment_status, shop_status, last_payment_at, due_date, updated_at
            ) VALUES (?, 'Monthly Basic', 0, 'Paid', 'Open', ?, ?, ?)
            """,
            (shop_id, now, due_date, now),
        )

        user_cur = db.execute(
            """
            INSERT INTO users (
                shop_id, username, full_name, password_hash, role, preferred_lang, is_active, created_at
            ) VALUES (?, ?, ?, ?, 'owner', ?, 1, ?)
            """,
            (shop_id, username, owner_name, pw_hash, preferred_lang, now),
        )
        user_id = user_cur.lastrowid

        write_audit_log(
            db,
            shop_id=shop_id,
            user_id=user_id,
            actor_type="shop_user",
            entity_type="auth",
            entity_id=user_id,
            action="register",
            after_data={"shop_name": shop_name, "owner_name": owner_name, "username": username},
        )
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        return jsonify({"error": "This username is already taken.", "code": "username_taken"}), 409

    session.clear()
    session.permanent = True
    session["user_id"] = user_id
    csrf_token = secrets.token_urlsafe(32)
    session["csrf_token"] = csrf_token

    return (
        jsonify(
            {
                "authenticated": True,
                "csrf_token": csrf_token,
                "karachi_today": karachi_today_str(),
                "user": {
                    "id": user_id,
                    "username": username,
                    "full_name": owner_name,
                    "role": "owner",
                    "preferred_lang": preferred_lang,
                    "shop": {
                        "id": shop_id,
                        "shop_name": shop_name,
                        "owner_name": owner_name,
                        "city": city,
                        "phone": phone,
                        "plan_name": "Monthly Basic",
                        "payment_status": "Paid",
                        "shop_status": "Open",
                    },
                },
            }
        ),
        201,
    )


@auth_bp.post("/login")
@rate_limited("login", "LOGIN_RATE_LIMIT", "LOGIN_RATE_WINDOW")
@csrf_protected
def login():
    """Authenticate an existing shop user."""
    data = request.get_json(silent=True) or {}
    username = str(data.get("username", "")).strip().lower()
    password = str(data.get("password", ""))

    if not username or not password:
        return jsonify({"error": "Username and password are required.", "code": "missing_credentials"}), 400

    db = get_db()
    row = db.execute(
        """
        SELECT
            u.id AS user_id,
            u.shop_id,
            u.username,
            u.full_name,
            u.password_hash,
            u.role,
            u.preferred_lang,
            u.is_active,
            s.shop_name,
            s.owner_name,
            s.city,
            s.phone,
            sub.plan_name,
            sub.payment_status,
            sub.shop_status
        FROM users u
        JOIN shops s ON s.id = u.shop_id
        LEFT JOIN subscriptions sub ON sub.shop_id = s.id
        WHERE lower(u.username) = ?
        """,
        (username,),
    ).fetchone()

    if not row or row["is_active"] != 1 or not verify_password(row["password_hash"], password):
        return jsonify({"error": "Invalid username or password.", "code": "invalid_credentials"}), 401

    write_audit_log(
        db,
        shop_id=row["shop_id"],
        user_id=row["user_id"],
        actor_type="shop_user",
        entity_type="auth",
        entity_id=row["user_id"],
        action="login",
        after_data={"username": row["username"]},
    )
    db.commit()

    session.clear()
    session.permanent = True
    session["user_id"] = row["user_id"]
    csrf_token = secrets.token_urlsafe(32)
    session["csrf_token"] = csrf_token

    return jsonify(
        {
            "authenticated": True,
            "csrf_token": csrf_token,
            "karachi_today": karachi_today_str(),
            "user": _serialize_session_user(dict(row)),
        }
    )


@auth_bp.post("/logout")
@csrf_protected
def logout():
    """Clear session and issue a fresh CSRF token."""
    session.clear()
    csrf_token = get_or_create_csrf_token()
    return jsonify({"authenticated": False, "csrf_token": csrf_token})


@auth_bp.post("/language")
@login_required
@csrf_protected
def update_language():
    """Persist user's preferred UI language ('en' or 'ur')."""
    data = request.get_json(silent=True) or {}
    lang = str(data.get("lang", "")).strip().lower()
    if lang not in ("en", "ur"):
        return jsonify({"error": "Language must be 'en' or 'ur'.", "code": "invalid_lang"}), 400

    db = get_db()
    db.execute("UPDATE users SET preferred_lang = ? WHERE id = ? AND shop_id = ?", (lang, g.user_id, g.shop_id))
    db.commit()
    return jsonify({"preferred_lang": lang})


@auth_bp.put("/profile")
@login_required
@csrf_protected
def update_profile():
    """Allow shopkeeper to update Owner Name, Shop Name, City, and Phone."""
    if getattr(g, "shop_status", "Open") == "Closed":
        return jsonify({"error": "Shop is closed. Contact admin to reopen.", "code": "shop_closed"}), 403

    data = request.get_json(silent=True) or {}
    shop_name = str(data.get("shop_name", "")).strip()
    owner_name = str(data.get("owner_name", "")).strip()
    city = str(data.get("city", "")).strip()
    phone = str(data.get("phone", "")).strip()

    if len(shop_name) < 2:
        return jsonify({"error": "Shop name must be at least 2 characters.", "code": "invalid_shop_name"}), 400
    if len(owner_name) < 2:
        return jsonify({"error": "Owner name must be at least 2 characters.", "code": "invalid_owner_name"}), 400

    db = get_db()
    now = karachi_now_iso()
    old_shop = db.execute(
        "SELECT shop_name, owner_name, city, phone FROM shops WHERE id = ?",
        (g.shop_id,),
    ).fetchone()

    db.execute(
        """
        UPDATE shops
        SET shop_name = ?, owner_name = ?, city = ?, phone = ?, updated_at = ?
        WHERE id = ?
        """,
        (shop_name, owner_name, city, phone, now, g.shop_id),
    )
    db.execute(
        "UPDATE users SET full_name = ? WHERE id = ? AND shop_id = ?",
        (owner_name, g.user_id, g.shop_id),
    )
    write_audit_log(
        db,
        shop_id=g.shop_id,
        user_id=g.user_id,
        actor_type="shop_user",
        entity_type="shop",
        entity_id=g.shop_id,
        action="profile_update",
        before_data=dict(old_shop) if old_shop else None,
        after_data={"shop_name": shop_name, "owner_name": owner_name, "city": city, "phone": phone},
    )
    db.commit()

    return jsonify(
        {
            "shop": {
                "id": g.shop_id,
                "shop_name": shop_name,
                "owner_name": owner_name,
                "city": city,
                "phone": phone,
            }
        }
    )
