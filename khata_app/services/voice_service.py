import base64
import difflib
import io
import json
import re
import uuid
import wave

from flask import current_app

from khata_app.utils import parse_pk_amount_to_paisa


class VoiceServiceError(Exception):
    """Structured error raised by voice processing with safe error codes."""

    def __init__(self, code: str, message: str, status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


ALLOWED_AUDIO_MIME_TYPES = {
    "audio/wav": "audio/wav",
    "audio/x-wav": "audio/wav",
    "audio/wave": "audio/wav",
    "audio/webm": "audio/webm",
    "audio/ogg": "audio/ogg",
    "audio/mp3": "audio/mp3",
    "audio/mpeg": "audio/mp3",
    "audio/aac": "audio/aac",
    "audio/flac": "audio/flac",
    "audio/mp4": "audio/mp4",
    "audio/m4a": "audio/mp4",
}

_NUMBER_WORDS_MAP = {
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
}

_UNIT_WORDS = {
    "kg", "kilo", "kilos", "gram", "grams", "g", "bag", "bags", "bori",
    "ton", "tons", "pcs", "pc", "piece", "pieces", "dozen", "liter", "litre",
    "liters", "litres", "pack", "packs", "packet", "packets", "box", "boxes",
    "foot", "feet", "meter", "meters", "bundle", "bundles",
}

_NOISE_PHRASES = (
    "add karlo", "add krlo", "add kar lo", "add kr lo", "add karo", "add kro",
    "jama karlo", "jama krlo", "jama kar lo", "jama kr lo", "jama karo", "jama kro",
    "likh lo", "likhlo", "entry kar lo", "entry krlo", "dal do", "daal do",
)


def normalize_audio_mime_type(raw_mime: str | None) -> str:
    """Strip codec parameters (e.g. ';codecs=opus') and normalize audio MIME type."""
    base = str(raw_mime or "").split(";")[0].strip().lower()
    if base not in ALLOWED_AUDIO_MIME_TYPES:
        raise VoiceServiceError(
            "unsupported_audio_format",
            "Unsupported audio format. Please record again or use manual entry.",
            400,
        )
    return ALLOWED_AUDIO_MIME_TYPES[base]


def _get_genai_client(*, api_version: str | None = None):
    """Instantiate official google-genai Client on the server only."""
    api_key = str(current_app.config.get("GEMINI_API_KEY", "")).strip()
    if not api_key:
        raise VoiceServiceError(
            "gemini_key_missing",
            "Voice AI is not configured on the server. Using smart offline parser.",
            503,
        )
    from google import genai

    if api_version:
        return genai.Client(api_key=api_key, http_options={"api_version": api_version})
    return genai.Client(api_key=api_key)


def _strip_json_fences(raw_text: str) -> str:
    cleaned = str(raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _classify_gemini_error(exc: Exception) -> VoiceServiceError:
    msg = str(exc).lower()
    if "429" in msg or "quota" in msg or "resource_exhausted" in msg or "rate limit" in msg:
        return VoiceServiceError(
            "gemini_quota_exceeded",
            "Voice AI daily limit reached. Using manual/fallback entry.",
            503,
        )
    if "api_key" in msg or "api key" in msg or "401" in msg or "403" in msg or "permission" in msg or "invalid argument" in msg:
        return VoiceServiceError(
            "gemini_invalid_key",
            "Voice AI key is invalid or unavailable. Using manual/fallback entry.",
            503,
        )
    return VoiceServiceError(
        "gemini_unavailable",
        "Voice AI is temporarily unavailable. Using manual/fallback entry.",
        503,
    )


def _smart_prompt(party_names: list[str]) -> str:
    parties_hint = ", ".join(party_names[:60]) if party_names else "(none yet)"
    return f"""
You are a Pakistani Khata (ledger) assistant for shopkeepers and traders.
Extract every distinct item/transaction into STRICT JSON matching this schema:
{{
  "transcript": "brief clean text of the input",
  "entries": [
    {{
      "party_name": string or null,
      "title": string or null,
      "quantity_text": string,
      "description": string,
      "amount_text": string or null,
      "direction": "LENA" or "DENA" or null,
      "mode": "Cash" or "Udhar",
      "entry_type": "new_entry" or "payment"
    }}
  ]
}}

CRITICAL SMART RULES:
1. One item per object in "entries". Split multi-item utterances into separate entries.
2. Example: "6 six eggs kamran bhai 650" -> party_name="Kamran Bhai", title="Eggs", quantity_text="6", amount_text="650", direction="LENA", mode="Cash".
3. Missing party (e.g. "300 add krlo" or "300 jama krlo"): set party_name=null (NEVER invent a fake name), direction="LENA", mode="Cash", amount_text="300".
4. Party + amount without udhar (e.g. "Amjad bhai ky 700"): set party_name="Amjad bhai", amount_text="700", direction="LENA", mode="Cash".
5. Explicit udhar (e.g. "Amjad bhai ky 700 udhar"): set party_name="Amjad bhai", amount_text="700", direction="LENA", mode="Udhar".
6. If "dene hain" / "dena" / "payable": direction="DENA", mode="Udhar".
7. If bare amount like "70 rupay" without action words like "add krlo" or "jama": direction=null.
8. Keep Pakistani amount phrases exact in amount_text (e.g. "2 lakh", "dedh lakh", "dhai hazar", "sawa lakh", "paune 2 lakh", "650").
9. Known parties in this shop: {parties_hint}
"""


def call_gemini_audio_extract(audio_bytes: bytes, mime_type: str, party_names: list[str]) -> dict:
    """Send in-memory audio bytes to Gemini and return raw parsed JSON dict."""
    client = _get_genai_client()
    from google.genai import types

    model_name = current_app.config.get("GEMINI_AUDIO_MODEL", "gemini-3.5-flash")
    try:
        response = client.models.generate_content(
            model=model_name,
            contents=[
                _smart_prompt(party_names),
                types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
            ],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1,
            ),
        )
    except VoiceServiceError:
        raise
    except Exception as exc:
        raise _classify_gemini_error(exc) from exc

    raw_text = getattr(response, "text", "") or ""
    cleaned = _strip_json_fences(raw_text)
    if not cleaned:
        raise VoiceServiceError("empty_speech", "Could not hear any entry in the recording.", 400)

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise VoiceServiceError(
            "voice_parse_failed",
            "Could not understand the spoken entry clearly. Please try again or enter manually.",
            422,
        ) from exc

    if not isinstance(parsed, dict):
        raise VoiceServiceError("voice_parse_failed", "Invalid voice response format.", 422)
    return parsed


def call_gemini_text_extract(text: str, party_names: list[str]) -> dict:
    """Send text (from Web Speech API or manual quick bar) to Gemini for structured extraction."""
    client = _get_genai_client()
    from google.genai import types

    model_name = current_app.config.get("GEMINI_AUDIO_MODEL", "gemini-3.5-flash")
    try:
        response = client.models.generate_content(
            model=model_name,
            contents=[_smart_prompt(party_names), f"Input text: {text}"],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1,
            ),
        )
    except VoiceServiceError:
        raise
    except Exception as exc:
        raise _classify_gemini_error(exc) from exc

    raw_text = getattr(response, "text", "") or ""
    cleaned = _strip_json_fences(raw_text)
    if not cleaned:
        raise VoiceServiceError("empty_speech", "Could not parse input text.", 400)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise VoiceServiceError("voice_parse_failed", "Invalid AI response.", 422) from exc
    if not isinstance(parsed, dict):
        raise VoiceServiceError("voice_parse_failed", "Invalid AI response.", 422)
    return parsed


