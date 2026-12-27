"""
WaterOne scraper for the VertexOne "MyAccount" portal (October 2026 portal).

Flow:
  1. Log in at https://myaccount.waterone.org/login (username + password form).
  2. If the portal asks for an MFA code, either fetch it from email over IMAP
     (optional MFA_IMAP_* settings) or fail with a clear message.
  3. Land on /account-summary. The Consumption chart there is a Highcharts
     chart whose series hold the data client-side:
       - a hidden daily series with ~2 years of [timestamp, gallons]
       - when the interval dropdown is set to Hourly, a visible hourly series
         with ~1 month of [timestamp, gallons]
  4. Read the series straight from the Highcharts object. No JSON API exists;
     the page talks to the server over a Blazor websocket.

Exports (same signatures the Flask app imports):
  scrape_water_data(backfill=False) -> [{"date": "YYYY-MM-DD", "gallons": float}]
  scrape_hourly_for_dates(dates)    -> [{"date", "hour", "gallons"}]
  scrape_hourly_data(page, meter_id, date_str) -> hourly records for one date
"""

import os
import re
import email
import imaplib
import logging
import sqlite3
from datetime import datetime, date, timedelta, timezone
from email.header import decode_header

import pytz
from playwright.sync_api import sync_playwright

from hourly import flag_placeholders

log = logging.getLogger(__name__)

W1_USER = os.getenv("W1_USER", "")
W1_PASS = os.getenv("W1_PASS", "")

# Optional: let the scraper read the MFA code from a mailbox over IMAP.
MFA_IMAP_HOST = os.getenv("MFA_IMAP_HOST", "")        # e.g. imap.gmail.com
MFA_IMAP_USER = os.getenv("MFA_IMAP_USER", "")
MFA_IMAP_PASS = os.getenv("MFA_IMAP_PASS", "")        # Gmail: an App Password
MFA_IMAP_FOLDER = os.getenv("MFA_IMAP_FOLDER", "INBOX")
MFA_WAIT_SECONDS = int(os.getenv("MFA_WAIT_SECONDS", "120"))

PORTAL = "https://myaccount.waterone.org"
LOGIN_URL = PORTAL + "/login"
SUMMARY_URL = PORTAL + "/account-summary"
DB_PATH = "/app/data/waterone.db"
SCREENSHOT_DIR = "/app/data"

LOCAL_TZ = pytz.timezone(os.getenv("TZ", "America/Chicago") or "America/Chicago")
DAY_MS = 86_400_000
HOUR_MS = 3_600_000

INTERVAL_HOURLY = "5"
INTERVAL_DAILY = "6"

MFA_INPUT_SELECTOR = (
    'input[autocomplete="one-time-code"], input[id*="code" i], input[name*="code" i], '
    'input[id*="otp" i], input[id*="mfa" i], input[id*="verif" i], input[inputmode="numeric"]'
)

# JS run inside the page: dump the usage chart's series as [x_ms, y] pairs.
_JS_READ_CHART = """
() => {
  if (typeof Highcharts === 'undefined') return null;
  const c = (Highcharts.charts || []).filter(Boolean)
    .find(ch => ch.renderTo && ch.renderTo.classList.contains('chart-container-hc-usage'));
  if (!c) return null;
  return {
    interval: c.userOptions.chartInterval,
    series: c.series.map(s => ({
      name: s.name, type: s.type, visible: s.visible,
      data: (s.options.data || []).map(p => [p.x, p.y])
    }))
  };
}
"""

_JS_SET_INTERVAL = """
(value) => {
  // Two selects share the usage_data_select class (units and interval);
  // pick the one that actually offers the requested interval value.
  const sel = [...document.querySelectorAll('select.usage_data_select')]
    .find(s => [...s.options].some(o => o.value === String(value)));
  if (!sel) return 'no-select';
  if (sel.value === String(value)) return 'already';
  sel.value = String(value);
  sel.dispatchEvent(new Event('change', {bubbles: true}));
  return 'ok';
}
"""


# --------------------------------------------------------------------------- helpers

def _screenshot(page, name):
    try:
        page.screenshot(path=os.path.join(SCREENSHOT_DIR, name))
    except Exception:
        pass


