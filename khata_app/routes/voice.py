import base64
import json
import sqlite3

from flask import Blueprint, current_app, g, jsonify, request

from khata_app.db import get_db
from khata_app.security import (
    csrf_protected,
    login_required,
    rate_limited,
    shop_open_required,
)
from khata_app.services.voice_service import (
    VoiceServiceError,
    call_gemini_audio_extract,
    call_gemini_text_extract,
    deterministic_parse_khata_text,
    generate_tts_audio,
    normalize_audio_mime_type,
    validate_and_enrich_voice_payload,
)
from khata_app.utils import (
    calculate_entry_status,
    format_pkr_from_paisa,
    karachi_now_iso,
    karachi_today_str,
    parse_pk_amount_to_paisa,
    validate_date_str,
    write_audit_log,
)

voice_bp = Blueprint("voice", __name__, url_prefix="/api/voice")


def _load_shop_parties(db, shop_id: int) -> list[dict]:
    return [
        dict(r)
        for r in db.execute(
            "SELECT id, name, phone FROM parties WHERE shop_id = ? AND is_deleted = 0 ORDER BY lower(name) ASC",
            (shop_id,),
        ).fetchall()
    ]


def _attach_open_entries(db, shop_id: int, preview: dict) -> None:
    for item in preview["items"]:
        if item["entry_type"] == "payment" and item["party_id"]:
            open_rows = db.execute(
                """
                SELECT
                    e.id,
                    e.serial_no,
                    e.title,
                    e.amount_paisa,
                    e.direction,
                    (e.amount_paisa - COALESCE((
                        SELECT SUM(p.amount_paisa) FROM payments p
                        WHERE p.entry_id = e.id AND p.shop_id = e.shop_id AND p.is_deleted = 0
                    ), 0)) AS balance_paisa
                FROM entries e
                WHERE e.shop_id = ? AND e.party_id = ? AND e.is_deleted = 0
                HAVING balance_paisa > 0
                ORDER BY e.id DESC
                LIMIT 10
                """,
                (shop_id, item["party_id"]),
            ).fetchall()
            item["open_entries"] = [dict(r) for r in open_rows]
        else:
            item["open_entries"] = []


@voice_bp.post("/smart-parse")
@login_required
@shop_open_required
@rate_limited("voice", "VOICE_RATE_LIMIT", "VOICE_RATE_WINDOW")
@csrf_protected
def smart_parse_text():
    """
    Parse Web Speech API transcript or typed smart text using Gemini on the server,
    falling back automatically to the deterministic rule-based parser if Gemini is
    unavailable or quota is exhausted.
    """
    data = request.get_json(silent=True) or {}
    text = str(data.get("text", "")).strip()
    if not text:
        return jsonify({"error": "Please speak or type an entry.", "code": "empty_speech"}), 400

    lang = str(data.get("lang") or g.user.get("preferred_lang") or "en").lower()
    if lang not in ("en", "ur"):
        lang = "en"

    selected_party_id = None
    if data.get("selected_party_id") not in (None, "", 0):
        try:
            selected_party_id = int(data["selected_party_id"])
        except (TypeError, ValueError):
            selected_party_id = None

    db = get_db()
    parties = _load_shop_parties(db, g.shop_id)
    party_names = [p["name"] for p in parties]

    source = "gemini"
    try:
        raw_json = call_gemini_text_extract(text, party_names)
    except VoiceServiceError:
        source = "fallback"
        raw_json = deterministic_parse_khata_text(text, lang=lang)

    try:
        preview = validate_and_enrich_voice_payload(
            raw_json,
            shop_parties=parties,
            selected_party_id=selected_party_id,
            lang=lang,
            allow_cash_without_party=True,
        )
    except VoiceServiceError as exc:
        if source == "gemini":
            raw_json = deterministic_parse_khata_text(text, lang=lang)
            preview = validate_and_enrich_voice_payload(
                raw_json,
                shop_parties=parties,
                selected_party_id=selected_party_id,
                lang=lang,
                allow_cash_without_party=True,
            )
            source = "fallback"
        else:
            return jsonify({"error": exc.message, "code": exc.code}), exc.status_code

    preview["source"] = source
    _attach_open_entries(db, g.shop_id, preview)
    return jsonify(preview)


