import sqlite3
from datetime import timedelta
import pytest

from khata_app import create_app
from khata_app.migrations import run_migrations
from khata_app.security import rate_limiter
from khata_app.services.voice_service import deterministic_parse_khata_text
from khata_app.utils import karachi_now


@pytest.fixture()
def db_path(tmp_path):
    return str(tmp_path / "test_redesign.db")


@pytest.fixture()
def app(db_path):
    rate_limiter.reset()
    return create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": db_path,
            "SECRET_KEY": "test-secret-key",
            "GEMINI_API_KEY": "",  # Force deterministic fallback cleanly in unit/route tests
            "SUPREME_ADMIN_USER": "superboss",
            "SUPREME_ADMIN_PASS": "StrongPass!99",
            "VOICE_RATE_LIMIT": 50,
            "VOICE_RATE_WINDOW": 60,
        }
    )


def _get_csrf(client, url="/api/auth/me") -> str:
    res = client.get(url)
    assert res.status_code == 200
    return res.get_json()["csrf_token"]


def _register_shop(client, username="new_shop", shop_name="Modern Traders"):
    csrf = _get_csrf(client)
    res = client.post(
        "/api/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "shop_name": shop_name,
            "owner_name": "Usman Khan",
            "city": "Lahore",
            "phone": "0300-5556677",
            "username": username,
            "password": "password123",
            "preferred_lang": "en",
        },
    )
    assert res.status_code == 201
    return res.get_json()["csrf_token"], res.get_json()["user"]


def _login_admin(admin_client):
    csrf = _get_csrf(admin_client, "/api/admin/me")
    res = admin_client.post(
        "/api/admin/login",
        headers={"X-CSRF-Token": csrf},
        json={"username": "superboss", "password": "StrongPass!99"},
    )
    assert res.status_code == 200
    return res.get_json()["csrf_token"]


def test_smart_parser_exact_rules_and_defaults(app):
    # 1. "6 six eggs kamran bhai 650"
    p1 = deterministic_parse_khata_text("6 six eggs kamran bhai 650")
    e1 = p1["entries"][0]
    assert e1["quantity_text"] == "6"
    assert e1["title"] == "Eggs"
    assert e1["party_name"].lower() == "kamran bhai"
    assert e1["amount_text"] == "650"
    assert e1["mode"] == "Cash"
    assert e1["direction"] == "LENA"

    # 2. Missing party -> party_name is None (never invented), mode Cash
    for phrase in ("300 add krlo", "300 jama krlo"):
        p2 = deterministic_parse_khata_text(phrase)
        e2 = p2["entries"][0]
        assert e2["party_name"] is None
        assert e2["mode"] == "Cash"
        assert e2["direction"] == "LENA"
        assert e2["amount_text"] == "300"

    # 3. "Amjad bhai ky 700" -> Cash
    p3 = deterministic_parse_khata_text("Amjad bhai ky 700")
    e3 = p3["entries"][0]
    assert e3["party_name"].lower() == "amjad bhai"
    assert e3["mode"] == "Cash"
    assert e3["amount_text"] == "700"

    # 4. "Amjad bhai ky 700 udhar" -> Udhar
    p4 = deterministic_parse_khata_text("Amjad bhai ky 700 udhar")
    e4 = p4["entries"][0]
    assert e4["party_name"].lower() == "amjad bhai"
    assert e4["mode"] == "Udhar"
    assert e4["amount_text"] == "700"


