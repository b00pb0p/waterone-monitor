import os
import hmac
import secrets
import time
from urllib.parse import quote
import sqlite3
import threading
import logging
import statistics
from datetime import datetime, date, timedelta
import pytz
from flask import Flask, jsonify, request, send_from_directory, session, redirect
from apscheduler.schedulers.background import BackgroundScheduler
from scraper import scrape_water_data, scrape_hourly_data, scrape_hourly_for_dates
from hourly import zero_placeholders

# Local timezone for "today", the daily schedule and displayed times. Set TZ in .env.
TZ_NAME = os.getenv("TZ", "America/Chicago") or "America/Chicago"
LOCAL_TZ = pytz.timezone(TZ_NAME)

def tz_abbr():
    return datetime.now(LOCAL_TZ).strftime("%Z")

os.makedirs("/app/data", exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.FileHandler("/app/data/waterone.log"), logging.StreamHandler()])
log = logging.getLogger(__name__)

app = Flask(__name__, static_folder="/app/frontend", static_url_path="")

# Optional sign-in for the whole dashboard and API. Off unless DASHBOARD_PASSWORD is set.
DASHBOARD_USER = os.getenv("DASHBOARD_USER", "admin")
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "")
PUBLIC_PATHS = {"/login", "/logout", "/icon.svg", "/favicon.ico", "/manifest.webmanifest"}

def _load_secret_key():
    # SECRET_KEY signs the sign-in cookie. If not set, generate one and keep it in the data
    # volume so sessions survive restarts.
    key = os.getenv("SECRET_KEY", "")
    if key:
        return key
    path = "/app/data/.secret_key"
    try:
        with open(path) as f:
            key = f.read().strip()
    except FileNotFoundError:
        key = ""
    if not key:
        key = secrets.token_hex(32)
        with open(path, "w") as f:
            f.write(key)
        os.chmod(path, 0o600)
    return key

app.secret_key = _load_secret_key()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  PERMANENT_SESSION_LIFETIME=timedelta(days=30))

def _pw_tag():
    # Stored in the session so changing DASHBOARD_PASSWORD signs everyone out.
    return hmac.new(app.secret_key.encode(), DASHBOARD_PASSWORD.encode(), "sha256").hexdigest()[:16]

def _creds_ok(user, pw):
    return (hmac.compare_digest((user or "").encode(), DASHBOARD_USER.encode())
            and hmac.compare_digest((pw or "").encode(), DASHBOARD_PASSWORD.encode()))

def _signed_in():
    if session.get("auth") == _pw_tag():
        return True
    auth = request.authorization  # HTTP Basic still works for scripts (curl -u user:pass)
    return auth is not None and auth.type == "basic" and _creds_ok(auth.username, auth.password)

def _safe_next(target):
    return target if target and target.startswith("/") and not target.startswith("//") else "/"

@app.before_request
def _guard():
    # Refuse state-changing requests that a browser marks as coming from another site
    # (stops a malicious page from triggering scrapes or changing settings on your LAN).
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return jsonify({"error": "Cross-site request refused."}), 403
    if not DASHBOARD_PASSWORD or request.path in PUBLIC_PATHS or _signed_in():
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "Sign-in required."}), 401
    return redirect("/login?next=" + quote(request.full_path.rstrip("?")))

@app.route("/login", methods=["GET", "POST"])
def login():
    if not DASHBOARD_PASSWORD:
        return redirect("/")
    if request.method == "GET":
        return send_from_directory("/app/frontend", "login.html")
    nxt = _safe_next(request.form.get("next", "/"))
    if _creds_ok(request.form.get("username"), request.form.get("password")):
        session.clear()
        session.permanent = True
        session["auth"] = _pw_tag()
        return redirect(nxt)
    log.warning(f"Failed dashboard sign-in from {request.remote_addr}")
    time.sleep(1)  # slow down password guessing
    return redirect("/login?error=1&next=" + quote(nxt))

@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login" if DASHBOARD_PASSWORD else "/")

DB_PATH = "/app/data/waterone.db"
ALERT_THRESHOLD = float(os.getenv("ALERT_THRESHOLD", "500"))

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def load_config_overrides():
    global ALERT_THRESHOLD, MAX_RETRIES, RETRY_INTERVAL_MINUTES
    try:
        with get_db() as conn:
            rows = conn.execute("SELECT key, value FROM config").fetchall()
        cfg = {r["key"]: r["value"] for r in rows}
        if "alert_threshold_override" in cfg:
            ALERT_THRESHOLD = float(cfg["alert_threshold_override"])
            log.info(f"Loaded threshold override: {ALERT_THRESHOLD}")
        if "max_retries" in cfg:
            MAX_RETRIES = int(cfg["max_retries"])
            log.info(f"Loaded max retries: {MAX_RETRIES}")
        if "retry_interval_minutes" in cfg:
            RETRY_INTERVAL_MINUTES = int(cfg["retry_interval_minutes"])
            log.info(f"Loaded retry interval: {RETRY_INTERVAL_MINUTES}m")
        if "scrape_hour" in cfg or "scrape_minute" in cfg:
            hour   = int(cfg.get("scrape_hour",   6))
            minute = int(cfg.get("scrape_minute",  0))
            scheduler.reschedule_job("daily_scrape", trigger="cron", hour=hour, minute=minute)
            for job in scheduler.get_jobs():
                if job.id.startswith("retry_scrape_"):
                    scheduler.remove_job(job.id)
            log.info(f"Loaded scrape schedule: {hour:02d}:{minute:02d} {TZ_NAME}")
    except Exception as e:
        log.warning(f"Could not load config overrides: {e}")