def _ms_to_utc(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


def _is_mfa_page(page) -> bool:
    try:
        if page.query_selector(MFA_INPUT_SELECTOR):
            return True
        text = (page.inner_text("body") or "").lower()
        return "verification code" in text or "authentication code" in text
    except Exception:
        return False


def _login_error_text(page):
    try:
        for sel in ['.alert-danger', '.text-danger', '.validation-message', '[role="alert"]']:
            el = page.query_selector(sel)
            if el:
                t = (el.inner_text() or "").strip()
                if t:
                    return t
    except Exception:
        pass
    return ""


def _fetch_mfa_code_from_email(not_before: datetime) -> str:
    """Poll the IMAP mailbox for a WaterOne message newer than `not_before`
    containing a 6-digit code."""
    if not (MFA_IMAP_HOST and MFA_IMAP_USER and MFA_IMAP_PASS):
        raise Exception(
            "Portal asked for an MFA code but MFA_IMAP_HOST/USER/PASS are not set. "
            "Either turn off Multi-Factor Authentication in the portal "
            "(Settings > Change Password / Setup MFA) or configure MFA_IMAP_* in .env."
        )
    deadline = datetime.now(timezone.utc) + timedelta(seconds=MFA_WAIT_SECONDS)
    seen = set()
    while datetime.now(timezone.utc) < deadline:
        try:
            m = imaplib.IMAP4_SSL(MFA_IMAP_HOST)
            m.login(MFA_IMAP_USER, MFA_IMAP_PASS)
            m.select(MFA_IMAP_FOLDER, readonly=True)
            since = (not_before - timedelta(days=1)).strftime("%d-%b-%Y")
            _, ids = m.search(None, f'(SINCE {since})')
            for uid in reversed((ids[0] or b"").split()[-15:]):
                if uid in seen:
                    continue
                seen.add(uid)
                _, raw = m.fetch(uid, "(RFC822)")
                msg = email.message_from_bytes(raw[0][1])
                hdr_date = email.utils.parsedate_to_datetime(msg.get("Date", "")) if msg.get("Date") else None
                if hdr_date and hdr_date.tzinfo is None:
                    hdr_date = hdr_date.replace(tzinfo=timezone.utc)
                if hdr_date and hdr_date < not_before - timedelta(minutes=2):
                    continue
                subject = ""
                for part, enc in decode_header(msg.get("Subject", "")):
                    subject += part.decode(enc or "utf-8", "ignore") if isinstance(part, bytes) else part
                sender = (msg.get("From") or "").lower()
                if "waterone" not in sender and "waterone" not in subject.lower() and "vertexone" not in sender:
                    continue
                body = ""
                for part in msg.walk():
                    if part.get_content_type() in ("text/plain", "text/html"):
                        try:
                            body += part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "ignore")
                        except Exception:
                            pass
                found = re.findall(r"(?<!\d)(\d{6})(?!\d)", re.sub(r"<[^>]+>", " ", body))
                if found:
                    m.logout()
                    log.info(f"MFA code found in email from {sender[:40]!r} subject {subject[:60]!r}")
                    return found[0]
            m.logout()
        except Exception as e:
            log.warning(f"IMAP poll error: {e}")
        import time
        time.sleep(8)
    raise Exception("Timed out waiting for the MFA email.")


def _complete_mfa(page, login_started_at: datetime):
    log.info("Portal is asking for an MFA code.")
    _screenshot(page, "mfa_prompt.png")
    code = _fetch_mfa_code_from_email(login_started_at)
    box = page.wait_for_selector(MFA_INPUT_SELECTOR, timeout=10000)
    box.fill(code)
    # Tick any "remember this device" style checkbox if the portal offers one.
    try:
        for cb in page.query_selector_all('input[type="checkbox"]'):
            label = (cb.evaluate("el => (el.labels && el.labels[0] && el.labels[0].innerText) || el.id || ''") or "").lower()
            if any(k in label for k in ("remember", "trust", "don't ask", "do not ask")):
                cb.check()
                log.info(f"Ticked remember-device checkbox: {label[:40]!r}")
                break
    except Exception:
        pass
    submit = page.query_selector('form button[type="submit"], button:has-text("Verify"), button:has-text("Submit"), button:has-text("Continue")')
    if submit:
        submit.click()
    else:
        page.keyboard.press("Enter")


