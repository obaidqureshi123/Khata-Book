from flask import Blueprint, g, jsonify, request

from khata_app.db import get_db
from khata_app.security import csrf_protected, login_required, shop_open_required
from khata_app.utils import (
    calculate_entry_status,
    karachi_now_iso,
    karachi_today_str,
    parse_pk_amount_to_paisa,
    validate_date_str,
    write_audit_log,
)

entries_bp = Blueprint("entries", __name__, url_prefix="/api")


def _fetch_entry_by_id(db, shop_id: int, entry_id: int, include_deleted: bool = False) -> dict | None:
    deleted_filter = "" if include_deleted else "AND e.is_deleted = 0"
    row = db.execute(
        f"""
        SELECT
            e.id,
            e.shop_id,
            e.serial_no,
            e.party_id,
            p.name AS party_name,
            p.phone AS party_phone,
            e.title,
            e.description,
            e.quantity_text,
            e.amount_paisa,
            e.direction,
            e.mode,
            e.entry_date,
            e.is_deleted,
            e.deleted_at,
            e.created_at,
            e.updated_at,
            COALESCE((
                SELECT SUM(pay.amount_paisa)
                FROM payments pay
                WHERE pay.entry_id = e.id AND pay.shop_id = e.shop_id AND pay.is_deleted = 0
            ), 0) AS paid_paisa
        FROM entries e
        LEFT JOIN parties p ON p.id = e.party_id AND p.shop_id = e.shop_id
        WHERE e.id = ? AND e.shop_id = ? {deleted_filter}
        """,
        (entry_id, shop_id),
    ).fetchone()
    if not row:
        return None
    item = dict(row)
    item["balance_paisa"] = item["amount_paisa"] - item["paid_paisa"]
    item["status"] = calculate_entry_status(
        item["amount_paisa"], item["paid_paisa"], item["direction"], item.get("mode", "Udhar")
    )
    return item