def init_db():
    with get_db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usage_date TEXT UNIQUE NOT NULL,
            gallons REAL NOT NULL,
            fetched_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS scrape_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_at TEXT NOT NULL,
            success INTEGER NOT NULL,
            message TEXT)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS usage_hourly (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            usage_date TEXT NOT NULL,
            hour       INTEGER NOT NULL,
            gallons    REAL NOT NULL,
            fetched_at TEXT NOT NULL,
            UNIQUE(usage_date, hour))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS config (
            key   TEXT PRIMARY KEY NOT NULL,
            value TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS weather_daily (
            usage_date TEXT PRIMARY KEY NOT NULL,
            avg_temp   REAL)""")
        conn.commit()
    migrate_notifications()
    clean_stored_placeholders()
    log.info("Database ready.")

LEAK_FLOOR_GPH = 2.0        # an overnight hour below this is just meter noise, never evidence of a leak
LEAK_WINDOW_NIGHTS = 30     # how many nights the leak watch looks at
LEAK_STREAK_TO_ALERT = 3    # consecutive elevated nights that count as a pattern

def leak_watch(nights=LEAK_WINDOW_NIGHTS):
    """Compare each night's quiet-hours flow (lowest hour between 1am and 5am) with the
    household's own overnight baseline. A leak is a run of nights that sit well above that
    baseline, not a single odd night."""
    import statistics
    since = (date.today() - timedelta(days=nights)).isoformat()
    with get_db() as conn:
        rows = conn.execute(
            """SELECT usage_date, MIN(gallons) AS min_gal, COUNT(*) AS hours
               FROM usage_hourly WHERE usage_date >= ? AND hour BETWEEN 1 AND 4
               GROUP BY usage_date ORDER BY usage_date ASC""", (since,)).fetchall()
    out = [{"date": r["usage_date"], "min_gph": r["min_gal"], "hours": r["hours"], "complete": r["hours"] >= 4} for r in rows]
    complete = [n for n in out if n["complete"]]
    # baseline: median of the nights before the last 7 (so a fresh leak can't hide inside its own baseline)
    history = complete[:-7] if len(complete) >= 14 else complete
    baseline = statistics.median([n["min_gph"] for n in history]) if history else 0.0
    threshold = max(LEAK_FLOOR_GPH, baseline * 2 + 1)
    for n in out:
        n["elevated"] = bool(n["complete"] and n["min_gph"] >= threshold)
    streak = 0
    for n in reversed(out):
        if n["elevated"]: streak += 1
        elif n["complete"]: break
    last7 = [n for n in complete[-7:]]
    elevated7 = sum(1 for n in last7 if n["elevated"])
    recent_avg = statistics.mean([n["min_gph"] for n in last7]) if last7 else None
    if not complete: status = "nodata"
    elif streak >= LEAK_STREAK_TO_ALERT or elevated7 >= 5: status = "leak"
    elif streak == 2 or elevated7 >= 3: status = "watch"
    else: status = "clear"
    return {"nights": out, "baseline_gph": round(baseline, 2), "threshold_gph": round(threshold, 2),
            "recent_avg_gph": round(recent_avg, 2) if recent_avg is not None else None,
            "consecutive": streak, "elevated_last7": elevated7, "status": status,
            "streak_to_alert": LEAK_STREAK_TO_ALERT}

def save_hourly(conn, records):
    """Store hourly readings, with the portal's placeholder bars for no-use hours set to 0."""
    days = {}
    for r in records:
        days.setdefault(r["date"], []).append(r)
    for day, rows in days.items():
        total = conn.execute("SELECT gallons FROM usage WHERE usage_date = ?", (day,)).fetchone()
        hours = zero_placeholders({r["hour"]: r["gallons"] for r in rows}, total["gallons"] if total else None,
                                  {r["hour"] for r in rows if r.get("maybe_placeholder")})
        for hour, gallons in hours.items():
            conn.execute("INSERT OR REPLACE INTO usage_hourly (usage_date, hour, gallons, fetched_at) VALUES (?, ?, ?, ?)",
                (day, hour, gallons, datetime.utcnow().isoformat()))

def clean_stored_placeholders():
    """Once: set placeholder bars saved by earlier versions to 0. Backs up the database first."""
    with get_db() as conn:
        if conn.execute("SELECT 1 FROM config WHERE key = 'placeholders_cleaned'").fetchone(): return
        totals = {r["usage_date"]: r["gallons"] for r in conn.execute("SELECT usage_date, gallons FROM usage")}
        days = {}
        for r in conn.execute("SELECT usage_date, hour, gallons FROM usage_hourly"):
            days.setdefault(r["usage_date"], {})[r["hour"]] = r["gallons"]
        fixes = []
        for day, hours in days.items():
            clean = zero_placeholders(hours, totals.get(day))
            fixes += [(day, h) for h in hours if clean[h] != hours[h]]
        if fixes:
            backup_path = os.path.join(os.path.dirname(DB_PATH), "waterone-before-placeholder-fix.db")
            backup = sqlite3.connect(backup_path)
            conn.backup(backup)
            backup.close()
            conn.executemany("UPDATE usage_hourly SET gallons = 0 WHERE usage_date = ? AND hour = ?", fixes)
            log.info(f"Set {len(fixes)} placeholder hours on {len({d for d, _ in fixes})} days to 0. Backup: {backup_path}")
        conn.execute("INSERT INTO config (key, value) VALUES ('placeholders_cleaned', ?)", (str(len(fixes)),))
        conn.commit()

def save_weather(conn, records):
    for r in records:
        if r.get("temp") is not None:
            conn.execute("INSERT OR REPLACE INTO weather_daily (usage_date, avg_temp) VALUES (?, ?)", (r["date"], r["temp"]))

def fmt_gallons(n):
    return f"{n:,.0f}"

NOTIFY_EVENTS = ("threshold", "leak", "failure")
NOTIFY_SERVICES = ("ntfy", "discord", "pushover", "telegram", "gotify", "email", "slack", "other")

def _cfg():
    with get_db() as conn:
        return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM config").fetchall()}

def _targets(cfg=None):
    """Notification targets: [{"service", "label", "url", "events": {event: bool}}]."""
    import json
    try:
        t = json.loads((cfg or _cfg()).get("notify_targets") or "[]")
        return t if isinstance(t, list) else []
    except ValueError:
        return []

def _save_targets(targets):
    import json
    with get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('notify_targets', ?)", (json.dumps(targets),))
        conn.commit()

def migrate_notifications():
    """One-time move from the old ntfy/Discord settings to per-service Apprise targets,
    keeping which events each service had switched on. Old keys are left in place."""
    from urllib.parse import urlsplit, quote
    cfg = _cfg()
    if "notify_targets" in cfg:
        return
    targets = []
    if cfg.get("ntfy_url"):
        u = urlsplit(cfg["ntfy_url"].strip())
        url = f"{'ntfys' if u.scheme == 'https' else 'ntfy'}://{u.netloc}{u.path}"
        if cfg.get("ntfy_token"):
            url += "?token=" + quote(cfg["ntfy_token"].strip(), safe="")
        targets.append({"service": "ntfy", "label": "", "url": url,
                        "events": {ev: cfg.get(f"ntfy_notify_{ev}") == "1" for ev in NOTIFY_EVENTS}})
    if cfg.get("discord_url"):
        targets.append({"service": "discord", "label": "", "url": cfg["discord_url"].strip(),   # Apprise takes webhook links as-is
                        "events": {ev: cfg.get(f"discord_notify_{ev}") == "1" for ev in NOTIFY_EVENTS}})
    _save_targets(targets)
    if targets:
        log.info(f"Moved {len(targets)} notification service(s) from the old ntfy/Discord settings to Apprise.")

def _send_one(url, title, body, notify_type="info"):
    import apprise
    ap = apprise.Apprise()
    return bool(ap.add(url) and ap.notify(title=title, body=body, notify_type=notify_type))

def send_notifications(event: str, message: str, title: str = "WaterOne Monitor"):
    """Send a notification for an event to every service that has that event switched on."""
    try:
        kind = {"failure": "failure", "threshold": "warning", "leak": "warning"}.get(event, "info")
        for t in _targets():
            if t.get("url") and t.get("events", {}).get(event):
                name = t.get("label") or t.get("service", "service")
                if _send_one(t["url"], title, message, kind):
                    log.info(f"Notification sent: {event} -> {name}")
                else:
                    log.warning(f"Notification '{event}' to {name} failed.")
    except Exception as e:
        log.warning(f"Notification error: {e}")

_scrape_lock = threading.Lock()
_scrape_running = False
_retry_count = 0
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "10"))
RETRY_INTERVAL_MINUTES = int(os.getenv("RETRY_INTERVAL_MINUTES", "30"))

