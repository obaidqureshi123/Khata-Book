import os
import re
import glob
import pytest

from khata_app import create_app
from khata_app.backup_manager import create_backup, ensure_todays_backup, restore_backup
from khata_app.security import rate_limiter


@pytest.fixture()
def db_path(tmp_path):
    return str(tmp_path / "test_phase4.db")


def _get_csrf(client, url="/api/auth/me") -> str:
    res = client.get(url)
    assert res.status_code == 200
    return res.get_json()["csrf_token"]


def test_pwa_manifest_service_worker_icons_and_assetlinks(db_path):
    rate_limiter.reset()
    app = create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": db_path,
            "SECRET_KEY": "k",
            "ANDROID_PACKAGE_NAME": "com.khatabook.app",
            "ANDROID_SHA256_FINGERPRINT": "AA:BB:CC:DD",
        }
    )
    c = app.test_client()

    m = c.get("/manifest.json")
    assert m.status_code == 200
    mj = m.get_json()
    assert mj["name"] == "Khata Book"
    assert mj["orientation"] == "portrait"

    sw = c.get("/sw.js")
    assert sw.status_code == 200
    assert b"Retry" in sw.data

    assert c.get("/static/icons/icon-192.png").status_code == 200
    assert c.get("/static/icons/icon-512.png").status_code == 200

    dal = c.get("/.well-known/assetlinks.json")
    assert dal.status_code == 200
    dal_json = dal.get_json()
    assert dal_json[0]["target"]["package_name"] == "com.khatabook.app"
    assert dal_json[0]["target"]["sha256_cert_fingerprints"] == ["AA:BB:CC:DD"]


def test_backup_offserver_retention_and_restore_preserves_balances(tmp_path):
    db_file = str(tmp_path / "live.db")
    local_bdir = str(tmp_path / "backups")
    offserver_bdir = str(tmp_path / "offserver_backups")

    rate_limiter.reset()
    app1 = create_app({"TESTING": True, "DATABASE_PATH": db_file, "SECRET_KEY": "k"})
    c1 = app1.test_client()
    csrf = _get_csrf(c1)
    c1.post(
        "/api/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "shop_name": "Backup Iron Store",
            "owner_name": "Haji Tariq",
            "city": "Gujranwala",
            "phone": "0300-9998877",
            "username": "backup_shop",
            "password": "password123",
        },
    )
    csrf = _get_csrf(c1)
    pid = c1.post("/api/parties", headers={"X-CSRF-Token": csrf}, json={"name": "Saleem"}).get_json()["party"]["id"]
    eid = c1.post(
        "/api/entries",
        headers={"X-CSRF-Token": csrf},
        json={"party_id": pid, "amount": "50,000", "direction": "LENA", "title": "Sariya"},
    ).get_json()["entry"]["id"]
    c1.post(f"/api/entries/{eid}/payments", headers={"X-CSRF-Token": csrf}, json={"amount": "10,000"})

    # Verify balance before backup is 40,000 PKR (4,000,000 paisa)
    assert c1.get("/api/dashboard").get_json()["total_lena_paisa"] == 4_000_000

    # Create daily backup + offserver copy
    b_res = ensure_todays_backup(db_file, local_bdir, offserver_dir=offserver_bdir, retention=30)
    assert b_res is not None
    assert os.path.exists(b_res["backup_path"])
    assert os.path.exists(b_res["offserver_path"])

    # Second call on same day skips duplicate daily backup
    assert ensure_todays_backup(db_file, local_bdir, offserver_dir=offserver_bdir, retention=30) is None

    # Test 30-file retention pruning
    for _ in range(32):
        create_backup(db_file, local_bdir, offserver_dir=offserver_bdir, retention=30)

    assert len(glob.glob(os.path.join(local_bdir, "khata_backup_*.db"))) == 30
    assert len(glob.glob(os.path.join(offserver_bdir, "khata_backup_*.db"))) == 30

    # Simulate data loss / accidental delete after backup
    c1.delete(f"/api/entries/{eid}", headers={"X-CSRF-Token": csrf})
    assert c1.get("/api/dashboard").get_json()["total_lena_paisa"] == 0

    # Restore from offserver backup
    latest_offserver = sorted(glob.glob(os.path.join(offserver_bdir, "khata_backup_*.db")))[-1]
    restore_backup(latest_offserver, db_file, safety_backup_dir=local_bdir)

    rate_limiter.reset()
    app2 = create_app({"TESTING": True, "DATABASE_PATH": db_file, "SECRET_KEY": "k"})
    c2 = app2.test_client()
    csrf2 = _get_csrf(c2)
    c2.post(
        "/api/auth/login",
        headers={"X-CSRF-Token": csrf2},
        json={"username": "backup_shop", "password": "password123"},
    )
    assert c2.get("/api/dashboard").get_json()["total_lena_paisa"] == 4_000_000


def test_secret_scan_no_keys_in_frontend_or_git_files():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    forbidden_patterns = [
        re.compile(r"AQ\.Ab8[A-Za-z0-9_-]{10,}"),
        re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
        re.compile(r"(?m)^(?:GEMINI_API_KEY|SUPREME_ADMIN_PASS|SECRET_KEY)=.+$"),
    ]
    scan_paths = []
    for root, dirs, files in os.walk(repo_root):
        dirs[:] = [d for d in dirs if d not in (".venv", ".git", ".pytest_cache", "__pycache__", "data", "backups", "node_modules", ".gradle", "build")]
        for fname in files:
            if fname == ".env":
                continue
            if fname.endswith((".py", ".html", ".js", ".mjs", ".css", ".json", ".yaml", ".yml", ".example", ".xml", ".gradle", ".java", "Dockerfile", "Procfile")):
                scan_paths.append(os.path.join(root, fname))

    assert len(scan_paths) > 10
    for fpath in scan_paths:
        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
        for pat in forbidden_patterns:
            assert not pat.search(content), f"Potential secret matched {pat.pattern} in {fpath}"


def test_capacitor_android_wrapper_permissions_and_offline_fallback():
    import json

    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    cap_dir = os.path.join(repo_root, "android_capacitor")

    with open(os.path.join(cap_dir, "capacitor.config.json"), "r", encoding="utf-8") as f:
        cfg = json.load(f)
    assert cfg["appId"] == "com.khatabook.app"
    assert cfg["appName"] == "Khata Book"
    assert cfg["server"]["errorPath"] == "index.html"

    manifest_path = os.path.join(cap_dir, "android", "app", "src", "main", "AndroidManifest.xml")
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = f.read()
    for perm in (
        "android.permission.INTERNET",
        "android.permission.ACCESS_NETWORK_STATE",
        "android.permission.RECORD_AUDIO",
        "android.permission.MODIFY_AUDIO_SETTINGS",
    ):
        assert perm in manifest
    assert 'android:screenOrientation="portrait"' in manifest
    assert 'android:windowSoftInputMode="adjustResize"' in manifest

    offline_html = os.path.join(cap_dir, "www", "index.html")
    with open(offline_html, "r", encoding="utf-8") as f:
        html = f.read()
    assert "Retry" in html and "No Internet" in html
