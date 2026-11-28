import json
import math
import os
import re
import shutil
import sys
import urllib.request
from datetime import date, datetime
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPTS_DIR not in sys.path:
    sys.path.append(SCRIPTS_DIR)

import config
from email_util import send_email

logger = config.setup_logging("price_matcher")

DATA_DIR = config.DATA_DIR
PROCESSED_DIR = config.PROCESSED_DIR
ARCHIVE_DIR = config.ARCHIVE_DIR
ALERTS_FILE = config.ALERTS_FILE
BLACKLIST_FILE = config.BLACKLIST_FILE
BASE_URL = config.COCOEAST_BASE_URL
PRICE_ADJUSTMENT_DAYS = config.PRICE_ADJUSTMENT_DAYS
RETURN_WINDOW_DAYS = config.RETURN_WINDOW_DAYS
ALERTS_FILENAME = os.path.basename(ALERTS_FILE)
BLACKLIST_FILENAME = os.path.basename(BLACKLIST_FILE)
IGNORED_FILENAME = os.path.basename(getattr(config, "IGNORED_FILE", "ignored_alerts.json"))
CLAIMED_FILENAME = os.path.basename(getattr(config, "CLAIMED_FILE", "claimed_adjustments.json"))
STATE_FILENAMES = {
    ALERTS_FILENAME,
    BLACKLIST_FILENAME,
    IGNORED_FILENAME,
    CLAIMED_FILENAME,
    "ignored_alerts.json",
    "claimed_adjustments.json",
    ".refund_pdfs_cache.json",
}

ITEM_ID_RE = re.compile(r"^\d{1,12}$")
REFUND_PDF_DATE_RE = re.compile(r"^REFUND_(\d{4}-\d{2}-\d{2})_.+\.pdf$")
POST_PATH_PREFIX = config.SCRAPER_PATH_PREFIX.lower()
POST_KEYWORDS = config.SCRAPER_KEYWORDS
SALE_ITEM_RE = re.compile(config.SCRAPER_ITEM_REGEX)
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"


def is_allowed_post_url(
    href: str,
    base_url: str = BASE_URL,
    allowed_hosts: frozenset[str] = config.ALLOWED_SCRAPER_HOSTS,
    path_prefix: str = POST_PATH_PREFIX,
    keywords: tuple[str, ...] = POST_KEYWORDS,
) -> str | None:
    """Validate that a scraped link points to an allowed HTTPS sale post URL."""
    if not href:
        return None
    full_url = urljoin(base_url, href.strip())
    parsed = urlparse(full_url)
    host = (parsed.hostname or "").lower()
    path = parsed.path.lower()

    if parsed.scheme != "https":
        return None
    if host not in allowed_hosts:
        return None
    if not path.startswith(path_prefix):
        return None
    if not any(keyword in path for keyword in keywords):
        return None

    return parsed._replace(fragment="").geturl()


def archive_old_refund_pdfs(
    processed_dir: str,
    archive_dir: str,
    current_date: date,
    return_window_days: int,
) -> int:
    """Archive standalone REFUND_YYYY-MM-DD_*.pdf files older than return_window_days."""
    if not os.path.isdir(processed_dir):
        return 0

    archived_count = 0
    for fname in os.listdir(processed_dir):
        match = REFUND_PDF_DATE_RE.match(fname)
        if not match:
            continue
        try:
            refund_date = datetime.strptime(match.group(1), "%Y-%m-%d").date()
        except ValueError:
            continue
        if (current_date - refund_date).days > return_window_days:
            shutil.move(os.path.join(processed_dir, fname), os.path.join(archive_dir, fname))
            logger.info("Archived expired refund PDF: %s", fname)
            archived_count += 1
    return archived_count


def is_item_refunded(receipt_id: str, item_id: str, refund_blacklist: set[str]) -> bool:
    """Check both receipt-scoped (receipt_id:item_id) and legacy bare item_id refunds."""
    return f"{receipt_id}:{item_id}" in refund_blacklist or item_id in refund_blacklist


def _extract_alert_price(val) -> float | None:
    if isinstance(val, dict):
        val = val.get("price")
    if val is None:
        return None
    try:
        num = float(val)
        return num if math.isfinite(num) and num > 0 else None
    except (TypeError, ValueError):
        return None


