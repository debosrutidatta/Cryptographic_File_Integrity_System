import os
import sqlite3
import bcrypt
from datetime import datetime, timezone, timedelta

# Database file stored locally inside the backend directory
DB_PATH = os.path.join(os.path.dirname(__file__), "database.db")

def get_ist_time_str():
    """Returns current Indian Standard Time (IST) formatted as YYYY-MM-DD HH:MM:SS."""
    ist_offset = timezone(timedelta(hours=5, minutes=30))
    return datetime.now(ist_offset).strftime('%Y-%m-%d %H:%M:%S')

def get_db_connection():
    """
    Creates a SQLite connection with Write-Ahead Logging (WAL) mode,
    row factory enabled, and foreign key constraints strictly enforced.
    """
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    return conn

def init_db():
    """Initializes the SQLite database schema, creating all required tables."""
    conn = get_db_connection()
    cursor = conn.cursor()

    # 1. Users Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 2. Monitored Targets Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS monitored_targets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target_path TEXT UNIQUE NOT NULL,
            is_directory BOOLEAN NOT NULL,
            added_by INTEGER,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (added_by) REFERENCES users(id) ON DELETE CASCADE
        )
    """)

    # 3. File Baselines Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS file_baselines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target_id INTEGER NOT NULL,
            file_name TEXT NOT NULL,
            file_path TEXT UNIQUE NOT NULL,
            file_size INTEGER NOT NULL,
            sha256_hash TEXT NOT NULL,
            last_updated DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (target_id) REFERENCES monitored_targets(id) ON DELETE CASCADE
        )
    """)

    # 4. Scan History Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS scan_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scan_timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            triggered_by INTEGER,
            total_files INTEGER NOT NULL,
            FOREIGN KEY (triggered_by) REFERENCES users(id) ON DELETE SET NULL
        )
    """)

    # 5. Scan Results Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS scan_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scan_id INTEGER NOT NULL,
            file_path TEXT NOT NULL,
            old_path TEXT NULL,
            status TEXT NOT NULL,
            current_hash TEXT NULL,
            FOREIGN KEY (scan_id) REFERENCES scan_history(id) ON DELETE CASCADE
        )
    """)

    # 6. File Change History Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS file_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_path TEXT NOT NULL,
            old_path TEXT,
            original_hash TEXT,
            previous_hash TEXT,
            current_hash TEXT,
            change_type TEXT NOT NULL,
            verification_result TEXT,
            changed_by TEXT,
            changed_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            scan_id INTEGER,
            FOREIGN KEY (scan_id) REFERENCES scan_history(id) ON DELETE SET NULL
        )
    """)

    cursor.execute("PRAGMA table_info(file_history)")
    columns = [row["name"] for row in cursor.fetchall()]
    if "old_path" not in columns:
        cursor.execute("ALTER TABLE file_history ADD COLUMN old_path TEXT")

    # 7. Security Logs Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS security_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            details TEXT NOT NULL,
            ip_address TEXT NULL,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # --- PERFORMANCE INDEXES ---
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_baselines_target ON file_baselines(target_id);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_results_scan ON scan_results(scan_id);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_logs_timestamp ON security_logs(timestamp);")

    conn.commit()
    conn.close()


# --- AUTHENTICATION HELPERS ---

def admin_exists():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM users;")
    count = cursor.fetchone()[0]
    conn.close()
    return count > 0

def create_admin_user(username, password):
    conn = get_db_connection()
    cursor = conn.cursor()
    password_hash = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
    try:
        cursor.execute("INSERT INTO users (username, password_hash) VALUES (?, ?)", (username, password_hash))
        conn.commit()
        return True, "Admin user created successfully."
    except sqlite3.IntegrityError:
        return False, "Username already exists."
    finally:
        conn.close()

def verify_admin_credentials(username, password):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM users WHERE username = ?", (username,))
    user = cursor.fetchone()
    conn.close()

    if user and bcrypt.checkpw(password.encode('utf-8'), user['password_hash'].encode('utf-8')):
        return True, user['id']
    return False, None


# --- TARGET MANAGEMENT HELPERS ---

def add_monitored_target(target_path, is_directory, added_by):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("INSERT INTO monitored_targets (target_path, is_directory, added_by) VALUES (?, ?, ?)", (target_path, is_directory, added_by))
        conn.commit()
        target_id = cursor.lastrowid
        return True, target_id, "Target registered successfully."
    except sqlite3.IntegrityError:
        return False, None, "Target path already exists."
    finally:
        conn.close()

def get_all_monitored_targets():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM monitored_targets;")
    targets = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return targets

def delete_monitored_target(target_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM monitored_targets WHERE id = ?", (target_id,))
    conn.commit()
    rows_affected = cursor.rowcount
    conn.close()
    return rows_affected > 0


# --- BASELINE & SCAN PERSISTENCE HELPERS ---

def save_baselines_for_target(target_id, scan_dict):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        for file_path, file_hash in scan_dict.items():
            file_name = os.path.basename(file_path)
            try:
                file_size = os.path.getsize(file_path)
            except OSError:
                file_size = 0
            cursor.execute(
                """INSERT OR REPLACE INTO file_baselines (target_id, file_name, file_path, file_size, sha256_hash)
                   VALUES (?, ?, ?, ?, ?)""",
                (target_id, file_name, file_path, file_size, file_hash)
            )
        conn.commit()
        return True, "Baselines established successfully."
    except Exception as exc:
        conn.rollback()
        return False, str(exc)
    finally:
        conn.close()

def get_baseline_dict_for_target(target_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT file_path, sha256_hash FROM file_baselines WHERE target_id = ?", (target_id,))
    rows = cursor.fetchall()
    conn.close()
    return {row["file_path"]: row["sha256_hash"] for row in rows}

def get_all_baselines_dict():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT file_path, sha256_hash FROM file_baselines;")
    rows = cursor.fetchall()
    conn.close()
    return {row["file_path"]: row["sha256_hash"] for row in rows}

def record_scan_history(triggered_by, total_files):
    """Records a new scan history entry with explicit IST timestamp."""
    conn = get_db_connection()
    cursor = conn.cursor()
    ist_time = get_ist_time_str()
    cursor.execute("INSERT INTO scan_history (scan_timestamp, triggered_by, total_files) VALUES (?, ?, ?)", (ist_time, triggered_by, total_files))
    conn.commit()
    scan_id = cursor.lastrowid
    conn.close()
    return scan_id

def save_scan_results(scan_id, comparison_results):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        for status, items in comparison_results.items():
            for item in items:
                if status in ["Safe", "Modified", "Deleted", "New"]:
                    cursor.execute("INSERT INTO scan_results (scan_id, file_path, old_path, status) VALUES (?, ?, NULL, ?)", (scan_id, item, status))
                elif status == "Renamed_Moved":
                    cursor.execute("INSERT INTO scan_results (scan_id, file_path, old_path, status) VALUES (?, ?, ?, ?)", (scan_id, item["to"], item["from"], status))
                elif status == "Copied_Duplicate":
                    cursor.execute("INSERT INTO scan_results (scan_id, file_path, old_path, status) VALUES (?, ?, ?, ?)", (scan_id, item["new_copy"], item["original_source"], status))
        conn.commit()
        return True
    except Exception as exc:
        conn.rollback()
        return False
    finally:
        conn.close()


# --- REPORTING, LOGGING & ANALYTICS HELPERS ---

def get_scan_reports():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT sh.id, sh.scan_timestamp, sh.total_files, u.username as triggered_by_user
        FROM scan_history sh
        LEFT JOIN users u ON sh.triggered_by = u.id
        ORDER BY sh.scan_timestamp DESC;
    """)
    scans = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return scans