def run_scrape():
    global _scrape_running, _retry_count, _retry_next_run
    if not _scrape_lock.acquire(blocking=False): return
    _scrape_running = True
    try:
        log.info("Scrape started.")
        records = scrape_water_data()
        if not records: raise Exception("Scraper returned no records.")
        new_count = 0
        updated_count = 0
        new_dates = []
        with get_db() as conn:
            for r in records:
                existing = conn.execute(
                    "SELECT gallons FROM usage WHERE usage_date = ?", (r["date"],)
                ).fetchone()
                if existing is None:
                    new_count += 1
                    new_dates.append(r["date"])
                elif existing[0] != r["gallons"]:
                    updated_count += 1
                    if r["date"] not in new_dates: new_dates.append(r["date"])
                conn.execute("INSERT OR REPLACE INTO usage (usage_date, gallons, fetched_at) VALUES (?, ?, ?)",
                    (r["date"], r["gallons"], datetime.utcnow().isoformat()))
            save_weather(conn, records)
            parts = []
            if new_count:     parts.append(f"{new_count} new")
            if updated_count: parts.append(f"{updated_count} updated")
            if not parts:     parts.append("no changes")
            msg = f"Fetched {len(records)} records — {', '.join(parts)}."
            conn.execute("INSERT INTO scrape_log (run_at, success, message) VALUES (?, 1, ?)",
                (datetime.utcnow().isoformat(), msg))
            conn.commit()
        # Fire threshold notification for any new days over threshold
        if new_dates:
            with get_db() as conn:
                _over = conn.execute(
                    "SELECT usage_date, gallons FROM usage WHERE usage_date IN ({}) AND gallons > ?".format(
                        ",".join("?" * len(new_dates))),
                    new_dates + [ALERT_THRESHOLD]
                ).fetchall()
            for _row in _over:
                send_notifications("threshold",
                    f"High usage: {fmt_gallons(_row['gallons'])} gal on {_row['usage_date']} (threshold: {fmt_gallons(ALERT_THRESHOLD)} gal)",
                    "⚠ WaterOne High Usage Alert")
        log.info(f"Scrape complete — {msg}")
        # Check if yesterday's data is now present
        _yesterday = (datetime.now(LOCAL_TZ).date() - timedelta(days=1)).isoformat()
        with get_db() as conn:
            _has_yesterday = conn.execute(
                "SELECT 1 FROM usage WHERE usage_date = ?", (_yesterday,)
            ).fetchone()
        if not _has_yesterday:
            log.info(f"Yesterday ({_yesterday}) not in data yet — scheduling retry.")
            schedule_retry()
        else:
            log.info(f"Yesterday ({_yesterday}) confirmed in data. Resetting retry count.")
            _retry_count = 0
            _retry_next_run = None
        # Fetch hourly for any new/updated dates
        if new_dates:
            log.info(f"Fetching hourly data for {len(new_dates)} date(s): {new_dates}")
            try:
                hourly_records = scrape_hourly_for_dates(new_dates)
                if hourly_records:
                    with get_db() as conn:
                        save_hourly(conn, hourly_records)
                        conn.commit()
                    log.info(f"Hourly fetch complete — {len(hourly_records)} records for {len(new_dates)} date(s).")
                    check_for_leak()
            except Exception as he:
                log.warning(f"Hourly fetch failed: {he}")
    except Exception as e:
        log.error(f"Scrape failed: {e}")
        try:
            with get_db() as conn:
                conn.execute("INSERT INTO scrape_log (run_at, success, message) VALUES (?, 0, ?)",
                    (datetime.utcnow().isoformat(), str(e)))
                conn.commit()
        except: pass
        # Only alert once the retry budget is exhausted; intermediate failures just log.
        if not schedule_retry():
            send_notifications("failure",
                f"Scrape failed after {MAX_RETRIES + 1} attempts: {str(e)[:100]}",
                "✗ WaterOne Scrape Failed")
    finally:
        _scrape_running = False
        _scrape_lock.release()

