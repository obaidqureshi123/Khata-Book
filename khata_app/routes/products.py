import re

from flask import Blueprint, g, jsonify, request

from khata_app.db import get_db
from khata_app.security import csrf_protected, login_required, shop_open_required
from khata_app.utils import karachi_now_iso, parse_pk_amount_to_paisa, write_audit_log

products_bp = Blueprint("products", __name__, url_prefix="/api/products")


def _parse_product_quick_text(raw_text: str) -> tuple[float, str, str] | None:
    """Parse quick input like '100 kilo atta' -> (100.0, 'kilo', 'Atta')."""
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s+([a-zA-Z]+)\s+(.+?)\s*$", str(raw_text or ""))
    if not m:
        return None
    qty = float(m.group(1))
    unit = m.group(2).strip().lower()
    name = m.group(3).strip().title()
    return qty, unit, name


def _serialize_product(row) -> dict:
    item = dict(row)
    item["is_low_stock"] = item["stock_qty"] <= item["low_stock_threshold"]
    return item


@products_bp.get("")
@login_required
@shop_open_required
def list_products():
    """List shop products with low-stock items automatically pinned to the top."""
    q = str(request.args.get("q", "")).strip().lower()
    db = get_db()

    params: list = [g.shop_id]
    search_clause = ""
    if q:
        search_clause = "AND (lower(name) LIKE ? OR lower(unit) LIKE ?)"
        like = f"%{q}%"
        params.extend([like, like])

    rows = db.execute(
        f"""
        SELECT id, name, unit, stock_qty, low_stock_threshold, unit_price_paisa, created_at, updated_at
        FROM products
        WHERE shop_id = ? AND is_deleted = 0
        {search_clause}
        ORDER BY (CASE WHEN stock_qty <= low_stock_threshold THEN 0 ELSE 1 END) ASC,
                 stock_qty ASC,
                 lower(name) ASC
        """,
        params,
    ).fetchall()

    items = [_serialize_product(r) for r in rows]
    low_stock_count = sum(1 for it in items if it["is_low_stock"])
    return jsonify({"products": items, "low_stock_count": low_stock_count})


@products_bp.post("")
@login_required
@shop_open_required
@csrf_protected
def create_product():
    """Create a product with initial stock quantity, unit, and low-stock threshold."""
    data = request.get_json(silent=True) or {}
    quick_text = str(data.get("quick_text", "")).strip()

    name = str(data.get("name", "")).strip()
    unit = str(data.get("unit", "pcs")).strip() or "pcs"
    qty_raw = data.get("stock_qty", 0)

    if quick_text and not name:
        parsed = _parse_product_quick_text(quick_text)
        if not parsed:
            return (
                jsonify({"error": "Use format like '100 kilo atta' or fill in the fields.", "code": "invalid_product"}),
                400,
            )
        qty, unit, name = parsed
    else:
        try:
            qty = float(qty_raw)
        except (TypeError, ValueError):
            return jsonify({"error": "Stock quantity must be a valid number.", "code": "invalid_qty"}), 400

    if len(name) < 2:
        return jsonify({"error": "Product name must be at least 2 characters.", "code": "invalid_product"}), 400
    if qty < 0:
        return jsonify({"error": "Stock quantity cannot be negative.", "code": "invalid_qty"}), 400

    try:
        threshold = float(data.get("low_stock_threshold", 10))
    except (TypeError, ValueError):
        threshold = 10.0
    if threshold < 0:
        threshold = 0.0

    unit_price_paisa = 0
    if str(data.get("unit_price", "")).strip() not in ("", "0"):
        try:
            unit_price_paisa = parse_pk_amount_to_paisa(data.get("unit_price"), allow_zero=True)
        except ValueError as exc:
            return jsonify({"error": str(exc), "code": "invalid_amount"}), 400

    db = get_db()
    now = karachi_now_iso()
    cur = db.execute(
        """
        INSERT INTO products (
            shop_id, name, unit, stock_qty, low_stock_threshold, unit_price_paisa,
            is_deleted, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
        """,
        (g.shop_id, name, unit, qty, threshold, unit_price_paisa, now, now),
    )
    prod_id = cur.lastrowid
    write_audit_log(
        db,
        shop_id=g.shop_id,
        user_id=g.user_id,
        actor_type="shop_user",
        entity_type="product",
        entity_id=prod_id,
        action="create",
        after_data={"name": name, "unit": unit, "stock_qty": qty, "unit_price_paisa": unit_price_paisa},
    )
    db.commit()

    row = db.execute(
        "SELECT id, name, unit, stock_qty, low_stock_threshold, unit_price_paisa, created_at, updated_at FROM products WHERE id = ?",
        (prod_id,),
    ).fetchone()
    return jsonify({"product": _serialize_product(row)}), 201


