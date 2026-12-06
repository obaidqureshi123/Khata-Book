import os
import sqlite3
from datetime import datetime, timedelta

from khata_app.config import KARACHI_TZ


def _connect_raw(db_path: str) -> sqlite3.Connection:
    parent = os.path.dirname(os.path.abspath(db_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(db_path, detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def _table_columns(conn: sqlite3.Connection, table_name: str) -> dict[str, sqlite3.Row]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {r["name"]: r for r in rows}


def backup_database(db_path: str, backup_dir: str | None = None) -> str | None:
    """Create a safe online SQLite backup before applying migrations."""
    if not os.path.exists(db_path) or os.path.getsize(db_path) == 0:
        return None

    target_dir = backup_dir or os.path.join(os.path.dirname(os.path.abspath(db_path)), "backups")
    os.makedirs(target_dir, exist_ok=True)
    stamp = datetime.now(KARACHI_TZ).strftime("%Y%m%d_%H%M%S")
    backup_path = os.path.join(target_dir, f"khata_backup_{stamp}.db")

    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(backup_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return backup_path


def _migration_002_phase2(conn: sqlite3.Connection) -> None:
    """Add admin_accounts table (hash-only), subscription status index, and backfill subscriptions."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS admin_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_subscriptions_status
            ON subscriptions(shop_status, payment_status);
        """
    )
    now_iso = datetime.now(KARACHI_TZ).isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT OR IGNORE INTO subscriptions (
            shop_id, plan_name, monthly_fee_paisa, payment_status, shop_status, last_payment_at, updated_at
        )
        SELECT id, 'Monthly Basic', 0, 'Paid', 'Open', ?, ?
        FROM shops
        WHERE id NOT IN (SELECT shop_id FROM subscriptions)
        """,
        (now_iso, now_iso),
    )


def _migration_003_phase3_voice_idempotency(conn: sqlite3.Connection) -> None:
    """Add idempotency table for voice confirmation double-tap protection."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS voice_confirmations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shop_id INTEGER NOT NULL REFERENCES shops(id) ON DELETE CASCADE,
            confirm_token TEXT NOT NULL,
            response_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(shop_id, confirm_token)
        );
        """
    )


def _migration_004_redesign_stock_messages_and_entries(conn: sqlite3.Connection) -> None:
    """
    Non-destructive migration:
    - Ensure subscriptions.due_date exists.
    - Ensure entries allows NULL party_id and has mode + quantity_text columns.
    - Ensure products and shop_messages tables exist.
    """
    sub_cols = _table_columns(conn, "subscriptions")
    if "due_date" not in sub_cols:
        conn.execute("ALTER TABLE subscriptions ADD COLUMN due_date TEXT")
    default_due = (datetime.now(KARACHI_TZ) + timedelta(days=30)).strftime("%Y-%m-%d")
    conn.execute("UPDATE subscriptions SET due_date = ? WHERE due_date IS NULL OR due_date = ''", (default_due,))

    entry_cols = _table_columns(conn, "entries")
    if not entry_cols:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shop_id INTEGER NOT NULL REFERENCES shops(id) ON DELETE CASCADE,
                serial_no INTEGER NOT NULL CHECK (serial_no > 0),
                party_id INTEGER REFERENCES parties(id),
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                quantity_text TEXT NOT NULL DEFAULT '',
                amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0),
                direction TEXT NOT NULL CHECK (direction IN ('LENA', 'DENA')),
                mode TEXT NOT NULL DEFAULT 'Udhar' CHECK (mode IN ('Cash', 'Udhar')),
                entry_date TEXT NOT NULL,
                is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0, 1)),
                deleted_at TEXT,
                deleted_by INTEGER REFERENCES users(id),
                created_by INTEGER REFERENCES users(id),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(shop_id, serial_no)
            );
            """
        )
    else:
        needs_rebuild = (
            "party_id" in entry_cols and entry_cols["party_id"]["notnull"] == 1
        ) or ("mode" not in entry_cols) or ("quantity_text" not in entry_cols)

        if needs_rebuild:
            has_qty = "quantity_text" in entry_cols
            has_mode = "mode" in entry_cols
            qty_expr = "COALESCE(quantity_text, '')" if has_qty else "''"
            mode_expr = "COALESCE(mode, 'Udhar')" if has_mode else "'Udhar'"

            conn.execute("PRAGMA foreign_keys = OFF;")
            conn.executescript(
                f"""
                CREATE TABLE entries_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    shop_id INTEGER NOT NULL REFERENCES shops(id) ON DELETE CASCADE,
                    serial_no INTEGER NOT NULL CHECK (serial_no > 0),
                    party_id INTEGER REFERENCES parties(id),
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    quantity_text TEXT NOT NULL DEFAULT '',
                    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0),
                    direction TEXT NOT NULL CHECK (direction IN ('LENA', 'DENA')),
                    mode TEXT NOT NULL DEFAULT 'Udhar' CHECK (mode IN ('Cash', 'Udhar')),
                    entry_date TEXT NOT NULL,
                    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0, 1)),
                    deleted_at TEXT,
                    deleted_by INTEGER REFERENCES users(id),
                    created_by INTEGER REFERENCES users(id),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(shop_id, serial_no)
                );

                INSERT INTO entries_new (
                    id, shop_id, serial_no, party_id, title, description, quantity_text,
                    amount_paisa, direction, mode, entry_date, is_deleted, deleted_at,
                    deleted_by, created_by, created_at, updated_at
                )
                SELECT
                    id, shop_id, serial_no, party_id, title, description, {qty_expr},
                    amount_paisa, direction, {mode_expr}, entry_date, is_deleted, deleted_at,
                    deleted_by, created_by, created_at, updated_at
                FROM entries;

                DROP TABLE entries;
                ALTER TABLE entries_new RENAME TO entries;

                CREATE INDEX IF NOT EXISTS idx_entries_shop_date
                    ON entries(shop_id, is_deleted, entry_date DESC, serial_no DESC);
                CREATE INDEX IF NOT EXISTS idx_entries_shop_party
                    ON entries(shop_id, is_deleted, party_id);
                """
            )
            conn.execute("PRAGMA foreign_keys = ON;")

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shop_id INTEGER NOT NULL REFERENCES shops(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            unit TEXT NOT NULL DEFAULT 'pcs',
            stock_qty REAL NOT NULL DEFAULT 0 CHECK (stock_qty >= 0),
            low_stock_threshold REAL NOT NULL DEFAULT 10 CHECK (low_stock_threshold >= 0),
            unit_price_paisa INTEGER NOT NULL DEFAULT 0 CHECK (unit_price_paisa >= 0),
            is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0, 1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_products_shop
            ON products(shop_id, is_deleted, stock_qty);

        CREATE TABLE IF NOT EXISTS shop_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shop_id INTEGER NOT NULL REFERENCES shops(id) ON DELETE CASCADE,
            sender_type TEXT NOT NULL CHECK (sender_type IN ('shop', 'admin')),
            message TEXT NOT NULL,
            is_read_by_admin INTEGER NOT NULL DEFAULT 0 CHECK (is_read_by_admin IN (0, 1)),
            is_read_by_shop INTEGER NOT NULL DEFAULT 0 CHECK (is_read_by_shop IN (0, 1)),
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_messages_shop
            ON shop_messages(shop_id, id DESC);
        """
    )


MIGRATIONS = [
    ("002_phase2_admin_and_subscriptions", _migration_002_phase2),
    ("003_phase3_voice_idempotency", _migration_003_phase3_voice_idempotency),
    ("004_redesign_stock_messages_and_entries", _migration_004_redesign_stock_messages_and_entries),
]


def run_migrations(db_path: str, auto_backup: bool = True) -> dict:
    """Apply pending schema migrations safely without losing existing data."""
    schema_path = os.path.join(os.path.dirname(__file__), "schema.sql")
    with open(schema_path, "r", encoding="utf-8") as f:
        schema_sql = f.read()

    existed_before = os.path.exists(db_path) and os.path.getsize(db_path) > 0
    conn = _connect_raw(db_path)
    applied_now: list[str] = []
    backup_file: str | None = None

    try:
        # Only run baseline schema.sql when database is brand new or missing core tables
        existing_tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "shops" not in existing_tables:
            conn.executescript(schema_sql)

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            )
            """
        )
        already = {
            row["version"]
            for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
        }
        pending = [(ver, fn) for ver, fn in MIGRATIONS if ver not in already]

        if pending and existed_before and auto_backup:
            conn.commit()
            conn.close()
            backup_file = backup_database(db_path)
            conn = _connect_raw(db_path)

        now_iso = datetime.now(KARACHI_TZ).isoformat(timespec="seconds")
        for version, fn in pending:
            fn(conn)
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, now_iso),
            )
            applied_now.append(version)

        conn.commit()
    finally:
        conn.close()

    return {"backup_file": backup_file, "applied": applied_now}


if __name__ == "__main__":
    from khata_app.config import Config

    result = run_migrations(Config.DATABASE_PATH, auto_backup=True)
    print("Migration complete:", result)
