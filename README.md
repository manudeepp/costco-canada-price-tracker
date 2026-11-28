# Costco Canada Price-Drop & Receipt Tracker

A **100% self-hosted, privacy-first** Costco receipt parser, price-adjustment monitor, analytics dashboard, and cross-device **Progressive Web App (PWA)**.

Drop your Costco receipt PDFs from any phone or computer, parse items locally using **Ollama** (your receipts never leave your home server), monitor daily warehouse sales, and get email alerts + a mobile-ready dashboard with direct offer links and offline-cached receipt PDFs for the Costco customer service desk.

> **Regional Support Notice (Canada First):**
> This project is currently **optimized for Costco Canada**—specifically **Eastern Canada** ([cocoeast.ca](https://cocoeast.ca/)) and **Western Canada** ([cocowest.ca](https://cocowest.ca/)). If you are in the US or another country, see [Adapting for Other Regions](#adapting-for-other-regions) to point the scraper and regex at a deals site for your region.

---

## Key Features

### Receipt Processing & Automation (`engine/`)
- **Automatic Inbox Watcher (`watcher.py`):** Polls `inbox/` continuously as a `systemd` service and triggers parsing as soon as a PDF finishes uploading.
- **Local LLM Parsing (`process_inbox.py`):** Uses `pdfplumber` + your chosen **Ollama** model to extract `item_id`, `name`, and `final_price`—automatically folding Costco instant savings lines (e.g., `TPD/2787419 12.00-`) into the parent item.
- **Refund Receipt Intercept:** Automatically detects `APPROVED - REFUND` PDFs, matches refunded items against active receipts, archives compressed refund PDFs, and stops tracking returned items.
- **30-Day & 90-Day Price Matcher (`price_matcher.py`):** Runs daily via `cron` and after every upload, checking your active items against recent regional Costco sale posts, deduplicating alerts, archiving receipts older than 90 days, and emailing direct links + bill numbers.

### Cross-Device Dashboard, PWA & Settings UI (`web/`)
- **Separated 30-Day vs. 90-Day Opportunities:**
  - **30-Day Instant Price Adjustments:** Show the receipt PDF at customer service for an immediate refund of the difference.
  - **90-Day Return & Rebuy Matches:** Buy at the new sale price and return using the older receipt PDF.
- **Actionable Controls on Every Drop:** **View Receipt PDF** (with offline Service Worker caching for weak warehouse signal), **View Deal Post ↗**, **Claim Price Match**, **Mark Full Return**, and **Ignore / Unignore**.
- **Visual Analytics & Period Filters:**
  - Filter by **All Time**, **This Year**, **Last 30 Days**, **This Month**, **Last 7 Days**, or any specific **`YYYY-MM` month**.
  - **Gross vs. Net Spend** tracking (accounting separately for full item returns and claimed price adjustments).
  - **Bar Charts** (Gross vs. Net Spend & Refunds), **Price-Tier Breakdown**, **Shopping Day-of-Week Cadence**, **Top 5 Single Costliest Purchases**, **Top 10 Repeat Purchases**, **Personal Price-Change Detector**, and **Scanned Refund PDF Audit**.
- **Built-In Settings UI (No SSH Needed):**
  - Live **Ollama model discovery** (`GET /api/tags`) to pick which local model handles receipt parsing vs. categorization/deal tasks, plus a live model tester.
  - One-click **Costco East (`cocoeast.ca`) / Costco West (`cocowest.ca`)** presets + **Test Scraper Live** preview.
  - Masked **Gmail App Password** config + **Send Test Email** button.
- **Works on Every Device:** Installable PWA on **Android, iPhone/iPad, Mac, Windows, and Linux** with Android **Share Sheet (`Share → CostcoTracker`)** PDF upload support.

---

## Repository Structure

```text
costco-canada-price-tracker/
├── .gitignore
├── requirements.txt
├── README.md
├── engine/                           # Core watcher, PDF/LLM parser & daily scraper
│   ├── .env.example
│   ├── costco-watcher.service.example
│   └── scripts/
│       ├── config.py                 # .env loader, timestamped logging, file locks, atomic JSON I/O
│       ├── email_util.py             # Gmail SMTP notification helper
│       ├── watcher.py                # Continuous inbox folder monitor
│       ├── process_inbox.py          # PDF extraction, refund intercept, Ollama JSON parsing, Ghostscript
│       └── price_matcher.py          # 30/90-day tracking, regional scraper, alerting & archiving
└── web/                              # Cross-device Python REST API & PWA dashboard
    ├── .env.example
    ├── costco-web.service.example
    ├── run.sh
    ├── app/
    │   ├── auth.py                   # PIN/password auth, signed HttpOnly cookies, Tailscale header auth
    │   ├── server.py                 # Threaded HTTP/REST API, PDF streaming & Android Share Target
    │   ├── settings_service.py       # Safe .env editor, Ollama /api/tags discovery & live scraper test
    │   └── tracker_service.py        # Receipts, 30d/90d split, analytics, PDF upload & claim actions
    └── static/
        ├── index.html
        ├── styles.css
        ├── app.js
        ├── manifest.json
        ├── sw.js
        └── icon.svg
```

---

## Prerequisites

- **Linux / Ubuntu server** (`systemd` + `cron`)
- **Python 3.10+**
- **Ghostscript (`gs`)** for compressing archived receipt PDFs:
  ```bash
  sudo apt update && sudo apt install -y ghostscript
  ```
- **Ollama** installed on the server (or another machine on your LAN/Tailnet):
  ```bash
  curl -fsSL https://ollama.com/install.sh | sh
  ```
- **Gmail account with a Google App Password** (requires 2-Step Verification enabled) for email alerts.
- **Tailscale** (free personal plan) for private HTTPS access from anywhere without opening router ports.

---

## Installation & Server Setup

### 1. Clone & Install Dependencies

```bash
git clone https://github.com/YOUR_USERNAME/costco-canada-price-tracker.git
cd costco-canada-price-tracker

python3 -m venv venv
./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r requirements.txt
```

### 2. Pull a Local LLM in Ollama

```bash
# Recommended default (strong JSON & discount subtraction accuracy)
ollama pull qwen2.5-coder:14b

# Lighter / faster alternatives if you have less RAM/VRAM
ollama pull qwen2.5:7b
ollama pull llama3.1:8b
```

Verify installed models at any time with `ollama list`. You can switch models per task later right inside the Web UI's **Settings** tab.

### 3. Configure `.env` Files

Create both `.env` files from the templates and lock down their permissions immediately:

```bash
cp engine/.env.example engine/.env
cp web/.env.example web/.env
chmod 600 engine/.env web/.env
```

Edit **`engine/.env`**:
- Set `SMTP_SENDER`, `SMTP_PASSWORD` (your 16-character Google App Password), and `SMTP_RECEIVER`.
- Set `COSTCO_BASE_DIR`, `INBOX_DIR`, `PROCESSED_DIR`, `DATA_DIR`, `ARCHIVE_DIR`, `ALERTS_FILE`, `BLACKLIST_FILE`, `IGNORED_FILE`, `CLAIMED_FILE`, and `PYTHON_BIN` to match your cloned folder path.
- Choose your Canadian region:
  - **Costco East Canada:** `COCOEAST_BASE_URL=https://cocoeast.ca/`, `SCRAPER_PATH_PREFIX=/costco-`
  - **Costco West Canada:** `COCOEAST_BASE_URL=https://cocowest.ca/`, `SCRAPER_PATH_PREFIX=/`

Edit **`web/.env`**:
- Set `COSTCO_TRACKER_DIR` to the full path of `engine/`.
- Change `APP_ACCESS_PIN` to a strong PIN or passphrase.

Restrict directory permissions so only your Linux user can read personal receipts and credentials:

```bash
mkdir -p engine/inbox engine/data engine/processed engine/archive
chmod 700 . engine engine/scripts engine/inbox engine/data engine/processed engine/archive web web/app web/static
chmod 600 engine/scripts/*.py web/app/*.py
```

### 4. Start Background Services (`systemd` + `cron`)

Copy and customize the two service templates (replacing `YOUR_LINUX_USER` and `/path/to/...` with your user and install path):

```bash
sudo cp engine/costco-watcher.service.example /etc/systemd/system/costco-watcher.service
sudo cp web/costco-web.service.example /etc/systemd/system/costco-web.service
sudo nano /etc/systemd/system/costco-watcher.service
sudo nano /etc/systemd/system/costco-web.service

sudo systemctl daemon-reload
sudo systemctl enable --now costco-watcher.service costco-web.service
systemctl status costco-watcher.service costco-web.service --no-pager
```

Schedule the daily price-drop check with `crontab -e` (e.g., daily at 12:00 PM):

```cron
0 12 * * * /path/to/costco-canada-price-tracker/venv/bin/python3 /path/to/costco-canada-price-tracker/engine/scripts/price_matcher.py >> /path/to/costco-canada-price-tracker/engine/matcher.log 2>&1
```

---

## Private Remote Access with Tailscale (Step-by-Step)

Using **Tailscale** keeps your web app completely off the public internet (zero router port forwarding), while giving you a valid HTTPS `*.ts.net` URL that works from home Wi-Fi or cellular data inside Costco.

### 1. Install Tailscale on the Server

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
```

Open the printed login link to connect the server to your Tailscale account.
- **Important tip:** In the [Tailscale Machines console](https://login.tailscale.com/admin/machines), click **`...` → Disable key expiry** on your server so it stays connected permanently without timing out after 180 days.

### 2. Enable MagicDNS & HTTPS Certificates

In the [Tailscale DNS settings](https://login.tailscale.com/admin/dns):
1. Ensure **MagicDNS** is enabled.
2. Scroll to **HTTPS Certificates** and click **Enable HTTPS**.

### 3. Expose the Web App Privately Over HTTPS

Run on your Ubuntu server:

```bash
sudo tailscale serve --bg 8000
```

Check your active URL anytime with:

```bash
tailscale serve status
# Example output:
# https://your-server.your-tailnet.ts.net (tailnet only)
# |-- / proxy http://127.0.0.1:8000
```

> **Security Tip:** Always use **`tailscale serve`** (private to your tailnet) and **never** `tailscale funnel` (which exposes a service to the entire public internet).

---

## Sharing Access With a Partner / Family Member (Separate Tailscale Account)

If a partner or family member creates **their own Tailscale account**, you have two ways to let them add this server and open the app:

### Option A: Invite Them Into Your Tailnet *(Recommended for Households)*
Tailscale's Free Personal plan allows **up to 3 users** in one tailnet:
1. Go to **Tailscale Admin Console → Users → Invite users** and invite their email.
2. They accept the invite using their **own** Google/Apple/Microsoft login and install the Tailscale app on their phone/laptop.
3. They turn Tailscale **ON** and open `https://your-server.your-tailnet.ts.net` directly. MagicDNS and HTTPS certificates work automatically with zero extra setup.

### Option B: Node Sharing *(Keep Completely Separate Tailscale Accounts)*
If they want to stay in their own independent Tailscale account and only see this single server (not your other machines):
1. Go to **Tailscale Admin Console → Machines**, click **`...` → Share...** next to your server, and copy the share link (or send an email invite).
2. They open the link while signed into **their own** Tailscale account and click **Accept**.
3. Your server now appears in their Tailscale client device list!
4. Have them turn Tailscale **ON** (with **MagicDNS / Accept DNS** enabled in Tailscale settings) and open the shared HTTPS URL `https://your-server.your-tailnet.ts.net` (or the server's `100.x.y.z` Tailscale IP).
5. **Optional passwordless Tailscale login:** In the Web UI **Settings** tab (or `web/.env`), you can set `TRUST_TAILSCALE_HEADER=true` and add both emails to `ALLOWED_TAILSCALE_USERS`. When accessed through `tailscale serve`, Tailscale passes the verified `Tailscale-User-Login` header so authorized household members are signed in cleanly.

---

## Installing & Using on Every Device (Android, iPhone, Mac, Windows)

1. Install the **Tailscale** app on the device, sign in, and switch Tailscale **ON**.
2. Open `https://your-server.your-tailnet.ts.net` in Chrome (Android/Windows/Mac) or Safari (iPhone/iPad/Mac) and enter your `APP_ACCESS_PIN`.
3. **Install as an App (PWA):**
   - **Android (Chrome):** Tap **`⋮` → Install app** (or **Add to Home screen**). Once installed, **`CostcoTracker`** appears in Android's system **Share** sheet—so you can share a PDF receipt straight from Gmail or the Costco app into your tracker!
   - **iPhone / iPad (Safari):** Tap **Share → Add to Home Screen**. *(Note: iOS Safari does not support Web Share Target yet, so open the installed app and tap the **Drop / Upload PDF** tab to pick the PDF from Files.)*
   - **Mac / Windows (Chrome / Edge):** Click the **Install** icon in the browser address bar to run the dashboard in its own window.
4. **Offline Warehouse Tip:** Open any active receipt PDF at home once over Tailscale; the PWA Service Worker caches viewed PDFs locally so you can still pull them up at the Costco returns counter if indoor cell signal is weak.

---

## Adapting for Other Regions (Beyond Canada)

Right now, the scraper defaults and presets target **Canada** (`cocoeast.ca` and `cocowest.ca`). To adapt this for a US or international Costco deals blog:

1. Open the **Settings** tab in the Web UI (or edit `engine/.env`).
2. Update **`COCOEAST_BASE_URL`** to your target `https://` website.
3. Adjust **`SCRAPER_PATH_PREFIX`**, **`SCRAPER_KEYWORDS`**, and **`SCRAPER_ITEM_REGEX`** (must contain 3 capture groups: `(item_id)`, `(description)`, `(price)`).
4. Click **Test Scraper Live** in Settings to verify that posts and items extract cleanly before saving.
5. If your target site puts deals inside unsupported HTML tags, check the `find_all([...])` tag list in `engine/scripts/price_matcher.py`.

---

## Hosting Multiple Future Services on the Same Tailscale Server

There is no practical limit on adding more self-hosted apps to the same server later:
- **Extra HTTPS ports:** `sudo tailscale serve --bg --https=8443 3000` (serves at `https://your-server.your-tailnet.ts.net:8443`).
- **Path routing on port 443:** `sudo tailscale serve --bg --set-path=/other-app 3000` (serves at `https://your-server.your-tailnet.ts.net/other-app`).
- **Separate subdomains:** Run apps with Tailscale sidecars/containers so each gets its own `https://app-name.your-tailnet.ts.net` hostname.

---

## Security Practices Built In

- **Zero Public Ports:** Designed to bind to `127.0.0.1` behind `tailscale serve`.
- **Secrets Isolation:** Gmail App Passwords, access PINs, and session signing keys live only in gitignored `.env` / `.session_secret` (`0600`) and are never sent back to browser clients.
- **SSRF & Link Validation:** Scraper URLs require `https://`, block private/loopback IPs, and restrict scraped links to the configured domain's host allowlist.
- **Prompt Injection Defense:** Untrusted receipt text is wrapped in `<receipt_text>` delimiters and every LLM-returned item is schema-validated (`item_id` digits only, bounded positive `final_price`, sanitized `name`).
- **Safe PDF Handling:** Enforces `MAX_PDF_SIZE_MB`, verifies `%PDF-` magic bytes on upload, and runs Ghostscript with `-dSAFER` and execution timeouts.
- **Concurrency Safety:** Uses `fcntl.flock` and atomic temp-file + `os.replace()` writes across both `engine/` and `web/`.