@products_bp.put("/<int:product_id>")
@login_required
@shop_open_required
@csrf_protected
def update_product(product_id: int):
    """Update product fields or stock level."""
    data = request.get_json(silent=True) or {}
    db = get_db()
    existing = db.execute(
        "SELECT * FROM products WHERE id = ? AND shop_id = ? AND is_deleted = 0",
        (product_id, g.shop_id),
    ).fetchone()
    if not existing:
        return jsonify({"error": "Product not found.", "code": "not_found"}), 404

    name = str(data.get("name", existing["name"])).strip()
    unit = str(data.get("unit", existing["unit"])).strip() or existing["unit"]
    if len(name) < 2:
        return jsonify({"error": "Product name must be at least 2 characters.", "code": "invalid_product"}), 400

    try:
        qty = float(data.get("stock_qty", existing["stock_qty"]))
        threshold = float(data.get("low_stock_threshold", existing["low_stock_threshold"]))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid numeric stock value.", "code": "invalid_qty"}), 400

    if qty < 0 or threshold < 0:
        return jsonify({"error": "Stock values cannot be negative.", "code": "invalid_qty"}), 400

    unit_price_paisa = existing["unit_price_paisa"]
    if "unit_price" in data and str(data["unit_price"]).strip() != "":
        try:
            unit_price_paisa = parse_pk_amount_to_paisa(data["unit_price"], allow_zero=True)
        except ValueError as exc:
            return jsonify({"error": str(exc), "code": "invalid_amount"}), 400

    now = karachi_now_iso()
    db.execute(
        """
        UPDATE products
        SET name = ?, unit = ?, stock_qty = ?, low_stock_threshold = ?, unit_price_paisa = ?, updated_at = ?
        WHERE id = ? AND shop_id = ?
        """,
        (name, unit, qty, threshold, unit_price_paisa, now, product_id, g.shop_id),
    )
    write_audit_log(
        db,
        shop_id=g.shop_id,
        user_id=g.user_id,
        actor_type="shop_user",
        entity_type="product",
        entity_id=product_id,
        action="update",
        before_data={"stock_qty": existing["stock_qty"], "name": existing["name"]},
        after_data={"stock_qty": qty, "name": name},
    )
    db.commit()

    row = db.execute(
        "SELECT id, name, unit, stock_qty, low_stock_threshold, unit_price_paisa, created_at, updated_at FROM products WHERE id = ?",
        (product_id,),
    ).fetchone()
    return jsonify({"product": _serialize_product(row)})


@products_bp.post("/<int:product_id>/adjust")
@login_required
@shop_open_required
@csrf_protected
def adjust_product_stock(product_id: int):
    """Add or deduct product stock quantity (e.g. delta=-5 when sold/used)."""
    data = request.get_json(silent=True) or {}
    try:
        delta = float(data.get("delta"))
    except (TypeError, ValueError):
        return jsonify({"error": "Please enter a valid quantity change.", "code": "invalid_qty"}), 400

    if delta == 0:
        return jsonify({"error": "Quantity change cannot be zero.", "code": "invalid_qty"}), 400

    db = get_db()
    existing = db.execute(
        "SELECT * FROM products WHERE id = ? AND shop_id = ? AND is_deleted = 0",
        (product_id, g.shop_id),
    ).fetchone()
    if not existing:
        return jsonify({"error": "Product not found.", "code": "not_found"}), 404

    new_qty = round(existing["stock_qty"] + delta, 4)
    if new_qty < 0:
        return jsonify({"error": "Insufficient stock for this deduction.", "code": "insufficient_stock"}), 400

    now = karachi_now_iso()
    db.execute(
        "UPDATE products SET stock_qty = ?, updated_at = ? WHERE id = ? AND shop_id = ?",
        (new_qty, now, product_id, g.shop_id),
    )
    write_audit_log(
        db,
        shop_id=g.shop_id,
        user_id=g.user_id,
        actor_type="shop_user",
        entity_type="product",
        entity_id=product_id,
        action="stock_adjust",
        before_data={"stock_qty": existing["stock_qty"]},
        after_data={"stock_qty": new_qty, "delta": delta},
    )
    db.commit()

    row = db.execute(
        "SELECT id, name, unit, stock_qty, low_stock_threshold, unit_price_paisa, created_at, updated_at FROM products WHERE id = ?",
        (product_id,),
    ).fetchone()
    return jsonify({"product": _serialize_product(row)})


@products_bp.delete("/<int:product_id>")
@login_required
@shop_open_required
@csrf_protected
def delete_product(product_id: int):
    """Soft-delete a product."""
    db = get_db()
    existing = db.execute(
        "SELECT id, name FROM products WHERE id = ? AND shop_id = ? AND is_deleted = 0",
        (product_id, g.shop_id),
    ).fetchone()
    if not existing:
        return jsonify({"error": "Product not found.", "code": "not_found"}), 404

    now = karachi_now_iso()
    db.execute(
        "UPDATE products SET is_deleted = 1, updated_at = ? WHERE id = ? AND shop_id = ?",
        (now, product_id, g.shop_id),
    )
    write_audit_log(
        db,
        shop_id=g.shop_id,
        user_id=g.user_id,
        actor_type="shop_user",
        entity_type="product",
        entity_id=product_id,
        action="soft_delete",
        before_data={"name": existing["name"]},
    )
    db.commit()
    return jsonify({"deleted": True, "id": product_id})
