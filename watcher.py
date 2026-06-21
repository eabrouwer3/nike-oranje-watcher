#!/usr/bin/env python3
"""
Nike jersey stock watcher (single product, single size).

Why it's built this way
-----------------------
Nike's storefront page (www.nike.com/t/...) returns 200 even from a datacenter
IP like Railway, and embeds a JSON island (__NEXT_DATA__) with an authoritative
COLORWAY-level status flag: `selectedProduct.statusModifier`. When the kit is
gone it reads OUT_OF_STOCK_SEARCHABLE; when it returns, that flag clears.

Nike's SIZE-level availability API (api.nike.com/deliver/available_gtins) is
Akamai-walled and returns 403 from datacenter IPs, so we can't get true
per-size stock from Railway without a residential proxy. Therefore:

  * Default (no proxy): we watch the colorway flag. This fires when the kit
    restocks in ANY size. That's an early warning, not a Medium guarantee —
    when it pings, open the link and check that M is the size that's back.
  * If you set PROXY_URL (a residential proxy): we additionally hit the
    GTIN availability API for your exact size and use that as the authoritative
    signal, falling back to the colorway flag if the API call fails.

Run
---
  python watcher.py --test-notify   # verify notifications
  python watcher.py --once          # one pass, prints result
  python watcher.py                 # loop every POLL_INTERVAL seconds
"""

from __future__ import annotations
import argparse
import json
import os
import random
import re
import smtplib
import sys
import time
from email.message import EmailMessage
from pathlib import Path

import requests

# --------------------------------------------------------------------------- #
# Config (all overridable via Railway environment variables)
# --------------------------------------------------------------------------- #

PRODUCT_URL = os.environ.get(
    "PRODUCT_URL",
    "https://www.nike.com/t/netherlands-national-team-2026-match-home-mens-aero-fit-soccer-jersey-7RGW9aLk",
)
SIZE = os.environ.get("SIZE", "M")                       # men's medium
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "300"))   # 5 minutes
JITTER = int(os.environ.get("JITTER", "30"))             # +/- seconds of noise
REMIND_EVERY_HOURS = float(os.environ.get("REMIND_EVERY_HOURS", "6"))
STATE_FILE = Path(os.environ.get("STATE_FILE", "jersey_state.json"))
PROXY_URL = os.environ.get("PROXY_URL")                  # optional residential proxy
ALWAYS_TRY_API = os.environ.get("ALWAYS_TRY_API") == "1" # try size API even w/o proxy

OOS_TOKEN = "OUT_OF_STOCK"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
API_HEADERS = {
    "User-Agent": HEADERS["User-Agent"],
    "Accept": "application/json",
    "nike-api-caller-id": "nike:dotcom:browse:wall.client:2.0",
}


# --------------------------------------------------------------------------- #
# Parsing the storefront page
# --------------------------------------------------------------------------- #


