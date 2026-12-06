import sqlite3
import pytest

from khata_app import create_app
from khata_app.security import rate_limiter
from khata_app.utils import karachi_today_str, parse_pk_amount_to_paisa


@pytest.fixture()
def db_path(tmp_path):
    return str(tmp_path / "test_khata.db")


@pytest.fixture()
def app(db_path):
    rate_limiter.reset()
    application = create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": db_path,
            "SECRET_KEY": "test-secret-key",
            "LOGIN_RATE_LIMIT": 5,
            "LOGIN_RATE_WINDOW": 60,
            "REGISTER_RATE_LIMIT": 20,
            "REGISTER_RATE_WINDOW": 60,
        }
    )
    return application


@pytest.fixture()
def client(app):
    return app.test_client()


def _get_csrf(client) -> str:
    res = client.get("/api/auth/me")
    assert res.status_code == 200
    return res.get_json()["csrf_token"]


def _register_shop(client, username: str, shop_name: str, owner_name: str = "Test Owner"):
    csrf = _get_csrf(client)
    res = client.post(
        "/api/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "shop_name": shop_name,
            "owner_name": owner_name,
            "city": "Lahore",
            "phone": "0300-1112233",
            "username": username,
            "password": "password123",
            "preferred_lang": "en",
        },
    )
    assert res.status_code == 201, res.get_json()
    return res.get_json()["csrf_token"], res.get_json()["user"]


def test_pakistani_money_parsing():
    assert parse_pk_amount_to_paisa("50,000") == 5_000_000
    assert parse_pk_amount_to_paisa("70 rupay") == 7_000
    assert parse_pk_amount_to_paisa("2 lakh") == 20_000_000
    assert parse_pk_amount_to_paisa("50 hazar") == 5_000_000
    assert parse_pk_amount_to_paisa("1 crore") == 1_000_000_000
    assert parse_pk_amount_to_paisa("2 lakh 50 hazar") == 25_000_000
    assert parse_pk_amount_to_paisa("1500.50") == 150_050

    for bad in ("", "0", "-50", "abc", "10.123"):
        with pytest.raises(ValueError):
            parse_pk_amount_to_paisa(bad)


def test_acceptance_1_payments_balance_and_overpayment_block(client):
    csrf, _ = _register_shop(client, "shop_one", "Al-Noor Sariya")

    party_res = client.post(
        "/api/parties",
        headers={"X-CSRF-Token": csrf},
        json={"name": "Saleem Contractor", "phone": "03001234567"},
    )
    assert party_res.status_code == 201
    party_id = party_res.get_json()["party"]["id"]

    # Bill 50,000
    entry_res = client.post(
        "/api/entries",
        headers={"X-CSRF-Token": csrf},
        json={
            "party_id": party_id,
            "title": "Sariya 4 Sootar",
            "amount": "50,000",
            "direction": "LENA",
        },
    )
    assert entry_res.status_code == 201
    entry = entry_res.get_json()["entry"]
    assert entry["serial_no"] == 1
    assert entry["amount_paisa"] == 5_000_000
    assert entry["balance_paisa"] == 5_000_000
    assert entry["status"] == "Udhar"

    # Pay 10,000
    p1 = client.post(
        f"/api/entries/{entry['id']}/payments",
        headers={"X-CSRF-Token": csrf},
        json={"amount": "10,000", "note": "Cash"},
    )
    assert p1.status_code == 201
    assert p1.get_json()["entry"]["balance_paisa"] == 4_000_000
    assert p1.get_json()["entry"]["status"] == "Partial"

    # Pay 20,000 -> balance 20,000
    p2 = client.post(
        f"/api/entries/{entry['id']}/payments",
        headers={"X-CSRF-Token": csrf},
        json={"amount": "20,000", "note": "Bank"},
    )
    assert p2.status_code == 201
    assert p2.get_json()["entry"]["paid_paisa"] == 3_000_000
    assert p2.get_json()["entry"]["balance_paisa"] == 2_000_000
    assert p2.get_json()["entry"]["status"] == "Partial"

    # Overpayment 25,000 must be blocked
    over = client.post(
        f"/api/entries/{entry['id']}/payments",
        headers={"X-CSRF-Token": csrf},
        json={"amount": "25,000"},
    )
    assert over.status_code == 400
    assert over.get_json()["code"] == "overpayment_blocked"

    # Pay remaining 20,000 -> status becomes Received
    p3 = client.post(
        f"/api/entries/{entry['id']}/payments",
        headers={"X-CSRF-Token": csrf},
        json={"amount": "20,000"},
    )
    assert p3.status_code == 201
    assert p3.get_json()["entry"]["balance_paisa"] == 0
    assert p3.get_json()["entry"]["status"] == "Received"


