import redis as redis_lib
import psycopg2
from psycopg2 import pool as pg_pool
from psycopg2.extras import execute_values
import os
import json
import time
import threading
import smtplib
from email.message import EmailMessage
from typing import List, Dict, Any

LOG_RETENTION_DAYS: int = int(os.environ.get("LOG_RETENTION_DAYS", "90"))
LOG_CLEANUP_INTERVAL_SECONDS: int = int(os.environ.get("LOG_CLEANUP_INTERVAL_SECONDS", str(6 * 60 * 60)))
BATCH_SIZE: int = int(os.environ.get("WORKER_BATCH_SIZE", "100"))

DEFAULT_THRESHOLD_NOTIFY: int = 3
DEFAULT_THRESHOLD_EMAIL: int = 5
DEFAULT_WINDOW_SECONDS: int = 60
DEFAULT_EMAIL_ENABLED: bool = True

REDIS_URL: str | None = os.environ.get("REDIS_URL")
if not REDIS_URL:
    raise RuntimeError(
        "REDIS_URL is not set. On Railway, add it as a reference variable "
        "(New Variable -> Add Reference -> Redis -> REDIS_URL) on this service."
    )

r = redis_lib.from_url(
    REDIS_URL,
    decode_responses=True,
    socket_keepalive=True,
    health_check_interval=10,
    socket_connect_timeout=5,
)

DATABASE_URL: str | None = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError(
        "DATABASE_URL is not set. On Railway, add it as a reference variable "
        "(New Variable -> Add Reference -> Postgres -> DATABASE_URL) on this service, "
        "not a typed value. For local dev, set DATABASE_URL in your .env / docker-compose."
    )

db_pool = pg_pool.SimpleConnectionPool(1, 10, dsn=DATABASE_URL, connect_timeout=5)

def get_conn():
    return db_pool.getconn()

def put_conn(conn):
    db_pool.putconn(conn)

