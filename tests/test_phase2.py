import sqlite3
import pytest

from khata_app import create_app
from khata_app.migrations import backup_database, run_migrations
from khata_app.security import rate_limiter


@pytest.fixture()
def db_path(tmp_path):
    return str(tmp_path / "test_phase2.db")


@pytest.fixture()
def app(db_path):
    rate_limiter.reset()
    return create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": db_path,
            "SECRET_KEY": "test-secret-key",
            "SUPREME_ADMIN_USER": "superboss",
            "SUPREME_ADMIN_PASS": "StrongPass!99",
            "LOGIN_RATE_LIMIT": 5,
            "LOGIN_RATE_WINDOW": 60,
            "REGISTER_RATE_LIMIT": 20,
            "REGISTER_RATE_WINDOW": 60,
        }
    )


def _get_csrf(client, url="/api/auth/me") -> str:
    res = client.get(url)
    assert res.status_code == 200
    return res.get_json()["csrf_token"]


def _register_shop(client, username: str, shop_name: str, city: str = "Lahore"):
    csrf = _get_csrf(client)
    res = client.post(
        "/api/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "shop_name": shop_name,
            "owner_name": f"Owner {username}",
            "city": city,
            "phone": "0300-1112233",
            "username": username,
            "password": "password123",
            "preferred_lang": "en",
        },
    )
    assert res.status_code == 201, res.get_json()
    return res.get_json()["csrf_token"], res.get_json()["user"]


def _login_admin(admin_client):
    csrf = _get_csrf(admin_client, "/api/admin/me")
    res = admin_client.post(
        "/api/admin/login",
        headers={"X-CSRF-Token": csrf},
        json={"username": "superboss", "password": "StrongPass!99"},
    )
    assert res.status_code == 200, res.get_json()
    return res.get_json()["csrf_token"]


def test_admin_disabled_when_env_missing(tmp_path):
    rate_limiter.reset()
    app_no_admin = create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": str(tmp_path / "no_admin.db"),
            "SECRET_KEY": "k",
            "SUPREME_ADMIN_USER": "",
            "SUPREME_ADMIN_PASS": "",
        }
    )
    assert app_no_admin.config["SUPREME_ADMIN_ENABLED"] is False
    c = app_no_admin.test_client()
    me = c.get("/api/admin/me").get_json()
    assert me["admin_enabled"] is False
    res = c.post(
        "/api/admin/login",
        headers={"X-CSRF-Token": me["csrf_token"]},
        json={"username": "admin", "password": "password"},
    )
    assert res.status_code == 403
    assert res.get_json()["code"] == "admin_disabled"


def test_admin_password_stored_as_hash_only_and_rate_limited(app, db_path):
    assert "SUPREME_ADMIN_PASS" not in app.config
    conn = sqlite3.connect(db_path)
    row = conn.execute("SELECT username, password_hash FROM admin_accounts").fetchone()
    conn.close()
    assert row is not None
    assert row[0] == "superboss"
    assert row[1] != "StrongPass!99"
    assert row[1].startswith("pbkdf2:sha256:")

    c = app.test_client()
    csrf = _get_csrf(c, "/api/admin/me")
    for _ in range(5):
        r = c.post(
            "/api/admin/login",
            headers={"X-CSRF-Token": csrf},
            json={"username": "superboss", "password": "wrong"},
        )
        assert r.status_code == 401
    limited = c.post(
        "/api/admin/login",
        headers={"X-CSRF-Token": csrf},
        json={"username": "superboss", "password": "wrong"},
    )
    assert limited.status_code == 429


def test_normal_user_cannot_open_admin_page_or_api(app):
    shop_client = app.test_client()
    csrf_shop, user = _register_shop(shop_client, "normal_trader", "Normal Sariya")
    shop_id = user["shop"]["id"]

    # Normal user blocked from /admin page and all /api/admin/* endpoints
    assert shop_client.get("/admin").status_code == 403
    assert shop_client.get("/api/admin/me").status_code == 403
    assert shop_client.get("/api/admin/shops").status_code == 403
    assert (
        shop_client.post(
            f"/api/admin/shops/{shop_id}/shop-status",
            headers={"X-CSRF-Token": csrf_shop},
            json={"shop_status": "Closed"},
        ).status_code
        == 403
    )
    assert (
        shop_client.post(
            f"/api/admin/shops/{shop_id}/payment-status",
            headers={"X-CSRF-Token": csrf_shop},
            json={"payment_status": "Unpaid"},
        ).status_code
        == 403
    )
    assert (
        shop_client.put(
            f"/api/admin/shops/{shop_id}/plan",
            headers={"X-CSRF-Token": csrf_shop},
            json={"plan_name": "Free", "amount": "0"},
        ).status_code
        == 403
    )