@voice_bp.post("/parse")
@login_required
@shop_open_required
@rate_limited("voice", "VOICE_RATE_LIMIT", "VOICE_RATE_WINDOW")
@csrf_protected
def parse_voice_entry():
    """
    Accept a <=60s recorded audio clip in memory, send to Gemini on the server,
    validate structured JSON, and return an editable preview (nothing saved yet).
    """
    audio_file = request.files.get("audio")
    if not audio_file:
        return jsonify({"error": "No audio recording received.", "code": "empty_audio"}), 400

    audio_bytes = audio_file.read()
    if not audio_bytes:
        return jsonify({"error": "Recorded audio is empty. Please speak again.", "code": "empty_audio"}), 400

    max_bytes = int(current_app.config.get("MAX_VOICE_AUDIO_BYTES", 10 * 1024 * 1024))
    if len(audio_bytes) > max_bytes:
        return jsonify({"error": "Recording is too large. Keep it under 60 seconds.", "code": "audio_too_long"}), 400

    duration_raw = request.form.get("duration_seconds", "0")
    try:
        duration_sec = float(duration_raw)
    except ValueError:
        duration_sec = 0.0
    if duration_sec > 62.0:
        return jsonify({"error": "Recording cannot exceed 60 seconds.", "code": "audio_too_long"}), 400

    raw_mime = request.form.get("mime_type") or audio_file.mimetype
    try:
        mime_type = normalize_audio_mime_type(raw_mime)
    except VoiceServiceError as exc:
        return jsonify({"error": exc.message, "code": exc.code}), exc.status_code

    lang = str(request.form.get("lang") or g.user.get("preferred_lang") or "en").lower()
    if lang not in ("en", "ur"):
        lang = "en"

    selected_party_id = None
    raw_sel_party = request.form.get("selected_party_id", "").strip()
    if raw_sel_party:
        try:
            selected_party_id = int(raw_sel_party)
        except ValueError:
            selected_party_id = None

    db = get_db()
    parties = _load_shop_parties(db, g.shop_id)
    party_names = [p["name"] for p in parties]

    try:
        raw_ai_json = call_gemini_audio_extract(audio_bytes, mime_type, party_names)
        preview = validate_and_enrich_voice_payload(
            raw_ai_json,
            shop_parties=parties,
            selected_party_id=selected_party_id,
            lang=lang,
            allow_cash_without_party=True,
        )
    except VoiceServiceError as exc:
        return jsonify({"error": exc.message, "code": exc.code}), exc.status_code
    finally:
        del audio_bytes

    _attach_open_entries(db, g.shop_id, preview)
    return jsonify(preview)