def _extract_amount_phrase(chunk: str) -> tuple[str | None, str]:
    """
    Find the primary monetary expression (usually at the end, or with Pakistani units)
    and return (amount_text, remaining_text).
    """
    # Look for Pakistani unit phrases first (e.g. "dedh lakh", "2 lakh", "50 hazar")
    unit_pat = re.compile(
        r"\b(?:(?:sawa|paune|pone|sadhe|saadhe)\s+)?(?:dedh|derh|dhai|ek|do|teen|char|panch|paanch|\d+(?:[.,]\d+)?)\s*"
        r"(?:crore|crores|karor|lakh|lakhs|lac|lacs|hazar|hazaar|thousand|sau|so|k)\b"
        r"(?:\s+\d+\s*(?:hazar|hazaar|sau))?",
        re.IGNORECASE,
    )
    matches = list(unit_pat.finditer(chunk))
    if matches:
        m = matches[-1]
        amount_text = m.group(0).strip()
        rem = (chunk[: m.start()] + " " + chunk[m.end() :]).strip()
        return amount_text, rem

    # Otherwise extract trailing number (or "70 rupay")
    num_pat = re.compile(r"(?:rs\.?\s*)?(\d[\d,]*(?:\.\d{1,2})?)\s*(?:rupay|rupees|rupaye|rs\.?|pkr|/-)?", re.IGNORECASE)
    num_matches = list(num_pat.finditer(chunk))
    if num_matches:
        # Prefer the last numeric token when there's a leading quantity like "6 eggs kamran bhai 650"
        m = num_matches[-1]
        amount_text = m.group(0).strip()
        rem = (chunk[: m.start()] + " " + chunk[m.end() :]).strip()
        return amount_text, rem

    return None, chunk