def test_quick_amount_only_entry_prompts_and_defaults(client):
    csrf, _ = _register_shop(client, "quick_shop", "Madina Traders")

    # No party selected -> asks for party
    r_no_party = client.post(
        "/api/entries",
        headers={"X-CSRF-Token": csrf},
        json={"amount": "70 rupay", "direction": "LENA"},
    )
    assert r_no_party.status_code == 400
    assert r_no_party.get_json()["code"] == "party_required"

    party_id = client.post(
        "/api/parties",
        headers={"X-CSRF-Token": csrf},
        json={"name": "Bilal Hardware"},
    ).get_json()["party"]["id"]

    # No direction -> asks Lena or Dena
    r_no_dir = client.post(
        "/api/entries",
        headers={"X-CSRF-Token": csrf},
        json={"party_id": party_id, "amount": "70 rupay"},
    )
    assert r_no_dir.status_code == 400
    assert r_no_dir.get_json()["code"] == "direction_required"

    # Valid amount-only quick entry in EN
    r_en = client.post(
        "/api/entries",
        headers={"X-CSRF-Token": csrf},
        json={"party_id": party_id, "amount": "70 rupay", "direction": "LENA", "lang": "en"},
    )
    assert r_en.status_code == 201
    e1 = r_en.get_json()["entry"]
    assert e1["serial_no"] == 1
    assert e1["title"] == "General Item"
    assert e1["amount_paisa"] == 7000
    assert e1["status"] == "Udhar"
    assert e1["entry_date"] == karachi_today_str()

    # Valid amount-only quick entry in UR
    r_ur = client.post(
        "/api/entries",
        headers={"X-CSRF-Token": csrf},
        json={"party_id": party_id, "amount": "2 lakh", "direction": "DENA", "lang": "ur"},
    )
    assert r_ur.status_code == 201
    e2 = r_ur.get_json()["entry"]
    assert e2["serial_no"] == 2
    assert e2["title"] == "Rozmarra Entry"
    assert e2["amount_paisa"] == 20_000_000


def test_edit_soft_delete_history_search_filter_pagination(client):
    csrf, _ = _register_shop(client, "filter_shop", "Bismillah Steel")
    p1 = client.post("/api/parties", headers={"X-CSRF-Token": csrf}, json={"name": "Jamshed Bhai"}).get_json()["party"]["id"]
    p2 = client.post("/api/parties", headers={"X-CSRF-Token": csrf}, json={"name": "Tariq Builder"}).get_json()["party"]["id"]

    for i in range(6):
        client.post(
            "/api/entries",
            headers={"X-CSRF-Token": csrf},
            json={
                "party_id": p1 if i < 4 else p2,
                "title": f"Sariya Lot {i+1}",
                "amount": str((i + 1) * 1000),
                "direction": "LENA" if i % 2 == 0 else "DENA",
            },
        )

    # Pagination
    page1 = client.get("/api/entries?per_page=5&page=1").get_json()
    page2 = client.get("/api/entries?per_page=5&page=2").get_json()
    assert len(page1["entries"]) == 5
    assert len(page2["entries"]) == 1
    assert page1["pagination"]["total_count"] == 6

    # Search by party
    tariq_res = client.get("/api/entries?q=tariq").get_json()
    assert tariq_res["pagination"]["total_count"] == 2

    # Edit entry and verify audit history
    target = page1["entries"][0]
    edit_res = client.put(
        f"/api/entries/{target['id']}",
        headers={"X-CSRF-Token": csrf},
        json={"title": "Updated Sariya Lot", "amount": "9,500"},
    )
    assert edit_res.status_code == 200
    assert edit_res.get_json()["entry"]["title"] == "Updated Sariya Lot"
    assert edit_res.get_json()["entry"]["amount_paisa"] == 950_000

    hist = client.get(f"/api/entries/{target['id']}/history").get_json()
    actions = [a["action"] for a in hist["audit_log"]]
    assert "update" in actions
    assert "create" in actions

    # Soft delete removes from active list
    del_res = client.delete(f"/api/entries/{target['id']}", headers={"X-CSRF-Token": csrf})
    assert del_res.status_code == 200
    after_del = client.get("/api/entries?per_page=10").get_json()
    assert after_del["pagination"]["total_count"] == 5