@voice_bp.post("/confirm")
@login_required
@shop_open_required
@csrf_protected
def confirm_voice_entries():
    """
    Save user-confirmed preview items atomically.
    Supports Cash entries without a party (party_id = NULL) and Udhar entries.
    Uses confirm_token idempotency so double-tapping Confirm never duplicates records.
    """
    data = request.get_json(silent=True) or {}
    confirm_token = str(data.get("confirm_token", "")).strip()
    if len(confirm_token) < 8:
        return jsonify({"error": "Invalid confirmation token.", "code": "invalid_token"}), 400

    items = data.get("items")
    if not isinstance(items, list) or not items:
        return jsonify({"error": "No entries to save.", "code": "empty_items"}), 400

    lang = str(data.get("lang") or g.user.get("preferred_lang") or "en").lower()
    default_title = "Rozmarra Entry" if lang == "ur" else "General Item"

    db = get_db()

    existing_conf = db.execute(
        "SELECT response_json FROM voice_confirmations WHERE shop_id = ? AND confirm_token = ?",
        (g.shop_id, confirm_token),
    ).fetchone()
    if existing_conf:
        payload = json.loads(existing_conf["response_json"])
        payload["idempotent_replay"] = True
        return jsonify(payload), 200

    now = karachi_now_iso()
    saved_entries: list[dict] = []
    saved_payments: list[dict] = []

    db.execute("BEGIN IMMEDIATE")
    try:
        existing_conf_tx = db.execute(
            "SELECT response_json FROM voice_confirmations WHERE shop_id = ? AND confirm_token = ?",
            (g.shop_id, confirm_token),
        ).fetchone()
        if existing_conf_tx:
            db.rollback()
            payload = json.loads(existing_conf_tx["response_json"])
            payload["idempotent_replay"] = True
            return jsonify(payload), 200

        for idx, raw in enumerate(items, start=1):
            if not isinstance(raw, dict):
                raise VoiceServiceError("invalid_item", f"Entry #{idx} is invalid.", 400)

            entry_type = str(raw.get("entry_type") or "new_entry").strip().lower()
            raw_mode = str(raw.get("mode") or "Udhar").strip().capitalize()
            mode = raw_mode if raw_mode in ("Cash", "Udhar") else "Udhar"

            direction = str(raw.get("direction") or "").strip().upper()
            try:
                amount_paisa = parse_pk_amount_to_paisa(raw.get("amount"))
            except ValueError as exc:
                raise VoiceServiceError("invalid_amount", f"Entry #{idx}: {exc}", 400) from exc

            try:
                entry_date = validate_date_str(raw.get("entry_date"))
            except ValueError as exc:
                raise VoiceServiceError("invalid_date", f"Entry #{idx}: {exc}", 400) from exc

            if entry_type == "payment":
                entry_id_raw = raw.get("target_entry_id")
                if not entry_id_raw:
                    raise VoiceServiceError(
                        "target_entry_required",
                        f"Entry #{idx}: Please select which bill this payment is for.",
                        400,
                    )
                entry_row = db.execute(
                    """
                    SELECT
                        e.id, e.amount_paisa,
                        COALESCE((
                            SELECT SUM(p.amount_paisa) FROM payments p
                            WHERE p.entry_id = e.id AND p.shop_id = e.shop_id AND p.is_deleted = 0
                        ), 0) AS paid_paisa
                    FROM entries e
                    WHERE e.id = ? AND e.shop_id = ? AND e.is_deleted = 0
                    """,
                    (int(entry_id_raw), g.shop_id),
                ).fetchone()
                if not entry_row:
                    raise VoiceServiceError("not_found", f"Entry #{idx}: Target entry not found.", 404)

                remaining = entry_row["amount_paisa"] - entry_row["paid_paisa"]
                if amount_paisa > remaining:
                    raise VoiceServiceError(
                        "overpayment_blocked",
                        f"Entry #{idx}: Payment exceeds remaining balance.",
                        400,
                    )

                note = str(raw.get("description") or raw.get("title") or "Voice payment").strip()
                p_cur = db.execute(
                    """
                    INSERT INTO payments (
                        shop_id, entry_id, amount_paisa, payment_date, note,
                        is_deleted, created_by, created_at
                    ) VALUES (?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (g.shop_id, entry_row["id"], amount_paisa, entry_date, note, g.user_id, now),
                )
                pay_id = p_cur.lastrowid
                db.execute("UPDATE entries SET updated_at = ? WHERE id = ? AND shop_id = ?", (now, entry_row["id"], g.shop_id))
                write_audit_log(
                    db,
                    shop_id=g.shop_id,
                    user_id=g.user_id,
                    actor_type="shop_user",
                    entity_type="entry",
                    entity_id=entry_row["id"],
                    action="payment_add",
                    after_data={"payment_id": pay_id, "amount_paisa": amount_paisa, "via": "voice"},
                )
                saved_payments.append({"id": pay_id, "entry_id": entry_row["id"], "amount_paisa": amount_paisa})
                continue

            if not direction and mode == "Cash":
                direction = "LENA"
            if direction not in ("LENA", "DENA"):
                raise VoiceServiceError(
                    "direction_required",
                    f"Entry #{idx}: Please choose Lena or Dena.",
                    400,
                )

            party_id_raw = raw.get("party_id")
            party_name_raw = str(raw.get("party_name") or "").strip()
            party_id: int | None = None
            party_name: str | None = None

            if party_id_raw not in (None, "", 0, "0"):
                party_row = db.execute(
                    "SELECT id, name FROM parties WHERE id = ? AND shop_id = ? AND is_deleted = 0",
                    (int(party_id_raw), g.shop_id),
                ).fetchone()
                if not party_row:
                    raise VoiceServiceError("party_not_found", f"Entry #{idx}: Selected party not found.", 404)
                party_id = party_row["id"]
                party_name = party_row["name"]
            elif party_name_raw:
                if len(party_name_raw) < 2:
                    raise VoiceServiceError(
                        "party_required",
                        f"Entry #{idx}: Party name must be at least 2 characters.",
                        400,
                    )
                existing_party = db.execute(
                    "SELECT id, name FROM parties WHERE shop_id = ? AND lower(name) = lower(?) AND is_deleted = 0",
                    (g.shop_id, party_name_raw),
                ).fetchone()
                if existing_party:
                    party_id = existing_party["id"]
                    party_name = existing_party["name"]
                else:
                    p_cur = db.execute(
                        """
                        INSERT INTO parties (shop_id, name, phone, notes, is_deleted, created_at, updated_at)
                        VALUES (?, ?, '', 'Added via smart entry', 0, ?, ?)
                        """,
                        (g.shop_id, party_name_raw, now, now),
                    )
                    party_id = p_cur.lastrowid
                    party_name = party_name_raw
                    write_audit_log(
                        db,
                        shop_id=g.shop_id,
                        user_id=g.user_id,
                        actor_type="shop_user",
                        entity_type="party",
                        entity_id=party_id,
                        action="create",
                        after_data={"name": party_name, "via": "voice"},
                    )
            elif mode != "Cash":
                raise VoiceServiceError(
                    "party_required",
                    f"Entry #{idx}: Please select or enter a party name for Udhar.",
                    400,
                )

            title = str(raw.get("title") or "").strip() or default_title
            quantity_text = str(raw.get("quantity_text") or "").strip()
            description = str(raw.get("description") or "").strip()

            next_serial = db.execute(
                "SELECT COALESCE(MAX(serial_no), 0) + 1 AS next_sn FROM entries WHERE shop_id = ?",
                (g.shop_id,),
            ).fetchone()["next_sn"]

            e_cur = db.execute(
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
            entry_id = e_cur.lastrowid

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
                    "amount_paisa": amount_paisa,
                    "direction": direction,
                    "mode": mode,
                    "entry_date": entry_date,
                    "via": "voice",
                },
            )
            saved_entries.append(
                {
                    "id": entry_id,
                    "serial_no": next_serial,
                    "party_id": party_id,
                    "party_name": party_name,
                    "title": title,
                    "quantity_text": quantity_text,
                    "amount_paisa": amount_paisa,
                    "direction": direction,
                    "mode": mode,
                }
            )

        response_payload = {
            "saved": True,
            "entries_count": len(saved_entries),
            "payments_count": len(saved_payments),
            "entries": saved_entries,
            "payments": saved_payments,
        }
        db.execute(
            """
            INSERT INTO voice_confirmations (shop_id, confirm_token, response_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (g.shop_id, confirm_token, json.dumps(response_payload), now),
        )
        db.commit()
    except VoiceServiceError as exc:
        db.rollback()
        return jsonify({"error": exc.message, "code": exc.code}), exc.status_code
    except sqlite3.IntegrityError:
        db.rollback()
        existing_retry = db.execute(
            "SELECT response_json FROM voice_confirmations WHERE shop_id = ? AND confirm_token = ?",
            (g.shop_id, confirm_token),
        ).fetchone()
        if existing_retry:
            payload = json.loads(existing_retry["response_json"])
            payload["idempotent_replay"] = True
            return jsonify(payload), 200
        raise
    except Exception:
        db.rollback()
        raise

    return jsonify(response_payload), 201


def _build_readout_script(db, shop_id: int, scope: str, target_id: int | None, lang: str) -> str:
    """Calculate exact totals from SQLite and build spoken readout script (server-only math)."""
    today = karachi_today_str()

    if scope == "summary":
        row = db.execute(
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
                COALESCE(SUM(CASE WHEN e.entry_date = ? THEN 1 ELSE 0 END), 0) AS today_count
            FROM entries e
            LEFT JOIN active_payments ap ON ap.entry_id = e.id
            WHERE e.shop_id = ? AND e.is_deleted = 0
            """,
            (shop_id, today, shop_id),
        ).fetchone()
        lena_str = format_pkr_from_paisa(row["total_lena_paisa"])
        dena_str = format_pkr_from_paisa(row["total_dena_paisa"])
        cnt = row["today_count"]
        if lang == "ur":
            return f"آپ کا کھاتہ خلاصہ: کل لینا ہے {lena_str}۔ کل دینا ہے {dena_str}۔ آج کے اندراجات کی تعداد {cnt} ہے۔"
        return f"Khata summary: Total Lena Hai is {lena_str}. Total Dena Hai is {dena_str}. Today's entries count is {cnt}."

    if scope == "party":
        if not target_id:
            raise VoiceServiceError("party_required", "Please select a party first.", 400)
        row = db.execute(
            """
            WITH active_payments AS (
                SELECT entry_id, COALESCE(SUM(amount_paisa), 0) AS paid_paisa
                FROM payments
                WHERE shop_id = ? AND is_deleted = 0
                GROUP BY entry_id
            ),
            bal AS (
                SELECT e.direction, (e.amount_paisa - COALESCE(ap.paid_paisa, 0)) AS balance_paisa
                FROM entries e
                LEFT JOIN active_payments ap ON ap.entry_id = e.id
                WHERE e.shop_id = ? AND e.party_id = ? AND e.is_deleted = 0
            )
            SELECT
                p.name,
                COALESCE((SELECT SUM(balance_paisa) FROM bal WHERE direction = 'LENA'), 0) AS lena_paisa,
                COALESCE((SELECT SUM(balance_paisa) FROM bal WHERE direction = 'DENA'), 0) AS dena_paisa
            FROM parties p
            WHERE p.id = ? AND p.shop_id = ? AND p.is_deleted = 0
            """,
            (shop_id, shop_id, target_id, target_id, shop_id),
        ).fetchone()
        if not row:
            raise VoiceServiceError("not_found", "Party not found.", 404)
        lena_str = format_pkr_from_paisa(row["lena_paisa"])
        dena_str = format_pkr_from_paisa(row["dena_paisa"])
        if lang == "ur":
            return f"{row['name']} کا کھاتہ: لینا بقایا {lena_str}، اور دینا بقایا {dena_str} ہے۔"
        return f"Ledger for {row['name']}: Receivable Lena balance is {lena_str}, and Payable Dena balance is {dena_str}."

    if scope == "entry":
        if not target_id:
            raise VoiceServiceError("not_found", "Entry not found.", 404)
        row = db.execute(
            """
            SELECT
                e.serial_no, p.name AS party_name, e.title, e.amount_paisa, e.direction, e.mode,
                COALESCE((
                    SELECT SUM(pay.amount_paisa) FROM payments pay
                    WHERE pay.entry_id = e.id AND pay.shop_id = e.shop_id AND pay.is_deleted = 0
                ), 0) AS paid_paisa
            FROM entries e
            LEFT JOIN parties p ON p.id = e.party_id AND p.shop_id = e.shop_id
            WHERE e.id = ? AND e.shop_id = ? AND e.is_deleted = 0
            """,
            (target_id, shop_id),
        ).fetchone()
        if not row:
            raise VoiceServiceError("not_found", "Entry not found.", 404)
        bal = row["amount_paisa"] - row["paid_paisa"]
        status = calculate_entry_status(row["amount_paisa"], row["paid_paisa"], row["direction"], row["mode"])
        total_str = format_pkr_from_paisa(row["amount_paisa"])
        bal_str = format_pkr_from_paisa(bal)
        party_label = row["party_name"] or ("نقد کھاتہ" if lang == "ur" else "Cash Sale")
        if lang == "ur":
            dir_ur = "لینا ہے" if row["direction"] == "LENA" else "دینا ہے"
            return (
                f"سیریل نمبر {row['serial_no']}، {party_label}، {row['title']}۔ "
                f"کل رقم {total_str} {dir_ur}، بقایا {bal_str}، حالت {status}۔"
            )
        dir_en = "Lena Hai" if row["direction"] == "LENA" else "Dena Hai"
        return (
            f"Entry number {row['serial_no']} for {party_label}, {row['title']}. "
            f"Total amount {total_str} {dir_en}, remaining balance {bal_str}, status {status}."
        )

    raise VoiceServiceError("invalid_scope", "Invalid readout scope.", 400)


@voice_bp.post("/readout")
@login_required
@shop_open_required
@rate_limited("voice", "VOICE_RATE_LIMIT", "VOICE_RATE_WINDOW")
@csrf_protected
def voice_readout():
    """
    Calculate totals on the server and use Gemini TTS to read them aloud.
    On Gemini failure/missing key/quota, falls back cleanly returning the exact text.
    """
    data = request.get_json(silent=True) or {}
    scope = str(data.get("scope") or "summary").strip().lower()
    lang = str(data.get("lang") or g.user.get("preferred_lang") or "en").strip().lower()
    if lang not in ("en", "ur"):
        lang = "en"

    target_id = None
    if data.get("target_id") not in (None, "", 0):
        try:
            target_id = int(data["target_id"])
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid target_id.", "code": "invalid_target"}), 400

    db = get_db()
    try:
        script_text = _build_readout_script(db, g.shop_id, scope, target_id, lang)
    except VoiceServiceError as exc:
        return jsonify({"error": exc.message, "code": exc.code}), exc.status_code

    try:
        audio_bytes, mime_type = generate_tts_audio(script_text)
        return jsonify(
            {
                "source": "gemini",
                "mime_type": mime_type,
                "audio_base64": base64.b64encode(audio_bytes).decode("ascii"),
                "text": script_text,
            }
        )
    except VoiceServiceError as exc:
        return jsonify(
            {
                "source": "fallback",
                "fallback_reason": exc.code,
                "message": exc.message,
                "text": script_text,
            }
        )
