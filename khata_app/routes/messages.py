from flask import Blueprint, g, jsonify, request

from khata_app.db import get_db
from khata_app.security import csrf_protected, login_required
from khata_app.utils import karachi_now_iso

messages_bp = Blueprint("messages", __name__, url_prefix="/api/messages")


@messages_bp.get("")
@login_required
def list_shop_messages():
    """
    List messages between this shop and Supreme Admin.
    Intentionally allowed even when the shop is Closed so the shopkeeper can
    view admin notices and reply from the Shutter Lock screen.
    """
    db = get_db()
    mark_read = str(request.args.get("mark_read", "0")) == "1"
    if mark_read:
        db.execute(
            "UPDATE shop_messages SET is_read_by_shop = 1 WHERE shop_id = ? AND sender_type = 'admin' AND is_read_by_shop = 0",
            (g.shop_id,),
        )
        db.commit()

    rows = db.execute(
        """
        SELECT id, sender_type, message, is_read_by_admin, is_read_by_shop, created_at
        FROM shop_messages
        WHERE shop_id = ?
        ORDER BY id ASC
        LIMIT 100
        """,
        (g.shop_id,),
    ).fetchall()

    unread_from_admin = sum(
        1 for r in rows if r["sender_type"] == "admin" and r["is_read_by_shop"] == 0
    )
    return jsonify(
        {
            "messages": [dict(r) for r in rows],
            "unread_from_admin": unread_from_admin,
        }
    )


@messages_bp.post("")
@login_required
@csrf_protected
def send_shop_message():
    """
    Send a message from the shopkeeper to Supreme Admin.
    Works anytime, including directly from the Closed-Shop Shutter Lock screen.
    """
    data = request.get_json(silent=True) or {}
    text = str(data.get("message", "")).strip()
    if len(text) < 2:
        return jsonify({"error": "Please enter a message.", "code": "empty_message"}), 400
    if len(text) > 1000:
        return jsonify({"error": "Message is too long (max 1000 characters).", "code": "message_too_long"}), 400

    db = get_db()
    now = karachi_now_iso()
    cur = db.execute(
        """
        INSERT INTO shop_messages (shop_id, sender_type, message, is_read_by_admin, is_read_by_shop, created_at)
        VALUES (?, 'shop', ?, 0, 1, ?)
        """,
        (g.shop_id, text, now),
    )
    db.commit()

    row = db.execute(
        "SELECT id, sender_type, message, is_read_by_admin, is_read_by_shop, created_at FROM shop_messages WHERE id = ?",
        (cur.lastrowid,),
    ).fetchone()
    return jsonify({"message": dict(row)}), 201
