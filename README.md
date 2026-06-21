# Oranje Watch 🟠

Watches Nike "Nike By You" custom Netherlands jerseys and emails you (via Resend)
when your size comes back. Ships watching **two** targets:

- **Primary:** Match (authentic) custom — currently OUT OF STOCK.
- **Backup:** Stadium (replica) custom — page says buyable, but Medium isn't
  actually available (a Nike rep confirmed). See "The truth problem" below.

Size defaults to **M**. Change with `SIZE`.

---

## The truth problem (read this first)

Nike's page carries a **style-level** flag (`OUT_OF_STOCK_SEARCHABLE` vs
`BUYABLE_BUY`). For custom "By You" jerseys this flag is unreliable per-size: a
style can read BUYABLE while your Medium is gone — exactly what happened with the
Stadium backup. The only **per-size truth** is Nike's GTIN availability API, and:

- From a **residential IP** (your homelab) it works → set `ALWAYS_TRY_API=1` for
  TRUE Medium detection on both jerseys.
- From a **datacenter** (Railway) it's Akamai-blocked (403). Your options there:
  add a residential `PROXY_URL` for truth, or accept **UNVERIFIED** alerts based
  on the style flag (treat them as "go look", not "M is back").

The watcher uses the API truth whenever it can reach it, and clearly labels any
alert that fell back to the style flag as `⚠️ UNVERIFIED`.

**Recommendation:** for these specific custom jerseys, run it on your homestead
box with `ALWAYS_TRY_API=1`. Residential IP = accurate, free, no proxy. Railway
is fine only if you add a residential proxy.

A **seed-on-first-run** guard records each target's baseline silently on the
first check, so the already-buyable Stadium won't false-fire — you only get
alerted on a real change after that.

---

## Notifications — Resend

Set `RESEND_API_KEY`, `RESEND_TO`, `RESEND_FROM`. Resend only sends from a
verified domain; the default `onboarding@resend.dev` needs no setup but only
delivers to the email on your own Resend account. Verify a domain to alert
others. Test first:

```bash
python watcher.py --test-notify
```

Pushover / Telegram / SMTP remain as optional extra channels (set their vars and
they fire alongside Resend) — handy if you want a faster-than-email push.

---

## Run locally / on your homelab (recommended)

```bash
pip install -r requirements.txt
cp .env.example .env          # set RESEND_*; set ALWAYS_TRY_API=1 on residential
set -a; source .env; set +a   # bash
python watcher.py --test-notify
python watcher.py --once       # one pass, prints status per target
python watcher.py              # loop forever
```

fish: `for line in (grep -v '^#' .env | grep '='); set -gx (string split -m1 '=' $line); end`

Keep it alive with systemd, a tmux session, or a tiny Docker container.

---

## Deploy to Railway

1. Push this folder to a GitHub repo.
2. Railway → **New Project → Deploy from GitHub repo**. It reads `railway.json`,
   builds with Nixpacks, runs `python watcher.py` as a worker (no port needed).
3. **Variables** tab: `RESEND_API_KEY`, `RESEND_TO`, `RESEND_FROM`. For accurate
   per-size checks add `PROXY_URL` (residential). Without it, alerts are
   UNVERIFIED style-flag early-warnings.
4. Deploy; watch logs for `[match_authentic_custom] in_stock=... verified=...`
   every 5 minutes.

Persist dedupe across redeploys: add a Volume at `/data`, set
`STATE_FILE=/data/jersey_state.json`.

---

## Caveats

- **Custom jerseys + datacenter = UNVERIFIED only.** The style flag can't prove
  Medium. Use a residential IP/proxy for truth.
- **If Nike 403s the page**, that target logs BLOCKED and is skipped that pass.
- **Page-shape risk.** "could not parse product JSON" in logs = Nike changed the
  layout; ping me to re-point the parser.
- A hot kit sells out fast; the email links straight to the build page.