def _extract_quantity_and_title(text: str) -> tuple[str, str]:
    """Extract leading quantity (e.g. '6 six eggs' -> ('6', 'Eggs'), '100 kilo atta' -> ('100 kilo', 'Atta'))."""
    tokens = [t for t in re.split(r"\s+", text.strip()) if t]
    if not tokens:
        return "", ""

    qty_parts: list[str] = []
    idx = 0

    # Handle leading digit or number word, and collapse spoken duplicate like "6 six"
    first_low = tokens[0].lower()
    if re.match(r"^\d+(?:\.\d+)?$", first_low) or first_low in _NUMBER_WORDS_MAP:
        num_val = _NUMBER_WORDS_MAP.get(first_low, tokens[0])
        qty_parts.append(num_val)
        idx = 1
        if idx < len(tokens):
            sec_low = tokens[idx].lower()
            if _NUMBER_WORDS_MAP.get(sec_low) == num_val or sec_low == first_low:
                idx += 1

        if idx < len(tokens) and tokens[idx].lower() in _UNIT_WORDS:
            qty_parts.append(tokens[idx].lower())
            idx += 1

    qty_text = " ".join(qty_parts).strip()
    rest_title = " ".join(tokens[idx:]).strip()
    return qty_text, rest_title.title() if rest_title else ""


