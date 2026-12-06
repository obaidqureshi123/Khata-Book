import secrets
from datetime import timedelta

from flask import Blueprint, current_app, g, jsonify, render_template, request, session

from khata_app.db import get_db
from khata_app.security import (
    csrf_protected,
    get_or_create_csrf_token,
    rate_limited,
    supreme_admin_required,
    verify_password,
)
from khata_app.utils import (
    karachi_now,
    karachi_now_iso,
    karachi_today_str,
    parse_pk_amount_to_paisa,
    write_audit_log,
)

admin_bp = Blueprint("admin", __name__)


def _serialize_admin_shop(row) -> dict:
    item = dict(row)
    item["last_update"] = item["sub_updated_at"] or item["shop_updated_at"]
    return item


@admin_bp.get("/admin")
def admin_page():
    """Render Supreme Admin login/dashboard page; block normal shop users with 403."""
    if session.get("user_id") and not session.get("is_supreme_admin"):
        return (
            render_template(
                "admin.html",
                csrf_token=get_or_create_csrf_token(),
                admin_enabled=bool(current_app.config.get("SUPREME_ADMIN_ENABLED")),
                forbidden=True,
            ),
            403,
        )

    csrf_token = get_or_create_csrf_token()
    return render_template(
        "admin.html",
        csrf_token=csrf_token,
        admin_enabled=bool(current_app.config.get("SUPREME_ADMIN_ENABLED")),
        forbidden=False,
    )


@admin_bp.get("/api/admin/me")
def admin_me():
    """Return Supreme Admin session state (never exposes shop data unless authenticated)."""
    if session.get("user_id") and not session.get("is_supreme_admin"):
        return jsonify({"error": "Supreme Admin access required.", "code": "admin_required"}), 403

    csrf_token = get_or_create_csrf_token()
    enabled = bool(current_app.config.get("SUPREME_ADMIN_ENABLED"))
    if not enabled:
        return jsonify(
            {
                "admin_enabled": False,
                "authenticated": False,
                "csrf_token": csrf_token,
                "karachi_today": karachi_today_str(),
            }
        )

    is_auth = bool(session.get("is_supreme_admin") and session.get("role") == "supreme_admin")
    username = session.get("supreme_admin_user") if is_auth else None
    return jsonify(
        {
            "admin_enabled": True,
            "authenticated": is_auth,
            "admin_user": username,
            "csrf_token": csrf_token,
            "karachi_today": karachi_today_str(),
        }
    )


@admin_bp.post("/api/admin/login")
@rate_limited("admin_login", "LOGIN_RATE_LIMIT", "LOGIN_RATE_WINDOW")
@csrf_protected
def admin_login():
    """Authenticate Supreme Admin against hashed credentials derived from .env."""
    if not current_app.config.get("SUPREME_ADMIN_ENABLED"):
        return (
            jsonify(
                {
                    "error": "Supreme Admin login is disabled because credentials are not configured.",
                    "code": "admin_disabled",
                }
            ),
            403,
        )

    data = request.get_json(silent=True) or {}
    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))

    if not username or not password:
        return jsonify({"error": "Username and password are required.", "code": "missing_credentials"}), 400

    db = get_db()
    row = db.execute(
        "SELECT id, username, password_hash FROM admin_accounts WHERE lower(username) = lower(?)",
        (username,),
    ).fetchone()

    if not row or not verify_password(row["password_hash"], password):
        return jsonify({"error": "Invalid admin credentials.", "code": "invalid_credentials"}), 401

    write_audit_log(
        db,
        shop_id=None,
        user_id=None,
        actor_type="supreme_admin",
        entity_type="auth",
        entity_id=row["id"],
        action="admin_login",
        after_data={"username": row["username"]},
    )
    db.commit()

    session.clear()
    session.permanent = True
    session["is_supreme_admin"] = True
    session["role"] = "supreme_admin"
    session["supreme_admin_user"] = row["username"]
    csrf_token = secrets.token_urlsafe(32)
    session["csrf_token"] = csrf_token

    return jsonify(
        {
            "admin_enabled": True,
            "authenticated": True,
            "admin_user": row["username"],
            "csrf_token": csrf_token,
            "karachi_today": karachi_today_str(),
        }
    )