def parse_pdp(html: str) -> dict | None:
    """Return {colorway_in_stock, size_gtin, price, title} or None if unparseable."""
    m = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
        html, re.S,
    )
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
        sp = data["props"]["pageProps"]["selectedProduct"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None

    status = sp.get("statusModifier") or ""
    colorway_in_stock = OOS_TOKEN not in status.upper()

    size_gtin = None
    for s in sp.get("sizes", []):
        if (s.get("label") or "").upper() == SIZE.upper():
            gtins = s.get("gtins") or []
            if gtins:
                size_gtin = gtins[0].get("gtin")
            break

    price = (sp.get("prices") or {}).get("currentPrice")
    title = sp.get("productInfo", {}).get("title") if isinstance(sp.get("productInfo"), dict) else None
    return {
        "colorway_in_stock": colorway_in_stock,
        "size_gtin": size_gtin,
        "price": price,
        "title": title or "Netherlands Match jersey",
    }


def check_size_api(gtin: str) -> bool | None:
    """Authoritative per-size check. Returns True/False, or None if blocked/failed.

    Only useful through a residential PROXY_URL; from a bare datacenter IP Nike
    returns 403 (Access Denied) and we return None to fall back to the colorway
    signal.
    """
    if not gtin:
        return None
    proxies = {"http": PROXY_URL, "https": PROXY_URL} if PROXY_URL else None
    url = (
        "https://api.nike.com/deliver/available_gtins/v3/"
        f"?filter=marketplace(US)&filter=language(en)&filter=gtins({gtin})"
    )
    try:
        r = requests.get(url, headers=API_HEADERS, proxies=proxies, timeout=20)
        if r.status_code != 200:
            return None
        objs = r.json().get("objects", [])
        for o in objs:
            if o.get("gtin") == gtin:
                return bool(o.get("available"))
        return None
    except (requests.RequestException, ValueError):
        return None


# --------------------------------------------------------------------------- #
# Notifications
# --------------------------------------------------------------------------- #


def notify(title: str, body: str, click: str | None = None) -> None:
    sent = []

    topic = os.environ.get("NTFY_TOPIC")
    if topic:
        base = os.environ.get("NTFY_SERVER", "https://ntfy.sh")
        h = {"Title": title, "Priority": "urgent", "Tags": "soccer,fire"}
        if click:
            h["Click"] = click
        try:
            requests.post(f"{base}/{topic}", data=body.encode(), headers=h, timeout=15)
            sent.append("ntfy")
        except requests.RequestException as e:
            print(f"[notify] ntfy failed: {e}", file=sys.stderr)

    pk, pu = os.environ.get("PUSHOVER_TOKEN"), os.environ.get("PUSHOVER_USER")
    if pk and pu:
        try:
            requests.post("https://api.pushover.net/1/messages.json",
                          data={"token": pk, "user": pu, "title": title,
                                "message": body, "priority": 1, "url": click or ""},
                          timeout=15)
            sent.append("pushover")
        except requests.RequestException as e:
            print(f"[notify] pushover failed: {e}", file=sys.stderr)

    tt, tc = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if tt and tc:
        try:
            text = f"*{title}*\n{body}" + (f"\n{click}" if click else "")
            requests.post(f"https://api.telegram.org/bot{tt}/sendMessage",
                          data={"chat_id": tc, "text": text, "parse_mode": "Markdown"},
                          timeout=15)
            sent.append("telegram")
        except requests.RequestException as e:
            print(f"[notify] telegram failed: {e}", file=sys.stderr)

    if os.environ.get("SMTP_HOST"):
        try:
            msg = EmailMessage()
            msg["Subject"], msg["From"], msg["To"] = title, os.environ["SMTP_FROM"], os.environ["SMTP_TO"]
            msg.set_content(body + (f"\n\n{click}" if click else ""))
            with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT", "587"))) as s:
                s.starttls()
                if os.environ.get("SMTP_USER"):
                    s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASS"])
                s.send_message(msg)
            sent.append("email")
        except Exception as e:  # noqa: BLE001
            print(f"[notify] email failed: {e}", file=sys.stderr)

    if sent:
        print(f"[notify] sent via {', '.join(sent)}: {title}")
    else:
        print(f"[notify] NO CHANNEL CONFIGURED. Would have sent: {title} | {body}",
              file=sys.stderr)


# --------------------------------------------------------------------------- #
# State + main loop
# --------------------------------------------------------------------------- #


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except json.JSONDecodeError:
            pass
    return {}


def save_state(state: dict) -> None:
    try:
        STATE_FILE.write_text(json.dumps(state, indent=2))
    except OSError as e:
        print(f"[state] could not persist: {e}", file=sys.stderr)


def run_once(state: dict) -> None:
    now = time.time()
    try:
        r = requests.get(PRODUCT_URL, headers=HEADERS, timeout=25)
    except requests.RequestException as e:
        print(f"[fetch] error: {e}", file=sys.stderr)
        return

    if r.status_code in (403, 429):
        print(f"[fetch] BLOCKED {r.status_code} — datacenter IP wall. Consider PROXY_URL.")
        # warn once so you know the watcher is effectively blind
        if not state.get("warned_blocked"):
            notify("⚠️ Jersey watcher blocked",
                   f"Nike returned {r.status_code}. The watcher can't see stock until "
                   f"you add a PROXY_URL. (This message sends once.)", PRODUCT_URL)
            state["warned_blocked"] = True
            save_state(state)
        return
    if r.status_code != 200:
        print(f"[fetch] HTTP {r.status_code}")
        return
    state.pop("warned_blocked", None)

    info = parse_pdp(r.text)
    if not info:
        print("[parse] could not read product JSON (page layout may have changed)")
        return

    # Prefer authoritative size-level signal when available; else colorway flag.
    size_result = None
    if PROXY_URL or ALWAYS_TRY_API:
        size_result = check_size_api(info["size_gtin"])

    if size_result is not None:
        in_stock = size_result
        basis = f"size {SIZE} (API)"
    else:
        in_stock = info["colorway_in_stock"]
        basis = "colorway (page flag)"

    print(f"[check] in_stock={in_stock} via {basis} | "
          f"gtin={info['size_gtin']} price=${info['price']}")

    prev_in = state.get("in_stock", False)
    last_alert = state.get("last_alert", 0)

    if in_stock:
        transitioned = not prev_in
        stale = REMIND_EVERY_HOURS > 0 and (now - last_alert) > REMIND_EVERY_HOURS * 3600
        if transitioned or stale:
            qualifier = "" if "API" in basis else " (any size — verify M!)"
            notify(
                title=f"🟠 Oranje back in stock{qualifier}",
                body=f"{info['title']} — ${info['price']}. Basis: {basis}. GO.",
                click=PRODUCT_URL,
            )
            state["last_alert"] = now
        state["in_stock"] = True
    else:
        state["in_stock"] = False

    state["last_check"] = now
    save_state(state)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--test-notify", action="store_true")
    args = ap.parse_args()

    if args.test_notify:
        notify("🟠 Test", "Jersey watcher notifications are working.", PRODUCT_URL)
        return

    state = load_state()
    if args.once:
        run_once(state)
        return

    print(f"Watching {PRODUCT_URL}\n  size={SIZE} interval={POLL_INTERVAL}s "
          f"proxy={'yes' if PROXY_URL else 'no'}")
    while True:
        try:
            run_once(state)
        except Exception as e:  # noqa: BLE001 — never let the loop die
            print(f"[loop] unexpected: {e}", file=sys.stderr)
        time.sleep(POLL_INTERVAL + random.randint(-JITTER, JITTER))


if __name__ == "__main__":
    main()