def check_for_leak():
    """Notify (once per day) while the overnight baseline stays elevated for a run of nights."""
    try:
        w = leak_watch()
        if w["status"] != "leak": return
        today = date.today().isoformat()
        with get_db() as conn:
            last = conn.execute("SELECT value FROM config WHERE key='leak_alert_last'").fetchone()
            if last and last["value"] == today: return
            conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('leak_alert_last', ?)", (today,))
            conn.commit()
        send_notifications("leak",
            f"Overnight water flow has been elevated for {w['consecutive']} nights in a row "
            f"({w['elevated_last7']} of the last 7). Quiet-hours flow is averaging {w['recent_avg_gph']:.1f} gal/hr "
            f"against a normal baseline of {w['baseline_gph']:.1f}. Check for a running toilet, a dripping valve, or irrigation.",
            "💧 WaterOne Leak Watch")
    except Exception as e:
        log.warning(f"Leak check failed: {e}")

scheduler = BackgroundScheduler(timezone=TZ_NAME)
_retry_next_run = None  # tz-aware (LOCAL_TZ) datetime of next retry, or None

def schedule_retry() -> bool:
    """Schedule a retry scrape if under retry limit. Returns True if a retry was
    scheduled, False if the retry budget is exhausted."""
    global _retry_count, _retry_next_run
    if _retry_count >= MAX_RETRIES:
        log.warning(f"Max retries ({MAX_RETRIES}) reached — giving up until next scheduled run.")
        _retry_count = 0
        _retry_next_run = None
        return False
    _retry_count += 1
    run_at = datetime.now(LOCAL_TZ) + timedelta(minutes=RETRY_INTERVAL_MINUTES)
    _retry_next_run = run_at
    # Remove any existing retry jobs first
    for job in scheduler.get_jobs():
        if job.id.startswith("retry_scrape_"):
            scheduler.remove_job(job.id)
    job_id = f"retry_scrape_{_retry_count}"
    scheduler.add_job(run_scrape, "date", run_date=run_at, id=job_id,
                      timezone=TZ_NAME)
    log.info(f"Retry {_retry_count}/{MAX_RETRIES} scheduled for {run_at.strftime('%I:%M %p %Z')} (+{RETRY_INTERVAL_MINUTES}m).")
    return True

def run_daily_scrape():
    """Wrapper for the scheduled daily run — resets retry count first."""
    global _retry_count, _retry_next_run
    _retry_count = 0
    _retry_next_run = None
    run_scrape()

scheduler.add_job(run_daily_scrape, "cron", hour=6, minute=0, id="daily_scrape")
scheduler.start()

@app.route("/api/status")
def api_status():
    with get_db() as conn:
        last_log  = conn.execute("SELECT * FROM scrape_log ORDER BY run_at DESC LIMIT 1").fetchone()
        last_date = conn.execute("SELECT usage_date FROM usage ORDER BY usage_date DESC LIMIT 1").fetchone()
    job = scheduler.get_job("daily_scrape")
    next_run = job.next_run_time.astimezone(LOCAL_TZ).strftime("%b %-d, %I:%M %p %Z") if job and job.next_run_time else None
    retry_next = _retry_next_run.strftime("%b %-d, %I:%M %p %Z") if _retry_next_run else None
    return jsonify({
        "scrape_running":   _scrape_running,
        "last_scrape":      dict(last_log) if last_log else None,
        "latest_data":      last_date["usage_date"] if last_date else None,
        "next_run":         next_run,
        "alert_threshold":  ALERT_THRESHOLD,
        "retry_count":      _retry_count,
        "retry_max":        MAX_RETRIES,
        "retry_next_run":   retry_next,
        "retry_interval":   RETRY_INTERVAL_MINUTES,
    })

@app.route("/api/scrape", methods=["POST"])
def api_scrape():
    if _scrape_running: return jsonify({"message": "Already in progress."}), 409
    threading.Thread(target=run_scrape, daemon=True).start()
    return jsonify({"message": "Scrape started."}), 202

@app.route("/api/usage/daily")
def api_daily():
    days = int(request.args.get("days", 30))
    since = (date.today() - timedelta(days=days)).isoformat()
    with get_db() as conn:
        rows = conn.execute("""SELECT u.usage_date, u.gallons, w.avg_temp FROM usage u
                               LEFT JOIN weather_daily w ON w.usage_date = u.usage_date
                               WHERE u.usage_date >= ? ORDER BY u.usage_date ASC""", (since,)).fetchall()
    data = [{"date": r["usage_date"], "gallons": r["gallons"], "temp": r["avg_temp"]} for r in rows]
    return jsonify({"days": days, "data": data, "alerts": [d for d in data if d["gallons"] > ALERT_THRESHOLD], "threshold": ALERT_THRESHOLD})