@admin_bp.post("/api/admin/logout")
@csrf_protected
def admin_logout():
    """Log out Supreme Admin and rotate CSRF token."""
    session.clear()
    csrf_token = get_or_create_csrf_token()
    return jsonify({"authenticated": False, "csrf_token": csrf_token})


@admin_bp.get("/api/admin/shops")
@supreme_admin_required
def list_shops():
    """List all shops with subscription status, summary counts, unread messages, search, and filters."""
    q = str(request.args.get("q", "")).strip().lower()
    filter_mode = str(request.args.get("filter", "all")).strip().lower()
    soon_cutoff = (karachi_now() + timedelta(days=5)).strftime("%Y-%m-%d")

    db = get_db()
    summary_row = db.execute(
        """
        SELECT
            COUNT(*) AS total_shops,
            COALESCE(SUM(CASE WHEN COALESCE(sub.shop_status, 'Open') = 'Open' THEN 1 ELSE 0 END), 0) AS open_shops,
            COALESCE(SUM(CASE WHEN sub.shop_status = 'Closed' THEN 1 ELSE 0 END), 0) AS closed_shops,
            COALESCE(SUM(CASE WHEN COALESCE(sub.payment_status, 'Paid') = 'Paid' THEN 1 ELSE 0 END), 0) AS paid_shops,
            COALESCE(SUM(CASE WHEN sub.payment_status = 'Unpaid' THEN 1 ELSE 0 END), 0) AS unpaid_shops,
            COALESCE(SUM(CASE WHEN sub.payment_status = 'Unpaid' OR (sub.due_date IS NOT NULL AND sub.due_date <= ?) THEN 1 ELSE 0 END), 0) AS due_soon_shops
        FROM shops s
        LEFT JOIN subscriptions sub ON sub.shop_id = s.id
        """,
        (soon_cutoff,),
    ).fetchone()

    total_unread = db.execute(
        "SELECT COUNT(*) AS cnt FROM shop_messages WHERE sender_type = 'shop' AND is_read_by_admin = 0"
    ).fetchone()["cnt"]

    where_clauses = ["1=1"]
    params: list = []

    if q:
        like = f"%{q}%"
        where_clauses.append(
            "(lower(s.shop_name) LIKE ? OR lower(s.city) LIKE ? OR lower(s.owner_name) LIKE ? OR lower(s.phone) LIKE ?)"
        )
        params.extend([like, like, like, like])

    if filter_mode == "unpaid":
        where_clauses.append("COALESCE(sub.payment_status, 'Paid') = 'Unpaid'")
    elif filter_mode == "due_soon":
        where_clauses.append(
            "(COALESCE(sub.payment_status, 'Paid') = 'Unpaid' OR (sub.due_date IS NOT NULL AND sub.due_date <= ?))"
        )
        params.append(soon_cutoff)
    elif filter_mode == "open":
        where_clauses.append("COALESCE(sub.shop_status, 'Open') = 'Open'")
    elif filter_mode == "closed":
        where_clauses.append("COALESCE(sub.shop_status, 'Open') = 'Closed'")

    where_sql = " AND ".join(where_clauses)
    rows = db.execute(
        f"""
        SELECT
            s.id AS shop_id,
            s.owner_name,
            s.shop_name,
            s.city,
            s.phone,
            s.updated_at AS shop_updated_at,
            sub.id AS subscription_id,
            COALESCE(sub.plan_name, 'Monthly Basic') AS plan_name,
            COALESCE(sub.monthly_fee_paisa, 0) AS monthly_fee_paisa,
            COALESCE(sub.payment_status, 'Paid') AS payment_status,
            COALESCE(sub.shop_status, 'Open') AS shop_status,
            sub.last_payment_at,
            sub.due_date,
            sub.updated_at AS sub_updated_at,
            COALESCE((
                SELECT COUNT(*) FROM shop_messages m
                WHERE m.shop_id = s.id AND m.sender_type = 'shop' AND m.is_read_by_admin = 0
            ), 0) AS unread_from_shop
        FROM shops s
        LEFT JOIN subscriptions sub ON sub.shop_id = s.id
        WHERE {where_sql}
        ORDER BY s.id DESC
        """,
        params,
    ).fetchall()

    summary = dict(summary_row)
    summary["total_unread_messages"] = total_unread

    return jsonify(
        {
            "summary": summary,
            "shops": [_serialize_admin_shop(r) for r in rows],
        }
    )


