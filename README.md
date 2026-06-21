# Oranje Watch 🟠

Watches a single Nike national-team jersey page and pushes you a notification
the moment it comes back in stock. Built to run as an always-on Railway service.

Default target: **Netherlands 2026 Match (Authentic) Home, men's Medium.**
Change `PRODUCT_URL` and `SIZE` to watch anything else.

---

## How it decides "in stock"

Nike's storefront page loads fine from a datacenter (Railway) and embeds a
**colorway-level** status flag. When the kit is gone it says
`OUT_OF_STOCK_SEARCHABLE`; when it returns, that clears. The watcher reads that
flag and fires on the out→in transition.

Nike's **size-level** availability API is bot-walled (403) from datacenter IPs,
so out of the box the watcher can't prove *Medium specifically* is back — only
that the colorway restocked in **some** size. In practice national-team kits
usually restock across sizes together, so this is a strong early warning. When
it pings, open the link and confirm M is the size that's available.

Want true size-level precision? Set `PROXY_URL` to a residential proxy. The
watcher will then query Nike's GTIN API for your exact size and use that as the
authoritative signal, falling back to the colorway flag if the proxy call fails.

---

## Notifications — how they work

The watcher supports four channels; configure **at least one**. They're checked
on every alert, so you can run several at once.

### ntfy (recommended — free, no account)
ntfy is a tiny publish/subscribe push service.
1. Install the **ntfy** app (iOS/Android) or open https://ntfy.sh in a browser.
2. Subscribe to a **topic** — any string you choose, e.g. `oranje-watch-7f3a9c`.
   The topic name IS the secret: anyone who knows it can read/post to it, so
   make it long and random. There's no login.
3. Set `NTFY_TOPIC` to that exact string.
4. When the watcher POSTs to `https://ntfy.sh/<topic>`, ntfy pushes it to every
   subscribed device as a phone notification. Tapping it opens the Nike page.

### Pushover
One-time ~$5 app. Set `PUSHOVER_TOKEN` (create an app at pushover.net) and
`PUSHOVER_USER` (your user key). Sends high-priority pushes.

### Telegram
Create a bot via @BotFather → `TELEGRAM_TOKEN`. Get your chat id (message the bot,
then read `getUpdates`, or use @userinfobot) → `TELEGRAM_CHAT_ID`.

### Email (SMTP)
Set `SMTP_HOST`/`PORT`/`USER`/`PASS`/`FROM`/`TO`. For Gmail use an app password.
Email is the slowest to reach your lock screen; prefer ntfy/Pushover for "ASAP."

Verify whichever you picked:
```bash
python watcher.py --test-notify
```

---

## Run locally

```bash
pip install -r requirements.txt
cp .env.example .env          # edit it, set NTFY_TOPIC
set -a; source .env; set +a   # load env (bash). fish: see note below.
python watcher.py --test-notify
python watcher.py --once       # single pass, prints status
python watcher.py              # loop forever
```

fish (since you run fish): `for line in (grep -v '^#' .env | grep '='); set -gx (string split -m1 '=' $line); end`

---

## Deploy to Railway

1. Push this folder to a GitHub repo.
2. Railway → **New Project → Deploy from GitHub repo** → pick it.
   Railway reads `railway.json`, builds with Nixpacks, and runs `python watcher.py`
   as a worker (no public port needed).
3. **Variables** tab → add your env vars (at minimum `NTFY_TOPIC`; optionally
   `PRODUCT_URL`, `SIZE`, `POLL_INTERVAL`, `PROXY_URL`).
4. Deploy. Watch the **Deploy Logs** — you should see a `[check] in_stock=False`
   line every 5 minutes.

### State across redeploys (optional)
Each redeploy resets the ephemeral filesystem, so the watcher forgets whether it
already alerted (harmless — if it's in stock right after deploy, you just get one
alert). To persist: add a **Volume** mounted at `/data` and set
`STATE_FILE=/data/jersey_state.json`.

### Cron instead of always-on (optional, cheaper)
If you'd rather it run-and-exit every 5 minutes than stay resident, Railway
supports a **cron schedule** on the service (`*/5 * * * *`). Use that *with* a
mounted volume for `STATE_FILE` so dedupe survives between runs, and make sure
the process exits after one pass — run `python watcher.py --once` as the start
command. The always-on default is simpler and, for a tiny sleeping process,
costs only cents/month within the Hobby credit.

---

## Cost

A bare `requests` poller sleeping 99% of the time uses ~60–90 MB RAM and almost
no CPU — well inside Railway's Hobby monthly credit.

## Caveats (the honest list)

- **Colorway-level by default.** Fires on any-size restock unless you add a proxy.
- **If Nike starts returning 403** (datacenter wall tightens), you'll get one
  "watcher blocked" notification and checks go blind until you add `PROXY_URL`.
- **Page-shape risk.** If Nike changes their page JSON, parsing returns "could
  not read product JSON" in the logs — ping me and I'll re-point the parser.
- A restock of a hot kit can sell out in minutes. The notification links straight
  to the product page; be ready to move.
