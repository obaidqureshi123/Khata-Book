-- Khata Book Database Schema (SQLite)
-- All money values are stored as whole paisa integers (1 PKR = 100 paisa).
-- All timestamps use Asia/Karachi (+05:00).

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS shops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_name TEXT NOT NULL,
    owner_name TEXT NOT NULL,
    city TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id INTEGER NOT NULL REFERENCES shops(id) ON DELETE CASCADE,
    username TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'owner' CHECK (role IN ('owner', 'staff')),
    preferred_lang TEXT NOT NULL DEFAULT 'en' CHECK (preferred_lang IN ('en', 'ur')),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_users_shop ON users(shop_id);

CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id INTEGER NOT NULL UNIQUE REFERENCES shops(id) ON DELETE CASCADE,
    plan_name TEXT NOT NULL DEFAULT 'Monthly Basic',
    monthly_fee_paisa INTEGER NOT NULL DEFAULT 0 CHECK (monthly_fee_paisa >= 0),
    payment_status TEXT NOT NULL DEFAULT 'Paid' CHECK (payment_status IN ('Paid', 'Unpaid')),
    shop_status TEXT NOT NULL DEFAULT 'Open' CHECK (shop_status IN ('Open', 'Closed')),
    last_payment_at TEXT,
    due_date TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS parties (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id INTEGER NOT NULL REFERENCES shops(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_parties_shop_active ON parties(shop_id, is_deleted, name);
CREATE UNIQUE INDEX IF NOT EXISTS idx_parties_shop_name_unique
    ON parties(shop_id, lower(name)) WHERE is_deleted = 0;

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

CREATE INDEX IF NOT EXISTS idx_entries_shop_date ON entries(shop_id, is_deleted, entry_date DESC, serial_no DESC);
CREATE INDEX IF NOT EXISTS idx_entries_shop_party ON entries(shop_id, is_deleted, party_id);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id INTEGER NOT NULL REFERENCES shops(id) ON DELETE CASCADE,
    entry_id INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0),
    payment_date TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0, 1)),
    deleted_at TEXT,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_payments_entry ON payments(shop_id, entry_id, is_deleted);
CREATE INDEX IF NOT EXISTS idx_payments_date ON payments(shop_id, payment_date, is_deleted);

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

CREATE INDEX IF NOT EXISTS idx_products_shop ON products(shop_id, is_deleted, stock_qty);

CREATE TABLE IF NOT EXISTS shop_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id INTEGER NOT NULL REFERENCES shops(id) ON DELETE CASCADE,
    sender_type TEXT NOT NULL CHECK (sender_type IN ('shop', 'admin')),
    message TEXT NOT NULL,
    is_read_by_admin INTEGER NOT NULL DEFAULT 0 CHECK (is_read_by_admin IN (0, 1)),
    is_read_by_shop INTEGER NOT NULL DEFAULT 0 CHECK (is_read_by_shop IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_shop ON shop_messages(shop_id, id DESC);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id INTEGER REFERENCES shops(id) ON DELETE CASCADE,
    user_id INTEGER REFERENCES users(id),
    actor_type TEXT NOT NULL DEFAULT 'shop_user' CHECK (actor_type IN ('shop_user', 'supreme_admin')),
    entity_type TEXT NOT NULL,
    entity_id INTEGER,
    action TEXT NOT NULL,
    before_json TEXT,
    after_json TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_log(shop_id, entity_type, entity_id, id DESC);