def _get_shop_sub_row(db, shop_id: int):
    return db.execute(
        """
        SELECT
            s.id AS shop_id,
            s.owner_name,
            s.shop_name,
            s.city,
            s.phone,
            s.updated_at AS shop_updated_at,
            sub.id AS subscription_id,
            sub.plan_name,
            sub.monthly_fee_paisa,
            sub.payment_status,
            sub.shop_status,
            sub.last_payment_at,
            sub.due_date,
            sub.updated_at AS sub_updated_at
        FROM shops s
        JOIN subscriptions sub ON sub.shop_id = s.id
        WHERE s.id = ?
        """,
        (shop_id,),
    ).fetchone()


@admin_bp.put("/api/admin/shops/<int:shop_id>/plan")
@supreme_admin_required
@csrf_protected
def update_shop_plan(shop_id: int):
    """Edit a shop's monthly plan name and fee amount (whole paisa)."""
    data = request.get_json(silent=True) or {}
    plan_name = str(data.get("plan_name", "")).strip()
    if len(plan_name) < 2:
        return jsonify({"error": "Plan name must be at least 2 characters.", "code": "invalid_plan"}), 400

    try:
        fee_paisa = parse_pk_amount_to_paisa(data.get("amount"), allow_zero=True)
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "invalid_amount"}), 400

    db = get_db()
    existing = _get_shop_sub_row(db, shop_id)
    if not existing:
        return jsonify({"error": "Shop not found.", "code": "not_found"}), 404

    due_date = str(data.get("due_date") or existing["due_date"] or "").strip() or existing["due_date"]
    now = karachi_now_iso()
    db.execute(
        """
        UPDATE subscriptions
        SET plan_name = ?, monthly_fee_paisa = ?, due_date = ?, updated_at = ?
        WHERE shop_id = ?
        """,
        (plan_name, fee_paisa, due_date, now, shop_id),
    )
    write_audit_log(
        db,
        shop_id=shop_id,
        user_id=None,
        actor_type="supreme_admin",
        entity_type="subscription",
        entity_id=existing["subscription_id"],
        action="plan_update",
        before_data={
            "plan_name": existing["plan_name"],
            "monthly_fee_paisa": existing["monthly_fee_paisa"],
        },
        after_data={
            "plan_name": plan_name,
            "monthly_fee_paisa": fee_paisa,
            "due_date": due_date,
            "admin_user": g.supreme_admin["username"],
        },
    )
    db.commit()

    updated = _get_shop_sub_row(db, shop_id)
    return jsonify({"shop": _serialize_admin_shop(updated)})


@admin_bp.post("/api/admin/shops/<int:shop_id>/payment-status")
@supreme_admin_required
@csrf_protected
def set_payment_status(shop_id: int):
    """Mark a shop Paid or Unpaid independently from Open/Closed."""
    data = request.get_json(silent=True) or {}
    new_status = str(data.get("payment_status", "")).strip()
    if new_status not in ("Paid", "Unpaid"):
        return jsonify({"error": "Payment status must be Paid or Unpaid.", "code": "invalid_status"}), 400

    db = get_db()
    existing = _get_shop_sub_row(db, shop_id)
    if not existing:
        return jsonify({"error": "Shop not found.", "code": "not_found"}), 404

    now = karachi_now_iso()
    last_payment_at = now if new_status == "Paid" else existing["last_payment_at"]
    due_date = (
        (karachi_now() + timedelta(days=30)).strftime("%Y-%m-%d")
        if new_status == "Paid"
        else existing["due_date"]
    )

    db.execute(
        """
        UPDATE subscriptions
        SET payment_status = ?, last_payment_at = ?, due_date = ?, updated_at = ?
        WHERE shop_id = ?
        """,
        (new_status, last_payment_at, due_date, now, shop_id),
    )
    write_audit_log(
        db,
        shop_id=shop_id,
        user_id=None,
        actor_type="supreme_admin",
        entity_type="subscription",
        entity_id=existing["subscription_id"],
        action="payment_status_change",
        before_data={
            "payment_status": existing["payment_status"],
            "last_payment_at": existing["last_payment_at"],
        },
        after_data={
            "payment_status": new_status,
            "last_payment_at": last_payment_at,
            "due_date": due_date,
            "admin_user": g.supreme_admin["username"],
        },
    )
    db.commit()

    updated = _get_shop_sub_row(db, shop_id)
    return jsonify({"shop": _serialize_admin_shop(updated)})