def test_smart_parse_multi_item_and_confirm_nullable_party(app):
    c = app.test_client()
    csrf, _ = _register_shop(c)

    res = c.post(
        "/api/voice/smart-parse",
        headers={"X-CSRF-Token": csrf},
        json={"text": "300 add krlo aur 6 six eggs kamran bhai 650 aur Amjad bhai ky 700 udhar", "lang": "en"},
    )
    assert res.status_code == 200
    preview = res.get_json()
    assert preview["source"] == "fallback"
    assert len(preview["items"]) == 3
    assert preview["items"][0]["party_name"] is None
    assert preview["items"][0]["mode"] == "Cash"
    assert preview["items"][0]["amount_paisa"] == 30_000
    assert preview["items"][1]["title"] == "Eggs"
    assert preview["items"][1]["quantity_text"] == "6"
    assert preview["items"][1]["amount_paisa"] == 65_000
    assert preview["items"][2]["mode"] == "Udhar"
    assert preview["items"][2]["amount_paisa"] == 70_000

    confirm_res = c.post(
        "/api/voice/confirm",
        headers={"X-CSRF-Token": csrf},
        json={
            "confirm_token": preview["confirm_token"],
            "lang": "en",
            "items": [
                {
                    "party_id": it["party_id"],
                    "party_name": it["party_name"] or "",
                    "title": it["title"],
                    "quantity_text": it["quantity_text"],
                    "amount": str(it["amount_paisa"] // 100),
                    "direction": it["direction"],
                    "mode": it["mode"],
                    "entry_type": "new_entry",
                }
                for it in preview["items"]
            ],
        },
    )
    assert confirm_res.status_code == 201
    assert confirm_res.get_json()["entries_count"] == 3

    ledger = c.get("/api/entries").get_json()["entries"]
    assert len(ledger) == 3

    # Today's sales includes Cash entries (300 + 650 = 950 Rs = 95,000 paisa) while 700 Udhar is separate
    overview = c.get("/api/analytics/overview").get_json()
    assert overview["today"]["sales_paisa"] == 95_000
    assert overview["today"]["udhar_given_paisa"] == 70_000


def test_yesterday_vs_today_comparison_and_product_low_stock_pinning(app):
    c = app.test_client()
    csrf, _ = _register_shop(c, username="stock_shop")

    yesterday = (karachi_now() - timedelta(days=1)).strftime("%Y-%m-%d")
    today = karachi_now().strftime("%Y-%m-%d")

    # Add yesterday cash sale Rs. 1,000 and today cash sale Rs. 1,600
    c.post(
        "/api/entries",
        headers={"X-CSRF-Token": csrf},
        json={"mode": "Cash", "amount": "1000", "entry_date": yesterday, "title": "Yesterday Sale"},
    )
    c.post(
        "/api/entries",
        headers={"X-CSRF-Token": csrf},
        json={"mode": "Cash", "amount": "1600", "entry_date": today, "title": "Today Sale"},
    )

    ov = c.get("/api/analytics/overview").get_json()
    assert ov["yesterday"]["sales_paisa"] == 100_000
    assert ov["today"]["sales_paisa"] == 160_000
    assert ov["net_difference_paisa"] == 60_000
    assert len(ov["daily_series"]) == 7

    # Product stock: add high stock first, then low stock -> low stock must pin to TOP
    r_high = c.post(
        "/api/products",
        headers={"X-CSRF-Token": csrf},
        json={"quick_text": "100 kilo atta", "low_stock_threshold": 10},
    )
    assert r_high.status_code == 201
    r_low = c.post(
        "/api/products",
        headers={"X-CSRF-Token": csrf},
        json={"name": "Cooking Oil", "unit": "litre", "stock_qty": 4, "low_stock_threshold": 10},
    )
    assert r_low.status_code == 201

    prods = c.get("/api/products").get_json()
    assert prods["low_stock_count"] == 1
    assert prods["products"][0]["name"] == "Cooking Oil"
    assert prods["products"][0]["is_low_stock"] is True
    assert prods["products"][1]["name"] == "Atta"
    assert prods["products"][1]["is_low_stock"] is False

    # Deduct 2 litres -> stays 2, cannot deduct 5
    oil_id = prods["products"][0]["id"]
    assert c.post(f"/api/products/{oil_id}/adjust", headers={"X-CSRF-Token": csrf}, json={"delta": -2}).get_json()["product"]["stock_qty"] == 2.0
    assert c.post(f"/api/products/{oil_id}/adjust", headers={"X-CSRF-Token": csrf}, json={"delta": -5}).status_code == 400


def test_profile_update_closed_shop_messaging_admin_red_alert_and_delete_shop(app):
    shop_c = app.test_client()
    admin_c = app.test_client()

    csrf_shop, user = _register_shop(shop_c, username="msg_shop", shop_name="Alpha Steel")
    shop_id = user["shop"]["id"]

    # Profile update
    p_res = shop_c.put(
        "/api/auth/profile",
        headers={"X-CSRF-Token": csrf_shop},
        json={"owner_name": "Haji Updated", "shop_name": "Alpha Steel & Iron", "city": "Multan", "phone": "0311-0001112"},
    )
    assert p_res.status_code == 200
    assert p_res.get_json()["shop"]["city"] == "Multan"

    # Admin closes shop
    csrf_admin = _login_admin(admin_c)
    admin_c.post(
        f"/api/admin/shops/{shop_id}/shop-status",
        headers={"X-CSRF-Token": csrf_admin},
        json={"shop_status": "Closed"},
    )

    # Closed shop is blocked from entries/products, but CAN message Supreme Admin
    assert shop_c.post("/api/entries", headers={"X-CSRF-Token": csrf_shop}, json={"mode": "Cash", "amount": "100"}).status_code == 403
    msg_res = shop_c.post(
        "/api/messages",
        headers={"X-CSRF-Token": csrf_shop},
        json={"message": "Paid via JazzCash, please reopen my shop."},
    )
    assert msg_res.status_code == 201

    # Admin sees unread message count > 0 and NO passwords anywhere
    shops_resp = admin_c.get("/api/admin/shops?filter=closed").get_json()
    assert shops_resp["summary"]["total_unread_messages"] == 1
    shop_item = shops_resp["shops"][0]
    assert shop_item["unread_from_shop"] == 1
    assert "password" not in str(shop_item).lower()

    # Opening thread clears unread alert
    thread_resp = admin_c.get(f"/api/admin/shops/{shop_id}/messages").get_json()
    assert thread_resp["total_unread"] == 0
    assert len(thread_resp["messages"]) == 1

    # Admin replies and then deletes shop with confirmation
    assert (
        admin_c.post(
            f"/api/admin/shops/{shop_id}/messages",
            headers={"X-CSRF-Token": csrf_admin},
            json={"message": "Verified payment, reopening shortly."},
        ).status_code
        == 201
    )
    assert admin_c.delete(f"/api/admin/shops/{shop_id}", headers={"X-CSRF-Token": csrf_admin}, json={}).status_code == 400
    assert admin_c.delete(f"/api/admin/shops/{shop_id}", headers={"X-CSRF-Token": csrf_admin}, json={"confirm": True}).status_code == 200
    assert admin_c.get("/api/admin/shops").get_json()["summary"]["total_shops"] == 0


def test_non_destructive_migration_004_from_phase3_db(tmp_path):
    db_file = str(tmp_path / "phase3_legacy.db")
    conn = sqlite3.connect(db_file)
    conn.executescript(
        """
        CREATE TABLE shops (id INTEGER PRIMARY KEY AUTOINCREMENT, shop_name TEXT NOT NULL, owner_name TEXT NOT NULL, city TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id INTEGER NOT NULL, username TEXT NOT NULL UNIQUE, full_name TEXT NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'owner', preferred_lang TEXT NOT NULL DEFAULT 'en', is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
        CREATE TABLE subscriptions (id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id INTEGER NOT NULL UNIQUE, plan_name TEXT NOT NULL DEFAULT 'Monthly Basic', monthly_fee_paisa INTEGER NOT NULL DEFAULT 0, payment_status TEXT NOT NULL DEFAULT 'Paid', shop_status TEXT NOT NULL DEFAULT 'Open', last_payment_at TEXT, updated_at TEXT NOT NULL);
        CREATE TABLE parties (id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id INTEGER NOT NULL, name TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '', is_deleted INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE entries (id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id INTEGER NOT NULL, serial_no INTEGER NOT NULL, party_id INTEGER NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', amount_paisa INTEGER NOT NULL, direction TEXT NOT NULL, entry_date TEXT NOT NULL, is_deleted INTEGER NOT NULL DEFAULT 0, deleted_at TEXT, deleted_by INTEGER, created_by INTEGER, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE payments (id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id INTEGER NOT NULL, entry_id INTEGER NOT NULL, amount_paisa INTEGER NOT NULL, payment_date TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', is_deleted INTEGER NOT NULL DEFAULT 0, deleted_at TEXT, created_by INTEGER, created_at TEXT NOT NULL);
        CREATE TABLE audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id INTEGER, user_id INTEGER, actor_type TEXT NOT NULL DEFAULT 'shop_user', entity_type TEXT NOT NULL, entity_id INTEGER, action TEXT NOT NULL, before_json TEXT, after_json TEXT, created_at TEXT NOT NULL);
        INSERT INTO shops (shop_name, owner_name, city, phone, created_at, updated_at) VALUES ('Old Shop', 'Haji', 'Lahore', '0300', '2026-01-01', '2026-01-01');
        INSERT INTO subscriptions (shop_id, updated_at) VALUES (1, '2026-01-01');
        INSERT INTO parties (shop_id, name, created_at, updated_at) VALUES (1, 'Old Party', '2026-01-01', '2026-01-01');
        INSERT INTO entries (shop_id, serial_no, party_id, title, amount_paisa, direction, entry_date, created_at, updated_at) VALUES (1, 1, 1, 'Old Sariya', 500000, 'LENA', '2026-01-01', '2026-01-01', '2026-01-01');
        """
    )
    conn.commit()
    conn.close()

    res = run_migrations(db_file, auto_backup=True)
    assert "004_redesign_stock_messages_and_entries" in res["applied"]

    conn2 = sqlite3.connect(db_file)
    old_entry = conn2.execute("SELECT title, amount_paisa, mode FROM entries WHERE id = 1").fetchone()
    assert old_entry == ("Old Sariya", 500000, "Udhar")
    # Nullable party_id now works!
    conn2.execute(
        "INSERT INTO entries (shop_id, serial_no, party_id, title, amount_paisa, direction, mode, entry_date, created_at, updated_at) VALUES (1, 2, NULL, 'Cash Sale', 30000, 'LENA', 'Cash', '2026-01-02', '2026-01-02', '2026-01-02')"
    )
    conn2.commit()
    conn2.close()