def deterministic_parse_khata_text(raw_text: str, lang: str = "en") -> dict:
    """
    Deterministic rule-based / regex fallback parser for Pakistani Khata entries.
    Handles multi-item splitting, missing party Cash defaults, Udhar flags,
    quantity + item + party extraction, and Pakistani amount phrases.
    """
    text = str(raw_text or "").strip()
    if not text:
        raise VoiceServiceError("empty_speech", "Please speak or type an entry first.", 400)

    segments = [seg.strip() for seg in re.split(r"\s*(?:,|\n|;|\baur\b|\band\b)\s*", text, flags=re.IGNORECASE) if seg.strip()]
    if not segments:
        segments = [text]

    # Check overall sentence-level direction clues to carry across "aur" clauses when segment lacks verbs
    lower_full = text.lower()
    global_has_dena = bool(re.search(r"\b(dene|dena|payable)\b", lower_full))

    parsed_entries: list[dict] = []
    for seg in segments:
        low_seg = seg.lower()
        has_udhar = bool(re.search(r"\b(udhar|udhaar|credit|baki|baqi)\b", low_seg))
        has_lena = bool(re.search(r"\b(lene|lena|receivable|wasool)\b", low_seg))
        has_cash_verb = bool(
            re.search(r"\b(add\s*krlo|add\s*karlo|add\s*karo|add\s*kro|jama\s*krlo|jama\s*karlo|jama|cash|naqad)\b", low_seg)
        )
        has_dena = bool(re.search(r"\b(dene|dena|payable)\b", low_seg)) or (
            global_has_dena and len(segments) > 1 and not has_cash_verb and not has_lena and not has_udhar
        )
        is_payment = bool(re.search(r"\b(wasooli|wusooli|payment\s+mili|ada\s+kiye|paid\s+bill)\b", low_seg))

        amount_text, remainder = _extract_amount_phrase(seg)

        # Clean noise & keywords from remainder
        cleaned_rem = remainder
        for phrase in _NOISE_PHRASES:
            cleaned_rem = re.sub(re.escape(phrase), " ", cleaned_rem, flags=re.IGNORECASE)
        cleaned_rem = re.sub(
            r"\b(udhar|udhaar|cash|naqad|dene|dena|lene|lena|hain|hai|hy|ha|ky|ke|ka|ki|ko|se|krlo|karlo|karo|kro|jama|add|rupay|rupees|rs\.?|pkr)\b",
            " ",
            cleaned_rem,
            flags=re.IGNORECASE,
        )
        cleaned_rem = re.sub(r"\s+", " ", cleaned_rem).strip(" -.,:")

        # Decide mode and direction
        if has_dena:
            direction = "DENA"
            mode = "Udhar" if not has_cash_verb else "Cash"
        elif has_udhar:
            direction = "LENA"
            mode = "Udhar"
        elif has_lena:
            direction = "LENA"
            mode = "Cash" if has_cash_verb else "Udhar"
        else:
            # Smart default: Cash LENA when party+amount or cash verb; null direction only if bare number without party/verb
            if cleaned_rem or has_cash_verb:
                direction = "LENA"
                mode = "Cash"
            else:
                direction = None
                mode = "Udhar"

        # Separate party_name vs quantity+title in cleaned_rem
        party_name: str | None = None
        title: str | None = None
        quantity_text = ""

        if cleaned_rem:
            # Check if phrase uses possessive "ky/ke/ka" in original segment before removal
            poss_match = re.match(r"^(.*?)\s+\b(?:ky|ke|ka|ki)\b\s*(.*)$", remainder, flags=re.IGNORECASE)
            if poss_match:
                cand_party = re.sub(
                    r"\b(udhar|udhaar|dene|dena|lene|lena|hain|hai|rupay|rs)\b", "", poss_match.group(1), flags=re.IGNORECASE
                ).strip(" -.,:")
                cand_item = re.sub(
                    r"\b(udhar|udhaar|dene|dena|lene|lena|hain|hai|rupay|rs)\b", "", poss_match.group(2), flags=re.IGNORECASE
                ).strip(" -.,:")
                party_name = cand_party.title() if cand_party else None
                quantity_text, title = _extract_quantity_and_title(cand_item)
            else:
                # Pattern like "6 six eggs kamran bhai" -> leading qty+item, trailing 1-2 words party (if honorific or >2 tokens)
                tokens = [t for t in cleaned_rem.split(" ") if t]
                honorifics = {"bhai", "sahib", "sahab", "sb", "traders", "store", "steel", "contractor", "builder", "ji", "uncle"}
                if len(tokens) >= 2 and tokens[-1].lower() in honorifics:
                    # Last 2 tokens are party (e.g. "kamran bhai")
                    party_tokens = tokens[-2:]
                    item_tokens = tokens[:-2]
                    party_name = " ".join(party_tokens).title()
                    quantity_text, title = _extract_quantity_and_title(" ".join(item_tokens))
                elif re.match(r"^\d+$", tokens[0]) or tokens[0].lower() in _NUMBER_WORDS_MAP:
                    # Starts with quantity -> if 2 tokens left after qty, treat as item unless honorific
                    quantity_text, title = _extract_quantity_and_title(cleaned_rem)
                else:
                    # Treat as party name (e.g. "Amjad bhai" or "Saleem")
                    party_name = cleaned_rem.title()

        parsed_entries.append(
            {
                "party_name": party_name,
                "title": title,
                "quantity_text": quantity_text,
                "description": "",
                "amount_text": amount_text,
                "direction": direction,
                "mode": mode,
                "entry_type": "payment" if is_payment else "new_entry",
            }
        )

    return {"transcript": text, "entries": parsed_entries}