def _login(page):
    if not W1_USER or not W1_PASS:
        raise Exception("W1_USER and W1_PASS environment variables are not set.")
    log.info("Opening WaterOne login page...")
    page.goto(LOGIN_URL, wait_until="load", timeout=60000)
    page.wait_for_selector("#Login_UserName", timeout=30000)
    page.wait_for_timeout(1500)  # let the Blazor circuit attach to the form
    page.fill("#Login_UserName", W1_USER)
    page.fill("#Login_Password", W1_PASS)
    started = datetime.now(timezone.utc)
    page.click('form button[type="submit"]')
    log.info("Submitted credentials.")

    mfa_done = False
    deadline = datetime.now(timezone.utc) + timedelta(seconds=90)
    while datetime.now(timezone.utc) < deadline:
        page.wait_for_timeout(1500)
        url = page.url
        if "account-summary" in url:
            log.info("Logged in; on account summary.")
            return
        if "integration-loading" in url:
            continue
        if not mfa_done and _is_mfa_page(page):
            _complete_mfa(page, started)
            mfa_done = True
            deadline = datetime.now(timezone.utc) + timedelta(seconds=60)
            continue
        err = _login_error_text(page)
        if err and ("invalid" in err.lower() or "incorrect" in err.lower() or "locked" in err.lower()):
            _screenshot(page, "login_error.png")
            raise Exception(f"Login rejected: {err[:120]}")
    _screenshot(page, "login_error.png")
    raise Exception(f"Login did not reach the account summary. Stuck at: {page.url}")


def _wait_for_chart(page, interval=None, timeout_s=45):
    """Wait until the usage chart exists and has a column series with data
    (and, if given, until its interval matches)."""
    deadline = datetime.now(timezone.utc) + timedelta(seconds=timeout_s)
    last = None
    while datetime.now(timezone.utc) < deadline:
        last = page.evaluate(_JS_READ_CHART)
        if last and (interval is None or str(last.get("interval")) == str(interval)):
            if any(s["type"] == "column" and s["data"] for s in last["series"]):
                return last
        page.wait_for_timeout(1000)
    _screenshot(page, "chart_error.png")
    raise Exception(f"Usage chart did not load (interval={interval}, got={last and last.get('interval')}).")