@app.route("/api/usage/leakwatch")
def api_leakwatch():
    return jsonify(leak_watch(int(request.args.get("nights", LEAK_WINDOW_NIGHTS))))

@app.route("/api/usage/hourly/grid")
def api_hourly_grid():
    days = int(request.args.get("days", 14))
    since = (date.today() - timedelta(days=days)).isoformat()
    with get_db() as conn:
        rows = conn.execute("SELECT usage_date, hour, gallons FROM usage_hourly WHERE usage_date >= ? ORDER BY usage_date, hour", (since,)).fetchall()
    grid = {}
    for r in rows:
        grid.setdefault(r["usage_date"], [None] * 24)[r["hour"]] = r["gallons"]
    vals = [v for row in grid.values() for v in row if v is not None]
    return jsonify({"dates": sorted(grid.keys()), "rows": grid, "max": max(vals) if vals else 0})

@app.route("/api/usage/records")
def api_records():
    with get_db() as conn:
        rows = conn.execute("SELECT usage_date, gallons FROM usage ORDER BY usage_date ASC").fetchall()
        months = conn.execute("""SELECT substr(usage_date,1,7) AS month, SUM(gallons) AS total, COUNT(*) AS days
                                 FROM usage GROUP BY month HAVING days >= 25 ORDER BY month""").fetchall()
    if not rows: return jsonify({})
    hi = max(rows, key=lambda r: r["gallons"]); lo = min((r for r in rows if r["gallons"] > 0), key=lambda r: r["gallons"], default=rows[0])
    best = longest = 0; cur = 0; cur_start = None; best_range = None
    for r in rows:
        if r["gallons"] <= ALERT_THRESHOLD:
            if cur == 0: cur_start = r["usage_date"]
            cur += 1
            if cur > longest: longest = cur; best_range = (cur_start, r["usage_date"])
        else: cur = 0
    bm = min(months, key=lambda m: m["total"]) if months else None
    wm = max(months, key=lambda m: m["total"]) if months else None
    return jsonify({
        "highest_day": {"date": hi["usage_date"], "gallons": hi["gallons"]},
        "lowest_day": {"date": lo["usage_date"], "gallons": lo["gallons"]},
        "longest_streak": {"days": longest, "start": best_range[0] if best_range else None, "end": best_range[1] if best_range else None},
        "best_month": {"month": bm["month"], "total": round(bm["total"], 1)} if bm else None,
        "worst_month": {"month": wm["month"], "total": round(wm["total"], 1)} if wm else None,
        "days_tracked": len(rows), "total_gallons": round(sum(r["gallons"] for r in rows), 1),
        "first_date": rows[0]["usage_date"],
    })

@app.route("/api/export/<kind>.csv")
def api_export(kind):
    import io, csv
    from flask import Response
    buf = io.StringIO(); w = csv.writer(buf)
    with get_db() as conn:
        if kind == "hourly":
            w.writerow(["date", "hour", "gallons"])
            for r in conn.execute("SELECT usage_date, hour, gallons FROM usage_hourly ORDER BY usage_date, hour"): w.writerow([r[0], r[1], r[2]])
        else:
            kind = "daily"
            w.writerow(["date", "gallons", "avg_temp_f"])
            for r in conn.execute("SELECT u.usage_date, u.gallons, w.avg_temp FROM usage u LEFT JOIN weather_daily w ON w.usage_date=u.usage_date ORDER BY u.usage_date"): w.writerow([r[0], r[1], r[2] if r[2] is not None else ""])
    return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename=waterone-{kind}.csv"})

@app.route("/api/usage/monthly")
def api_monthly():
    with get_db() as conn:
        rows = conn.execute("""SELECT strftime("%Y-%m", usage_date) AS month,
            SUM(gallons) AS total_gallons, AVG(gallons) AS avg_daily,
            MAX(gallons) AS max_daily, COUNT(*) AS days_recorded
            FROM usage GROUP BY month ORDER BY month DESC LIMIT 24""").fetchall()
    return jsonify({"data": [dict(r) for r in rows]})

def month_projection(today, total, days_recorded):
    """Days in the current month and the projected month total (daily average x days in month).
    Shared by the dashboard summary and Insights so both show the same number."""
    import calendar
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    projected = round(total / days_recorded * days_in_month) if total and days_recorded else None
    return days_in_month, projected

@app.route("/api/usage/summary")
def api_summary():
    today_local = datetime.now(LOCAL_TZ).date()
    yesterday = (today_local - timedelta(days=1)).isoformat()
    month_start = today_local.replace(day=1).isoformat()
    with get_db() as conn:
        y = conn.execute("SELECT gallons FROM usage WHERE usage_date = ?", (yesterday,)).fetchone()
        m = conn.execute("SELECT SUM(gallons) AS total, AVG(gallons) AS avg, COUNT(*) AS days FROM usage WHERE usage_date >= ?", (month_start,)).fetchone()
        a = conn.execute("SELECT AVG(gallons) AS avg, MAX(gallons) AS max FROM usage").fetchone()
    return jsonify({"yesterday_gallons": y["gallons"] if y else None,
        "yesterday_alert": (y["gallons"] > ALERT_THRESHOLD) if y else False,
        "month_total_gallons": round(m["total"],1) if m and m["total"] else None,
        "month_avg_daily": round(m["avg"],1) if m and m["avg"] else None,
        "month_days_recorded": m["days"] if m else 0,
        "days_in_month": month_projection(today_local, m["total"] if m else None, m["days"] if m else 0)[0],
        "month_projected": month_projection(today_local, m["total"] if m else None, m["days"] if m else 0)[1],
        "all_time_avg": round(a["avg"],1) if a and a["avg"] else None,
        "all_time_max": a["max"] if a else None, "threshold": ALERT_THRESHOLD})

