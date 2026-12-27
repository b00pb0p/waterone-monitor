# WaterOne Usage Monitor

**See your water use every day, not once a month on the bill.**

A small self-hosted app for **WaterOne** (Johnson County, Kansas) customers. Once a day it signs
in to your [myaccount.waterone.org](https://myaccount.waterone.org) account, saves your daily and
hourly readings to a local database, and shows them on a fast, mobile-friendly dashboard. It
watches for leaks and sends you an alert when something looks off.

![Dashboard](docs/dashboard.jpg)

> [!NOTE]
> **Unofficial.** Not affiliated with, endorsed by, or supported by WaterOne or VertexOne. It reads
> the same pages you see when you sign in, so it **may break without notice** when the portal changes.

## Features

- **Daily and hourly usage**, with average temperature overlaid and all the history the portal
  still keeps backfilled on first run.
- **Leak watch.** Learns your home's normal overnight flow and flags a run of nights that sit well
  above it, the classic sign of a running toilet, dripping valve, or sprinkler left on.
- **Cost and budget.** Enter your rate and a monthly goal to see dollars, month-to-date pace and a
  projected month total.
- **Pattern map.** Hour-by-hour heatmap so routines like irrigation and laundry stand out.
- **Insights and records.** Day-of-week habits, year-over-year, anomalies, streaks and personal bests.
- **Alerts** for high-usage days, possible leaks and failed fetches, through
  [Apprise](https://github.com/caronc/apprise): ntfy, Discord, Pushover, Telegram, Gotify, email and 100+ more.
- **Home Assistant integration** with sensors, a leak alert and hourly history for the Energy
  dashboard.
- **CSV export**, optional sign-in page, and installable on your phone's home screen.

![Leak watch, over-threshold days, fetch log and the hourly pattern map](docs/leak-and-pattern.jpg)

![Insights: streaks, projection, day of week and records](docs/insights.jpg)

<sub>Screenshots use generated demo data.</sub>

Your account number and meter ID are read from the portal after login. There is nothing to look
up or configure beyond your WaterOne username and password.

> [!TIP]
> WaterOne bills in tiers and adds fixed meter charges, so a single rate is an estimate. Divide a
> recent bill's water charges by its gallons (in thousands) for the closest blended rate.

## Quick start (Docker Compose)

1. Get the compose file and the example settings:

   ```bash
   mkdir waterone && cd waterone
   curl -fsSLO https://raw.githubusercontent.com/b00pb0p/waterone-monitor/main/docker-compose.yml
   curl -fsSL https://raw.githubusercontent.com/b00pb0p/waterone-monitor/main/.env.example -o .env
   ```

2. Edit `.env` and fill in `W1_USER` and `W1_PASS` (your WaterOne login). Setting
   `DASHBOARD_PASSWORD` is recommended too.

3. Start it:

   ```bash
   docker compose up -d
   ```

4. Open `http://<your-server>:5050`. On first start it fetches recent days with hourly detail,
   then backfills all the daily history the portal still keeps (a minute or two). After that it
   fetches once a day on its own. **Backfill hourly** loads hour-by-hour detail for older days.

To build the image yourself instead of pulling it, replace `image:` with `build: .` in
`docker-compose.yml` and run `docker compose up -d --build` from a clone of this repository.

Data (database, log and debug screenshots) lives in `./data`, so it survives upgrades.

## Configuration

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `W1_USER` | yes | | WaterOne portal username (email) |
| `W1_PASS` | yes | | WaterOne portal password |
| `ALERT_THRESHOLD` | no | `500` | Daily gallons that count as "high usage" |
| `TZ` | no | `America/Chicago` | Timezone for "today", the schedule and displayed times |
| `DASHBOARD_USER` | no | `admin` | Username for the optional dashboard password |
| `DASHBOARD_PASSWORD` | no | | Turns on a sign-in page for the dashboard and API when set |
| `SECRET_KEY` | no | auto-generated | Signs the sign-in cookie; generated and saved to `data/.secret_key` if unset |
| `MAX_RETRIES` | no | `10` | Retries after a failed fetch |
| `RETRY_INTERVAL_MINUTES` | no | `30` | Minutes between retries |
| `MFA_IMAP_HOST` / `MFA_IMAP_USER` / `MFA_IMAP_PASS` | no | | Mailbox to read the MFA code from (see below) |
| `MFA_IMAP_FOLDER` | no | `INBOX` | Folder the WaterOne code email arrives in |

The fetch time, alert threshold, rate, goal and notification targets can also be changed on
the dashboard's **Settings** page.

## Notifications

In **Settings → Notifications**, choose **+ Add service**, paste its
[Apprise URL](https://github.com/caronc/apprise/wiki), pick which events it gets (high usage,
leak, fetch failed), press **Test**, then **Save changes**. Add as many services as you like,
each with its own events. Some examples:

| Service | URL |
|---|---|
| ntfy | `ntfys://ntfy.sh/your-topic` (add `?token=tk_…` for a protected topic) |
| Discord | paste the webhook link as-is: `https://discord.com/api/webhooks/…` |
| Pushover | `pover://user-key@app-token` |
| Telegram | `tgram://bot-token/chat-id` |
| Email | `mailtos://user:app-password@example.com` |

**Other** takes any of Apprise's 100+ services. If you used the ntfy or Discord settings from an
earlier version, they're carried over on first start with the same events switched on.

## Home Assistant

This repository also holds a Home Assistant integration that reads from your running monitor.
It needs Home Assistant 2026.12 or later.

1. In HACS, add `https://github.com/b00pb0p/waterone-monitor` as a custom repository of type
   *Integration*, download **WaterOne Monitor** and restart Home Assistant.
2. Go to **Settings > Devices & services > Add integration**, choose **WaterOne Monitor** and
   enter your monitor's address.

HACS installs only the integration, not the monitor. See the
[Home Assistant guide](docs/home-assistant.md) for the Energy dashboard, the list of entities
and installing by hand.

## Multi-factor authentication

The scraper runs unattended, so it cannot type a code you receive. Pick one:

- **Turn off MFA** for your account in the WaterOne portal (Settings > Change Password / Setup MFA), or
- **Let it read the code from email.** Set the `MFA_IMAP_*` variables to a mailbox that receives
  the WaterOne code. For Gmail, enable 2-Step Verification and create an
  [App Password](https://myaccount.google.com/apppasswords) for `MFA_IMAP_PASS`.
  Consider a filter that sends WaterOne mail to its own folder and point `MFA_IMAP_FOLDER` at it.

## Security notes

- **The dashboard has no login by default.** Set `DASHBOARD_PASSWORD` to require signing in
  (sessions last 30 days; changing the password signs everyone out). Scripts can still call the
  API with HTTP Basic auth, e.g. `curl -u admin:password`. The password crosses the network in
  plain text unless you use HTTPS, so rely on it only on your own network or behind HTTPS.
  Without a password, anyone who can reach port 5050 can see your usage and change settings,
  including notification URLs.
- Keep it on your home network, or put it behind a reverse proxy with HTTPS and authentication
  (Authelia, Authentik, Caddy/nginx, Tailscale, etc.). Do not expose plain HTTP to the internet.
- Requests that change things (fetch, settings, deleting logs) are refused when the browser
  marks them as coming from another website, so a malicious page cannot trigger them.
- **Credentials are stored in plain text** in `.env` (and IMAP credentials, if you use them).
  Restrict the file (`chmod 600 .env`), never commit it, and use a dedicated app password for IMAP.
- Notification URLs (which often contain tokens) are stored in the local SQLite database.

## How it works

A headless Chromium (Playwright) logs in to the VertexOne-based portal, opens the account
summary page and reads the Highcharts series behind the consumption chart. Results are stored
in SQLite under `/app/data`. A Flask app serves the JSON API and the static dashboard, and
APScheduler runs the daily fetch.

```
backend/app.py        Flask API, scheduler, alerts, leak detection
backend/scraper.py    Playwright login + chart scraping
frontend/             Dashboard (index.html skin + app-core.js)
custom_components/    Home Assistant integration
```

## Troubleshooting

- Check the fetch log on the dashboard or `data/waterone.log`.
- When the scraper cannot find the login form or chart, it saves a screenshot to `data/`.
  These can contain your account details, so do not post them publicly without cropping.

## Disclaimer

This software is provided as is, without warranty (see [LICENSE](LICENSE)). It is not an official
WaterOne product, and usage figures shown here are not your bill. Automated access may be
restricted by the portal's terms of use; you are responsible for how you use it.

## License

[MIT](LICENSE)