def ensure_table_exists() -> None:
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS organizations (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    api_key TEXT UNIQUE NOT NULL
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id SERIAL PRIMARY KEY,
                    organization_id INTEGER REFERENCES organizations(id),
                    email TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS logs (
                    id SERIAL PRIMARY KEY,
                    organization_id INTEGER REFERENCES organizations(id),
                    service TEXT,
                    level TEXT,
                    message TEXT,
                    created_at TIMESTAMP DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS alert_settings (
                    organization_id INTEGER PRIMARY KEY REFERENCES organizations(id),
                    threshold_notify INTEGER NOT NULL DEFAULT 3,
                    threshold_email INTEGER NOT NULL DEFAULT 5,
                    window_seconds INTEGER NOT NULL DEFAULT 60,
                    email_enabled BOOLEAN NOT NULL DEFAULT TRUE
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS alerts (
                    id SERIAL PRIMARY KEY,
                    organization_id INTEGER REFERENCES organizations(id),
                    service TEXT,
                    level TEXT,
                    message TEXT,
                    emailed BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMP DEFAULT NOW()
                )
            """)
        conn.commit()
    finally:
        put_conn(conn)

def cleanup_old_logs() -> None:
    """Background loop: purge logs older than LOG_RETENTION_DAYS."""
    while True:
        try:
            conn = get_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM logs WHERE created_at < NOW() - (%s || ' days')::interval",
                        (LOG_RETENTION_DAYS,)
                    )
                    deleted = cur.rowcount
                conn.commit()
                if deleted:
                    print(f"Retention cleanup: removed {deleted} logs older than {LOG_RETENTION_DAYS} days")
            finally:
                put_conn(conn)
        except Exception as e:
            print(f"Retention cleanup error (continuing): {e}")
        time.sleep(LOG_CLEANUP_INTERVAL_SECONDS)

def send_alert_email(to_email: str, service: str, error_count: int, window_seconds: int) -> None:
    smtp_host = os.environ.get("SMTP_HOST")
    smtp_port = int(os.environ.get("SMTP_PORT", "587"))
    smtp_user = os.environ.get("SMTP_USER")
    smtp_password = os.environ.get("SMTP_PASSWORD")
    from_email = os.environ.get("ALERT_FROM_EMAIL", smtp_user)

    if not smtp_host or not smtp_user or not smtp_password:
        print(f"SMTP not configured, skipping alert email for {service}")
        return

    msg = EmailMessage()
    msg["Subject"] = f"Log Tunnel alert: {service} is erroring"
    msg["From"] = from_email
    msg["To"] = to_email
    msg.set_content(
        f"{service} logged {error_count} errors in the last {window_seconds} seconds.\n\n"
        f"Check your dashboard for details."
    )

    with smtplib.SMTP(smtp_host, smtp_port) as smtp:
        smtp.starttls()
        smtp.login(smtp_user, smtp_password)
        smtp.send_message(msg)

    print(f"Alert email sent to {to_email} for {service}")

def check_and_send_alert(organization_id: int, service: str) -> None:
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT threshold_notify, threshold_email, window_seconds, email_enabled FROM alert_settings WHERE organization_id = %s",
                (organization_id,)
            )
            settings_row = cur.fetchone()
            
            threshold_notify, threshold_email, window_seconds, email_enabled = settings_row if settings_row else (
                DEFAULT_THRESHOLD_NOTIFY, DEFAULT_THRESHOLD_EMAIL, DEFAULT_WINDOW_SECONDS, DEFAULT_EMAIL_ENABLED
            )

            cur.execute("""
                SELECT COUNT(*) FROM logs
                WHERE organization_id = %s AND service = %s AND level = 'error'
                  AND created_at > NOW() - (%s || ' seconds')::interval
            """, (organization_id, service, window_seconds))
            error_count = cur.fetchone()[0]

            if error_count < threshold_notify:
                return

            cur.execute("""
                SELECT EXISTS (
                    SELECT 1 FROM alerts
                    WHERE organization_id = %s AND service = %s
                      AND created_at > NOW() - (%s || ' seconds')::interval
                )
            """, (organization_id, service, window_seconds))
            if cur.fetchone()[0]:
                return

            should_email = email_enabled and error_count >= threshold_email
            message = f"{service} logged {error_count} errors in the last {window_seconds}s"

            cur.execute("""
                INSERT INTO alerts (organization_id, service, level, message, emailed)
                VALUES (%s, %s, 'error', %s, %s)
                RETURNING id, created_at
            """, (organization_id, service, message, should_email))
            alert_id, created_at = cur.fetchone()
            
            if should_email:
                cur.execute(
                    "SELECT email FROM users WHERE organization_id = %s ORDER BY id LIMIT 1",
                    (organization_id,)
                )
                user_row = cur.fetchone()
                
        conn.commit()

        r.publish("alert_events", json.dumps({
            "id": alert_id,
            "organization_id": organization_id,
            "service": service,
            "level": "error",
            "message": message,
            "emailed": should_email,
            "time": str(created_at)
        }))

        if should_email and user_row:
            send_alert_email(user_row[0], service, error_count, window_seconds)

    except Exception as e:
        print(f"Alert check error for {service} (continuing): {e}")
    finally:
        put_conn(conn)

def drain_queue(first_item: str) -> List[str]:
    batch = [first_item]
    pipe = r.pipeline()
    for _ in range(BATCH_SIZE - 1):
        pipe.rpop("log_queue")
    
    for raw in pipe.execute():
        if raw is None:
            break
        batch.append(raw)
    return batch

def process_batch(raw_logs: List[str]) -> None:
    logs = [json.loads(raw) for raw in raw_logs]

    conn = get_conn()
    try:
        with conn.cursor() as cur:
            rows = execute_values(
                cur,
                """
                INSERT INTO logs (organization_id, service, level, message)
                VALUES %s
                RETURNING id, created_at
                """,
                [(log["organization_id"], log["service"], log["level"], log["message"]) for log in logs],
                fetch=True
            )
        conn.commit()
    finally:
        put_conn(conn)

    for log, (new_id, created_at) in zip(logs, rows):
        r.publish("log_events", json.dumps({
            "id": new_id,
            "organization_id": log["organization_id"],
            "service": log["service"],
            "level": log["level"],
            "message": log["message"],
            "time": str(created_at),
            "client_token": log.get("client_token")
        }))
        print(f"Processed log from {log['service']}: {log['message']}")

        if log["level"] == "error":
            threading.Thread(
                target=check_and_send_alert,
                args=(log["organization_id"], log["service"]),
                daemon=True
            ).start()

def main() -> None:
    print("Worker started, connecting to database...")

    while True:
        try:
            ensure_table_exists()
            print("Database table verified. Waiting for logs...")
            break
        except Exception as e:
            print(f"Database not ready yet ({e}), retrying in 2s...")
            time.sleep(2)

    threading.Thread(target=cleanup_old_logs, daemon=True).start()
    print(f"Retention cleanup running every {LOG_CLEANUP_INTERVAL_SECONDS}s (keeping {LOG_RETENTION_DAYS} days of logs).")

    while True:
        try:
            result = r.brpop("log_queue", timeout=5)
            if result is None:
                continue

            _, raw_log = result
            batch = drain_queue(raw_log)
            process_batch(batch)

        except Exception as e:
            print(f"Worker error (continuing): {e}")
            time.sleep(2)

if __name__ == "__main__":
    main()