@app.route("/api/logs")
def api_logs():
    limit = int(request.args.get("limit", 20))
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM scrape_log ORDER BY run_at DESC LIMIT ?", (limit,)).fetchall()
    return jsonify({"logs": [dict(r) for r in rows]})

@app.route("/api/usage/insights")
def api_insights():
    today = datetime.now(LOCAL_TZ).date()
    month_start = today.replace(day=1)
    with get_db() as conn:
        all_rows = conn.execute("SELECT usage_date, gallons FROM usage ORDER BY usage_date DESC").fetchall()
    if not all_rows: return jsonify({})
    all_data = [{"date": r["usage_date"], "gallons": r["gallons"]} for r in all_rows]
    all_asc = list(reversed(all_data))
    gals = [d["gallons"] for d in all_asc]
    streak = 0
    streak_type = "under"
    for d in all_data:
        if d["gallons"] <= ALERT_THRESHOLD: streak += 1
        else: break
    if streak == 0:
        streak_type = "over"
        for d in all_data:
            if d["gallons"] > ALERT_THRESHOLD: streak += 1
            else: break
    month_data = [d for d in all_asc if d["date"] >= month_start.isoformat()]
    month_total = sum(d["gallons"] for d in month_data)
    days_rec = len(month_data)
    daily_avg = month_total / days_rec if days_rec > 0 else None
    days_in_month, projected = month_projection(today, month_total, days_rec)
    anomalies = []
    if len(gals) >= 7:
        mean = statistics.mean(gals)
        stdev = statistics.stdev(gals)
        if stdev > 0:
            cutoff = (today - timedelta(days=30)).isoformat()
            for d in [x for x in all_asc if x["date"] >= cutoff]:
                z = (d["gallons"] - mean) / stdev
                if z > 2.0:
                    anomalies.append({"date": d["date"], "gallons": d["gallons"],
                        "z_score": round(z,2), "pct_above_avg": round((d["gallons"]-mean)/mean*100)})
            anomalies.sort(key=lambda x: x["gallons"], reverse=True)
    dow = {i: [] for i in range(7)}
    for d in all_asc:
        dow[datetime.strptime(d["date"],"%Y-%m-%d").weekday()].append(d["gallons"])
    dow_names = ["Mon","Tue","Wed","Thu","Fri","Sat","Sun"]
    dow_out = [{"day": dow_names[i], "avg": round(statistics.mean(v),1) if v else None, "count": len(v)} for i,v in dow.items()]
    with get_db() as conn:
        all_years = [r[0] for r in conn.execute(
            "SELECT DISTINCT strftime('%Y', usage_date) FROM usage ORDER BY 1 ASC"
        ).fetchall()]
    yoy = []
    for yr in all_years:
        with get_db() as conn:
            rows = conn.execute("""SELECT strftime("%m", usage_date) AS month,
                SUM(gallons) AS total, COUNT(*) AS days FROM usage
                WHERE strftime("%Y", usage_date) = ? GROUP BY month ORDER BY month""", (yr,)).fetchall()
        yoy.append({"year": int(yr), "months": [{"month": r["month"], "total": round(r["total"],1), "days": r["days"]} for r in rows]})
    return jsonify({"streak": {"count": streak, "type": streak_type, "threshold": ALERT_THRESHOLD},
        "projection": {"month_so_far": round(month_total,1), "days_recorded": days_rec,
            "days_in_month": days_in_month, "projected_total": projected,
            "daily_avg": round(daily_avg,1) if daily_avg else None},
        "anomalies": anomalies, "dow_breakdown": dow_out, "yoy": yoy})

@app.route("/api/usage/heatmap")
def api_heatmap():
    months = int(request.args.get("months", 13))
    since = (date.today() - timedelta(days=months*31)).isoformat()
    with get_db() as conn:
        rows = conn.execute("SELECT usage_date, gallons FROM usage WHERE usage_date >= ? ORDER BY usage_date ASC", (since,)).fetchall()
    data = {r["usage_date"]: r["gallons"] for r in rows}
    max_val = max(data.values()) if data else 0
    avg_val = statistics.mean(data.values()) if data else 0
    return jsonify({"data": data, "max": max_val, "avg": round(avg_val,1), "threshold": ALERT_THRESHOLD})

def run_backfill():
    global _scrape_running
    if not _scrape_lock.acquire(blocking=False): return
    _scrape_running = True
    try:
        log.info("BACKFILL started.")
        records = scrape_water_data(backfill=True)
        if not records: raise Exception("No records returned.")
        inserted = 0
        with get_db() as conn:
            for r in records:
                conn.execute("INSERT OR REPLACE INTO usage (usage_date, gallons, fetched_at) VALUES (?, ?, ?)",
                    (r["date"], r["gallons"], datetime.utcnow().isoformat()))
                inserted += 1
            save_weather(conn, records)
            conn.execute("INSERT INTO scrape_log (run_at, success, message) VALUES (?, 1, ?)",
                (datetime.utcnow().isoformat(), f"BACKFILL: inserted/updated {inserted} records."))
            conn.commit()
        log.info(f"Backfill complete - {inserted} records.")
    except Exception as e:
        log.error(f"Backfill failed: {e}")
        try:
            with get_db() as conn:
                conn.execute("INSERT INTO scrape_log (run_at, success, message) VALUES (?, 0, ?)",
                    (datetime.utcnow().isoformat(), f"BACKFILL FAILED: {e}"))
                conn.commit()
        except: pass
    finally:
        _scrape_running = False
        _scrape_lock.release()

@app.route("/api/backfill", methods=["POST"])
def api_backfill():
    if _scrape_running:
        return jsonify({"message": "Scrape already in progress."}), 409
    threading.Thread(target=run_backfill, daemon=True).start()
    return jsonify({"message": "Backfill started."}), 202

