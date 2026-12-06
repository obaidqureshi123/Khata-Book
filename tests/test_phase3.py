import base64
import io
import pytest

from khata_app import create_app
from khata_app.security import rate_limiter
from khata_app.utils import parse_pk_amount_to_paisa


@pytest.fixture()
def db_path(tmp_path):
    return str(tmp_path / "test_phase3.db")


@pytest.fixture()
def app(db_path):
    rate_limiter.reset()
    return create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": db_path,
            "SECRET_KEY": "test-secret-key",
            "GEMINI_API_KEY": "test-fake-key-for-mocked-tests",
            "GEMINI_AUDIO_MODEL": "gemini-2.5-flash",
            "GEMINI_TTS_MODEL": "gemini-2.5-flash-preview-tts",
            "SUPREME_ADMIN_USER": "superboss",
            "SUPREME_ADMIN_PASS": "StrongPass!99",
            "VOICE_RATE_LIMIT": 20,
            "VOICE_RATE_WINDOW": 60,
        }
    )


def _get_csrf(client, url="/api/auth/me") -> str:
    res = client.get(url)
    assert res.status_code == 200
    return res.get_json()["csrf_token"]


def _register_shop(client, username="voice_shop", shop_name="Al-Noor Sariya"):
    csrf = _get_csrf(client)
    res = client.post(
        "/api/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "shop_name": shop_name,
            "owner_name": "Haji Aslam",
            "city": "Lahore",
            "phone": "0300-1234567",
            "username": username,
            "password": "password123",
            "preferred_lang": "en",
        },
    )
    assert res.status_code == 201
    return res.get_json()["csrf_token"], res.get_json()["user"]


def _fake_audio_upload(client, csrf, *, data=b"RIFF\x00\x00\x00\x00WAVEfmt ", mime="audio/wav", duration="4", extra=None):
    form = {
        "audio": (io.BytesIO(data), "voice.wav", mime),
        "mime_type": mime,
        "duration_seconds": duration,
        "lang": "en",
    }
    if extra:
        form.update(extra)
    return client.post(
        "/api/voice/parse",
        headers={"X-CSRF-Token": csrf},
        data=form,
        content_type="multipart/form-data",
    )


def test_pakistani_fractional_amounts():
    assert parse_pk_amount_to_paisa("dedh lakh") == 15_000_000
    assert parse_pk_amount_to_paisa("dhai lakh") == 25_000_000
    assert parse_pk_amount_to_paisa("sawa lakh") == 12_500_000
    assert parse_pk_amount_to_paisa("sawa do lakh") == 22_500_000
    assert parse_pk_amount_to_paisa("paune lakh") == 7_500_000
    assert parse_pk_amount_to_paisa("paune 2 lakh") == 17_500_000
    assert parse_pk_amount_to_paisa("dedh hazar") == 150_000