@entries_bp.get("/dashboard")
@login_required
@shop_open_required
def dashboard_summary():
    """Return Total Lena Hai, Total Dena Hai, and Today's Summary in whole paisa."""
    db = get_db()
    today = karachi_today_str()

    totals = db.execute(
        """
        WITH active_payments AS (
            SELECT entry_id, COALESCE(SUM(amount_paisa), 0) AS paid_paisa
            FROM payments
            WHERE shop_id = ? AND is_deleted = 0
            GROUP BY entry_id
        )
        SELECT
            COALESCE(SUM(CASE WHEN e.direction = 'LENA' THEN (e.amount_paisa - COALESCE(ap.paid_paisa, 0)) ELSE 0 END), 0) AS total_lena_paisa,
            COALESCE(SUM(CASE WHEN e.direction = 'DENA' THEN (e.amount_paisa - COALESCE(ap.paid_paisa, 0)) ELSE 0 END), 0) AS total_dena_paisa,
            COALESCE(SUM(CASE WHEN e.entry_date = ? THEN 1 ELSE 0 END), 0) AS today_entries_count,
            COALESCE(SUM(CASE WHEN e.entry_date = ? AND e.direction = 'LENA' THEN e.amount_paisa ELSE 0 END), 0) AS today_lena_paisa,
            COALESCE(SUM(CASE WHEN e.entry_date = ? AND e.direction = 'DENA' THEN e.amount_paisa ELSE 0 END), 0) AS today_dena_paisa
        FROM entries e
        LEFT JOIN active_payments ap ON ap.entry_id = e.id
        WHERE e.shop_id = ? AND e.is_deleted = 0
        """,
        (g.shop_id, today, today, today, g.shop_id),
    ).fetchone()

    pay_today = db.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN e.direction = 'LENA' THEN pay.amount_paisa ELSE 0 END), 0) AS today_received_paisa,
            COALESCE(SUM(CASE WHEN e.direction = 'DENA' THEN pay.amount_paisa ELSE 0 END), 0) AS today_paid_paisa
        FROM payments pay
        JOIN entries e ON e.id = pay.entry_id AND e.shop_id = pay.shop_id
        WHERE pay.shop_id = ? AND pay.is_deleted = 0 AND e.is_deleted = 0 AND pay.payment_date = ?
        """,
        (g.shop_id, today),
    ).fetchone()

    return jsonify(
        {
            "karachi_today": today,
            "total_lena_paisa": totals["total_lena_paisa"],
            "total_dena_paisa": totals["total_dena_paisa"],
            "today_summary": {
                "date": today,
                "entries_count": totals["today_entries_count"],
                "lena_added_paisa": totals["today_lena_paisa"],
                "dena_added_paisa": totals["today_dena_paisa"],
                "payments_received_paisa": pay_today["today_received_paisa"],
                "payments_paid_paisa": pay_today["today_paid_paisa"],
            },
        }
    )


@entries_bp.get("/entries")
@login_required
@shop_open_required
def list_entries():
    """Return paginated, filtered, register-ordered entries for the current shop."""
    db = get_db()
    today = karachi_today_str()

    q = str(request.args.get("q", "")).strip().lower()
    party_id_raw = str(request.args.get("party_id", "")).strip()
    status_filter = str(request.args.get("status", "All")).strip()
    mode_filter = str(request.args.get("mode", "All")).strip()
    direction_filter = str(request.args.get("direction", "All")).strip().upper()
    date_filter = str(request.args.get("date_filter", "all")).strip().lower()
    date_from = str(request.args.get("date_from", "")).strip()
    date_to = str(request.args.get("date_to", "")).strip()

    try:
        page = max(1, int(request.args.get("page", 1)))
    except ValueError:
        page = 1
    try:
        per_page = min(50, max(5, int(request.args.get("per_page", 15))))
    except ValueError:
        per_page = 15

    where_clauses = ["e.shop_id = ?", "e.is_deleted = 0"]
    params: list = [g.shop_id]

    if party_id_raw:
        try:
            where_clauses.append("e.party_id = ?")
            params.append(int(party_id_raw))
        except ValueError:
            return jsonify({"error": "Invalid party filter.", "code": "invalid_filter"}), 400

    if q:
        like = f"%{q}%"
        if q.isdigit():
            where_clauses.append(
                "(lower(COALESCE(p.name, '')) LIKE ? OR lower(COALESCE(p.phone, '')) LIKE ? OR lower(e.title) LIKE ? OR CAST(e.serial_no AS TEXT) = ?)"
            )
            params.extend([like, like, like, q])
        else:
            where_clauses.append(
                "(lower(COALESCE(p.name, '')) LIKE ? OR lower(COALESCE(p.phone, '')) LIKE ? OR lower(e.title) LIKE ? OR lower(e.description) LIKE ?)"
            )
            params.extend([like, like, like, like])

    if direction_filter in ("LENA", "DENA"):
        where_clauses.append("e.direction = ?")
        params.append(direction_filter)

    if mode_filter.lower() in ("cash", "udhar"):
        where_clauses.append("e.mode = ?")
        params.append("Cash" if mode_filter.lower() == "cash" else "Udhar")

    if date_filter == "today":
        where_clauses.append("e.entry_date = ?")
        params.append(today)
    elif date_filter == "custom":
        if date_from:
            try:
                validate_date_str(date_from)
            except ValueError as exc:
                return jsonify({"error": str(exc), "code": "invalid_date"}), 400
            where_clauses.append("e.entry_date >= ?")
            params.append(date_from)
        if date_to:
            try:
                validate_date_str(date_to)
            except ValueError as exc:
                return jsonify({"error": str(exc), "code": "invalid_date"}), 400
            where_clauses.append("e.entry_date <= ?")
            params.append(date_to)

    status_clause = ""
    normalized_status = status_filter.lower()
    if normalized_status == "udhar":
        status_clause = "WHERE paid_paisa = 0"
    elif normalized_status == "partial":
        status_clause = "WHERE paid_paisa > 0 AND paid_paisa < amount_paisa"
    elif normalized_status in ("settled", "paid_or_received"):
        status_clause = "WHERE paid_paisa >= amount_paisa"
    elif normalized_status == "cash":
        status_clause = "WHERE mode = 'Cash'"
    elif normalized_status == "received":
        status_clause = "WHERE paid_paisa >= amount_paisa AND direction = 'LENA'"
    elif normalized_status == "paid":
        status_clause = "WHERE paid_paisa >= amount_paisa AND direction = 'DENA'"

    where_sql = " AND ".join(where_clauses)
    cte_sql = f"""
        WITH active_payments AS (
            SELECT entry_id, COALESCE(SUM(amount_paisa), 0) AS paid_paisa
            FROM payments
            WHERE shop_id = ? AND is_deleted = 0
            GROUP BY entry_id
        ),
        computed AS (
            SELECT
                e.id,
                e.shop_id,
                e.serial_no,
                e.party_id,
                p.name AS party_name,
                p.phone AS party_phone,
                e.title,
                e.description,
                e.quantity_text,
                e.amount_paisa,
                e.direction,
                e.mode,
                e.entry_date,
                e.created_at,
                e.updated_at,
                COALESCE(ap.paid_paisa, 0) AS paid_paisa
            FROM entries e
            LEFT JOIN parties p ON p.id = e.party_id AND p.shop_id = e.shop_id
            LEFT JOIN active_payments ap ON ap.entry_id = e.id
            WHERE {where_sql}
        )
    """
    all_params = [g.shop_id, *params]

    total_count = db.execute(
        f"{cte_sql} SELECT COUNT(*) AS cnt FROM computed {status_clause}",
        all_params,
    ).fetchone()["cnt"]

    total_pages = max(1, (total_count + per_page - 1) // per_page)
    if page > total_pages:
        page = total_pages
    offset = (page - 1) * per_page

    rows = db.execute(
        f"""
        {cte_sql}
        SELECT * FROM computed
        {status_clause}
        ORDER BY entry_date DESC, serial_no DESC
        LIMIT ? OFFSET ?
        """,
        [*all_params, per_page, offset],
    ).fetchall()

    items = []
    for r in rows:
        item = dict(r)
        item["balance_paisa"] = item["amount_paisa"] - item["paid_paisa"]
        item["status"] = calculate_entry_status(
            item["amount_paisa"], item["paid_paisa"], item["direction"], item.get("mode", "Udhar")
        )
        items.append(item)

    return jsonify(
        {
            "entries": items,
            "pagination": {
                "page": page,
                "per_page": per_page,
                "total_count": total_count,
                "total_pages": total_pages,
            },
        }
    )


@entries_bp.post("/entries")
@login_required
@shop_open_required
@csrf_protected
def create_entry():
    """Create a ledger entry (supports Cash without party, and full/quick Udhar entries)."""
    data = request.get_json(silent=True) or {}

    raw_mode = str(data.get("mode") or "Udhar").strip().capitalize()
    mode = raw_mode if raw_mode in ("Cash", "Udhar") else "Udhar"

    party_id_raw = data.get("party_id")
    party_id: int | None = None
    if party_id_raw not in (None, "", 0, "0"):
        try:
            party_id = int(party_id_raw)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid party selected.", "code": "invalid_party"}), 400
    elif mode != "Cash":
        return jsonify({"error": "Please select a party first.", "code": "party_required"}), 400

    direction = str(data.get("direction", "")).strip().upper()
    if not direction and mode == "Cash":
        direction = "LENA"
    if direction not in ("LENA", "DENA"):
        return jsonify({"error": "Please choose Lena or Dena.", "code": "direction_required"}), 400

    try:
        amount_paisa = parse_pk_amount_to_paisa(data.get("amount"))
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "invalid_amount"}), 400

    try:
        entry_date = validate_date_str(data.get("entry_date"))
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "invalid_date"}), 400

    lang = str(data.get("lang") or g.user.get("preferred_lang") or "en").lower()
    raw_title = str(data.get("title", "")).strip()
    if not raw_title:
        title = "Rozmarra Entry" if lang == "ur" else "General Item"
    else:
        title = raw_title
    description = str(data.get("description", "")).strip()
    quantity_text = str(data.get("quantity_text", "")).strip()

    db = get_db()
    party_name = None
    if party_id is not None:
        party = db.execute(
            "SELECT id, name FROM parties WHERE id = ? AND shop_id = ? AND is_deleted = 0",
            (party_id, g.shop_id),
        ).fetchone()
        if not party:
            return jsonify({"error": "Selected party was not found in your shop.", "code": "party_not_found"}), 404
        party_name = party["name"]

    now = karachi_now_iso()
    db.execute("BEGIN IMMEDIATE")
    try:
        next_serial = db.execute(
            "SELECT COALESCE(MAX(serial_no), 0) + 1 AS next_sn FROM entries WHERE shop_id = ?",
            (g.shop_id,),
        ).fetchone()["next_sn"]

        cur = db.execute(
            """
            INSERT INTO entries (
                shop_id, serial_no, party_id, title, description, quantity_text,
                amount_paisa, direction, mode, entry_date, is_deleted,
                created_by, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
            """,
            (
                g.shop_id,
                next_serial,
                party_id,
                title,
                description,
                quantity_text,
                amount_paisa,
                direction,
                mode,
                entry_date,
                g.user_id,
                now,
                now,
            ),
        )
        entry_id = cur.lastrowid

        if mode == "Cash":
            db.execute(
                """
                INSERT INTO payments (
                    shop_id, entry_id, amount_paisa, payment_date, note,
                    is_deleted, created_by, created_at
                ) VALUES (?, ?, ?, ?, 'Cash', 0, ?, ?)
                """,
                (g.shop_id, entry_id, amount_paisa, entry_date, g.user_id, now),
            )

        write_audit_log(
            db,
            shop_id=g.shop_id,
            user_id=g.user_id,
            actor_type="shop_user",
            entity_type="entry",
            entity_id=entry_id,
            action="create",
            after_data={
                "serial_no": next_serial,
                "party_id": party_id,
                "party_name": party_name,
                "title": title,
                "quantity_text": quantity_text,
                "description": description,
                "amount_paisa": amount_paisa,
                "direction": direction,
                "mode": mode,
                "entry_date": entry_date,
            },
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    entry = _fetch_entry_by_id(db, g.shop_id, entry_id)
    return jsonify({"entry": entry}), 201


@entries_bp.put("/entries/<int:entry_id>")
@login_required
@shop_open_required
@csrf_protected
def update_entry(entry_id: int):
    """Edit an existing entry and record before/after history in audit_log."""
    data = request.get_json(silent=True) or {}
    db = get_db()
    existing = _fetch_entry_by_id(db, g.shop_id, entry_id)
    if not existing:
        return jsonify({"error": "Entry not found.", "code": "not_found"}), 404

    raw_mode = str(data.get("mode", existing.get("mode", "Udhar"))).strip().capitalize()
    mode = raw_mode if raw_mode in ("Cash", "Udhar") else existing.get("mode", "Udhar")

    party_id_raw = data.get("party_id", existing["party_id"])
    party_id: int | None = None
    party_name: str | None = None
    if party_id_raw not in (None, "", 0, "0"):
        try:
            party_id = int(party_id_raw)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid party selected.", "code": "invalid_party"}), 400
        party = db.execute(
            "SELECT id, name FROM parties WHERE id = ? AND shop_id = ? AND is_deleted = 0",
            (party_id, g.shop_id),
        ).fetchone()
        if not party:
            return jsonify({"error": "Selected party was not found in your shop.", "code": "party_not_found"}), 404
        party_name = party["name"]
    elif mode != "Cash":
        return jsonify({"error": "Please select a party for Udhar entries.", "code": "party_required"}), 400

    direction = str(data.get("direction", existing["direction"])).strip().upper()
    if direction not in ("LENA", "DENA"):
        return jsonify({"error": "Direction must be LENA or DENA.", "code": "direction_required"}), 400

    if "amount" in data and str(data["amount"]).strip() != "":
        try:
            amount_paisa = parse_pk_amount_to_paisa(data["amount"])
        except ValueError as exc:
            return jsonify({"error": str(exc), "code": "invalid_amount"}), 400
    else:
        amount_paisa = existing["amount_paisa"]

    if existing.get("mode") != "Cash" and mode != "Cash" and amount_paisa < existing["paid_paisa"]:
        return (
            jsonify(
                {
                    "error": "Entry amount cannot be less than total payments already recorded.",
                    "code": "amount_below_paid",
                }
            ),
            400,
        )

    title = str(data.get("title", existing["title"])).strip() or existing["title"]
    description = str(data.get("description", existing["description"])).strip()
    quantity_text = str(data.get("quantity_text", existing.get("quantity_text", ""))).strip()

    try:
        entry_date = validate_date_str(data.get("entry_date", existing["entry_date"]))
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "invalid_date"}), 400

    now = karachi_now_iso()
    before_snapshot = {
        "party_id": existing["party_id"],
        "party_name": existing["party_name"],
        "title": existing["title"],
        "quantity_text": existing.get("quantity_text", ""),
        "description": existing["description"],
        "amount_paisa": existing["amount_paisa"],
        "direction": existing["direction"],
        "mode": existing.get("mode", "Udhar"),
        "entry_date": existing["entry_date"],
    }
    after_snapshot = {
        "party_id": party_id,
        "party_name": party_name,
        "title": title,
        "quantity_text": quantity_text,
        "description": description,
        "amount_paisa": amount_paisa,
        "direction": direction,
        "mode": mode,
        "entry_date": entry_date,
    }

    db.execute(
        """
        UPDATE entries
        SET party_id = ?, title = ?, description = ?, quantity_text = ?, amount_paisa = ?,
            direction = ?, mode = ?, entry_date = ?, updated_at = ?
        WHERE id = ? AND shop_id = ? AND is_deleted = 0
        """,
        (party_id, title, description, quantity_text, amount_paisa, direction, mode, entry_date, now, entry_id, g.shop_id),
    )

    if mode == "Cash":
        db.execute(
            "UPDATE payments SET is_deleted = 1, deleted_at = ? WHERE entry_id = ? AND shop_id = ? AND is_deleted = 0",
            (now, entry_id, g.shop_id),
        )
        db.execute(
            """
            INSERT INTO payments (
                shop_id, entry_id, amount_paisa, payment_date, note,
                is_deleted, created_by, created_at
            ) VALUES (?, ?, ?, ?, 'Cash', 0, ?, ?)
            """,
            (g.shop_id, entry_id, amount_paisa, entry_date, g.user_id, now),
        )
    elif existing.get("mode") == "Cash" and mode == "Udhar":
        db.execute(
            "UPDATE payments SET is_deleted = 1, deleted_at = ? WHERE entry_id = ? AND shop_id = ? AND note = 'Cash' AND is_deleted = 0",
            (now, entry_id, g.shop_id),
        )

    write_audit_log(
        db,
        shop_id=g.shop_id,
        user_id=g.user_id,
        actor_type="shop_user",
        entity_type="entry",
        entity_id=entry_id,
        action="update",
        before_data=before_snapshot,
        after_data=after_snapshot,
    )
    db.commit()

    return jsonify({"entry": _fetch_entry_by_id(db, g.shop_id, entry_id)})


@entries_bp.delete("/entries/<int:entry_id>")
@login_required
@shop_open_required
@csrf_protected
def soft_delete_entry(entry_id: int):
    """Soft-delete an entry while keeping its audit trail intact."""
    db = get_db()
    existing = _fetch_entry_by_id(db, g.shop_id, entry_id)
    if not existing:
        return jsonify({"error": "Entry not found.", "code": "not_found"}), 404

    now = karachi_now_iso()
    db.execute(
        """
        UPDATE entries
        SET is_deleted = 1, deleted_at = ?, deleted_by = ?, updated_at = ?
        WHERE id = ? AND shop_id = ? AND is_deleted = 0
        """,
        (now, g.user_id, now, entry_id, g.shop_id),
    )
    write_audit_log(
        db,
        shop_id=g.shop_id,
        user_id=g.user_id,
        actor_type="shop_user",
        entity_type="entry",
        entity_id=entry_id,
        action="soft_delete",
        before_data={
            "serial_no": existing["serial_no"],
            "party_name": existing["party_name"],
            "title": existing["title"],
            "amount_paisa": existing["amount_paisa"],
            "paid_paisa": existing["paid_paisa"],
            "direction": existing["direction"],
            "entry_date": existing["entry_date"],
        },
    )
    db.commit()
    return jsonify({"deleted": True, "id": entry_id})


@entries_bp.post("/entries/<int:entry_id>/payments")
@login_required
@shop_open_required
@csrf_protected
def add_payment(entry_id: int):
    """Record a payment against an entry, blocking any overpayment."""
    data = request.get_json(silent=True) or {}
    try:
        payment_paisa = parse_pk_amount_to_paisa(data.get("amount"))
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "invalid_amount"}), 400

    try:
        payment_date = validate_date_str(data.get("payment_date"))
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": "invalid_date"}), 400

    note = str(data.get("note", "")).strip()
    db = get_db()

    db.execute("BEGIN IMMEDIATE")
    try:
        entry = _fetch_entry_by_id(db, g.shop_id, entry_id)
        if not entry:
            db.rollback()
            return jsonify({"error": "Entry not found.", "code": "not_found"}), 404

        remaining_paisa = entry["balance_paisa"]
        if remaining_paisa <= 0:
            db.rollback()
            return jsonify({"error": "This entry is already fully settled.", "code": "already_settled"}), 400

        if payment_paisa > remaining_paisa:
            db.rollback()
            return (
                jsonify(
                    {
                        "error": "Payment exceeds remaining balance. Overpayment is blocked.",
                        "code": "overpayment_blocked",
                        "remaining_paisa": remaining_paisa,
                    }
                ),
                400,
            )

        now = karachi_now_iso()
        cur = db.execute(
            """
            INSERT INTO payments (
                shop_id, entry_id, amount_paisa, payment_date, note,
                is_deleted, created_by, created_at
            ) VALUES (?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (g.shop_id, entry_id, payment_paisa, payment_date, note, g.user_id, now),
        )
        payment_id = cur.lastrowid

        db.execute(
            "UPDATE entries SET updated_at = ? WHERE id = ? AND shop_id = ?",
            (now, entry_id, g.shop_id),
        )

        write_audit_log(
            db,
            shop_id=g.shop_id,
            user_id=g.user_id,
            actor_type="shop_user",
            entity_type="entry",
            entity_id=entry_id,
            action="payment_add",
            after_data={
                "payment_id": payment_id,
                "amount_paisa": payment_paisa,
                "payment_date": payment_date,
                "note": note,
                "remaining_after_paisa": remaining_paisa - payment_paisa,
            },
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    updated_entry = _fetch_entry_by_id(db, g.shop_id, entry_id)
    payment_row = db.execute(
        "SELECT id, entry_id, amount_paisa, payment_date, note, created_at FROM payments WHERE id = ? AND shop_id = ?",
        (payment_id, g.shop_id),
    ).fetchone()
    return jsonify({"entry": updated_entry, "payment": dict(payment_row)}), 201


@entries_bp.get("/entries/<int:entry_id>/history")
@login_required
@shop_open_required
def entry_history(entry_id: int):
    """Return all payments and edit/audit history for a single shop entry."""
    db = get_db()
    entry = _fetch_entry_by_id(db, g.shop_id, entry_id, include_deleted=True)
    if not entry:
        return jsonify({"error": "Entry not found.", "code": "not_found"}), 404

    payments = db.execute(
        """
        SELECT p.id, p.amount_paisa, p.payment_date, p.note, p.created_at, u.full_name AS recorded_by
        FROM payments p
        LEFT JOIN users u ON u.id = p.created_by
        WHERE p.entry_id = ? AND p.shop_id = ? AND p.is_deleted = 0
        ORDER BY p.payment_date DESC, p.id DESC
        """,
        (entry_id, g.shop_id),
    ).fetchall()

    audits = db.execute(
        """
        SELECT a.id, a.action, a.before_json, a.after_json, a.created_at, u.full_name AS actor_name
        FROM audit_log a
        LEFT JOIN users u ON u.id = a.user_id
        WHERE a.shop_id = ? AND a.entity_type = 'entry' AND a.entity_id = ?
        ORDER BY a.id DESC
        """,
        (g.shop_id, entry_id),
    ).fetchall()

    return jsonify(
        {
            "entry": entry,
            "payments": [dict(p) for p in payments],
            "audit_log": [dict(a) for a in audits],
        }
    )