@app.route("/api/usage/hourly")
def api_hourly():
    date_str = request.args.get("date")
    if not date_str:
        return jsonify({"error": "date param required"}), 400
    with get_db() as conn:
        rows = conn.execute(
            "SELECT hour, gallons FROM usage_hourly WHERE usage_date = ? ORDER BY hour ASC",
            (date_str,)
        ).fetchall()
    return jsonify({"date": date_str, "data": [{"hour": r["hour"], "gallons": r["gallons"]} for r in rows]})

@app.route("/api/settings", methods=["GET"])
def api_settings_get():
    with get_db() as conn:
        rows = conn.execute("SELECT key, value FROM config").fetchall()
        oldest = conn.execute("SELECT MIN(usage_date) AS d FROM usage").fetchone()
    cfg = {r["key"]: r["value"] for r in rows}
    job = scheduler.get_job("daily_scrape")
    next_run_local = job.next_run_time.astimezone(LOCAL_TZ).strftime("%b %-d, %I:%M %p %Z") if job else None
    scrape_hour   = int(cfg.get("scrape_hour",   "6"))
    scrape_minute = int(cfg.get("scrape_minute", "0"))
    return jsonify({
        "alert_threshold":        ALERT_THRESHOLD,
        "meter_id":               cfg.get("meter_id", ""),
        "account_number":         cfg.get("account_number", ""),
        "timezone":               TZ_NAME,
        "auth_enabled":           bool(DASHBOARD_PASSWORD),
        "dashboard_user":         DASHBOARD_USER if DASHBOARD_PASSWORD else "",
        "tz_abbr":                tz_abbr(),
        "oldest_dtm":             oldest["d"] if oldest and oldest["d"] else "",
        "scrape_hour":            scrape_hour,
        "scrape_minute":          scrape_minute,
        "next_run_local":         next_run_local,
        "max_retries":            int(cfg.get("max_retries",            str(MAX_RETRIES))),
        "retry_interval_minutes": int(cfg.get("retry_interval_minutes", str(RETRY_INTERVAL_MINUTES))),
        "water_rate":             float(cfg.get("water_rate", "0") or 0),
        "monthly_goal":           float(cfg.get("monthly_goal", "0") or 0),
    })

@app.route("/api/settings", methods=["POST"])
def api_settings_post():
    """Save any mix of settings in one request. Everything is checked first; nothing is saved
    unless every provided value is valid."""
    global ALERT_THRESHOLD, MAX_RETRIES, RETRY_INTERVAL_MINUTES
    data = request.get_json() or {}
    errors, cfg_updates = [], {}

    def num(key, cast, lo, hi, msg):
        try:
            v = cast(data[key] if data[key] not in ("", None) else 0)
            if not (lo <= v <= hi): raise ValueError
            return v
        except (ValueError, TypeError):
            errors.append(msg)

    threshold = num("alert_threshold", float, 1, 100_000, "Daily limit must be a positive number of gallons.") if "alert_threshold" in data else None
    rate      = num("water_rate", float, 0, 1000, "Water rate must be between $0 and $1,000 per 1,000 gal.") if "water_rate" in data else None
    goal      = num("monthly_goal", float, 0, 1_000_000, "Monthly goal must be between 0 and 1,000,000 gal.") if "monthly_goal" in data else None
    hour      = num("scrape_hour", int, 0, 23, "Fetch time is not valid.") if "scrape_hour" in data else None
    minute    = num("scrape_minute", int, 0, 59, "Fetch time is not valid.") if "scrape_minute" in data else None
    retries   = num("max_retries", int, 1, 50, "Retries must be between 1 and 50.") if "max_retries" in data else None
    interval  = num("retry_interval_minutes", int, 1, 120, "Retry interval must be 1 to 120 minutes.") if "retry_interval_minutes" in data else None
    if errors:
        return jsonify({"error": " ".join(dict.fromkeys(errors))}), 400
    if not any(k in data for k in ("alert_threshold", "water_rate", "monthly_goal", "scrape_hour",
                                   "scrape_minute", "max_retries", "retry_interval_minutes")):
        return jsonify({"error": "No valid settings provided."}), 400

    if threshold is not None:
        ALERT_THRESHOLD = threshold; cfg_updates["alert_threshold_override"] = threshold
    if rate is not None: cfg_updates["water_rate"] = rate
    if goal is not None: cfg_updates["monthly_goal"] = goal
    if retries is not None:
        MAX_RETRIES = retries; cfg_updates["max_retries"] = retries
    if interval is not None:
        RETRY_INTERVAL_MINUTES = interval; cfg_updates["retry_interval_minutes"] = interval
    if hour is not None or minute is not None:
        cfg = _cfg()
        hour = hour if hour is not None else int(cfg.get("scrape_hour", 6))
        minute = minute if minute is not None else int(cfg.get("scrape_minute", 0))
        scheduler.reschedule_job("daily_scrape", trigger="cron", hour=hour, minute=minute)
        for job in scheduler.get_jobs():          # a new schedule cancels pending retries
            if job.id.startswith("retry_scrape_"):
                scheduler.remove_job(job.id)
        cfg_updates["scrape_hour"], cfg_updates["scrape_minute"] = hour, minute
    with get_db() as conn:
        for k, v in cfg_updates.items():
            conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", (k, str(v)))
        conn.commit()
    job = scheduler.get_job("daily_scrape")
    next_run = job.next_run_time.astimezone(LOCAL_TZ).strftime("%b %-d, %I:%M %p %Z") if job and job.next_run_time else None
    return jsonify({"message": "Settings saved.", "next_run_local": next_run})

@app.route("/api/settings/notifications", methods=["GET"])
def api_notifications_get():
    return jsonify({"targets": _targets()})

def _url_ok(url):
    import apprise
    return apprise.Apprise.instantiate(url) is not None