def test_voice_multi_entry_preview_and_confirm_double_tap_idempotency(app, monkeypatch):
    client = app.test_client()
    csrf, _ = _register_shop(client)

    def mock_extract(_bytes, _mime, _parties):
        return {
            "transcript": "Saleem bhai ke 2 lakh dene hain aur Jamshed bhai ke 2 lakh",
            "entries": [
                {
                    "party_name": "Saleem bhai",
                    "title": None,
                    "description": "",
                    "amount_text": "2 lakh",
                    "direction": "DENA",
                    "entry_type": "new_entry",
                },
                {
                    "party_name": "Jamshed bhai",
                    "title": None,
                    "description": "",
                    "amount_text": "2 lakh",
                    "direction": "DENA",
                    "entry_type": "new_entry",
                },
            ],
        }

    monkeypatch.setattr("khata_app.routes.voice.call_gemini_audio_extract", mock_extract)

    preview_res = _fake_audio_upload(client, csrf)
    assert preview_res.status_code == 200
    preview = preview_res.get_json()
    assert len(preview["items"]) == 2
    assert preview["items"][0]["party_name"] == "Saleem bhai"
    assert preview["items"][0]["amount_paisa"] == 20_000_000
    assert preview["items"][0]["direction"] == "DENA"
    assert preview["items"][1]["party_name"] == "Jamshed bhai"
    assert preview["items"][1]["amount_paisa"] == 20_000_000
    assert preview["items"][1]["direction"] == "DENA"

    # Nothing saved before Confirm
    assert client.get("/api/entries").get_json()["pagination"]["total_count"] == 0

    confirm_payload = {
        "confirm_token": preview["confirm_token"],
        "lang": "en",
        "items": [
            {
                "party_name": item["party_name"],
                "title": item["title"],
                "description": item["description"],
                "amount": str(item["amount_paisa"] // 100),
                "direction": item["direction"],
                "entry_type": "new_entry",
            }
            for item in preview["items"]
        ],
    }

    c1 = client.post("/api/voice/confirm", headers={"X-CSRF-Token": csrf}, json=confirm_payload)
    assert c1.status_code == 201
    assert c1.get_json()["entries_count"] == 2

    # Double-tap with same confirm_token must NOT create duplicates
    c2 = client.post("/api/voice/confirm", headers={"X-CSRF-Token": csrf}, json=confirm_payload)
    assert c2.status_code == 200
    assert c2.get_json()["idempotent_replay"] is True

    entries = client.get("/api/entries").get_json()["entries"]
    assert len(entries) == 2
    assert client.get("/api/dashboard").get_json()["total_dena_paisa"] == 40_000_000


def test_voice_amount_only_defaults_and_asks_direction(app, monkeypatch):
    client = app.test_client()
    csrf, _ = _register_shop(client)
    party_id = client.post(
        "/api/parties", headers={"X-CSRF-Token": csrf}, json={"name": "Bilal Traders"}
    ).get_json()["party"]["id"]

    monkeypatch.setattr(
        "khata_app.routes.voice.call_gemini_audio_extract",
        lambda _b, _m, _p: {
            "transcript": "70 rupay",
            "entries": [
                {
                    "party_name": None,
                    "title": None,
                    "description": "",
                    "amount_text": "70 rupay",
                    "direction": None,
                    "entry_type": "new_entry",
                }
            ],
        },
    )

    res = _fake_audio_upload(client, csrf, extra={"selected_party_id": str(party_id), "lang": "en"})
    assert res.status_code == 200
    item = res.get_json()["items"][0]
    assert item["party_id"] == party_id
    assert item["party_name"] == "Bilal Traders"
    assert item["title"] == "General Item"
    assert item["status"] == "Udhar"
    assert item["amount_paisa"] == 7000
    assert item["direction"] is None
    assert "direction" in item["needs_clarification"]

    # Nothing saved before Confirm
    assert client.get("/api/entries").get_json()["pagination"]["total_count"] == 0


def test_voice_similar_parties_never_guesses(app, monkeypatch):
    client = app.test_client()
    csrf, _ = _register_shop(client)
    client.post("/api/parties", headers={"X-CSRF-Token": csrf}, json={"name": "Saleem Contractor"})
    client.post("/api/parties", headers={"X-CSRF-Token": csrf}, json={"name": "Saleem Builder"})

    monkeypatch.setattr(
        "khata_app.routes.voice.call_gemini_audio_extract",
        lambda _b, _m, _p: {
            "transcript": "Saleem ke dedh lakh lene hain",
            "entries": [
                {
                    "party_name": "Saleem",
                    "title": "Sariya",
                    "description": "",
                    "amount_text": "dedh lakh",
                    "direction": "LENA",
                    "entry_type": "new_entry",
                }
            ],
        },
    )

    res = _fake_audio_upload(client, csrf)
    assert res.status_code == 200
    item = res.get_json()["items"][0]
    assert item["amount_paisa"] == 15_000_000
    assert item["party_id"] is None
    assert "ambiguous_party" in item["needs_clarification"]
    assert len(item["similar_parties"]) == 2


def test_missing_or_wrong_api_key_does_not_crash_and_manual_works(tmp_path):
    rate_limiter.reset()
    app_no_key = create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": str(tmp_path / "nokey.db"),
            "SECRET_KEY": "k",
            "GEMINI_API_KEY": "",
        }
    )
    c = app_no_key.test_client()
    csrf, _ = _register_shop(c)

    # Missing key returns friendly 503 on parse
    r_parse = _fake_audio_upload(c, csrf)
    assert r_parse.status_code == 503
    assert r_parse.get_json()["code"] == "gemini_key_missing"

    # Readout falls back cleanly with text
    r_read = c.post("/api/voice/readout", headers={"X-CSRF-Token": csrf}, json={"scope": "summary", "lang": "en"})
    assert r_read.status_code == 200
    assert r_read.get_json()["source"] == "fallback"
    assert "Total Lena Hai" in r_read.get_json()["text"]

    # Manual entry still works
    pid = c.post("/api/parties", headers={"X-CSRF-Token": csrf}, json={"name": "Manual Party"}).get_json()["party"]["id"]
    r_manual = c.post(
        "/api/entries",
        headers={"X-CSRF-Token": csrf},
        json={"party_id": pid, "amount": "5000", "direction": "LENA"},
    )
    assert r_manual.status_code == 201