def get_last_alerted_price(receipt_id: str, item_id: str, alerts_history: dict) -> float:
    """Return lowest previously alerted price for a receipt item (supporting legacy float & dict entries)."""
    scoped_key = f"{receipt_id}:{item_id}"
    candidates = []
    for key in (scoped_key, item_id):
        num = _extract_alert_price(alerts_history.get(key))
        if num is not None:
            candidates.append(num)
    return min(candidates) if candidates else float("inf")


def prune_stale_state(
    alerts_history: dict,
    refund_blacklist: list[str],
    active_receipt_ids: set[str],
    active_item_ids: set[str],
) -> tuple[dict, list[str], bool, bool]:
    """Prune expired receipt-scoped entries and orphaned legacy entries."""
    cleaned_alerts: dict[str, float] = {}
    alerts_changed = False
    for key, val in alerts_history.items():
        if ":" in key:
            r_id, _ = key.split(":", 1)
            if r_id in active_receipt_ids:
                cleaned_alerts[key] = val
            else:
                alerts_changed = True
        else:
            if key in active_item_ids:
                cleaned_alerts[key] = val
            else:
                alerts_changed = True

    cleaned_blacklist: list[str] = []
    blacklist_changed = False
    for entry in refund_blacklist:
        entry_str = str(entry).strip()
        if not entry_str:
            blacklist_changed = True
            continue
        if ":" in entry_str:
            r_id, _ = entry_str.split(":", 1)
            if r_id in active_receipt_ids:
                cleaned_blacklist.append(entry_str)
            else:
                blacklist_changed = True
        else:
            cleaned_blacklist.append(entry_str)

    cleaned_blacklist = sorted(set(cleaned_blacklist))
    if len(cleaned_blacklist) != len(refund_blacklist):
        blacklist_changed = True

    return cleaned_alerts, cleaned_blacklist, alerts_changed, blacklist_changed


