import os
from datetime import timedelta
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

KARACHI_TZ = ZoneInfo("Asia/Karachi")


class Config:
    """Central Flask configuration loaded from environment variables."""

    BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    DATA_DIR = os.path.join(BASE_DIR, "data")
    DATABASE_PATH = os.environ.get("KHATA_DB_PATH", "").strip() or os.path.join(
        DATA_DIR, "khata_book.db"
    )

    SECRET_KEY = os.environ.get("SECRET_KEY") or "dev-only-insecure-key-change-in-env"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("FORCE_HTTPS", "0") == "1"
    PERMANENT_SESSION_LIFETIME = timedelta(days=7)
    TRUST_PROXY = os.environ.get("TRUST_PROXY", "0") == "1"

    # Rate limits (requests per window seconds)
    LOGIN_RATE_LIMIT = int(os.environ.get("LOGIN_RATE_LIMIT", "10"))
    LOGIN_RATE_WINDOW = int(os.environ.get("LOGIN_RATE_WINDOW", "60"))
    REGISTER_RATE_LIMIT = int(os.environ.get("REGISTER_RATE_LIMIT", "5"))
    REGISTER_RATE_WINDOW = int(os.environ.get("REGISTER_RATE_WINDOW", "60"))
    VOICE_RATE_LIMIT = int(os.environ.get("VOICE_RATE_LIMIT", "20"))
    VOICE_RATE_WINDOW = int(os.environ.get("VOICE_RATE_WINDOW", "60"))

    # Supreme admin credentials (hashed into DB on startup)
    SUPREME_ADMIN_USER = os.environ.get("SUPREME_ADMIN_USER", "")
    SUPREME_ADMIN_PASS = os.environ.get("SUPREME_ADMIN_PASS", "")

    # Gemini Voice (Phase 3 - server-side only)
    GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
    GEMINI_AUDIO_MODEL = os.environ.get("GEMINI_AUDIO_MODEL", "").strip() or "gemini-3.5-flash"
    GEMINI_TTS_MODEL = os.environ.get("GEMINI_TTS_MODEL", "").strip() or "gemini-3.8-flash-tts"
    MAX_VOICE_AUDIO_BYTES = int(os.environ.get("MAX_VOICE_AUDIO_BYTES", str(10 * 1024 * 1024)))

    # Backups (Phase 4)
    BACKUP_DIR = os.environ.get("BACKUP_DIR", "").strip() or os.path.join(DATA_DIR, "backups")
    OFFSERVER_BACKUP_DIR = os.environ.get("OFFSERVER_BACKUP_DIR", "").strip()
    BACKUP_RETENTION_COUNT = int(os.environ.get("BACKUP_RETENTION_COUNT", "30"))
    ENABLE_DAILY_BACKUP_SCHEDULER = os.environ.get("ENABLE_DAILY_BACKUP_SCHEDULER", "1") == "1"

    # Public Android TWA Digital Asset Links config (not a secret)
    ANDROID_PACKAGE_NAME = os.environ.get("ANDROID_PACKAGE_NAME", "").strip()
    ANDROID_SHA256_FINGERPRINT = os.environ.get("ANDROID_SHA256_FINGERPRINT", "").strip()
