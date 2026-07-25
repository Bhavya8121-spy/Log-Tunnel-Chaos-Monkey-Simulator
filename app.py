import eventlet
eventlet.monkey_patch()

from psycogreen.eventlet import patch_psycopg
patch_psycopg()

from functools import wraps

from flask import Flask, request, g
from flask_cors import CORS
from flask_socketio import SocketIO
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash

import psycopg2
from psycopg2 import pool as pg_pool
import redis as redis_lib
import os
import json
import time
import secrets
import threading

# Defaults to "*" (allow any origin) because this build is meant to run as
# a public, no-login demo: there's no session cookie in play for the demo
# flow (see DEMO_API_KEY below), just a Bearer token, so a wildcard origin
# doesn't expose anything sensitive. Set CORS_ORIGINS to a comma-separated
# list to lock it down once you're not running an open demo anymore.
cors_origins_raw = os.environ.get("CORS_ORIGINS", "*")
cors_origins = cors_origins_raw if cors_origins_raw.strip() == "*" else cors_origins_raw.split(",")

# The API key for the shared "Public Demo" organization every anonymous
# visitor is bootstrapped into -- see ensure_demo_org() and GET /demo/key.
# It's deliberately a plain, human-readable string rather than a secret:
# anyone who "guesses" it just lands in the same public demo org everyone
# else is already in, so there's nothing to protect by obscuring it.
DEMO_API_KEY = os.environ.get("DEMO_API_KEY", "log-tunnel-public-demo")
DEMO_ORG_NAME = "Public Demo"

app = Flask(__name__)
CORS(app, supports_credentials=True, origins=cors_origins)
socketio = SocketIO(app, cors_allowed_origins=cors_origins, async_mode="eventlet")
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'dev-secret-change-in-production')
# Frontend and API are on different origins in production (different Railway
# subdomains), so the session cookie needs SameSite=None + Secure to be sent
# cross-site at all. Locally (plain http://localhost) Secure cookies won't be
# sent, so this is gated behind an env var you set only in production.
if os.environ.get("CROSS_SITE_COOKIES", "false").lower() == "true":
    app.config['SESSION_COOKIE_SAMESITE'] = 'None'
    app.config['SESSION_COOKIE_SECURE'] = True
login_manager = LoginManager(app)

# REDIS_URL is provided automatically by Railway's managed Redis add-on.
# Falls back to the local docker-compose "redis" service when unset.
REDIS_URL = os.environ.get("REDIS_URL")
if REDIS_URL:
    r = redis_lib.from_url(REDIS_URL, decode_responses=True, socket_keepalive=True, health_check_interval=10)
else:
    r = redis_lib.Redis(host="redis", port=6379, decode_responses=True, socket_keepalive=True, health_check_interval=10)

# DATABASE_URL is provided automatically by Railway's managed Postgres add-on.
# Falls back to the local docker-compose "db" service when unset.
DATABASE_URL = os.environ.get("DATABASE_URL")

if DATABASE_URL:
    db_pool = pg_pool.SimpleConnectionPool(1, 10, dsn=DATABASE_URL, connect_timeout=5)
else:
    db_pool = pg_pool.SimpleConnectionPool(
        1, 10,
        host="db",
        dbname="postgres",
        user="postgres",
        password=os.environ.get("DB_PASSWORD"),
        connect_timeout=5,
    )

def get_conn():
    return db_pool.getconn()

def put_conn(conn):
    db_pool.putconn(conn)

def init_db():
    """STEP 1.2 / 1.3: create every table this app depends on -- organizations,
    users, logs, alert_settings, alerts -- using IF NOT EXISTS so startup is
    safe to re-run against a database that already has some/all tables
    (fresh deploy, restart, or a second instance starting concurrently)."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS organizations (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                api_key TEXT UNIQUE NOT NULL
            )
        """)
        # Provision the shared public-demo org so anonymous visitors have
        # somewhere to land immediately -- no signup required. Re-running
        # this on every startup is safe/a no-op once the row exists.
        cur.execute(
            "INSERT INTO organizations (name, api_key) VALUES (%s, %s) ON CONFLICT (api_key) DO NOTHING",
            (DEMO_ORG_NAME, DEMO_API_KEY)
        )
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

class User(UserMixin):
    def __init__(self, id, email, organization_id):
        self.id = id
        self.email = email
        self.organization_id = organization_id

@login_manager.user_loader
def load_user(user_id):
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, email, organization_id FROM users WHERE id = %s", (user_id,))
        row = cur.fetchone()
    finally:
        put_conn(conn)
    if row:
        return User(row[0], row[1], row[2])
    return None

_api_key_cache = {}
_api_key_cache_lock = threading.Lock()

_visitor_count = 0
_visitor_count_lock = threading.Lock()

