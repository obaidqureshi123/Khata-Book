import sqlite3

from flask import Blueprint, g, jsonify, request

from khata_app.db import get_db
from khata_app.security import csrf_protected, login_required, shop_open_required
from khata_app.utils import karachi_now_iso, write_audit_log

parties_bp = Blueprint("parties", __name__, url_prefix="/api/parties")


@parties_bp.get("")
@login_required
@shop_open_required
def list_parties():
    """List active parties for the current shop with live LENA/DENA balance summaries."""
    query = str(request.args.get("q", "")).strip().lower()
    db = get_db()

    params: list = [g.shop_id]
    search_clause = ""
    if query:
        search_clause = "AND (lower(p.name) LIKE ? OR lower(p.phone) LIKE ?)"
        like = f"%{query}%"
        params.extend([like, like])

    rows = db.execute(
        f"""
        WITH active_payments AS (
            SELECT entry_id, COALESCE(SUM(amount_paisa), 0) AS paid_paisa
            FROM payments
            WHERE shop_id = ? AND is_deleted = 0
            GROUP BY entry_id
        ),
        entry_balances AS (
            SELECT
                e.party_id,
                e.direction,
                (e.amount_paisa - COALESCE(ap.paid_paisa, 0)) AS balance_paisa
            FROM entries e
            LEFT JOIN active_payments ap ON ap.entry_id = e.id
            WHERE e.shop_id = ? AND e.is_deleted = 0
        )
        SELECT
            p.id,
            p.name,
            p.phone,
            p.notes,
            p.created_at,
            p.updated_at,
            COALESCE(SUM(CASE WHEN eb.direction = 'LENA' THEN eb.balance_paisa ELSE 0 END), 0) AS lena_balance_paisa,
            COALESCE(SUM(CASE WHEN eb.direction = 'DENA' THEN eb.balance_paisa ELSE 0 END), 0) AS dena_balance_paisa,
            COUNT(eb.party_id) AS entry_count
        FROM parties p
        LEFT JOIN entry_balances eb ON eb.party_id = p.id
        WHERE p.shop_id = ? AND p.is_deleted = 0
        {search_clause}
        GROUP BY p.id
        ORDER BY lower(p.name) ASC
        """,
        [g.shop_id, g.shop_id, *params],
    ).fetchall()

    return jsonify({"parties": [dict(r) for r in rows]})


@parties_bp.post("")
@login_required
@shop_open_required
@csrf_protected
def create_party():
    """Create a new party for the current shop."""
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    phone = str(data.get("phone", "")).strip()
    notes = str(data.get("notes", "")).strip()

    if len(name) < 2:
        return jsonify({"error": "Party name must be at least 2 characters.", "code": "invalid_party_name"}), 400

    db = get_db()
    now = karachi_now_iso()
    try:
        cur = db.execute(
            """
            INSERT INTO parties (shop_id, name, phone, notes, is_deleted, created_at, updated_at)
            VALUES (?, ?, ?, ?, 0, ?, ?)
            """,
            (g.shop_id, name, phone, notes, now, now),
        )
        party_id = cur.lastrowid
        write_audit_log(
            db,
            shop_id=g.shop_id,
            user_id=g.user_id,
            actor_type="shop_user",
            entity_type="party",
            entity_id=party_id,
            action="create",
            after_data={"name": name, "phone": phone, "notes": notes},
        )
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        return jsonify({"error": "A party with this name already exists.", "code": "duplicate_party"}), 409

    row = db.execute(
        "SELECT id, name, phone, notes, created_at, updated_at FROM parties WHERE id = ? AND shop_id = ?",
        (party_id, g.shop_id),
    ).fetchone()
    party = dict(row)
    party.update({"lena_balance_paisa": 0, "dena_balance_paisa": 0, "entry_count": 0})
    return jsonify({"party": party}), 201


@parties_bp.put("/<int:party_id>")
@login_required
@shop_open_required
@csrf_protected
def update_party(party_id: int):
    """Update an existing party belonging to the current shop."""
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    phone = str(data.get("phone", "")).strip()
    notes = str(data.get("notes", "")).strip()

    if len(name) < 2:
        return jsonify({"error": "Party name must be at least 2 characters.", "code": "invalid_party_name"}), 400

    db = get_db()
    existing = db.execute(
        "SELECT id, name, phone, notes FROM parties WHERE id = ? AND shop_id = ? AND is_deleted = 0",
        (party_id, g.shop_id),
    ).fetchone()
    if not existing:
        return jsonify({"error": "Party not found.", "code": "not_found"}), 404

    now = karachi_now_iso()
    try:
        db.execute(
            """
            UPDATE parties SET name = ?, phone = ?, notes = ?, updated_at = ?
            WHERE id = ? AND shop_id = ?
            """,
            (name, phone, notes, now, party_id, g.shop_id),
        )
        write_audit_log(
            db,
            shop_id=g.shop_id,
            user_id=g.user_id,
            actor_type="shop_user",
            entity_type="party",
            entity_id=party_id,
            action="update",
            before_data={"name": existing["name"], "phone": existing["phone"], "notes": existing["notes"]},
            after_data={"name": name, "phone": phone, "notes": notes},
        )
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        return jsonify({"error": "A party with this name already exists.", "code": "duplicate_party"}), 409

    row = db.execute(
        "SELECT id, name, phone, notes, created_at, updated_at FROM parties WHERE id = ? AND shop_id = ?",
        (party_id, g.shop_id),
    ).fetchone()
    return jsonify({"party": dict(row)})