def _pick_series(chart, step_ms, kind="column"):
    """Series of the given type whose points are spaced `step_ms` apart; prefer the longest."""
    best = None
    for s in chart["series"]:
        if s["type"] != kind or len(s["data"]) < 2:
            continue
        xs = [p[0] for p in s["data"] if p[0] is not None]
        if len(xs) < 2:
            continue
        gaps = sorted(xs[i + 1] - xs[i] for i in range(min(len(xs) - 1, 50)))
        if gaps[len(gaps) // 2] != step_ms:
            continue
        if best is None or len(s["data"]) > len(best["data"]):
            best = s
    return best


def _store_config(key, value):
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", (key, str(value)))
        conn.commit()
        conn.close()
    except Exception as e:
        log.warning(f"Could not store config {key}: {e}")


def _read_account_number(page) -> str:
    """Best-effort read of the account number shown in the portal sidebar/header.
    Prefers a number next to an "Account" label; falls back to the first
    12-digit number on the page (WaterOne account numbers are 12 digits)."""
    try:
        text = page.inner_text("body")
    except Exception:
        return ""
    m = re.search(r"Account\s*(?:#|No\.?|Number)?\s*:?\s*(\d{8,14})\b", text, re.I)
    if not m:
        m = re.search(r"\b(\d{12})\b", text)
    return m.group(1) if m else ""


def _open_browser(p):
    browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled", "--no-sandbox"])
    context = browser.new_context(
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
        viewport={"width": 1600, "height": 1000},
    )
    return browser, context.new_page()


def _hourly_records(chart, dates=None):
    s = _pick_series(chart, HOUR_MS)
    if not s:
        return []
    wanted = set(dates) if dates else None
    chart_max = max((y for x, y in s["data"] if x is not None and y is not None), default=0)
    out = []
    for x, y in s["data"]:
        if x is None or y is None:
            continue
        dt = _ms_to_utc(x)        # chart uses useUTC, so UTC fields are the local wall clock
        d = dt.strftime("%Y-%m-%d")
        if wanted is not None and d not in wanted:
            continue
        out.append({"date": d, "hour": dt.hour, "gallons": float(y)})
    return flag_placeholders(out, chart_max)


# --------------------------------------------------------------------------- public API

def scrape_water_data(backfill=False) -> list:
    with sync_playwright() as p:
        browser, page = _open_browser(p)
        try:
            _login(page)
            if "account-summary" not in page.url:
                page.goto(SUMMARY_URL, wait_until="load", timeout=60000)
            chart = _wait_for_chart(page)
            account_number = _read_account_number(page)
            if account_number:
                _store_config("account_number", account_number)
            daily = _pick_series(chart, DAY_MS)
            if not daily:
                _screenshot(page, "chart_error.png")
                raise Exception("No daily series found in the usage chart.")

            meter_id = daily["name"] if re.fullmatch(r"\d+", str(daily["name"] or "")) else ""
            if meter_id:
                _store_config("meter_id", meter_id)
            first_x = next((x for x, _ in daily["data"] if x is not None), None)
            if first_x:
                _store_config("oldest_dtm", _ms_to_utc(first_x).strftime("%Y-%m-%d 00:00:00"))

            # Average-temperature spline (the portal shows ~1 month of it) keyed by date
            temps = {}
            temp_series = _pick_series(chart, DAY_MS, kind="spline")
            if temp_series:
                for x, y in temp_series["data"]:
                    if x is not None and y is not None:
                        temps[_ms_to_utc(x).date().isoformat()] = round(float(y), 1)
                log.info(f"Captured {len(temps)} days of average temperature.")

            today_local = datetime.now(LOCAL_TZ).date()
            cutoff = today_local - timedelta(days=16) if not backfill else date(1970, 1, 1)
            records = []
            for x, y in daily["data"]:
                if x is None or y is None:
                    continue
                d = _ms_to_utc(x).date()
                if d >= today_local or d < cutoff:   # skip today's partial day
                    continue
                rec = {"date": d.isoformat(), "gallons": float(y)}
                if d.isoformat() in temps:
                    rec["temp"] = temps[d.isoformat()]
                records.append(rec)
            if not records:
                raise Exception("Daily series was present but held no usable records.")
            log.info(f"{'BACKFILL' if backfill else 'NORMAL'} mode: extracted {len(records)} daily records "
                     f"({records[0]['date']} to {records[-1]['date']}), meter {meter_id or '?'}.")
            return records
        finally:
            browser.close()


def scrape_hourly_data(page, meter_id, date_str) -> list:
    """Hourly records for one date from an already-open account summary page."""
    page.evaluate(_JS_SET_INTERVAL, INTERVAL_HOURLY)
    chart = _wait_for_chart(page, interval=INTERVAL_HOURLY)
    return _hourly_records(chart, [date_str])


def scrape_hourly_for_dates(dates: list) -> list:
    """Hourly records for the given dates (the portal exposes roughly the last month)."""
    if not dates:
        return []
    with sync_playwright() as p:
        browser, page = _open_browser(p)
        try:
            _login(page)
            if "account-summary" not in page.url:
                page.goto(SUMMARY_URL, wait_until="load", timeout=60000)
            _wait_for_chart(page)
            page.evaluate(_JS_SET_INTERVAL, INTERVAL_HOURLY)
            chart = _wait_for_chart(page, interval=INTERVAL_HOURLY)
            records = _hourly_records(chart, list(dates))
            covered = sorted({r["date"] for r in records})
            missing = sorted(set(dates) - set(covered))
            log.info(f"Hourly: {len(records)} records for {len(covered)} date(s)"
                     + (f"; not available for {missing}" if missing else "") + ".")
            return records
        finally:
            browser.close()