@socketio.on("connect")
def handle_socket_connect():
    global _visitor_count
    with _visitor_count_lock:
        _visitor_count += 1
        count = _visitor_count
    socketio.emit("visitor_count", {"count": count})

@socketio.on("disconnect")
def handle_socket_disconnect():
    global _visitor_count
    with _visitor_count_lock:
        _visitor_count = max(0, _visitor_count - 1)
        count = _visitor_count
    socketio.emit("visitor_count", {"count": count})

def require_api_key(view_func):
    """STEP 2.1: protects /logs (and other org-scoped routes) via an
    Authorization: Bearer <api_key> header.

    STEP 2.2: valid keys are cached in a thread-safe in-process dict after
    the first lookup, so a log POST does not pay for a blocking Postgres
    round trip on every single call. Without this, the ingestion path was
    slow and of unpredictable duration under load -- enough that the
    independent worker/Redis-pubsub path (which does no per-log auth check)
    would often finish and publish "new_log" before this request even got
    to emit "log_queued". That reordering made dots look like they only
    ever showed up after already being written to Postgres."""
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        api_key = request.headers.get("Authorization", "").replace("Bearer ", "")
        if not api_key:
            return {"error": "Missing API key"}, 401

        with _api_key_cache_lock:
            organization_id = _api_key_cache.get(api_key)

        if organization_id is None:
            conn = get_conn()
            try:
                cur = conn.cursor()
                cur.execute("SELECT id FROM organizations WHERE api_key = %s", (api_key,))
                org_row = cur.fetchone()
            finally:
                put_conn(conn)

            if not org_row:
                return {"error": "Invalid API key"}, 401

            organization_id = org_row[0]
            with _api_key_cache_lock:
                _api_key_cache[api_key] = organization_id

        g.organization_id = organization_id
        return view_func(*args, **kwargs)
    return wrapped

@app.route("/docs")
def docs():
    return app.send_static_file("docs.html")

@app.route("/demo/key")
def demo_key():
    """Public, unauthenticated: hands the frontend the shared 'Public Demo'
    organization's API key so the dashboard can start streaming immediately
    instead of gating on /login or /signup. See DEMO_API_KEY above."""
    return {"api_key": DEMO_API_KEY, "organization_name": DEMO_ORG_NAME}

def _queue_one_log(organization_id, service, level, message):
    """Shared by /logs and /logs/batch: rate-limit, stamp a client_token,
    emit log_queued, push to redis. Returns None on success or an
    (error_response, status_code) tuple if this entry was rate-limited."""
    if service:
        limit_key = f"rate_limit:{service}"
        current_hits = r.incr(limit_key)
        if current_hits == 1:
            r.expire(limit_key, 1)
        if current_hits > 10:
            return {"error": "Too Many Requests", "message": f"Service '{service}' exceeded 10 logs/sec"}, 429

    log_entry_dict = {
        "organization_id": organization_id,
        "service": service,
        "level": level,
        "message": message,
        "client_token": secrets.token_hex(8)   # STEP 2.3: correlation ID across the whole transit pipeline
    }
    # STEP 2.4: push to redis FIRST, and only emit "log_queued" once that
    # succeeds. Emitting first (the old order) meant a transient Redis
    # blip on the push -- which does happen, see the worker's own
    # "Timeout reading from socket" retries -- left a dot on screen that
    # was told it existed but was never actually enqueued. It would then
    # sit frozen at the gate forever, since no "new_log" confirmation for
    # it could ever arrive. Pushing first means the UI is only ever told
    # about logs that are genuinely in the queue. The frontend already
    # has a fallback (spawnFromApiLog) for the reverse race -- "new_log"
    # arriving before "log_queued" -- so flipping the order here is safe.
    try:
        r.lpush("log_queue", json.dumps(log_entry_dict))
    except Exception as e:
        print(f"Failed to enqueue log (service={service}): {e}")
        return {"error": "Could not queue log, please retry"}, 503

    socketio.emit("log_queued", log_entry_dict)
    return None

@app.route("/logs", methods=["POST"])
@require_api_key
def create_log():
    data = request.get_json()
    service = data.get("service")
    level = data.get("level")
    message = data.get("message")

    error = _queue_one_log(g.organization_id, service, level, message)
    if error:
        return error
    return {"status": "log queued"}, 201

