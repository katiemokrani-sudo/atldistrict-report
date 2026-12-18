# atldistrict-report

Scrapes the [ATL Airport District](https://www.atldistrict.com/) website and
emails a Markdown report with the current **District Deals** and **all upcoming
events**. Runs automatically every **Monday and Thursday at 8:00 AM US Eastern**
via GitHub Actions.

## How it works

- Reads `sitemap.xml`, which lists every offer and event page.
- Fetches each page and parses the structured JSON-LD embedded in it
  (no fragile HTML scraping).
- Deals: title, business, address, validity dates, description.
- Events: title, venue, dates, description — deduplicated, sorted, upcoming only.
- Emails the report via Gmail SMTP. No third-party packages (stdlib only).

## One-time setup

1. **Gmail App Password** — the report is sent from your Gmail account:
   - Google Account → Security → 2-Step Verification must be on.
   - Then Google Account → Security → App passwords → create one for "Mail".
   - Copy the 16-character password.
2. **Repo secrets** — Settings → Secrets and variables → Actions → New repository secret:
   - `GMAIL_USER` — your Gmail address (the sender)
   - `GMAIL_APP_PASSWORD` — the 16-character app password
   - `TO_EMAIL` — the address that receives the report
3. **Enable Actions** — Settings → Actions → General → allow all actions
   (default on most accounts).

## Running it

- Automatically: Mondays and Thursdays, 8:00 AM Eastern
  (`cron: 0 13 * * 1,4` — reads as 9:00 AM during daylight saving time).
- Manually: Actions → ATL District report → Run workflow.

Each run logs a one-line summary (counts of deals/events/errors) and uploads
`report.md` as an artifact.

## Customization

- Schedule or time: edit the `cron` line in
  [`.github/workflows/report.yml`](.github/workflows/report.yml).
- Recipient: change the `TO_EMAIL` secret.
- To test locally: `python report.py` (writes `report.md` when the email
  secrets are absent).