@admin_bp.post("/api/admin/shops/<int:shop_id>/shop-status")
@supreme_admin_required
@csrf_protected
def set_shop_status(shop_id: int):
    """Open or Close a shop without touching any ledger data."""
    data = request.get_json(silent=True) or {}
    new_status = str(data.get("shop_status", "")).strip()
    if new_status not in ("Open", "Closed"):
        return jsonify({"error": "Shop status must be Open or Closed.", "code": "invalid_status"}), 400

    db = get_db()
    existing = _get_shop_sub_row(db, shop_id)
    if not existing:
        return jsonify({"error": "Shop not found.", "code": "not_found"}), 404

    now = karachi_now_iso()
    db.execute(
        """
        UPDATE subscriptions
        SET shop_status = ?, updated_at = ?
        WHERE shop_id = ?
        """,
        (new_status, now, shop_id),
    )
    write_audit_log(
        db,
        shop_id=shop_id,
        user_id=None,
        actor_type="supreme_admin",
        entity_type="subscription",
        entity_id=existing["subscription_id"],
        action="shop_status_change",
        before_data={"shop_status": existing["shop_status"]},
        after_data={
            "shop_status": new_status,
            "admin_user": g.supreme_admin["username"],
        },
    )
    db.commit()

    updated = _get_shop_sub_row(db, shop_id)
    return jsonify({"shop": _serialize_admin_shop(updated)})


@admin_bp.delete("/api/admin/shops/<int:shop_id>")
@supreme_admin_required
@csrf_protected
def delete_shop(shop_id: int):
    """Permanently delete a shop after explicit admin confirmation."""
    data = request.get_json(silent=True) or {}
    if not data.get("confirm"):
        return jsonify({"error": "Confirmation required to delete shop.", "code": "confirm_required"}), 400

    db = get_db()
    shop = db.execute("SELECT id, shop_name, owner_name FROM shops WHERE id = ?", (shop_id,)).fetchone()
    if not shop:
        return jsonify({"error": "Shop not found.", "code": "not_found"}), 404

    write_audit_log(
        db,
        shop_id=None,
        user_id=None,
        actor_type="supreme_admin",
        entity_type="shop",
        entity_id=shop_id,
        action="delete_shop",
        before_data={"shop_id": shop_id, "shop_name": shop["shop_name"], "owner_name": shop["owner_name"]},
        after_data={"admin_user": g.supreme_admin["username"]},
    )
    db.execute("DELETE FROM shops WHERE id = ?", (shop_id,))
    db.commit()
    return jsonify({"deleted": True, "shop_id": shop_id})


@admin_bp.get("/api/admin/shops/<int:shop_id>/audit")
@supreme_admin_required
def shop_admin_audit(shop_id: int):
    """Return audit history for subscription and status changes of a shop."""
    db = get_db()
    shop = _get_shop_sub_row(db, shop_id)
    if not shop:
        return jsonify({"error": "Shop not found.", "code": "not_found"}), 404

    rows = db.execute(
        """
        SELECT id, actor_type, entity_type, action, before_json, after_json, created_at
        FROM audit_log
        WHERE shop_id = ? AND entity_type = 'subscription'
        ORDER BY id DESC
        LIMIT 50
        """,
        (shop_id,),
    ).fetchall()

    return jsonify({"shop": _serialize_admin_shop(shop), "audit_log": [dict(r) for r in rows]})