@app.route("/logs/batch", methods=["POST"])
@require_api_key
def create_logs_batch():
    """For sidecar agents (Fluent Bit, Vector, a custom tailer script)
    tailing container stdout/stderr -- they naturally accumulate many
    lines and flush on an interval/size trigger, so one HTTP request per
    log line doesn't scale. This accepts a JSON array of
    {service, level, message} objects in a single call.

    Kept intentionally simple: each entry still goes through the same
    per-service rate limit and emits its own "log_queued"/gets its own dot
    in the UI, so a burst of container logs still animates individually --
    it's just the HTTP overhead that's batched, not the visualization."""
    data = request.get_json()
    if not isinstance(data, list):
        return {"error": "Expected a JSON array of log objects"}, 400
    if len(data) > 1000:
        return {"error": "Batch too large, max 1000 entries per request"}, 400

    accepted = 0
    rate_limited = 0
    failed = 0
    for entry in data:
        if not isinstance(entry, dict):
            continue
        error = _queue_one_log(
            g.organization_id,
            entry.get("service"),
            entry.get("level"),
            entry.get("message"),
        )
        if error:
            _, status = error
            if status == 429:
                rate_limited += 1
            else:
                failed += 1
        else:
            accepted += 1

    return {"status": "batch processed", "accepted": accepted, "rate_limited": rate_limited, "failed": failed}, 201

@app.route("/logs", methods=["GET"])
@require_api_key
def get_logs():
    conn = get_conn()
    try:
        cur = conn.cursor()

        service_filter = request.args.get("service")
        level_filter = request.args.get("level")
        q = request.args.get("q")
        start = request.args.get("start")
        end = request.args.get("end")
        page = max(int(request.args.get("page", 1)), 1)
        per_page = min(int(request.args.get("per_page", 50)), 100)
        offset = (page - 1) * per_page

        where = "WHERE organization_id = %s"
        params = [g.organization_id]
        if service_filter:
            where += " AND service = %s"
            params.append(service_filter)
        if level_filter:
            where += " AND level = %s"
            params.append(level_filter)
        if q:
            where += " AND message ILIKE %s"
            params.append(f"%{q}%")
        if start:
            where += " AND created_at >= %s"
            params.append(start)
        if end:
            where += " AND created_at <= %s"
            params.append(end)

        cur.execute(f"SELECT COUNT(*) FROM logs {where}", params)
        total = cur.fetchone()[0]

        cur.execute(
            f"SELECT id, service, level, message, created_at FROM logs {where} ORDER BY id DESC LIMIT %s OFFSET %s",
            params + [per_page, offset]
        )
        rows = cur.fetchall()
    finally:
        put_conn(conn)

    logs = [{"id": r[0], "service": r[1], "level": r[2], "message": r[3], "time": str(r[4])} for r in rows]
    total_pages = max((total + per_page - 1) // per_page, 1)
    return {"logs": logs, "total": total, "page": page, "total_pages": total_pages}

@app.route("/queue-depth")
def queue_depth():
    depth = r.llen("log_queue")
    return {"depth": depth}

@app.route("/alerts")
@require_api_key
def alerts():
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT service, COUNT(*) as error_count
            FROM logs
            WHERE organization_id = %s
              AND level = 'error'
              AND created_at > NOW() - INTERVAL '5 minutes'
            GROUP BY service
            HAVING COUNT(*) >= 3
        """, (g.organization_id,))
        rows = cur.fetchall()
    finally:
        put_conn(conn)

    triggered = [{"service": row[0], "error_count": row[1], "message": f"{row[0]} has {row[1]} errors in the last 5 minutes"} for row in rows]
    return {"alerts": triggered, "alert_count": len(triggered)}

@app.route("/alerts/settings", methods=["GET"])
@login_required
def get_alert_settings():
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT threshold_notify, threshold_email, window_seconds, email_enabled FROM alert_settings WHERE organization_id = %s",
            (current_user.organization_id,)
        )
        row = cur.fetchone()
    finally:
        put_conn(conn)

    if row:
        return {"threshold_notify": row[0], "threshold_email": row[1], "window_seconds": row[2], "email_enabled": row[3]}
    return {"threshold_notify": 3, "threshold_email": 5, "window_seconds": 60, "email_enabled": True}

@app.route("/alerts/settings", methods=["POST"])
@login_required
def update_alert_settings():
    data = request.get_json()
    threshold_notify = data.get("threshold_notify", 3)
    threshold_email = data.get("threshold_email", 5)
    window_seconds = data.get("window_seconds", 60)
    email_enabled = data.get("email_enabled", True)

    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO alert_settings (organization_id, threshold_notify, threshold_email, window_seconds, email_enabled)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (organization_id) DO UPDATE
            SET threshold_notify = EXCLUDED.threshold_notify,
                threshold_email = EXCLUDED.threshold_email,
                window_seconds = EXCLUDED.window_seconds,
                email_enabled = EXCLUDED.email_enabled
        """, (current_user.organization_id, threshold_notify, threshold_email, window_seconds, email_enabled))
        conn.commit()
    finally:
        put_conn(conn)

    return {"threshold_notify": threshold_notify, "threshold_email": threshold_email, "window_seconds": window_seconds, "email_enabled": email_enabled}