def match_party_for_shop(spoken_name: str | None, shop_parties: list[dict]) -> dict:
    """
    Match spoken party_name strictly against the current shop's parties.
    Detects exact matches, single strong fuzzy matches, and ambiguous multi-matches.
    """
    name = str(spoken_name or "").strip()
    if not name:
        return {"party_name": None, "matched_party": None, "similar_parties": []}

    lowered = name.lower()

    for p in shop_parties:
        if p["name"].strip().lower() == lowered:
            return {"party_name": p["name"], "matched_party": p, "similar_parties": []}

    candidates: list[tuple[float, dict]] = []
    spoken_tokens = {tok for tok in re.split(r"\s+", lowered) if len(tok) >= 2}
    for p in shop_parties:
        p_lower = p["name"].strip().lower()
        p_tokens = {tok for tok in re.split(r"\s+", p_lower) if len(tok) >= 2}
        ratio = difflib.SequenceMatcher(None, lowered, p_lower).ratio()
        if lowered in p_lower or p_lower in lowered or (spoken_tokens & p_tokens) or ratio >= 0.68:
            score = max(ratio, 0.85 if (lowered in p_lower or (spoken_tokens & p_tokens)) else ratio)
            candidates.append((score, p))

    candidates.sort(key=lambda pair: pair[0], reverse=True)

    if len(candidates) == 1:
        matched = candidates[0][1]
        return {"party_name": matched["name"], "matched_party": matched, "similar_parties": []}

    if len(candidates) >= 2:
        return {
            "party_name": name,
            "matched_party": None,
            "similar_parties": [
                {"id": c[1]["id"], "name": c[1]["name"], "phone": c[1].get("phone", "")}
                for c in candidates[:5]
            ],
        }

    return {"party_name": name, "matched_party": None, "similar_parties": []}


