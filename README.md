# WaterOne Usage Monitor

A self-hosted dashboard for **WaterOne** (Johnson County, Kansas) customers. It logs in to
your [myaccount.waterone.org](https://myaccount.waterone.org) account once a day, saves your
daily and hourly water usage to a local SQLite database, and shows it on a dark, mobile-friendly
dashboard, with alerts when something looks wrong.

> **Unofficial.** This project is not affiliated with, endorsed by, or supported by WaterOne or
> VertexOne. It reads the same pages you see when you log in, so it **may break without notice**
> whenever the portal changes.

<!-- Screenshots: add images to docs/ and reference them here -->
<!-- ![Dashboard](docs/dashboard.png) -->
<!-- ![Leak watch](docs/leak-watch.png) -->

## Features

- **Daily and hourly usage.** Daily totals plus hour-by-hour detail, with average temperature
  overlaid where the portal provides it. Backfills all the history the portal still has.
- **Leak watch.** Learns your household's normal overnight baseline and flags a run of nights
  sitting well above it, the usual sign of a running toilet or a leak.
- **Cost and budget.** Enter your rate per 1,000 gallons and a monthly goal to see dollars,
  month-to-date pace and a projected month total.
  *Note:* WaterOne bills in tiers (and adds fixed meter charges), so a single flat rate is an
  estimate. Use your blended rate from a recent bill for the closest result.
- **Pattern map.** A heatmap of usage by hour and day so routines (irrigation, laundry) stand out.
- **Records.** Highest and lowest days, streaks and other personal bests.
- **CSV export** of daily and hourly data.
- **Alerts** via [ntfy](https://ntfy.sh) and/or a Discord webhook for high-usage days, possible
  leaks and failed fetches.
- Scheduled daily fetch with automatic retries, configurable from the Settings page.

Your account number and meter ID are read from the portal after login; there is nothing to
look up or configure beyond your username and password.

## Quick start (Docker Compose)

1. Create a folder and download `docker-compose.yml` and `.env.example` into it.
2. Copy the env file and fill in your WaterOne login:

   ```bash
   cp .env.example .env
   ```

3. Start it:

   ```bash
   docker compose up -d
   ```

4. Open `http://<your-server>:5050`, then press **Fetch now** (or wait for the daily schedule).
   The first run backfills as much history as the portal offers.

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
- The ntfy token and Discord webhook URL are stored in the local SQLite database.

## How it works

A headless Chromium (Playwright) logs in to the VertexOne-based portal, opens the account
summary page and reads the Highcharts series behind the consumption chart. Results are stored
in SQLite under `/app/data`. A Flask app serves the JSON API and the static dashboard, and
APScheduler runs the daily fetch.

```
backend/app.py        Flask API, scheduler, alerts, leak detection
backend/scraper.py    Playwright login + chart scraping
frontend/             Dashboard (index.html skin + app-core.js)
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
