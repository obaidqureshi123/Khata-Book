import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from khata_app.config import KARACHI_TZ

# Map Urdu/Arabic-Indic digits to ASCII digits
_DIGIT_TRANS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")

_MULTIPLIERS: dict[str, Decimal] = {
    "crore": Decimal("10000000"),
    "crores": Decimal("10000000"),
    "karor": Decimal("10000000"),
    "karore": Decimal("10000000"),
    "کروڑ": Decimal("10000000"),
    "lakh": Decimal("100000"),
    "lakhs": Decimal("100000"),
    "lac": Decimal("100000"),
    "lacs": Decimal("100000"),
    "لاکھ": Decimal("100000"),
    "hazar": Decimal("1000"),
    "hazaar": Decimal("1000"),
    "thousand": Decimal("1000"),
    "ہزار": Decimal("1000"),
    "k": Decimal("1000"),
    "sau": Decimal("100"),
    "so": Decimal("100"),
    "hundred": Decimal("100"),
    "سو": Decimal("100"),
}

_WORD_NUMBERS: dict[str, Decimal] = {
    "ek": Decimal("1"),
    "aik": Decimal("1"),
    "ایک": Decimal("1"),
    "do": Decimal("2"),
    "دو": Decimal("2"),
    "teen": Decimal("3"),
    "تین": Decimal("3"),
    "char": Decimal("4"),
    "chaar": Decimal("4"),
    "چار": Decimal("4"),
    "panch": Decimal("5"),
    "paanch": Decimal("5"),
    "پانچ": Decimal("5"),
    "che": Decimal("6"),
    "chay": Decimal("6"),
    "چھ": Decimal("6"),
    "saat": Decimal("7"),
    "سات": Decimal("7"),
    "aath": Decimal("8"),
    "آٹھ": Decimal("8"),
    "nau": Decimal("9"),
    "نو": Decimal("9"),
    "das": Decimal("10"),
    "دس": Decimal("10"),
    "dedh": Decimal("1.5"),
    "derh": Decimal("1.5"),
    "ڈیڑھ": Decimal("1.5"),
    "dhai": Decimal("2.5"),
    "adhaai": Decimal("2.5"),
    "ڈھائی": Decimal("2.5"),
    "aadha": Decimal("0.5"),
    "adha": Decimal("0.5"),
    "آدھا": Decimal("0.5"),
}

_FRACTION_PREFIXES: dict[str, Decimal] = {
    "sawa": Decimal("0.25"),
    "سوا": Decimal("0.25"),
    "paune": Decimal("-0.25"),
    "pone": Decimal("-0.25"),
    "پونے": Decimal("-0.25"),
    "sadhe": Decimal("0.5"),
    "saadhe": Decimal("0.5"),
    "sarhe": Decimal("0.5"),
    "ساڑھے": Decimal("0.5"),
}

_CURRENCY_NOISE = {
    "rs",
    "rs.",
    "pkr",
    "rupay",
    "rupee",
    "rupees",
    "rupaye",
    "rupia",
    "روپے",
    "روپیہ",
    "ka",
    "ke",
    "ki",
    "only",
    "/-",
}


def karachi_now() -> datetime:
    """Return current timezone-aware datetime in Asia/Karachi."""
    return datetime.now(KARACHI_TZ)


def karachi_now_iso() -> str:
    """Return current ISO-8601 timestamp string in Asia/Karachi."""
    return karachi_now().isoformat(timespec="seconds")


def karachi_today_str() -> str:
    """Return today's date (YYYY-MM-DD) in Asia/Karachi."""
    return karachi_now().strftime("%Y-%m-%d")