def validate_and_enrich_voice_payload(
    raw_payload: dict,
    *,
    shop_parties: list[dict],
    selected_party_id: int | None = None,
    lang: str = "en",
    allow_cash_without_party: bool = False,
) -> dict:
    """
    Validate parsed JSON strictly on the server, parse Pakistani amounts to whole paisa,
    resolve party ambiguity, and apply smart defaults without writing to DB.
    """
    if not isinstance(raw_payload, dict):
        raise VoiceServiceError("voice_parse_failed", "Invalid voice data.", 422)

    raw_entries = raw_payload.get("entries")
    if not isinstance(raw_entries, list) or len(raw_entries) == 0:
        raise VoiceServiceError(
            "empty_speech",
            "No ledger entry was heard. Please speak clearly and try again.",
            400,
        )

    selected_party = None
    if selected_party_id:
        for p in shop_parties:
            if p["id"] == selected_party_id:
                selected_party = p
                break

    default_title = "Rozmarra Entry" if lang == "ur" else "General Item"
    validated_items: list[dict] = []

    for raw_item in raw_entries[:10]:
        if not isinstance(raw_item, dict):
            continue

        needs_clarification: list[str] = []

        raw_amount = raw_item.get("amount_text")
        if raw_amount is None:
            raw_amount = raw_item.get("amount")
        amount_paisa: int | None = None
        amount_error: str | None = None
        if raw_amount is not None and str(raw_amount).strip() != "":
            try:
                amount_paisa = parse_pk_amount_to_paisa(raw_amount)
            except ValueError as exc:
                amount_error = str(exc)
                needs_clarification.append("amount")
        else:
            needs_clarification.append("amount")

        raw_mode = str(raw_item.get("mode") or "").strip().capitalize()
        mode = raw_mode if raw_mode in ("Cash", "Udhar") else "Udhar"

        raw_dir = str(raw_item.get("direction") or "").strip().upper()
        direction = raw_dir if raw_dir in ("LENA", "DENA") else None
        if direction is None:
            needs_clarification.append("direction")

        spoken_party = str(raw_item.get("party_name") or "").strip()
        matched_party = None
        similar_parties: list[dict] = []
        resolved_party_name: str | None = None

        if spoken_party:
            match_info = match_party_for_shop(spoken_party, shop_parties)
            resolved_party_name = match_info["party_name"]
            matched_party = match_info["matched_party"]
            similar_parties = match_info["similar_parties"]
            if similar_parties:
                needs_clarification.append("ambiguous_party")
        elif selected_party:
            matched_party = selected_party
            resolved_party_name = selected_party["name"]
        else:
            if not (allow_cash_without_party and mode == "Cash"):
                needs_clarification.append("party")

        raw_type = str(raw_item.get("entry_type") or "new_entry").strip().lower()
        entry_type = "payment" if raw_type == "payment" else "new_entry"

        raw_title = str(raw_item.get("title") or "").strip()
        title = raw_title if raw_title else default_title
        quantity_text = str(raw_item.get("quantity_text") or "").strip()
        description = str(raw_item.get("description") or "").strip()

        status = "Cash" if mode == "Cash" else "Udhar"

        validated_items.append(
            {
                "party_id": matched_party["id"] if matched_party else None,
                "party_name": resolved_party_name,
                "similar_parties": similar_parties,
                "title": title,
                "quantity_text": quantity_text,
                "description": description,
                "amount_text": str(raw_amount).strip() if raw_amount is not None else "",
                "amount_paisa": amount_paisa,
                "amount_error": amount_error,
                "direction": direction,
                "mode": mode,
                "status": status,
                "entry_type": entry_type,
                "needs_clarification": needs_clarification,
            }
        )

    if not validated_items:
        raise VoiceServiceError("empty_speech", "Could not extract any valid entry.", 400)

    return {
        "confirm_token": uuid.uuid4().hex,
        "transcript": str(raw_payload.get("transcript") or "").strip(),
        "items": validated_items,
    }


def _pcm_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 24000, channels: int = 1, sampwidth: int = 2) -> bytes:
    """Wrap raw linear PCM bytes (audio/L16) in a standard RIFF WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def generate_tts_audio(text: str) -> tuple[bytes, str]:
    """
    Generate speech audio from server-prepared text using the Gemini TTS model.
    Returns (audio_bytes, mime_type) ready for browser playback.
    """
    client = _get_genai_client(api_version="v1beta")
    from google.genai import types

    tts_model = current_app.config.get("GEMINI_TTS_MODEL", "gemini-3.8-flash-tts")
    try:
        response = client.models.generate_content(
            model=tts_model,
            contents=text,
            config=types.GenerateContentConfig(
                response_modalities=["AUDIO"],
                speech_config=types.SpeechConfig(
                    voice_config=types.VoiceConfig(
                        prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Kore")
                    )
                ),
            ),
        )
        part = response.candidates[0].content.parts[0]
        inline = getattr(part, "inline_data", None)
        if not inline or not getattr(inline, "data", None):
            raise VoiceServiceError("tts_empty", "No audio generated.", 503)

        raw_data = inline.data
        if isinstance(raw_data, str):
            audio_bytes = base64.b64decode(raw_data)
        else:
            audio_bytes = bytes(raw_data)

        mime_type = str(getattr(inline, "mime_type", "") or "").lower()
        if not audio_bytes.startswith(b"RIFF") and ("l16" in mime_type or "pcm" in mime_type or mime_type == ""):
            audio_bytes = _pcm_to_wav_bytes(audio_bytes, sample_rate=24000, channels=1, sampwidth=2)
            mime_type = "audio/wav"
        elif audio_bytes.startswith(b"RIFF"):
            mime_type = "audio/wav"

        return audio_bytes, mime_type or "audio/wav"
    except VoiceServiceError:
        raise
    except Exception as exc:
        raise _classify_gemini_error(exc) from exc