def test_closing_shop_blocks_reads_and_writes_and_reopen_restores(app):
    shop_client = app.test_client()
    admin_client = app.test_client()

    csrf_shop, user = _register_shop(shop_client, "lock_shop", "Karachi Steel", city="Karachi")
    shop_id = user["shop"]["id"]

    party_id = shop_client.post(
        "/api/parties", headers={"X-CSRF-Token": csrf_shop}, json={"name": "Aslam Builder"}
    ).get_json()["party"]["id"]
    entry = shop_client.post(
        "/api/entries",
        headers={"X-CSRF-Token": csrf_shop},
        json={"party_id": party_id, "title": "Sariya 6 Sootar", "amount": "50,000", "direction": "LENA"},
    ).get_json()["entry"]

    csrf_admin = _login_admin(admin_client)

    # Mark Unpaid AND Close (separate controls)
    r_unpaid = admin_client.post(
        f"/api/admin/shops/{shop_id}/payment-status",
        headers={"X-CSRF-Token": csrf_admin},
        json={"payment_status": "Unpaid"},
    )
    assert r_unpaid.status_code == 200
    assert r_unpaid.get_json()["shop"]["payment_status"] == "Unpaid"
    assert r_unpaid.get_json()["shop"]["shop_status"] == "Open"

    r_close = admin_client.post(
        f"/api/admin/shops/{shop_id}/shop-status",
        headers={"X-CSRF-Token": csrf_admin},
        json={"shop_status": "Closed"},
    )
    assert r_close.status_code == 200
    assert r_close.get_json()["shop"]["shop_status"] == "Closed"

    # Server blocks BOTH reading and adding entries while Closed (code = shop_closed_unpaid)
    for blocked_resp in (
        shop_client.get("/api/dashboard"),
        shop_client.get("/api/parties"),
        shop_client.get("/api/entries"),
        shop_client.get(f"/api/entries/{entry['id']}/history"),
        shop_client.post(
            "/api/entries",
            headers={"X-CSRF-Token": csrf_shop},
            json={"party_id": party_id, "amount": "1000", "direction": "LENA"},
        ),
        shop_client.post(
            "/api/parties", headers={"X-CSRF-Token": csrf_shop}, json={"name": "Blocked Party"}
        ),
        shop_client.post(
            f"/api/entries/{entry['id']}/payments",
            headers={"X-CSRF-Token": csrf_shop},
            json={"amount": "1000"},
        ),
    ):
        assert blocked_resp.status_code == 403
        assert blocked_resp.get_json()["code"] == "shop_closed_unpaid"

    # /api/auth/me still reports Closed + Unpaid for shutter UI, and logout still works
    me_while_closed = shop_client.get("/api/auth/me")
    assert me_while_closed.status_code == 200
    assert me_while_closed.get_json()["user"]["shop"]["shop_status"] == "Closed"
    assert me_while_closed.get_json()["user"]["shop"]["payment_status"] == "Unpaid"

    # Reopen shop ("Khalein") -> all old entries restored unchanged
    r_open = admin_client.post(
        f"/api/admin/shops/{shop_id}/shop-status",
        headers={"X-CSRF-Token": csrf_admin},
        json={"shop_status": "Open"},
    )
    assert r_open.status_code == 200
    assert r_open.get_json()["shop"]["shop_status"] == "Open"

    entries_after = shop_client.get("/api/entries").get_json()["entries"]
    assert len(entries_after) == 1
    assert entries_after[0]["id"] == entry["id"]
    assert entries_after[0]["amount_paisa"] == 5_000_000
    assert entries_after[0]["title"] == "Sariya 6 Sootar"

    # Verify audit log recorded both actions
    audit_rows = admin_client.get(f"/api/admin/shops/{shop_id}/audit").get_json()["audit_log"]
    actions = [a["action"] for a in audit_rows]
    assert "payment_status_change" in actions
    assert "shop_status_change" in actions

    # Logout works even if closed
    admin_client.post(
        f"/api/admin/shops/{shop_id}/shop-status",
        headers={"X-CSRF-Token": csrf_admin},
        json={"shop_status": "Closed"},
    )
    logout_res = shop_client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf_shop}, json={})
    assert logout_res.status_code == 200
    assert logout_res.get_json()["authenticated"] is False