def get_scan_details_by_id(scan_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM scan_results WHERE scan_id = ?", (scan_id,))
    results = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return results

def log_security_event(event_type, details, ip_address=None):
    """Logs a security event with explicit IST timestamp."""
    conn = get_db_connection()
    cursor = conn.cursor()
    ist_time = get_ist_time_str()
    cursor.execute("INSERT INTO security_logs (event_type, details, ip_address, timestamp) VALUES (?, ?, ?, ?)", (event_type, details, ip_address, ist_time))
    conn.commit()
    conn.close()

def get_security_logs():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM security_logs ORDER BY timestamp DESC;")
    logs = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return logs

def get_latest_file_history(file_path):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM file_history WHERE file_path = ? ORDER BY id DESC LIMIT 1", (file_path,))
    record = cursor.fetchone()
    conn.close()
    return record

def save_file_history(file_path, original_hash, previous_hash, current_hash, change_type, verification_result, changed_by=None, scan_id=None, old_path=None, changed_at=None):
    conn = get_db_connection()
    cursor = conn.cursor()
    if changed_at:
        cursor.execute("""
            INSERT INTO file_history (file_path, old_path, original_hash, previous_hash, current_hash, change_type, verification_result, changed_by, scan_id, changed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (file_path, old_path, original_hash, previous_hash, current_hash, change_type, verification_result, changed_by, scan_id, changed_at))
    else:
        cursor.execute("""
            INSERT INTO file_history (file_path, old_path, original_hash, previous_hash, current_hash, change_type, verification_result, changed_by, scan_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (file_path, old_path, original_hash, previous_hash, current_hash, change_type, verification_result, changed_by, scan_id))
    conn.commit()
    conn.close()

def get_file_history():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT fch.*, sh.scan_timestamp, u.username as triggered_by_user
        FROM file_history fch
        LEFT JOIN scan_history sh ON fch.scan_id = sh.id
        LEFT JOIN users u ON sh.triggered_by = u.id
        ORDER BY fch.id DESC;
    """)
    logs = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return logs

def get_scan_timeline_trends():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT id, scan_timestamp FROM scan_history ORDER BY scan_timestamp ASC;")
    scans = cursor.fetchall()
    timeline_data = []
    statuses = ["Safe", "Modified", "Deleted", "New", "Renamed_Moved", "Copied_Duplicate"]
    for scan in scans:
        scan_id = scan["id"]
        timestamp = scan["scan_timestamp"]
        cursor.execute("SELECT status, COUNT(*) as count FROM scan_results WHERE scan_id = ? GROUP BY status;", (scan_id,))
        results = {row["status"]: row["count"] for row in cursor.fetchall()}
        entry = {"scan_id": scan_id, "timestamp": timestamp}
        for s in statuses:
            entry[s] = results.get(s, 0)
        timeline_data.append(entry)
    conn.close()
    return timeline_data

def get_latest_scan_distribution():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT id FROM scan_history ORDER BY scan_timestamp DESC LIMIT 1;")
    latest = cursor.fetchone()
    if not latest:
        conn.close()
        return {}
    scan_id = latest["id"]
    cursor.execute("SELECT status, COUNT(*) as count FROM scan_results WHERE scan_id = ? GROUP BY status;", (scan_id,))
    results = {row["status"]: row["count"] for row in cursor.fetchall()}
    conn.close()
    return results

def get_cumulative_scan_distribution():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT status, COUNT(*) as count FROM scan_results GROUP BY status;")
    results = {row["status"]: row["count"] for row in cursor.fetchall()}
    conn.close()
    return results

if __name__ == "__main__":
    init_db()
    print("SQLite Database initialized successfully.")