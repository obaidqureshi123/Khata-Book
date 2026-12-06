import argparse
import glob
import os
import shutil
import sqlite3
import threading
from datetime import datetime

from khata_app.config import KARACHI_TZ


def _verify_sqlite_integrity(path: str) -> None:
    conn = sqlite3.connect(path)
    try:
        res = conn.execute("PRAGMA integrity_check;").fetchone()
        if not res or res[0] != "ok":
            raise RuntimeError(f"SQLite integrity check failed for {path}: {res}")
    finally:
        conn.close()


def _prune_old_backups(directory: str, retention: int) -> list[str]:
    if retention <= 0 or not os.path.isdir(directory):
        return []
    files = sorted(glob.glob(os.path.join(directory, "khata_backup_*.db")))
    removed: list[str] = []
    if len(files) > retention:
        for old_path in files[: len(files) - retention]:
            os.remove(old_path)
            removed.append(old_path)
    return removed


def create_backup(
    db_path: str,
    backup_dir: str,
    *,
    offserver_dir: str | None = None,
    retention: int = 30,
) -> dict:
    """
    Create a crash-safe SQLite backup using sqlite3.Connection.backup(),
    verify integrity, optionally copy off-server, and keep the last `retention` copies.
    """
    if not os.path.exists(db_path):
        raise FileNotFoundError(f"Database not found: {db_path}")

    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now(KARACHI_TZ).strftime("%Y%m%d_%H%M%S_%f")
    filename = f"khata_backup_{stamp}.db"
    backup_path = os.path.join(backup_dir, filename)

    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(backup_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    _verify_sqlite_integrity(backup_path)
    pruned_local = _prune_old_backups(backup_dir, retention)

    offserver_path = None
    pruned_offserver: list[str] = []
    if offserver_dir:
        os.makedirs(offserver_dir, exist_ok=True)
        offserver_path = os.path.join(offserver_dir, filename)
        shutil.copy2(backup_path, offserver_path)
        _verify_sqlite_integrity(offserver_path)
        pruned_offserver = _prune_old_backups(offserver_dir, retention)

    return {
        "backup_path": backup_path,
        "offserver_path": offserver_path,
        "pruned_local": pruned_local,
        "pruned_offserver": pruned_offserver,
    }


def restore_backup(
    backup_file: str,
    target_db_path: str,
    *,
    safety_backup_dir: str | None = None,
) -> dict:
    """
    Verify backup file integrity and restore it safely into target_db_path.
    Saves a pre-restore safety snapshot of target_db_path if it already exists.
    """
    if not os.path.exists(backup_file):
        raise FileNotFoundError(f"Backup file not found: {backup_file}")

    _verify_sqlite_integrity(backup_file)

    safety_path = None
    if os.path.exists(target_db_path) and os.path.getsize(target_db_path) > 0:
        sdir = safety_backup_dir or os.path.join(os.path.dirname(os.path.abspath(target_db_path)), "backups")
        safety_res = create_backup(target_db_path, sdir, retention=30)
        safety_path = safety_res["backup_path"]

    os.makedirs(os.path.dirname(os.path.abspath(target_db_path)), exist_ok=True)
    for suffix in ("-wal", "-shm"):
        sidecar = target_db_path + suffix
        if os.path.exists(sidecar):
            os.remove(sidecar)

    src = sqlite3.connect(backup_file)
    dst = sqlite3.connect(target_db_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    _verify_sqlite_integrity(target_db_path)
    return {"restored_to": target_db_path, "safety_backup": safety_path}


def ensure_todays_backup(
    db_path: str,
    backup_dir: str,
    *,
    offserver_dir: str | None = None,
    retention: int = 30,
) -> dict | None:
    """Run a backup if no backup exists yet for today's Asia/Karachi date."""
    if not os.path.exists(db_path):
        return None
    today_prefix = f"khata_backup_{datetime.now(KARACHI_TZ).strftime('%Y%m%d')}_"
    if os.path.isdir(backup_dir):
        for fname in os.listdir(backup_dir):
            if fname.startswith(today_prefix) and fname.endswith(".db"):
                return None
    return create_backup(
        db_path,
        backup_dir,
        offserver_dir=offserver_dir or None,
        retention=retention,
    )


_scheduler_started = False
_scheduler_lock = threading.Lock()


def start_daily_backup_scheduler(app) -> None:
    """Start a single background daemon thread that creates a daily backup automatically."""
    global _scheduler_started
    if app.config.get("TESTING") or not app.config.get("ENABLE_DAILY_BACKUP_SCHEDULER", True):
        return

    with _scheduler_lock:
        if _scheduler_started:
            return
        _scheduler_started = True

    db_path = app.config["DATABASE_PATH"]
    backup_dir = app.config["BACKUP_DIR"]
    offserver_dir = app.config.get("OFFSERVER_BACKUP_DIR") or None
    retention = int(app.config.get("BACKUP_RETENTION_COUNT", 30))

    stop_event = threading.Event()

    def _loop():
        while not stop_event.is_set():
            try:
                ensure_todays_backup(
                    db_path,
                    backup_dir,
                    offserver_dir=offserver_dir,
                    retention=retention,
                )
            except Exception as exc:
                app.logger.warning("Daily backup check failed: %s", exc)
            stop_event.wait(3600)

    t = threading.Thread(target=_loop, name="khata-daily-backup", daemon=True)
    t.start()


def main() -> None:
    from khata_app.config import Config

    parser = argparse.ArgumentParser(description="Khata Book SQLite Backup & Restore Utility")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("backup", help="Create a verified backup now and prune older copies")
    p_restore = sub.add_parser("restore", help="Restore database from a backup .db file")
    p_restore.add_argument("backup_file", help="Path to the backup .db file")

    args = parser.parse_args()
    if args.cmd == "backup":
        res = create_backup(
            Config.DATABASE_PATH,
            Config.BACKUP_DIR,
            offserver_dir=Config.OFFSERVER_BACKUP_DIR or None,
            retention=Config.BACKUP_RETENTION_COUNT,
        )
        print("Backup created:", res)
    elif args.cmd == "restore":
        res = restore_backup(args.backup_file, Config.DATABASE_PATH, safety_backup_dir=Config.BACKUP_DIR)
        print("Restore completed:", res)


if __name__ == "__main__":
    main()