@app.route("/alerts/history", methods=["GET"])
@login_required
def get_alert_history():
    page = max(int(request.args.get("page", 1)), 1)
    per_page = min(int(request.args.get("per_page", 25)), 100)
    offset = (page - 1) * per_page

    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM alerts WHERE organization_id = %s", (current_user.organization_id,))
        total = cur.fetchone()[0]

        cur.execute("""
            SELECT service, level, message, emailed, created_at FROM alerts
            WHERE organization_id = %s
            ORDER BY created_at DESC
            LIMIT %s OFFSET %s
        """, (current_user.organization_id, per_page, offset))
        rows = cur.fetchall()
    finally:
        put_conn(conn)

    alerts = [
        {"service": row[0], "level": row[1], "message": row[2], "emailed": row[3], "time": str(row[4])}
        for row in rows
    ]
    total_pages = max((total + per_page - 1) // per_page, 1)
    return {"alerts": alerts, "page": page, "total_pages": total_pages}

@app.route("/signup", methods=["POST"])
def signup():
    data = request.get_json()
    org_name = data.get("organization_name")
    email = data.get("email")
    password = data.get("password")

    if not org_name or not email or not password:
        return {"error": "Missing required fields"}, 400

    conn = get_conn()
    try:
        cur = conn.cursor()

        cur.execute("SELECT id FROM users WHERE email = %s", (email,))
        if cur.fetchone():
            return {"error": "Email already registered"}, 409

        api_key = secrets.token_urlsafe(24)
        cur.execute("INSERT INTO organizations (name, api_key) VALUES (%s, %s) RETURNING id", (org_name, api_key))
        organization_id = cur.fetchone()[0]

        password_hash = generate_password_hash(password)
        cur.execute(
            "INSERT INTO users (organization_id, email, password_hash) VALUES (%s, %s, %s) RETURNING id",
            (organization_id, email, password_hash)
        )
        user_id = cur.fetchone()[0]
        conn.commit()
    finally:
        put_conn(conn)

    user = User(user_id, email, organization_id)
    login_user(user)

    return {"status": "account created", "organization_id": organization_id, "api_key": api_key}, 201

@app.route("/login", methods=["POST"])
def login():
    data = request.get_json()
    email = data.get("email")
    password = data.get("password")

    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, email, organization_id, password_hash FROM users WHERE email = %s", (email,))
        row = cur.fetchone()
    finally:
        put_conn(conn)

    if not row or not check_password_hash(row[3], password):
        return {"error": "Invalid email or password"}, 401

    user = User(row[0], row[1], row[2])
    login_user(user)
    return {"status": "logged in", "organization_id": row[2]}, 200

@app.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    return {"status": "logged out"}, 200

@app.route("/me")
@login_required
def me():
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT api_key FROM organizations WHERE id = %s", (current_user.organization_id,))
        api_key = cur.fetchone()[0]
    finally:
        put_conn(conn)
    return {"email": current_user.email, "organization_id": current_user.organization_id, "api_key": api_key}

@app.route("/logs/services")
@require_api_key
def logs_services():
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT DISTINCT service FROM logs WHERE organization_id = %s AND service IS NOT NULL",
            (g.organization_id,)
        )
        rows = cur.fetchall()
    finally:
        put_conn(conn)
    return {"services": [row[0] for row in rows]}


@app.route("/api-key/rotate", methods=["POST"])
@login_required
def rotate_api_key():
    new_key = secrets.token_urlsafe(24)

    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT api_key FROM organizations WHERE id = %s", (current_user.organization_id,))
        old_row = cur.fetchone()
        cur.execute(
            "UPDATE organizations SET api_key = %s WHERE id = %s",
            (new_key, current_user.organization_id)
        )
        conn.commit()
    finally:
        put_conn(conn)

    if old_row:
        with _api_key_cache_lock:
            _api_key_cache.pop(old_row[0], None)

    return {"api_key": new_key}, 200

def listen_for_processed_logs():
    while True:
        try:
            pubsub = r.pubsub()
            pubsub.subscribe("log_events", "alert_events")
            for message in pubsub.listen():
                if message["type"] == "message":
                    data = json.loads(message["data"])
                    if message["channel"] == "log_events":
                        socketio.emit("new_log", data)
                    elif message["channel"] == "alert_events":
                        socketio.emit("new_alert", data)
        except Exception as e:
            print(f"Listener error, reconnecting: {e}")
            time.sleep(2)

def init_db_with_retry():
    while True:
        try:
            init_db()
            print("Database initialized.")
            return
        except Exception as e:
            print(f"Database not ready yet ({e}), retrying in 2s...")
            time.sleep(2)

init_db_with_retry()
threading.Thread(target=listen_for_processed_logs, daemon=True).start()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5001"))
    socketio.run(app, host="0.0.0.0", port=port)