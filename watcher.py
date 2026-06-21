#!/usr/bin/env python3
"""
Nike jersey stock watcher — multi-target, size-aware, Resend email alerts.

The truth problem (read this)
-----------------------------
Nike's storefront page embeds a STYLE-level flag (selectedProduct.statusModifier:
OUT_OF_STOCK_SEARCHABLE vs BUYABLE_BUY). For "Nike By You" custom jerseys this
flag LIES about your specific size: a style can read BUYABLE_BUY while your
Medium is gone. The only per-size truth is Nike's GTIN availability API
(api.nike.com/deliver/available_gtins/v2), which is Akamai-blocked (403) from
datacenter IPs but works from a residential IP or through a residential proxy.

So:
  * size API reachable (residential IP, or PROXY_URL set, or ALWAYS_TRY_API=1
    from a residential host) -> we use TRUE per-size availability. Trustworthy.
  * size API blocked (bare datacenter / Railway) -> we fall back to the style
    flag and label the alert UNVERIFIED. Treat it as "go look", not "M is back".

A seed-on-first-run guard means a target that is already BUYABLE_BUY at startup
(the Stadium) records a baseline silently and only alerts on a later CHANGE.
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
# Targets — your two exact URLs. Override with PRODUCT_URL to watch one custom
# URL instead. GTIN is auto-read from the page each run; the baked value is only
# a fallback if parsing the size list fails.
# --------------------------------------------------------------------------- #

DEFAULT_TARGETS = [
    {
        "key": "match_authentic_custom",
        "label": "Match AUTHENTIC custom (primary)",
        "url": "https://www.nike.com/t/netherlands-2026-27-match-home-mens-aero-fit-soccer-authentic-custom-jersey-by-you-7RGW9aLk/NN203948230-CUS",
        "gtin_fallback": "00191447995063",
    },
    {
        "key": "stadium_replica_custom",
        "label": "Stadium REPLICA custom (backup)",
        "url": "https://www.nike.com/t/netherlands-2026-stadium-home-mens-dri-fit-soccer-replica-jersey-custom-jersey-by-you-3FCEyhL8/NN203948239-CUS",
        "gtin_fallback": "00191447995124",
    },
]

SIZE = os.environ.get("SIZE", "M")
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "300"))
JITTER = int(os.environ.get("JITTER", "30"))
REMIND_EVERY_HOURS = float(os.environ.get("REMIND_EVERY_HOURS", "6"))
STATE_FILE = Path(os.environ.get("STATE_FILE", "jersey_state.json"))
PROXY_URL = os.environ.get("PROXY_URL")
ALWAYS_TRY_API = os.environ.get("ALWAYS_TRY_API") == "1"

OOS_TOKEN = "OUT_OF_STOCK"

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
API_HEADERS = {
    "User-Agent": HEADERS["User-Agent"],
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
    "nike-api-caller-id": "nike:dotcom:browse:wall.client:2.0",
}


def targets() -> list[dict]:
    one = os.environ.get("PRODUCT_URL")
    if one:
        return [{"key": "custom", "label": "watched jersey", "url": one, "gtin_fallback": None}]
    return DEFAULT_TARGETS


# --------------------------------------------------------------------------- #
# Parsing + checks
# --------------------------------------------------------------------------- #


def parse_pdp(html: str) -> dict | None:
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    if not m:
        return None
    try:
        sp = json.loads(m.group(1))["props"]["pageProps"]["selectedProduct"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None
    status = (sp.get("statusModifier") or "").upper()
    gtin = None
    for s in sp.get("sizes", []):
        if (s.get("label") or "").upper() == SIZE.upper():
            g = s.get("gtins") or []
            gtin = g[0].get("gtin") if g else None
            break
    return {
        "style_buyable": OOS_TOKEN not in status,   # style-level flag (can lie per-size)
        "status_raw": status or "(none)",
        "size_gtin": gtin,
        "price": (sp.get("prices") or {}).get("currentPrice"),
        "title": (sp.get("productInfo") or {}).get("title") if isinstance(sp.get("productInfo"), dict) else None,
    }


def check_size_api(gtin: str | None) -> bool | None:
    """TRUE per-size availability via Nike v2 GTIN API. None if blocked/failed."""
    if not gtin:
        return None
    proxies = {"http": PROXY_URL, "https": PROXY_URL} if PROXY_URL else None
    url = ("https://api.nike.com/deliver/available_gtins/v2/"
           f"?filter=marketplace(US)&filter=language(en)&filter=gtins({gtin})")
    try:
        r = requests.get(url, headers=API_HEADERS, proxies=proxies, timeout=20)
        if r.status_code != 200:
            return None
        for o in r.json().get("objects", []):
            if o.get("gtin") == gtin:
                return bool(o.get("available"))
    except (requests.RequestException, ValueError):
        return None
    return None


# --------------------------------------------------------------------------- #
# Notifications (Resend primary; optional extras)
# --------------------------------------------------------------------------- #


def notify(title: str, body: str, click: str | None = None) -> None:
    sent = []
    rk = os.environ.get("RESEND_API_KEY")
    if rk:
        sender = os.environ.get("RESEND_FROM", "Oranje Watch <onboarding@resend.dev>")
        to = [t.strip() for t in os.environ.get("RESEND_TO", "").split(",") if t.strip()]
        if not to:
            print("[notify] RESEND_API_KEY set but RESEND_TO is empty", file=sys.stderr)
        else:
            link = f'<p><a href="{click}">{click}</a></p>' if click else ""
            try:
                rr = requests.post("https://api.resend.com/emails",
                    headers={"Authorization": f"Bearer {rk}", "Content-Type": "application/json"},
                    json={"from": sender, "to": to, "subject": title,
                          "html": f"<p>{body}</p>{link}",
                          "text": body + (f"\n\n{click}" if click else "")}, timeout=15)
                if rr.status_code in (200, 201):
                    sent.append("resend")
                else:
                    print(f"[notify] resend HTTP {rr.status_code}: {rr.text[:300]}", file=sys.stderr)
            except requests.RequestException as e:
                print(f"[notify] resend failed: {e}", file=sys.stderr)

    pk, pu = os.environ.get("PUSHOVER_TOKEN"), os.environ.get("PUSHOVER_USER")
    if pk and pu:
        try:
            requests.post("https://api.pushover.net/1/messages.json",
                data={"token": pk, "user": pu, "title": title, "message": body,
                      "priority": 1, "url": click or ""}, timeout=15)
            sent.append("pushover")
        except requests.RequestException as e:
            print(f"[notify] pushover failed: {e}", file=sys.stderr)

    tt, tc = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if tt and tc:
        try:
            text = f"*{title}*\n{body}" + (f"\n{click}" if click else "")
            requests.post(f"https://api.telegram.org/bot{tt}/sendMessage",
                data={"chat_id": tc, "text": text, "parse_mode": "Markdown"}, timeout=15)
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

    print(f"[notify] sent via {', '.join(sent)}: {title}" if sent
          else f"[notify] NO CHANNEL CONFIGURED. Would send: {title} | {body}",
          file=sys.stderr if not sent else sys.stdout)


# --------------------------------------------------------------------------- #
# State + loop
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


def check_target(t: dict, state: dict) -> None:
    now = time.time()
    st = state.setdefault(t["key"], {})
    try:
        r = requests.get(t["url"], headers=HEADERS, timeout=25)
    except requests.RequestException as e:
        print(f"[{t['key']}] fetch error: {e}", file=sys.stderr)
        return

    if r.status_code in (403, 429):
        print(f"[{t['key']}] BLOCKED {r.status_code}")
        return
    if r.status_code != 200:
        print(f"[{t['key']}] HTTP {r.status_code}")
        return

    info = parse_pdp(r.text)
    if not info:
        print(f"[{t['key']}] could not parse product JSON")
        return

    gtin = info["size_gtin"] or t.get("gtin_fallback")
    size_truth = check_size_api(gtin) if (PROXY_URL or ALWAYS_TRY_API) else None

    if size_truth is not None:
        in_stock, verified, basis = size_truth, True, f"size {SIZE} API"
    else:
        in_stock, verified, basis = info["style_buyable"], False, f"style flag {info['status_raw']}"

    print(f"[{t['key']}] in_stock={in_stock} verified={verified} via {basis} "
          f"gtin={gtin} price=${info['price']}")

    # Seed on first sight: record baseline, never alert on the very first observation.
    if "in_stock" not in st:
        st.update(in_stock=in_stock, seeded_at=now, last_status=basis)
        save_state(state)
        return

    prev_in = st.get("in_stock", False)
    last_alert = st.get("last_alert", 0)
    if in_stock:
        transitioned = not prev_in
        stale = (REMIND_EVERY_HOURS > 0 and last_alert > 0
                 and (now - last_alert) > REMIND_EVERY_HOURS * 3600)
        if transitioned or stale:
            tag = "" if verified else "  ⚠️ UNVERIFIED (style flag — confirm Medium yourself)"
            notify(
                title=f"🟠 {t['label']}: {SIZE} {'AVAILABLE' if verified else 'maybe available'}",
                body=(f"{t['label']} — Netherlands {SIZE}, ${info['price']}.\n"
                      f"Signal: {basis}.{tag}\nGO build & check out."),
                click=t["url"],
            )
            st["last_alert"] = now
    st["in_stock"] = in_stock
    st["last_status"] = basis
    st["last_check"] = now
    save_state(state)


def run_once(state: dict) -> None:
    for t in targets():
        check_target(t, state)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--test-notify", action="store_true")
    args = ap.parse_args()
    if args.test_notify:
        notify("🟠 Test", "Jersey watcher notifications are working.", DEFAULT_TARGETS[0]["url"])
        return
    state = load_state()
    if args.once:
        run_once(state)
        return
    print(f"Watching {len(targets())} target(s), size={SIZE}, interval={POLL_INTERVAL}s, "
          f"size-API={'on' if (PROXY_URL or ALWAYS_TRY_API) else 'off (style-flag fallback)'}")
    while True:
        try:
            run_once(state)
        except Exception as e:  # noqa: BLE001
            print(f"[loop] unexpected: {e}", file=sys.stderr)
        time.sleep(POLL_INTERVAL + random.randint(-JITTER, JITTER))


if __name__ == "__main__":
    main()