def _events_dict(ev):
    """Accept events as ["leak", ...] or {"leak": true, ...}."""
    if isinstance(ev, dict):
        return {e: bool(ev.get(e)) for e in NOTIFY_EVENTS}
    on = set(ev) if isinstance(ev, list) else set()
    return {e: e in on for e in NOTIFY_EVENTS}

@app.route("/api/settings/notifications", methods=["POST"])
def api_notifications_post():
    data = request.get_json() or {}
    clean = []
    for t in data.get("targets") or []:
        if not isinstance(t, dict):
            continue
        url = str(t.get("url") or "").strip()
        service = t.get("service") if t.get("service") in NOTIFY_SERVICES else "other"
        name = str(t.get("label") or "").strip()[:40] or service.capitalize()
        if not url:
            return jsonify({"error": f"{name}: add its URL, or remove it."}), 400
        if not _url_ok(url):
            return jsonify({"error": f"{name}: that URL isn't one Apprise recognizes."}), 400
        clean.append({"service": service, "label": str(t.get("label") or "").strip()[:40], "url": url,
                      "events": _events_dict(t.get("events"))})
    _save_targets(clean)
    return jsonify({"message": "Notifications saved."})

@app.route("/api/settings/notifications/test", methods=["POST"])
def api_notifications_test():
    # Tests one URL as typed in the form, saved or not.
    url = str((request.get_json() or {}).get("url") or "").strip()
    if not url:
        return jsonify({"error": "Add a URL first."}), 400
    if not _url_ok(url):
        return jsonify({"error": "That URL isn't one Apprise recognizes."}), 400
    if not _send_one(url, "WaterOne Monitor test", "Test notification from WaterOne Monitor."):
        return jsonify({"error": "Sending failed. Check the URL; the log has details."}), 502
    return jsonify({"message": "Test sent."})

@app.route("/api/logs/<int:log_id>", methods=["DELETE"])
def api_delete_log(log_id):
    with get_db() as conn:
        conn.execute("DELETE FROM scrape_log WHERE id = ?", (log_id,))
        conn.commit()
    return jsonify({"deleted": log_id})

@app.route("/api/logs/clear", methods=["DELETE"])
def api_clear_logs():
    with get_db() as conn:
        conn.execute("DELETE FROM scrape_log")
        conn.commit()
    return jsonify({"message": "All logs cleared."})

@app.route("/api/backfill/hourly", methods=["POST"])
def api_backfill_hourly():
    if _scrape_running:
        return jsonify({"message": "Scrape already in progress."}), 409
    def run_hourly_backfill():
        global _scrape_running
        if not _scrape_lock.acquire(blocking=False): return
        _scrape_running = True
        try:
            log.info("HOURLY BACKFILL started.")
            with get_db() as conn:
                # Include dates with no hourly data OR clearly-partial data (< 5 hourly records).
                # Fully-populated days (24 records) are skipped even if daily/hourly totals drift slightly.
                all_dates = [r[0] for r in conn.execute(
                    """SELECT u.usage_date FROM usage u
                       LEFT JOIN usage_hourly h ON u.usage_date = h.usage_date
                       GROUP BY u.usage_date
                       HAVING COUNT(h.hour) < 5
                       ORDER BY u.usage_date ASC"""
                ).fetchall()]
            if not all_dates:
                with get_db() as conn:
                    conn.execute("INSERT INTO scrape_log (run_at, success, message) VALUES (?, 1, ?)",
                        (datetime.utcnow().isoformat(), "Hourly backfill: no missing dates found."))
                    conn.commit()
                return
            log.info(f"Hourly backfill: {len(all_dates)} dates to fetch.")
            hourly_records = scrape_hourly_for_dates(all_dates)
            inserted = 0
            if hourly_records:
                with get_db() as conn:
                    save_hourly(conn, hourly_records)
                    conn.commit()
                inserted = len(hourly_records)
            with get_db() as conn:
                conn.execute("INSERT INTO scrape_log (run_at, success, message) VALUES (?, 1, ?)",
                    (datetime.utcnow().isoformat(),
                     f"Hourly backfill complete: {inserted} hourly records across {len(all_dates)} dates."))
                conn.commit()
            log.info(f"Hourly backfill complete: {inserted} records.")
        except Exception as e:
            log.error(f"Hourly backfill failed: {e}")
            try:
                with get_db() as conn:
                    conn.execute("INSERT INTO scrape_log (run_at, success, message) VALUES (?, 0, ?)",
                        (datetime.utcnow().isoformat(), f"HOURLY BACKFILL FAILED: {e}"))
                    conn.commit()
            except: pass
        finally:
            _scrape_running = False
            _scrape_lock.release()
    threading.Thread(target=run_hourly_backfill, daemon=True).start()
    return jsonify({"message": "Hourly backfill started."}), 202

@app.route("/", defaults={"path": ""})
@app.route("/<path:path>")
def serve_frontend(path):
    # Serve real files from the frontend folder (alternate skins, scripts, icons); anything else is the SPA.
    if path and os.path.isfile(os.path.join("/app/frontend", path)) and ".." not in path:
        return send_from_directory("/app/frontend", path)
    return send_from_directory("/app/frontend", "index.html")

if __name__ == "__main__":
    init_db()
    load_config_overrides()
    # Auto-scrape if database is empty
    def _check_and_scrape():
        import time
        time.sleep(5)  # Wait for scheduler to start
        with get_db() as conn:
            count = conn.execute("SELECT COUNT(*) as c FROM usage").fetchone()["c"]
        if count == 0:
            log.info("Empty database detected — triggering initial scrape, then a history backfill...")
            run_scrape()
            run_backfill()
    threading.Thread(target=_check_and_scrape, daemon=True).start()
    app.run(host="0.0.0.0", port=5000, debug=False)