def test_acceptance_4_shop_isolation(app):
    client_a = app.test_client()
    client_b = app.test_client()

    csrf_a, _ = _register_shop(client_a, "shop_a", "Shop A Steel")
    csrf_b, _ = _register_shop(client_b, "shop_b", "Shop B Cement")

    party_a = client_a.post(
        "/api/parties", headers={"X-CSRF-Token": csrf_a}, json={"name": "Secret Client A"}
    ).get_json()["party"]["id"]
    entry_a = client_a.post(
        "/api/entries",
        headers={"X-CSRF-Token": csrf_a},
        json={"party_id": party_a, "amount": "5000", "direction": "LENA"},
    ).get_json()["entry"]["id"]

    # Shop B sees empty parties, entries, and 0 totals
    assert client_b.get("/api/parties").get_json()["parties"] == []
    assert client_b.get("/api/entries").get_json()["entries"] == []
    assert client_b.get("/api/dashboard").get_json()["total_lena_paisa"] == 0

    # Shop B cannot access, edit, pay, or delete Shop A's entry
    assert client_b.get(f"/api/entries/{entry_a}/history").status_code == 404
    assert (
        client_b.put(
            f"/api/entries/{entry_a}", headers={"X-CSRF-Token": csrf_b}, json={"title": "Hacked"}
        ).status_code
        == 404
    )
    assert (
        client_b.post(
            f"/api/entries/{entry_a}/payments", headers={"X-CSRF-Token": csrf_b}, json={"amount": "100"}
        ).status_code
        == 404
    )
    assert client_b.delete(f"/api/entries/{entry_a}", headers={"X-CSRF-Token": csrf_b}).status_code == 404


def test_acceptance_6_persistence_across_restart(db_path):
    app1 = create_app({"TESTING": True, "DATABASE_PATH": db_path, "SECRET_KEY": "k1"})
    c1 = app1.test_client()
    csrf1, _ = _register_shop(c1, "persist_user", "Qadri Iron Store")
    pid = c1.post("/api/parties", headers={"X-CSRF-Token": csrf1}, json={"name": "Haji Akbar"}).get_json()["party"]["id"]
    c1.post(
        "/api/entries",
        headers={"X-CSRF-Token": csrf1},
        json={"party_id": pid, "amount": "1 lakh", "direction": "LENA", "title": "10 Ton Sariya"},
    )

    # Simulate fresh server restart with a brand new Flask app instance
    rate_limiter.reset()
    app2 = create_app({"TESTING": True, "DATABASE_PATH": db_path, "SECRET_KEY": "k1"})
    c2 = app2.test_client()
    csrf2 = _get_csrf(c2)
    login_res = c2.post(
        "/api/auth/login",
        headers={"X-CSRF-Token": csrf2},
        json={"username": "persist_user", "password": "password123"},
    )
    assert login_res.status_code == 200
    dash = c2.get("/api/dashboard").get_json()
    assert dash["total_lena_paisa"] == 10_000_000


def test_security_password_hash_csrf_and_rate_limit(app, db_path):
    client = app.test_client()
    csrf, _ = _register_shop(client, "sec_user", "Security Traders")

    # Password is hashed in SQLite
    conn = sqlite3.connect(db_path)
    pw_hash = conn.execute("SELECT password_hash FROM users WHERE username = 'sec_user'").fetchone()[0]
    conn.close()
    assert pw_hash != "password123"
    assert pw_hash.startswith("pbkdf2:sha256:")

    # CSRF missing -> 403
    no_csrf = client.post("/api/parties", json={"name": "No CSRF Party"})
    assert no_csrf.status_code == 403
    assert no_csrf.get_json()["code"] == "csrf_invalid"

    # Logout + Login rate limiting
    client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}, json={})
    csrf = _get_csrf(client)
    for _ in range(5):
        r = client.post(
            "/api/auth/login",
            headers={"X-CSRF-Token": csrf},
            json={"username": "sec_user", "password": "wrongpassword"},
        )
        assert r.status_code == 401

    limited = client.post(
        "/api/auth/login",
        headers={"X-CSRF-Token": csrf},
        json={"username": "sec_user", "password": "wrongpassword"},
    )
    assert limited.status_code == 429
    assert limited.get_json()["code"] == "rate_limited"