def test_lock_isolated_between_shops_and_search_filter(app):
    c1 = app.test_client()
    c2 = app.test_client()
    admin = app.test_client()

    csrf1, u1 = _register_shop(c1, "shop_lhr", "Lahore Iron", city="Lahore")
    csrf2, u2 = _register_shop(c2, "shop_mul", "Multan Steel", city="Multan")

    p2 = c2.post("/api/parties", headers={"X-CSRF-Token": csrf2}, json={"name": "Khan Sons"}).get_json()["party"]["id"]
    c2.post(
        "/api/entries",
        headers={"X-CSRF-Token": csrf2},
        json={"party_id": p2, "amount": "2000", "direction": "LENA"},
    )

    csrf_admin = _login_admin(admin)
    admin.put(
        f"/api/admin/shops/{u1['shop']['id']}/plan",
        headers={"X-CSRF-Token": csrf_admin},
        json={"plan_name": "Pro Sariya", "amount": "2,500"},
    )
    admin.post(
        f"/api/admin/shops/{u1['shop']['id']}/shop-status",
        headers={"X-CSRF-Token": csrf_admin},
        json={"shop_status": "Closed"},
    )

    # Shop 1 locked (Paid -> shop_closed)
    r1 = c1.get("/api/entries")
    assert r1.status_code == 403
    assert r1.get_json()["code"] == "shop_closed"

    # Shop 2 completely unaffected
    r2 = c2.get("/api/entries")
    assert r2.status_code == 200
    assert len(r2.get_json()["entries"]) == 1

    # Admin search by location and filter by closed
    closed_list = admin.get("/api/admin/shops?filter=closed").get_json()
    assert closed_list["summary"]["total_shops"] == 2
    assert closed_list["summary"]["open_shops"] == 1
    assert closed_list["summary"]["closed_shops"] == 1
    assert len(closed_list["shops"]) == 1
    assert closed_list["shops"][0]["shop_name"] == "Lahore Iron"
    assert closed_list["shops"][0]["monthly_fee_paisa"] == 250_000

    multan_search = admin.get("/api/admin/shops?q=multan").get_json()
    assert len(multan_search["shops"]) == 1
    assert multan_search["shops"][0]["city"] == "Multan"


def test_lock_status_survives_server_restart(db_path):
    rate_limiter.reset()
    app1 = create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": db_path,
            "SECRET_KEY": "k1",
            "SUPREME_ADMIN_USER": "superboss",
            "SUPREME_ADMIN_PASS": "StrongPass!99",
        }
    )
    shop_c = app1.test_client()
    admin_c = app1.test_client()
    _, u = _register_shop(shop_c, "persist_lock", "Faisalabad Steel")
    csrf_a = _login_admin(admin_c)
    admin_c.post(
        f"/api/admin/shops/{u['shop']['id']}/shop-status",
        headers={"X-CSRF-Token": csrf_a},
        json={"shop_status": "Closed"},
    )

    # Restart app pointing to same DB
    rate_limiter.reset()
    app2 = create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": db_path,
            "SECRET_KEY": "k1",
            "SUPREME_ADMIN_USER": "superboss",
            "SUPREME_ADMIN_PASS": "StrongPass!99",
        }
    )
    shop_c2 = app2.test_client()
    csrf2 = _get_csrf(shop_c2)
    shop_c2.post(
        "/api/auth/login",
        headers={"X-CSRF-Token": csrf2},
        json={"username": "persist_lock", "password": "password123"},
    )
    blocked = shop_c2.get("/api/entries")
    assert blocked.status_code == 403
    assert blocked.get_json()["code"] == "shop_closed"


def test_backup_and_migration_preserves_existing_data(tmp_path):
    db_file = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(db_file)
    # Create minimal Phase 1 tables without schema_migrations / admin_accounts
    conn.executescript(
        """
        CREATE TABLE shops (id INTEGER PRIMARY KEY AUTOINCREMENT, shop_name TEXT, owner_name TEXT, city TEXT, phone TEXT, created_at TEXT, updated_at TEXT);
        CREATE TABLE subscriptions (id INTEGER PRIMARY KEY AUTOINCREMENT, shop_id INTEGER UNIQUE, plan_name TEXT, monthly_fee_paisa INTEGER, payment_status TEXT, shop_status TEXT, last_payment_at TEXT, updated_at TEXT);
        INSERT INTO shops (shop_name, owner_name, city, phone, created_at, updated_at) VALUES ('Legacy Shop', 'Haji Sahib', 'Lahore', '0300', '2026-01-01', '2026-01-01');
        """
    )
    conn.commit()
    conn.close()

    backup_file = backup_database(db_file, str(tmp_path / "backups"))
    assert backup_file is not None

    res = run_migrations(db_file, auto_backup=True)
    assert "002_phase2_admin_and_subscriptions" in res["applied"]

    conn2 = sqlite3.connect(db_file)
    shop_row = conn2.execute("SELECT shop_name FROM shops").fetchone()
    sub_row = conn2.execute("SELECT shop_status, payment_status FROM subscriptions").fetchone()
    conn2.close()
    assert shop_row[0] == "Legacy Shop"
    assert sub_row == ("Open", "Paid")
