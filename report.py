#!/usr/bin/env python3
"""ATL Airport District deals + events report.

Scrapes atldistrict.com via its sitemap and the JSON-LD embedded in each
offer/event detail page, then emails a Markdown report via Gmail SMTP.

Standard library only. Secrets come from env vars:
  GMAIL_USER          the Gmail address sending the report
  GMAIL_APP_PASSWORD  a Gmail App Password (not the account password)
  TO_EMAIL            the recipient address
Without them the report is written to report.md instead of emailed.
"""

import json
import os
import re
import smtplib
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from email.message import EmailMessage
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

BASE = "https://www.atldistrict.com"
SITEMAP_URL = BASE + "/sitemap.xml"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
}
MAX_WORKERS = 8

# Venue listing pages embed their full event calendar; used as a second
# source to catch events not yet in the sitemap.
VENUE_IDS = [2770, 2774, 1500, 102, 2756, 2838, 104, 1490]


def normalize_event_path(path):
    path = re.sub(r"^/?event/", "", urllib.parse.unquote(path).strip("/").lower())
    return path


def fetch(url, retries=3):
    last = None
    for attempt in range(retries):
        try:
            req = Request(url, headers=HEADERS)
            with urlopen(req, timeout=45) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except (HTTPError, URLError, TimeoutError) as exc:
            last = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"failed to fetch {url}: {last}")


def sitemap_urls(kind):
    xml = fetch(SITEMAP_URL)
    locs = re.findall(r"<loc>([^<]+)</loc>", xml)
    return sorted({loc for loc in locs if f"/{kind}/" in loc})


def jsonld_nodes(html):
    nodes = []
    for block in re.findall(
        r'<script type="application/ld\+json">(.*?)</script>', html, re.S
    ):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        graph = data.get("@graph", [data]) if isinstance(data, dict) else data
        for node in graph:
            if isinstance(node, dict):
                nodes.append(node)
    return nodes


def parse_day(value):
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def fmt_day(d):
    return d.strftime("%a %b %d, %Y")


def clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


# ---------------------------------------------------------------- deals

def scrape_offer(url):
    try:
        html = fetch(url)
    except RuntimeError as exc:
        return {"url": url, "error": str(exc)}
    product = next(
        (n for n in jsonld_nodes(html) if n.get("@type") == "Product"), None
    )
    if not product:
        return {"url": url, "error": "no Product JSON-LD found"}
    offer = product.get("offers") or {}
    business = (
        ((product.get("brand") or {}).get("name"))
        or ((offer.get("seller") or {}).get("name"))
        or "Unknown business"
    )
    location = offer.get("itemOffered")
    location = location[0] if isinstance(location, list) else location
    address = ""
    if isinstance(location, dict):
        addr = location.get("address") or {}
        address = ", ".join(
            clean(str(addr.get(k, "")))
            for k in ("streetAddress", "addressLocality", "addressRegion")
            if addr.get(k)
        )
    return {
        "url": url,
        "title": clean(product.get("name")),
        "business": clean(business),
        "address": address,
        "description": clean(product.get("description")),
        "valid_from": parse_day(offer.get("validFrom")),
        "valid_until": parse_day(offer.get("priceValidUntil")),
        "link": clean(location.get("url")) if isinstance(location, dict) else "",
    }


def scrape_offers():
    urls = sitemap_urls("offer")
    deals, errors = [], []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = [pool.submit(scrape_offer, u) for u in urls]
        for fut in as_completed(futures):
            result = fut.result()
            (errors if "error" in result else deals).append(result)
    return deals, errors, len(urls)


# ---------------------------------------------------------------- events

def scrape_event(url):
    try:
        html = fetch(url)
    except RuntimeError as exc:
        return {"url": url, "error": str(exc)}
    event = next((n for n in jsonld_nodes(html) if n.get("@type") == "Event"), None)
    if not event:
        return {"url": url, "error": "no Event JSON-LD found"}
    location = event.get("location") or {}
    organizer = event.get("organizer") or {}
    return {
        "url": url,
        "title": clean(event.get("name")),
        "venue": clean(location.get("name")) or clean(organizer.get("name")) or "",
        "description": clean(event.get("description")),
        "start": parse_day(event.get("startDate")),
        "end": parse_day(event.get("endDate")),
    }