@admin_bp.get("/api/admin/messages")
@supreme_admin_required
def list_all_message_threads():
    """List shops ordered by unread messages and latest message activity for Admin Inbox."""
    db = get_db()
    rows = db.execute(
        """
        SELECT
            s.id AS shop_id,
            s.shop_name,
            s.owner_name,
            s.city,
            s.phone,
            COALESCE(sub.shop_status, 'Open') AS shop_status,
            COALESCE(sub.payment_status, 'Paid') AS payment_status,
            COALESCE((
                SELECT COUNT(*) FROM shop_messages m
                WHERE m.shop_id = s.id AND m.sender_type = 'shop' AND m.is_read_by_admin = 0
            ), 0) AS unread_count,
            (
                SELECT m.message FROM shop_messages m
                WHERE m.shop_id = s.id
                ORDER BY m.id DESC LIMIT 1
            ) AS last_message,
            (
                SELECT m.created_at FROM shop_messages m
                WHERE m.shop_id = s.id
                ORDER BY m.id DESC LIMIT 1
            ) AS last_message_at
        FROM shops s
        LEFT JOIN subscriptions sub ON sub.shop_id = s.id
        ORDER BY unread_count DESC, COALESCE(last_message_at, '') DESC, s.id DESC
        """
    ).fetchall()

    total_unread = sum(r["unread_count"] for r in rows)
    return jsonify({"threads": [dict(r) for r in rows], "total_unread": total_unread})


@admin_bp.get("/api/admin/shops/<int:shop_id>/messages")
@supreme_admin_required
def get_shop_messages_admin(shop_id: int):
    """Fetch conversation for a shop and mark shop->admin messages as read."""
    db = get_db()
    shop = db.execute("SELECT id, shop_name, owner_name FROM shops WHERE id = ?", (shop_id,)).fetchone()
    if not shop:
        return jsonify({"error": "Shop not found.", "code": "not_found"}), 404

    db.execute(
        "UPDATE shop_messages SET is_read_by_admin = 1 WHERE shop_id = ? AND sender_type = 'shop' AND is_read_by_admin = 0",
        (shop_id,),
    )
    db.commit()

    msgs = db.execute(
        """
        SELECT id, sender_type, message, is_read_by_admin, is_read_by_shop, created_at
        FROM shop_messages
        WHERE shop_id = ?
        ORDER BY id ASC
        LIMIT 100
        """,
        (shop_id,),
    ).fetchall()

    total_unread = db.execute(
        "SELECT COUNT(*) AS cnt FROM shop_messages WHERE sender_type = 'shop' AND is_read_by_admin = 0"
    ).fetchone()["cnt"]

    return jsonify(
        {
            "shop": dict(shop),
            "messages": [dict(m) for m in msgs],
            "total_unread": total_unread,
        }
    )


@admin_bp.post("/api/admin/shops/<int:shop_id>/messages")
@supreme_admin_required
@csrf_protected
def send_message_to_shop(shop_id: int):
    """Send a message from Supreme Admin to a shopkeeper."""
    data = request.get_json(silent=True) or {}
    text = str(data.get("message", "")).strip()
    if len(text) < 2:
        return jsonify({"error": "Please enter a message.", "code": "empty_message"}), 400
    if len(text) > 1000:
        return jsonify({"error": "Message is too long (max 1000 characters).", "code": "message_too_long"}), 400

    db = get_db()
    shop = db.execute("SELECT id FROM shops WHERE id = ?", (shop_id,)).fetchone()
    if not shop:
        return jsonify({"error": "Shop not found.", "code": "not_found"}), 404

    now = karachi_now_iso()
    cur = db.execute(
        """
        INSERT INTO shop_messages (shop_id, sender_type, message, is_read_by_admin, is_read_by_shop, created_at)
        VALUES (?, 'admin', ?, 1, 0, ?)
        """,
        (shop_id, text, now),
    )
    write_audit_log(
        db,
        shop_id=shop_id,
        user_id=None,
        actor_type="supreme_admin",
        entity_type="message",
        entity_id=cur.lastrowid,
        action="admin_message_sent",
        after_data={"admin_user": g.supreme_admin["username"]},
    )
    db.commit()

    row = db.execute(
        "SELECT id, sender_type, message, is_read_by_admin, is_read_by_shop, created_at FROM shop_messages WHERE id = ?",
        (cur.lastrowid,),
    ).fetchone()
    return jsonify({"message": dict(row)}), 201