def run_price_matcher() -> int:
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    os.makedirs(DATA_DIR, exist_ok=True)
    current_date = datetime.now().date()

    state_lock_path = os.path.join(DATA_DIR, ".state.lock")
    with config.file_lock(state_lock_path):
        alerts_history = config.load_json_safe(ALERTS_FILE, {}, logger)
        if not isinstance(alerts_history, dict):
            alerts_history = {}

        refund_blacklist_raw = config.load_json_safe(BLACKLIST_FILE, [], logger)
        if not isinstance(refund_blacklist_raw, list):
            refund_blacklist_raw = []
        refund_blacklist = {str(x).strip() for x in refund_blacklist_raw if str(x).strip()}

        json_files = sorted(
            f for f in os.listdir(DATA_DIR) if f.endswith(".json") and f not in STATE_FILENAMES
        )

        # Map item_id -> list of active purchase entries across all active receipts
        active_items: dict[str, list[dict]] = {}
        active_receipt_ids: set[str] = set()
        all_active_item_ids: set[str] = set()

        for filename in json_files:
            file_path = os.path.join(DATA_DIR, filename)
            base_name = filename[:-5]
            pdf_filename = f"{base_name}.pdf"
            pdf_processed_path = os.path.join(PROCESSED_DIR, pdf_filename)

            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)

                raw_date = data.get("purchase_date")
                try:
                    purchase_date = datetime.strptime(raw_date, "%Y-%m-%d").date()
                except Exception:
                    purchase_date = current_date

                days_elapsed = (current_date - purchase_date).days

                if days_elapsed > RETURN_WINDOW_DAYS:
                    shutil.move(file_path, os.path.join(ARCHIVE_DIR, filename))
                    if os.path.exists(pdf_processed_path):
                        shutil.move(pdf_processed_path, os.path.join(ARCHIVE_DIR, pdf_filename))
                    logger.info("Archived expired receipt (>%d days): %s", RETURN_WINDOW_DAYS, filename)
                    continue

                receipt_id = str(data.get("receipt_id", base_name)).strip()
                active_receipt_ids.add(receipt_id)

                if days_elapsed <= PRICE_ADJUSTMENT_DAYS:
                    status_window = f"{PRICE_ADJUSTMENT_DAYS}-Day Price Adjustment"
                    days_left = PRICE_ADJUSTMENT_DAYS - days_elapsed
                else:
                    status_window = f"{RETURN_WINDOW_DAYS}-Day Return & Rebuy"
                    days_left = RETURN_WINDOW_DAYS - days_elapsed

                for item in data.get("items", []):
                    if not isinstance(item, dict):
                        continue
                    item_id = str(item.get("item_id", "")).strip()
                    if not ITEM_ID_RE.match(item_id):
                        continue

                    all_active_item_ids.add(item_id)
                    if is_item_refunded(receipt_id, item_id, refund_blacklist):
                        continue

                    try:
                        paid_price = float(item.get("final_price", 0.0))
                    except (TypeError, ValueError):
                        continue
                    if not math.isfinite(paid_price) or paid_price <= 0.0:
                        continue

                    active_items.setdefault(item_id, []).append(
                        {
                            "item_id": item_id,
                            "name": str(item.get("name", "UNKNOWN ITEM")).strip(),
                            "paid_price": paid_price,
                            "purchase_date": purchase_date,
                            "window": status_window,
                            "days_left": days_left,
                            "pdf_file": pdf_filename,
                            "receipt_id": receipt_id,
                        }
                    )
            except Exception as exc:
                logger.error("Failed parsing %s: %s", filename, exc)

        archive_old_refund_pdfs(PROCESSED_DIR, ARCHIVE_DIR, current_date, RETURN_WINDOW_DAYS)

        alerts_history, pruned_blacklist, alerts_pruned, blacklist_pruned = prune_stale_state(
            alerts_history, sorted(refund_blacklist), active_receipt_ids, all_active_item_ids
        )
        if alerts_pruned:
            config.atomic_write_json(ALERTS_FILE, alerts_history)
            logger.info("Pruned stale entries from %s", ALERTS_FILENAME)
        if blacklist_pruned:
            config.atomic_write_json(BLACKLIST_FILE, pruned_blacklist)
            logger.info("Pruned stale entries from %s", BLACKLIST_FILENAME)

    for entries in active_items.values():
        entries.sort(key=lambda e: (-e["paid_price"], e["days_left"]))

    total_tracked_entries = sum(len(entries) for entries in active_items.values())
    if not active_items:
        logger.info("No active items to track; exiting.")
        return 0

    req = urllib.request.Request(BASE_URL, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=config.HTTP_TIMEOUT) as response:
            soup = BeautifulSoup(response.read().decode("utf-8", errors="replace"), "html.parser")
    except Exception as exc:
        logger.error("Failed to fetch index page %s: %s", BASE_URL, exc)
        send_email(
            "🔴 Costco Tracker: Scraper Error",
            f"Failed to fetch {BASE_URL} during price match check:\n{exc}",
        )
        return 1

    post_urls: list[str] = []
    for anchor in soup.find_all("a", href=True):
        valid_url = is_allowed_post_url(anchor["href"], BASE_URL, config.ALLOWED_SCRAPER_HOSTS)
        if valid_url:
            post_urls.append(valid_url)

    recent_posts = list(dict.fromkeys(post_urls))[:4]
    if not recent_posts:
        logger.warning("No matching sale posts found on %s", BASE_URL)
        send_email(
            "🟡 Costco Tracker: Scraper Warning",
            f"Connected to {BASE_URL}, but found 0 matching sale posts. "
            "The site layout or URL format may have changed.",
        )
        return 0

    matches_found: list[dict] = []
    matched_keys: set[tuple[str, str]] = set()
    new_alert_updates: dict[str, float] = {}
    failed_posts: list[str] = []

    for post_url in recent_posts:
        try:
            post_req = urllib.request.Request(post_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(post_req, timeout=config.HTTP_TIMEOUT) as post_resp:
                post_html = post_resp.read().decode("utf-8", errors="replace")
            post_soup = BeautifulSoup(post_html, "html.parser")

            for el in post_soup.find_all(["p", "div", "figcaption", "li", "h3", "h4"]):
                text = re.sub(r"\s+", " ", el.get_text(separator=" ", strip=True))
                m = SALE_ITEM_RE.search(text)
                if not m:
                    continue

                s_id = m.group(1)
                s_price = float(m.group(3))
                if s_id not in active_items or s_price <= 0.0:
                    continue

                for entry in active_items[s_id]:
                    receipt_id = entry["receipt_id"]
                    paid = entry["paid_price"]
                    last_alerted = get_last_alerted_price(receipt_id, s_id, alerts_history)
                    match_key = (receipt_id, s_id)

                    if s_price < paid and s_price < last_alerted and match_key not in matched_keys:
                        matched_keys.add(match_key)
                        matches_found.append(
                            {
                                "item_id": s_id,
                                "name": entry["name"],
                                "paid_price": paid,
                                "sale_price": s_price,
                                "diff": paid - s_price,
                                "window": entry["window"],
                                "days_left": entry["days_left"],
                                "pdf_file": entry["pdf_file"],
                                "receipt_id": receipt_id,
                                "purchase_date": entry["purchase_date"],
                                "url": post_url,
                            }
                        )
                        scoped_key = f"{receipt_id}:{s_id}"
                        alert_record = {
                            "price": s_price,
                            "url": post_url,
                            "updated_at": current_date.strftime("%Y-%m-%d"),
                        }
                        alerts_history[scoped_key] = alert_record
                        new_alert_updates[scoped_key] = alert_record
                    elif s_price < paid and math.isclose(s_price, last_alerted, rel_tol=1e-5):
                        # Backfill source post URL for legacy float entries without triggering duplicate email
                        scoped_key = f"{receipt_id}:{s_id}"
                        existing_rec = alerts_history.get(scoped_key) or alerts_history.get(s_id)
                        if not isinstance(existing_rec, dict) or not existing_rec.get("url"):
                            alert_record = {
                                "price": s_price,
                                "url": post_url,
                                "updated_at": current_date.strftime("%Y-%m-%d"),
                            }
                            alerts_history[scoped_key] = alert_record
                            new_alert_updates[scoped_key] = alert_record
        except Exception as exc:
            logger.error("Failed to fetch/parse post %s: %s", post_url, exc)
            failed_posts.append(f"{post_url} ({exc})")

    if len(failed_posts) == len(recent_posts):
        send_email(
            "🔴 Costco Tracker: Scraper Error",
            "All sale posts failed to load during price match check:\n\n" + "\n".join(failed_posts),
        )
        return 1

    if new_alert_updates:
        with config.file_lock(state_lock_path):
            latest_alerts = config.load_json_safe(ALERTS_FILE, {}, logger)
            if not isinstance(latest_alerts, dict):
                latest_alerts = {}
            latest_alerts.update(new_alert_updates)
            config.atomic_write_json(ALERTS_FILE, latest_alerts)

    if matches_found:
        email_body = "💰 ELIGIBLE COSTCO PRICE MATCHES DETECTED 💰\n\n"
        for match in matches_found:
            email_body += f"Product:       {match['name']} (ID: {match['item_id']})\n"
            email_body += f"Original Paid: ${match['paid_price']:.2f}\n"
            email_body += f"Current Sale:  ${match['sale_price']:.2f} (Savings: ${match['diff']:.2f})\n"
            email_body += f"Action Window: {match['window']} ({match['days_left']} days left)\n"
            email_body += f"Source Post:   {match['url']}\n\n"
            email_body += "RECEIPT DETAILS FOR REFUND:\n"
            email_body += f"Purchase Date: {match['purchase_date']}\n"
            email_body += f"Bill Number:   {match['receipt_id']}\n"
            email_body += f"File Location: /processed/{match['pdf_file']}\n"
            email_body += "-" * 55 + "\n\n"

        email_body += "Show the referenced PDF file at the customer service desk to claim your refund!"
        send_email(f"🎉 Costco Price Alert: {len(matches_found)} Drops Detected!", email_body)
    else:
        status_msg = (
            f"Tracking {total_tracked_entries} active purchase entries "
            f"({len(active_items)} unique items across {len(active_receipt_ids)} receipts). "
            "No new drops detected today."
        )
        if failed_posts:
            status_msg += f"\n\nWarning: {len(failed_posts)} post(s) failed to load:\n" + "\n".join(
                failed_posts
            )
        send_email("⚪ Costco Tracker: Status OK", status_msg)

    return 0


def main() -> None:
    lock_path = os.path.join(DATA_DIR, ".price_matcher.lock")
    with config.file_lock(lock_path):
        exit_code = run_price_matcher()
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