def validate_date_str(value: str | None) -> str:
    """Validate YYYY-MM-DD date string or default to today's Asia/Karachi date."""
    if value is None or str(value).strip() == "":
        return karachi_today_str()
    cleaned = str(value).strip()
    try:
        datetime.strptime(cleaned, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("Invalid date format. Expected YYYY-MM-DD.") from exc
    return cleaned


def parse_pk_amount_to_paisa(raw_value, *, allow_zero: bool = False) -> int:
    """
    Parse a PKR amount into whole paisa integers without using floats.

    Supports plain numbers ("50000", "50,000.50", "70 rupay") as well as
    Pakistani units ("2 lakh", "1.5 crore", "50 hazar", "2 lakh 50 hazar").
    """
    if raw_value is None or isinstance(raw_value, bool):
        raise ValueError("Amount is required.")

    if isinstance(raw_value, int):
        if raw_value < 0 or (raw_value == 0 and not allow_zero):
            raise ValueError("Amount must be greater than zero.")
        return raw_value * 100

    text = str(raw_value).translate(_DIGIT_TRANS).strip().lower()
    if not text:
        raise ValueError("Amount is required.")

    # Remove commas inside numbers and strip currency noise like "/-"
    text = text.replace(",", "").replace("/-", " ")
    # Separate attached letters and numbers like "2lakh", "50k", "rs70"
    text = re.sub(r"(\d+(?:\.\d+)?)\s*([a-z\u0600-\u06ff]+)", r"\1 \2", text)
    text = re.sub(r"([a-z\u0600-\u06ff]+)\s*(\d+(?:\.\d+)?)", r"\1 \2", text)

    tokens = [tok for tok in re.split(r"\s+", text) if tok]
    filtered: list[str] = []
    for tok in tokens:
        stripped = tok.strip(".,:;!?()[]{}")
        if not stripped or stripped in _CURRENCY_NOISE:
            continue
        filtered.append(stripped)

    if not filtered:
        raise ValueError("Please enter a valid positive amount.")

    total_pkr = Decimal("0")
    pending_number: Decimal | None = None
    i = 0

    def _parse_single_number(token: str) -> Decimal | None:
        if token in _WORD_NUMBERS:
            return _WORD_NUMBERS[token]
        try:
            n = Decimal(token)
        except InvalidOperation:
            return None
        if not n.is_finite():
            return None
        return n

    while i < len(filtered):
        tok = filtered[i]
        if tok in _FRACTION_PREFIXES:
            offset = _FRACTION_PREFIXES[tok]
            next_num = _parse_single_number(filtered[i + 1]) if i + 1 < len(filtered) else None
            if next_num is not None:
                val = next_num + offset
                i += 2
            else:
                # Standalone "sawa lakh" (1.25), "paune lakh" (0.75), "sadhe lakh" (1.5)
                val = Decimal("1") + offset
                i += 1
            if val <= 0:
                raise ValueError("Amount must be greater than zero.")
            if pending_number is not None:
                total_pkr += pending_number
            pending_number = val
            continue

        if tok in _MULTIPLIERS:
            if pending_number is None:
                raise ValueError("Please provide a number before unit (e.g. '2 lakh').")
            total_pkr += pending_number * _MULTIPLIERS[tok]
            pending_number = None
            i += 1
            continue

        num = _parse_single_number(tok)
        if num is None:
            raise ValueError("Could not understand the amount entered.")
        if num < 0 or (num == 0 and not allow_zero):
            raise ValueError("Amount must be greater than zero.")
        if pending_number is not None:
            total_pkr += pending_number
        pending_number = num
        i += 1

    if pending_number is not None:
        total_pkr += pending_number

    if total_pkr < 0 or (total_pkr == 0 and not allow_zero):
        raise ValueError("Amount must be greater than zero.")

    paisa_decimal = total_pkr * Decimal("100")
    if paisa_decimal != paisa_decimal.to_integral_value():
        raise ValueError("Amount cannot have fractions smaller than 1 paisa.")

    return int(paisa_decimal)


def format_pkr_from_paisa(paisa: int) -> str:
    """Format whole paisa integer into readable PKR string without float rounding."""
    neg = paisa < 0
    abs_p = abs(int(paisa))
    rs = abs_p // 100
    rem = abs_p % 100
    prefix = "-Rs " if neg else "Rs "
    if rem == 0:
        return f"{prefix}{rs:,}"
    return f"{prefix}{rs:,}.{rem:02d}"


def calculate_entry_status(amount_paisa: int, paid_paisa: int, direction: str, mode: str = "Udhar") -> str:
    """Calculate entry settlement status from whole paisa totals."""
    if mode == "Cash" and paid_paisa >= amount_paisa:
        return "Cash"
    if paid_paisa <= 0:
        return "Udhar"
    if paid_paisa < amount_paisa:
        return "Partial"
    return "Received" if direction == "LENA" else "Paid"


def write_audit_log(
    db,
    *,
    shop_id: int | None,
    user_id: int | None,
    actor_type: str,
    entity_type: str,
    entity_id: int | None,
    action: str,
    before_data: dict | None = None,
    after_data: dict | None = None,
) -> None:
    """Insert an immutable audit trail entry."""
    db.execute(
        """
        INSERT INTO audit_log (
            shop_id, user_id, actor_type, entity_type, entity_id,
            action, before_json, after_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            shop_id,
            user_id,
            actor_type,
            entity_type,
            entity_id,
            action,
            json.dumps(before_data, ensure_ascii=False) if before_data is not None else None,
            json.dumps(after_data, ensure_ascii=False) if after_data is not None else None,
            karachi_now_iso(),
        ),
    )