def test_wrong_api_key_real_sdk_does_not_crash(tmp_path):
    rate_limiter.reset()
    app_bad_key = create_app(
        {
            "TESTING": True,
            "DATABASE_PATH": str(tmp_path / "badkey.db"),
            "SECRET_KEY": "k",
            "GEMINI_API_KEY": "wrong-invalid-api-key-000",
            "GEMINI_AUDIO_MODEL": "gemini-3.5-flash",
            "GEMINI_TTS_MODEL": "gemini-3.8-flash-tts",
        }
    )
    c = app_bad_key.test_client()
    csrf, _ = _register_shop(c, username="badkey_shop")

    r_parse = _fake_audio_upload(c, csrf)
    assert r_parse.status_code == 503
    assert r_parse.get_json()["code"] in ("gemini_invalid_key", "gemini_unavailable")

    r_read = c.post("/api/voice/readout", headers={"X-CSRF-Token": csrf}, json={"scope": "summary", "lang": "en"})
    assert r_read.status_code == 200
    assert r_read.get_json()["source"] == "fallback"
    assert "Total Lena Hai" in r_read.get_json()["text"]


def test_sunayein_readout_wraps_pcm_in_wav_and_blocks_closed_shop(app, monkeypatch):
    shop_c = app.test_client()
    admin_c = app.test_client()

    csrf, user = _register_shop(shop_c)
    pid = shop_c.post("/api/parties", headers={"X-CSRF-Token": csrf}, json={"name": "Tariq Steel"}).get_json()["party"]["id"]
    shop_c.post(
        "/api/entries",
        headers={"X-CSRF-Token": csrf},
        json={"party_id": pid, "amount": "50,000", "direction": "LENA"},
    )

    captured = {}

    def mock_tts(text):
        captured["text"] = text
        from khata_app.services.voice_service import _pcm_to_wav_bytes

        return _pcm_to_wav_bytes(b"\x00\x00" * 100), "audio/wav"

    monkeypatch.setattr("khata_app.routes.voice.generate_tts_audio", mock_tts)
    r_read = shop_c.post(
        "/api/voice/readout",
        headers={"X-CSRF-Token": csrf},
        json={"scope": "summary", "lang": "en"},
    )
    assert r_read.status_code == 200
    body = r_read.get_json()
    assert body["source"] == "gemini"
    assert body["mime_type"] == "audio/wav"
    assert "Rs 50,000" in captured["text"]
    raw_wav = base64.b64decode(body["audio_base64"])
    assert raw_wav.startswith(b"RIFF")

    # Empty audio & >60s audio rejected
    assert _fake_audio_upload(shop_c, csrf, data=b"").status_code == 400
    assert _fake_audio_upload(shop_c, csrf, duration="65").status_code == 400

    # Lock shop via admin -> voice endpoints return 403
    a_csrf = _get_csrf(admin_c, "/api/admin/me")
    a_csrf = admin_c.post(
        "/api/admin/login",
        headers={"X-CSRF-Token": a_csrf},
        json={"username": "superboss", "password": "StrongPass!99"},
    ).get_json()["csrf_token"]
    admin_c.post(
        f"/api/admin/shops/{user['shop']['id']}/shop-status",
        headers={"X-CSRF-Token": a_csrf},
        json={"shop_status": "Closed"},
    )

    assert _fake_audio_upload(shop_c, csrf).status_code == 403
    assert shop_c.post("/api/voice/readout", headers={"X-CSRF-Token": csrf}, json={"scope": "summary"}).status_code == 403