def scrape_events(today):
    urls = sitemap_urls("event")
    known = {normalize_event_path(u.split("/event/", 1)[1]) for u in urls}
    extra = set()
    for vid in VENUE_IDS:
        try:
            html = fetch(f"{BASE}/listing/x/{vid}/")
        except RuntimeError:
            continue
        for path in re.findall(r'"url":"(/event/[^"]+?)"', html):
            if normalize_event_path(path) not in known:
                extra.add(BASE + path)
    urls = sorted(set(urls) | extra)
    events, errors = [], []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = [pool.submit(scrape_event, u) for u in urls]
        for fut in as_completed(futures):
            result = fut.result()
            (errors if "error" in result else events).append(result)
    seen, upcoming = set(), []
    for ev in events:
        end = ev["end"] or ev["start"]
        if not end or end < today:
            continue
        key = (ev["title"].lower(), str(ev["start"]), ev["venue"].lower())
        if key in seen:
            continue
        seen.add(key)
        upcoming.append(ev)
    upcoming.sort(key=lambda e: (e["start"], e["venue"].lower(), e["title"].lower()))
    return upcoming, errors, len(urls)


# ---------------------------------------------------------------- report

def build_report(deals, events, today):
    lines = [
        "# ATL Airport District — Deals & Events",
        "",
        f"_Report generated {fmt_day(today)} from "
        f"[atldistrict.com]({BASE}/plan-your-visit/eat-drink/deals/)_",
        "",
    ]

    lines += ["## Deals", ""]
    by_business = {}
    for deal in sorted(deals, key=lambda d: (d["business"].lower(), d["title"].lower())):
        by_business.setdefault(deal["business"], []).append(deal)
    for business, items in by_business.items():
        lines.append(f"### {business}")
        for deal in items:
            lines.append(f"**{deal['title']}**")
            if deal["address"]:
                lines.append(f"_{deal['address']}_")
            if deal["valid_from"] or deal["valid_until"]:
                lo = fmt_day(deal["valid_from"]) if deal["valid_from"] else "always"
                hi = fmt_day(deal["valid_until"]) if deal["valid_until"] else "no end"
                lines.append(f"Valid: {lo} – {hi}")
            if deal["description"]:
                lines.append(deal["description"])
            lines.append(f"[Details]({deal['url']})")
            lines.append("")
    lines += ["## Events (all upcoming)", ""]
    current_month = None
    for ev in events:
        month = ev["start"].strftime("%B %Y")
        if month != current_month:
            current_month = month
            lines += [f"### {month}", ""]
        when = fmt_day(ev["start"])
        if ev["end"] and ev["end"] != ev["start"]:
            when += f" – {fmt_day(ev['end'])}"
        line = f"- **{when}** — {ev['title']}"
        if ev["venue"]:
            line += f" @ {ev['venue']}"
        lines.append(line)
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------- email

def send_email(subject, body):
    msg = EmailMessage()
    msg["From"] = GMAIL_USER
    msg["To"] = TO_EMAIL
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as smtp:
        smtp.login(GMAIL_USER, GMAIL_APP_PASSWORD)
        smtp.send_message(msg)


GMAIL_USER = None
GMAIL_APP_PASSWORD = None
TO_EMAIL = None


def main():
    global GMAIL_USER, GMAIL_APP_PASSWORD, TO_EMAIL
    GMAIL_USER = os.environ.get("GMAIL_USER")
    GMAIL_APP_PASSWORD = os.environ.get("GMAIL_APP_PASSWORD")
    TO_EMAIL = os.environ.get("TO_EMAIL")

    today = date.today()
    deals, deal_errors, n_offer_urls = scrape_offers()
    events, event_errors, n_event_urls = scrape_events(today)
    report = build_report(deals, events, today)

    summary = (
        f"offers in sitemap: {n_offer_urls}, deals parsed: {len(deals)}, "
        f"deal errors: {len(deal_errors)} | "
        f"event urls in sitemap: {n_event_urls}, upcoming events: {len(events)}, "
        f"event errors: {len(event_errors)}"
    )
    print(summary)
    for err in (deal_errors + event_errors)[:5]:
        print("ERROR", err.get("url"), err.get("error"), file=sys.stderr)

    if GMAIL_USER and GMAIL_APP_PASSWORD and TO_EMAIL:
        send_email(
            f"ATL District Deals & Events — {fmt_day(today)}", report
        )
        print(f"emailed report to {TO_EMAIL}")
    else:
        with open("report.md", "w", encoding="utf-8") as fh:
            fh.write(report)
        print("secrets missing — wrote report.md instead of emailing")


if __name__ == "__main__":
    main()
