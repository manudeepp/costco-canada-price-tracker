"""Receipt, price-drop alert, analytics, PDF upload, and action orchestration service."""

import fcntl
import json
import math
import os
import re
import subprocess
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pdfplumber

from app.settings_service import get_public_settings, get_tracker_dir, list_ollama_models

ITEM_ID_RE = re.compile(r"^\d{1,12}$")
SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
STATE_JSON_FILES = {
    "alerts_history.json",
    "refunded_items.json",
    "ignored_alerts.json",
    "claimed_adjustments.json",
    ".refund_pdfs_cache.json",
}


def _load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            json.dump(payload, tmp_file, indent=2)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, str(path))
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def _check_watcher_service() -> dict[str, Any]:
    try:
        res = subprocess.run(
            ["systemctl", "is-active", "costco-watcher.service"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        status = res.stdout.strip() or "unknown"
        return {"active": status == "active", "status": status}
    except Exception as exc:
        return {"active": False, "status": f"error: {exc}"}


def _read_recent_logs(tracker_dir: Path, max_lines: int = 25) -> list[str]:
    log_path = tracker_dir / "matcher.log"
    if not log_path.is_file():
        return []
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            lines = [line.rstrip() for line in f if line.strip()]
        return lines[-max_lines:]
    except Exception:
        return []


def _is_item_refunded(receipt_id: str, item_id: str, blacklist: set[str]) -> bool:
    return f"{receipt_id}:{item_id}" in blacklist or item_id in blacklist


def _is_item_ignored(receipt_id: str, item_id: str, ignored_set: set[str]) -> bool:
    return f"{receipt_id}:{item_id}" in ignored_set or item_id in ignored_set


def _get_claimed_adjustment(
    receipt_id: str, item_id: str, claimed_map: dict[str, Any]
) -> dict[str, Any] | None:
    scoped_key = f"{receipt_id}:{item_id}"
    entry = claimed_map.get(scoped_key)
    if isinstance(entry, dict):
        return entry
    return None


def _get_alerted_info(
    receipt_id: str, item_id: str, alerts_history: dict[str, Any], scraper_base_url: str = "https://cocoeast.ca/"
) -> tuple[float | None, str | None, bool]:
    """Return (lowest_alerted_price, source_url, is_exact_post_url)."""
    best_price: float | None = None
    best_url: str | None = None

    for key in (f"{receipt_id}:{item_id}", item_id):
        if key not in alerts_history:
            continue
        raw = alerts_history[key]
        url_candidate = None
        if isinstance(raw, dict):
            val_raw = raw.get("price")
            url_candidate = str(raw.get("url") or "").strip() or None
        else:
            val_raw = raw
        try:
            val = float(val_raw)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(val) or val <= 0:
            continue
        if best_price is None or val < best_price or (math.isclose(val, best_price) and url_candidate and not best_url):
            best_price = val
            if url_candidate:
                best_url = url_candidate

    if best_price is None:
        return None, None, False

    if best_url:
        return best_price, best_url, True

    base = (scraper_base_url or "https://cocoeast.ca/").rstrip("/")
    return best_price, f"{base}/?s={item_id}", False


def _get_alerted_price(receipt_id: str, item_id: str, alerts_history: dict[str, Any]) -> float | None:
    price, _, _ = _get_alerted_info(receipt_id, item_id, alerts_history)
    return price


def _parse_refund_pdf_details(
    processed_dir: Path, archive_dir: Path, cache_path: Path
) -> list[dict[str, Any]]:
    """Extract date, subtotal, total, and item summary from REFUND_*.pdf files with caching."""
    cache = _load_json(cache_path, {})
    if not isinstance(cache, dict):
        cache = {}
    cache_dirty = False
    results: list[dict[str, Any]] = []

    for scope_label, folder in (("processed", processed_dir), ("archive", archive_dir)):
        if not folder.is_dir():
            continue
        for fname in sorted(os.listdir(folder), reverse=True):
            if not (fname.startswith("REFUND_") and fname.endswith(".pdf")):
                continue
            fpath = folder / fname
            cached = cache.get(fname)
            if isinstance(cached, dict) and "subtotal" in cached:
                entry = dict(cached)
                entry["scope"] = scope_label
                entry["pdf_url"] = f"/api/pdfs/{scope_label}/{fname}"
                results.append(entry)
                continue

            date_m = re.search(r"REFUND_(\d{4}-\d{2}-\d{2})_(.+)\.pdf$", fname)
            ref_date = date_m.group(1) if date_m else ""
            ref_id = date_m.group(2) if date_m else fname

            subtotal = 0.0
            total = 0.0
            items_summary: list[str] = []
            try:
                text = ""
                with pdfplumber.open(str(fpath)) as pdf:
                    for page in pdf.pages:
                        t = page.extract_text()
                        if t:
                            text += t + "\n"
                sub_m = re.search(r"SUBTOTAL\s+([\d,]+\.\d{2})-", text)
                tot_m = re.search(r"TOTAL\s+([\d,]+\.\d{2})-", text)
                if sub_m:
                    subtotal = float(sub_m.group(1).replace(",", ""))
                if tot_m:
                    total = float(tot_m.group(1).replace(",", ""))
                if not subtotal and total:
                    subtotal = total

                for line in text.splitlines():
                    line_s = line.strip()
                    if any(
                        k in line_s
                        for k in ("SUBTOTAL", "TOTAL", "AMOUNT:", "MASTERCARD", "Master Card", "HST")
                    ):
                        continue
                    im = re.search(r"\b(\d{4,10})\b\s*(.*?)\s*([\d,]+\.\d{2})-", line_s)
                    if im:
                        amt = float(im.group(3).replace(",", ""))
                        desc = im.group(2).strip() or f"Item #{im.group(1)}"
                        items_summary.append(f"{desc} (#{im.group(1)}: -${amt:.2f})")
            except Exception:
                pass

            record = {
                "filename": fname,
                "refund_date": ref_date,
                "receipt_id": ref_id,
                "subtotal": round(subtotal, 2),
                "total_with_tax": round(total or subtotal, 2),
                "items_summary": items_summary,
            }
            cache[fname] = record
            cache_dirty = True

            out_rec = dict(record)
            out_rec["scope"] = scope_label
            out_rec["pdf_url"] = f"/api/pdfs/{scope_label}/{fname}"
            results.append(out_rec)

    if cache_dirty:
        try:
            _atomic_write_json(cache_path, cache)
        except Exception:
            pass

    results.sort(key=lambda r: r.get("refund_date", ""), reverse=True)
    return results


def _parse_receipt_file(
    json_path: Path,
    scope: str,
    pdf_dir: Path,
    today: date,
    price_adj_days: int,
    return_days: int,
    alerts_history: dict[str, Any],
    blacklist: set[str],
    ignored_set: set[str],
    claimed_map: dict[str, Any],
    scraper_base_url: str = "https://cocoeast.ca/",
) -> dict[str, Any] | None:
    data = _load_json(json_path, None)
    if not isinstance(data, dict):
        return None

    base_name = json_path.stem
    pdf_name = f"{base_name}.pdf"
    pdf_exists = (pdf_dir / pdf_name).is_file()
    raw_date = str(data.get("purchase_date", "")).strip()
    try:
        p_date = datetime.strptime(raw_date, "%Y-%m-%d").date()
    except ValueError:
        p_date = today

    days_elapsed = max(0, (today - p_date).days)
    receipt_id = str(data.get("receipt_id", base_name)).strip()

    if days_elapsed <= price_adj_days:
        window_type = "30_day"
        window_label = f"{price_adj_days}-Day Price Adjustment"
        days_left = price_adj_days - days_elapsed
    elif days_elapsed <= return_days:
        window_type = "90_day"
        window_label = f"{return_days}-Day Return & Rebuy"
        days_left = return_days - days_elapsed
    else:
        window_type = "expired"
        window_label = "Expired (>90 Days)"
        days_left = 0

    items_out: list[dict[str, Any]] = []
    receipt_gross = 0.0
    receipt_returned_val = 0.0
    receipt_claimed_adj_val = 0.0
    receipt_pending_savings = 0.0

    for raw_item in data.get("items", []):
        if not isinstance(raw_item, dict):
            continue
        item_id = str(raw_item.get("item_id", "")).strip()
        name = str(raw_item.get("name", "UNKNOWN ITEM")).strip()
        try:
            paid_price = round(float(raw_item.get("final_price", 0.0)), 2)
        except (TypeError, ValueError):
            paid_price = 0.0

        refunded = _is_item_refunded(receipt_id, item_id, blacklist)
        ignored = _is_item_ignored(receipt_id, item_id, ignored_set)
        claimed_info = _get_claimed_adjustment(receipt_id, item_id, claimed_map)
        price_matched = claimed_info is not None and not refunded
        alerted_price, source_url, is_exact_post = _get_alerted_info(
            receipt_id, item_id, alerts_history, scraper_base_url
        )

        claimed_savings = 0.0
        if price_matched and claimed_info:
            try:
                claimed_savings = round(float(claimed_info.get("savings", 0.0)), 2)
            except (TypeError, ValueError):
                claimed_savings = 0.0
            if claimed_savings <= 0 and alerted_price is not None and alerted_price < paid_price:
                claimed_savings = round(paid_price - alerted_price, 2)

        raw_drop = (
            not refunded
            and not price_matched
            and alerted_price is not None
            and alerted_price < paid_price
            and scope == "active"
        )
        has_drop = raw_drop and not ignored
        savings = round(paid_price - alerted_price, 2) if raw_drop and alerted_price else 0.0

        receipt_gross += paid_price
        if refunded:
            receipt_returned_val += paid_price
        elif price_matched:
            receipt_claimed_adj_val += claimed_savings
        if has_drop:
            receipt_pending_savings += savings

        net_item_price = (
            0.0 if refunded else round(max(0.0, paid_price - claimed_savings), 2)
        )

        items_out.append(
            {
                "item_id": item_id,
                "name": name,
                "final_price": paid_price,
                "net_price": net_item_price,
                "refunded": refunded,
                "price_matched": price_matched,
                "claimed_savings": claimed_savings,
                "ignored": ignored,
                "alerted_sale_price": alerted_price,
                "source_url": source_url,
                "is_exact_post": is_exact_post,
                "has_price_drop": has_drop,
                "has_ignored_drop": raw_drop and ignored,
                "savings": savings,
            }
        )

    receipt_net = round(max(0.0, receipt_gross - receipt_returned_val - receipt_claimed_adj_val), 2)

    return {
        "filename": json_path.name,
        "scope": scope,
        "receipt_id": receipt_id,
        "purchase_date": p_date.strftime("%Y-%m-%d"),
        "weekday": p_date.strftime("%A"),
        "days_elapsed": days_elapsed,
        "days_left": days_left,
        "window_type": window_type,
        "window_label": window_label,
        "pdf_filename": pdf_name if pdf_exists else None,
        "pdf_url": f"/api/pdfs/{'processed' if scope == 'active' else 'archive'}/{pdf_name}"
        if pdf_exists
        else None,
        "item_count": len(items_out),
        "total_spent": round(receipt_gross, 2),
        "net_spent": receipt_net,
        "returned_value": round(receipt_returned_val, 2),
        "claimed_adjustments_value": round(receipt_claimed_adj_val, 2),
        "claimable_savings": round(receipt_pending_savings, 2),
        "items": items_out,
    }


def get_dashboard_data() -> dict[str, Any]:
    """Assemble full dashboard payload: 30d/90d split drops, gross/net accounting, analytics, and health."""
    tracker_dir = get_tracker_dir()
    settings = get_public_settings()
    data_dir = tracker_dir / "data"
    processed_dir = tracker_dir / "processed"
    archive_dir = tracker_dir / "archive"
    inbox_dir = tracker_dir / "inbox"

    alerts_history = _load_json(data_dir / "alerts_history.json", {})
    if not isinstance(alerts_history, dict):
        alerts_history = {}
    blacklist_raw = _load_json(data_dir / "refunded_items.json", [])
    if not isinstance(blacklist_raw, list):
        blacklist_raw = []
    blacklist = {str(x).strip() for x in blacklist_raw if str(x).strip()}
    ignored_raw = _load_json(data_dir / "ignored_alerts.json", [])
    if not isinstance(ignored_raw, list):
        ignored_raw = []
    ignored_set = {str(x).strip() for x in ignored_raw if str(x).strip()}
    claimed_map = _load_json(data_dir / "claimed_adjustments.json", {})
    if not isinstance(claimed_map, dict):
        claimed_map = {}

    today = datetime.now().date()
    price_adj_days = settings["price_adjustment_days"]
    return_days = settings["return_window_days"]
    scraper_base_url = settings["cocoeast_base_url"]

    active_receipts: list[dict[str, Any]] = []
    if data_dir.is_dir():
        for fname in sorted(os.listdir(data_dir), reverse=True):
            if not fname.endswith(".json") or fname in STATE_JSON_FILES:
                continue
            parsed = _parse_receipt_file(
                data_dir / fname,
                "active",
                processed_dir,
                today,
                price_adj_days,
                return_days,
                alerts_history,
                blacklist,
                ignored_set,
                claimed_map,
                scraper_base_url,
            )
            if parsed:
                active_receipts.append(parsed)

    archived_receipts: list[dict[str, Any]] = []
    if archive_dir.is_dir():
        for fname in sorted(os.listdir(archive_dir), reverse=True):
            if not fname.endswith(".json"):
                continue
            parsed = _parse_receipt_file(
                archive_dir / fname,
                "archive",
                archive_dir,
                today,
                price_adj_days,
                return_days,
                alerts_history,
                blacklist,
                ignored_set,
                claimed_map,
                scraper_base_url,
            )
            if parsed:
                archived_receipts.append(parsed)

    refund_pdfs = _parse_refund_pdf_details(
        processed_dir, archive_dir, data_dir / ".refund_pdfs_cache.json"
    )

    claimable_drops: list[dict[str, Any]] = []
    claimable_drops_30d: list[dict[str, Any]] = []
    claimable_drops_90d: list[dict[str, Any]] = []
    ignored_drops: list[dict[str, Any]] = []
    expiring_soon: list[dict[str, Any]] = []
    item_catalog: dict[str, dict[str, Any]] = {}
    monthly_spend: dict[str, dict[str, float]] = {}

    active_gross_spend = 0.0
    active_net_spend = 0.0
    lifetime_gross_spend = 0.0
    lifetime_net_spend = 0.0
    lifetime_returned_items_val = 0.0
    lifetime_claimed_adj_val = 0.0
    active_purchase_entries = 0
    items_30d_count = 0
    items_90d_count = 0
    spend_30d_window = 0.0
    spend_90d_window = 0.0

    for receipt in active_receipts + archived_receipts:
        is_active = receipt["scope"] == "active"
        month_key = receipt["purchase_date"][:7]
        m_bucket = monthly_spend.setdefault(
            month_key,
            {
                "month": month_key,
                "gross_spent": 0.0,
                "net_spent": 0.0,
                "returned_value": 0.0,
                "claimed_adjustments": 0.0,
                "trip_count": 0,
            },
        )
        m_bucket["gross_spent"] = round(m_bucket["gross_spent"] + receipt["total_spent"], 2)
        m_bucket["net_spent"] = round(m_bucket["net_spent"] + receipt["net_spent"], 2)
        m_bucket["returned_value"] = round(
            m_bucket["returned_value"] + receipt["returned_value"], 2
        )
        m_bucket["claimed_adjustments"] = round(
            m_bucket["claimed_adjustments"] + receipt["claimed_adjustments_value"], 2
        )
        m_bucket["trip_count"] += 1

        lifetime_gross_spend += receipt["total_spent"]
        lifetime_net_spend += receipt["net_spent"]
        lifetime_returned_items_val += receipt["returned_value"]
        lifetime_claimed_adj_val += receipt["claimed_adjustments_value"]

        if is_active:
            active_gross_spend += receipt["total_spent"]
            active_net_spend += receipt["net_spent"]

        for item in receipt["items"]:
            item_id = item["item_id"]
            cat = item_catalog.setdefault(
                item_id,
                {
                    "item_id": item_id,
                    "name": item["name"],
                    "purchase_count": 0,
                    "min_paid": item["final_price"],
                    "max_paid": item["final_price"],
                    "last_paid": item["final_price"],
                    "last_purchase_date": receipt["purchase_date"],
                    "lowest_sale_alert": item["alerted_sale_price"],
                    "source_url": item.get("source_url"),
                    "total_spent": 0.0,
                    "net_spent": 0.0,
                    "active_receipt_count": 0,
                    "price_history": [],
                },
            )
            cat["purchase_count"] += 1
            cat["min_paid"] = min(cat["min_paid"], item["final_price"])
            cat["max_paid"] = max(cat["max_paid"], item["final_price"])
            cat["total_spent"] = round(cat["total_spent"] + item["final_price"], 2)
            cat["net_spent"] = round(cat["net_spent"] + item["net_price"], 2)
            cat["price_history"].append(
                {
                    "date": receipt["purchase_date"],
                    "price": item["final_price"],
                    "receipt_id": receipt["receipt_id"],
                }
            )
            if receipt["purchase_date"] >= cat["last_purchase_date"]:
                cat["last_purchase_date"] = receipt["purchase_date"]
                cat["last_paid"] = item["final_price"]
                cat["name"] = item["name"]
            if item["alerted_sale_price"] is not None:
                if (
                    cat["lowest_sale_alert"] is None
                    or item["alerted_sale_price"] < cat["lowest_sale_alert"]
                ):
                    cat["lowest_sale_alert"] = item["alerted_sale_price"]
                    cat["source_url"] = item.get("source_url")
                elif not cat.get("source_url") and item.get("source_url"):
                    cat["source_url"] = item.get("source_url")

            if not is_active:
                continue

            cat["active_receipt_count"] += 1
            if not item["refunded"]:
                active_purchase_entries += 1
                if receipt["window_type"] == "30_day":
                    items_30d_count += 1
                    spend_30d_window += item["net_price"]
                elif receipt["window_type"] == "90_day":
                    items_90d_count += 1
                    spend_90d_window += item["net_price"]

                if 0 <= receipt["days_left"] <= 7 and item["final_price"] >= 10.0:
                    expiring_soon.append(
                        {
                            "item_id": item_id,
                            "name": item["name"],
                            "paid_price": item["final_price"],
                            "purchase_date": receipt["purchase_date"],
                            "receipt_id": receipt["receipt_id"],
                            "window_label": receipt["window_label"],
                            "window_type": receipt["window_type"],
                            "days_left": receipt["days_left"],
                            "pdf_url": receipt["pdf_url"],
                        }
                    )

            if item["has_price_drop"] or item.get("has_ignored_drop"):
                drop_entry = {
                    "item_id": item_id,
                    "name": item["name"],
                    "paid_price": item["final_price"],
                    "sale_price": item["alerted_sale_price"],
                    "savings": item["savings"],
                    "purchase_date": receipt["purchase_date"],
                    "receipt_id": receipt["receipt_id"],
                    "receipt_filename": receipt["filename"],
                    "window_label": receipt["window_label"],
                    "window_type": receipt["window_type"],
                    "days_left": receipt["days_left"],
                    "pdf_filename": receipt["pdf_filename"],
                    "pdf_url": receipt["pdf_url"],
                    "source_url": item.get("source_url"),
                    "is_exact_post": bool(item.get("is_exact_post")),
                    "ignored": bool(item.get("ignored")),
                }
                if item["has_price_drop"]:
                    claimable_drops.append(drop_entry)
                    if receipt["window_type"] == "30_day":
                        claimable_drops_30d.append(drop_entry)
                    else:
                        claimable_drops_90d.append(drop_entry)
                else:
                    ignored_drops.append(drop_entry)

    for lst in (claimable_drops, claimable_drops_30d, claimable_drops_90d, ignored_drops):
        lst.sort(key=lambda d: (-d["savings"], d["days_left"]))

    expiring_soon.sort(key=lambda e: (e["days_left"], -e["paid_price"]))

    for cat in item_catalog.values():
        cat["price_history"].sort(key=lambda p: p["date"])
        cat["avg_paid"] = round(cat["total_spent"] / max(1, cat["purchase_count"]), 2)
        cat["price_spread"] = round(cat["max_paid"] - cat["min_paid"], 2)

    catalog_list = sorted(
        item_catalog.values(),
        key=lambda c: (-c["purchase_count"], -c["total_spent"]),
    )

    inbox_pdfs = (
        sorted(f for f in os.listdir(inbox_dir) if f.lower().endswith(".pdf"))
        if inbox_dir.is_dir()
        else []
    )

    total_claimable_savings = round(sum(d["savings"] for d in claimable_drops), 2)
    savings_30d = round(sum(d["savings"] for d in claimable_drops_30d), 2)
    savings_90d = round(sum(d["savings"] for d in claimable_drops_90d), 2)
    refund_pdfs_subtotal = round(sum(r.get("subtotal", 0.0) for r in refund_pdfs), 2)
    refund_pdfs_total_tax = round(sum(r.get("total_with_tax", 0.0) for r in refund_pdfs), 2)
    total_claimed_and_returned = round(
        lifetime_returned_items_val + lifetime_claimed_adj_val, 2
    )

    watcher_info = _check_watcher_service()
    ollama_info = list_ollama_models()

    return {
        "today": today.strftime("%Y-%m-%d"),
        "summary": {
            "active_receipts_count": len(active_receipts),
            "archived_receipts_count": len(archived_receipts),
            "active_purchase_entries": active_purchase_entries,
            "unique_items_count": len(catalog_list),
            "items_in_30d_window": items_30d_count,
            "items_in_90d_window": items_90d_count,
            "spend_in_30d_window": round(spend_30d_window, 2),
            "spend_in_90d_window": round(spend_90d_window, 2),
            "claimable_drops_count": len(claimable_drops),
            "claimable_drops_30d_count": len(claimable_drops_30d),
            "claimable_drops_90d_count": len(claimable_drops_90d),
            "ignored_drops_count": len(ignored_drops),
            "total_claimable_savings": total_claimable_savings,
            "claimable_savings_30d": savings_30d,
            "claimable_savings_90d": savings_90d,
            "active_total_spend": round(active_gross_spend, 2),
            "active_net_spend": round(active_net_spend, 2),
            "lifetime_total_spend": round(lifetime_gross_spend, 2),
            "lifetime_net_spend": round(lifetime_net_spend, 2),
            "lifetime_returned_items_value": round(lifetime_returned_items_val, 2),
            "lifetime_claimed_adjustments_value": round(lifetime_claimed_adj_val, 2),
            "total_claimed_and_returned_value": total_claimed_and_returned,
            "refund_pdfs_subtotal": refund_pdfs_subtotal,
            "refund_pdfs_total_with_tax": refund_pdfs_total_tax,
            "expiring_soon_count": len(expiring_soon),
            "inbox_pending_count": len(inbox_pdfs),
        },
        "claimable_drops": claimable_drops,
        "claimable_drops_30d": claimable_drops_30d,
        "claimable_drops_90d": claimable_drops_90d,
        "ignored_drops": ignored_drops,
        "expiring_soon": expiring_soon[:20],
        "active_receipts": active_receipts,
        "archived_receipts": archived_receipts,
        "refund_pdfs": refund_pdfs,
        "item_catalog": catalog_list,
        "monthly_spend": [
            {
                "month": k,
                "total_spent": v["gross_spent"],
                "gross_spent": v["gross_spent"],
                "net_spent": v["net_spent"],
                "returned_value": v["returned_value"],
                "claimed_adjustments": v["claimed_adjustments"],
                "trip_count": v["trip_count"],
            }
            for k, v in sorted(monthly_spend.items())
        ],
        "system": {
            "watcher_service": watcher_info,
            "ollama": {
                "online": ollama_info["online"],
                "endpoint": ollama_info["endpoint"],
                "installed_models_count": len(ollama_info["models"]),
                "active_model": settings["ollama_model"],
            },
            "scraper_base_url": settings["cocoeast_base_url"],
            "inbox_pending_files": inbox_pdfs,
            "recent_logs": _read_recent_logs(tracker_dir),
        },
    }


def set_item_refund_status(receipt_id: str, item_id: str, refunded: bool) -> dict[str, Any]:
    """Mark or unmark a specific (receipt_id, item_id) as a full item return."""
    r_id = str(receipt_id or "").strip()
    i_id = str(item_id or "").strip()
    if not r_id or not ITEM_ID_RE.match(i_id):
        raise ValueError("Invalid receipt_id or numeric item_id")

    tracker_dir = get_tracker_dir()
    data_dir = tracker_dir / "data"
    blacklist_path = data_dir / "refunded_items.json"
    lock_path = data_dir / ".state.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    scoped_key = f"{r_id}:{i_id}"
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            current = _load_json(blacklist_path, [])
            if not isinstance(current, list):
                current = []
            bl_set = {str(x).strip() for x in current if str(x).strip()}
            if refunded:
                bl_set.add(scoped_key)
            else:
                bl_set.discard(scoped_key)
                bl_set.discard(i_id)
            _atomic_write_json(blacklist_path, sorted(bl_set))
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    return {"ok": True, "receipt_id": r_id, "item_id": i_id, "refunded": refunded}


def set_item_claimed_adjustment(
    receipt_id: str,
    item_id: str,
    claimed: bool,
    savings: float | None = None,
    sale_price: float | None = None,
) -> dict[str, Any]:
    """Record or remove a claimed price-adjustment refund (the price difference, not a full return)."""
    r_id = str(receipt_id or "").strip()
    i_id = str(item_id or "").strip()
    if not r_id or not ITEM_ID_RE.match(i_id):
        raise ValueError("Invalid receipt_id or numeric item_id")

    tracker_dir = get_tracker_dir()
    data_dir = tracker_dir / "data"
    claimed_path = data_dir / "claimed_adjustments.json"
    alerts_path = data_dir / "alerts_history.json"
    blacklist_path = data_dir / "refunded_items.json"
    lock_path = data_dir / ".state.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    scoped_key = f"{r_id}:{i_id}"
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            claimed_map = _load_json(claimed_path, {})
            if not isinstance(claimed_map, dict):
                claimed_map = {}

            if claimed:
                calc_savings = float(savings or 0.0)
                calc_sale = float(sale_price or 0.0)
                if calc_savings <= 0:
                    alerts = _load_json(alerts_path, {})
                    alert_p = _get_alerted_price(r_id, i_id, alerts if isinstance(alerts, dict) else {})
                    # Look up paid price from receipt
                    paid_p = 0.0
                    for folder in (data_dir, tracker_dir / "archive"):
                        if not folder.is_dir():
                            continue
                        for fname in os.listdir(folder):
                            if not fname.endswith(".json") or fname in STATE_JSON_FILES:
                                continue
                            rdata = _load_json(folder / fname, None)
                            if isinstance(rdata, dict) and str(rdata.get("receipt_id")) == r_id:
                                for it in rdata.get("items", []):
                                    if str(it.get("item_id")).strip() == i_id:
                                        paid_p = float(it.get("final_price", 0.0))
                                        break
                    if alert_p is not None and paid_p > alert_p:
                        calc_savings = round(paid_p - alert_p, 2)
                        calc_sale = alert_p

                claimed_map[scoped_key] = {
                    "receipt_id": r_id,
                    "item_id": i_id,
                    "savings": round(max(0.0, calc_savings), 2),
                    "sale_price": round(max(0.0, calc_sale), 2),
                    "claimed_date": datetime.now().strftime("%Y-%m-%d"),
                }
                # Ensure it isn't also marked as a full item return
                bl = _load_json(blacklist_path, [])
                if isinstance(bl, list) and scoped_key in bl:
                    bl_set = {str(x).strip() for x in bl if str(x).strip()}
                    bl_set.discard(scoped_key)
                    _atomic_write_json(blacklist_path, sorted(bl_set))
            else:
                claimed_map.pop(scoped_key, None)

            _atomic_write_json(claimed_path, claimed_map)
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    return {"ok": True, "receipt_id": r_id, "item_id": i_id, "price_matched": claimed}


def set_item_ignore_status(receipt_id: str, item_id: str, ignored: bool) -> dict[str, Any]:
    """Ignore/dismiss or restore a price-drop alert for (receipt_id, item_id) without marking it refunded."""
    r_id = str(receipt_id or "").strip()
    i_id = str(item_id or "").strip()
    if not r_id or not ITEM_ID_RE.match(i_id):
        raise ValueError("Invalid receipt_id or numeric item_id")

    tracker_dir = get_tracker_dir()
    data_dir = tracker_dir / "data"
    ignored_path = data_dir / "ignored_alerts.json"
    lock_path = data_dir / ".state.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    scoped_key = f"{r_id}:{i_id}"
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            current = _load_json(ignored_path, [])
            if not isinstance(current, list):
                current = []
            ig_set = {str(x).strip() for x in current if str(x).strip()}
            if ignored:
                ig_set.add(scoped_key)
            else:
                ig_set.discard(scoped_key)
                ig_set.discard(i_id)
            _atomic_write_json(ignored_path, sorted(ig_set))
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    return {"ok": True, "receipt_id": r_id, "item_id": i_id, "ignored": ignored}


def update_receipt_items(filename: str, raw_items: list[dict[str, Any]]) -> dict[str, Any]:
    """Allow inline correction of LLM-parsed items on an active receipt JSON."""
    if not SAFE_FILENAME_RE.match(filename) or not filename.endswith(".json"):
        raise ValueError("Invalid receipt filename")
    if filename in STATE_JSON_FILES:
        raise ValueError("Cannot edit state files via receipt editor")

    tracker_dir = get_tracker_dir()
    json_path = (tracker_dir / "data" / filename).resolve()
    if json_path.parent != (tracker_dir / "data").resolve() or not json_path.is_file():
        raise ValueError("Receipt file not found in active data directory")

    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError("Receipt must contain at least one valid item")

    cleaned_items: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise ValueError(f"Item #{idx + 1} is invalid")
        item_id = str(item.get("item_id", "")).strip()
        if not ITEM_ID_RE.match(item_id):
            raise ValueError(f"Item #{idx + 1} has invalid numeric item_id: {item_id!r}")
        name = re.sub(r"[\x00-\x1f\x7f]+", " ", str(item.get("name", "")).strip())[:120]
        if not name:
            raise ValueError(f"Item #{idx + 1} ({item_id}) name cannot be empty")
        try:
            price = round(float(item.get("final_price")), 2)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Item #{idx + 1} ({item_id}) has invalid price") from exc
        if not math.isfinite(price) or price <= 0 or price > 50000:
            raise ValueError(f"Item #{idx + 1} ({item_id}) price must be between 0.01 and 50000")

        cleaned_items.append({"item_id": item_id, "name": name, "final_price": price})

    lock_path = tracker_dir / "data" / ".state.lock"
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            data = _load_json(json_path, {})
            if not isinstance(data, dict):
                raise ValueError("Corrupt receipt JSON")
            data["items"] = cleaned_items
            _atomic_write_json(json_path, data)
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    return {"ok": True, "filename": filename, "item_count": len(cleaned_items)}


def upload_pdf_to_inbox(
    filename: str, content: bytes, process_immediately: bool = True
) -> dict[str, Any]:
    """Validate and save an uploaded PDF into costco-tracker/inbox/ and optionally process it."""
    settings = get_public_settings()
    max_bytes = settings["max_pdf_size_mb"] * 1024 * 1024
    if not content:
        raise ValueError("Uploaded PDF file is empty")
    if len(content) > max_bytes:
        raise ValueError(
            f"PDF size ({len(content) / (1024 * 1024):.1f} MB) exceeds {settings['max_pdf_size_mb']} MB limit"
        )
    if not content.lstrip().startswith(b"%PDF-"):
        raise ValueError("Uploaded file is not a valid PDF document (missing %PDF- header)")

    base = os.path.basename(str(filename or "receipt.pdf"))
    stem = re.sub(r"[^A-Za-z0-9_-]", "_", os.path.splitext(base)[0]).strip("._-") or "receipt"
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = f"{stem[:48]}_{timestamp}.pdf"

    tracker_dir = get_tracker_dir()
    inbox_dir = tracker_dir / "inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    target_path = inbox_dir / safe_name

    fd, tmp_path = tempfile.mkstemp(dir=str(inbox_dir), prefix=".upload_", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, str(target_path))
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise

    process_result = None
    if process_immediately:
        process_result = trigger_process_inbox()

    return {
        "ok": True,
        "saved_filename": safe_name,
        "size_bytes": len(content),
        "processed": process_result,
    }


def trigger_process_inbox() -> dict[str, Any]:
    """Run costco-tracker/scripts/process_inbox.py and return status/output."""
    tracker_dir = get_tracker_dir()
    python_bin = tracker_dir / "venv" / "bin" / "python3"
    script = tracker_dir / "scripts" / "process_inbox.py"
    try:
        res = subprocess.run(
            [str(python_bin), str(script)],
            capture_output=True,
            text=True,
            timeout=240,
            check=False,
        )
        output = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        return {"ok": res.returncode == 0, "returncode": res.returncode, "output": output}
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": -1, "output": "process_inbox.py timed out after 240s"}
    except Exception as exc:
        return {"ok": False, "returncode": -1, "output": str(exc)}


def trigger_price_matcher() -> dict[str, Any]:
    """Run costco-tracker/scripts/price_matcher.py on demand and return status/output."""
    tracker_dir = get_tracker_dir()
    python_bin = tracker_dir / "venv" / "bin" / "python3"
    script = tracker_dir / "scripts" / "price_matcher.py"
    try:
        res = subprocess.run(
            [str(python_bin), str(script)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        output = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        return {"ok": res.returncode == 0, "returncode": res.returncode, "output": output}
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": -1, "output": "price_matcher.py timed out after 120s"}
    except Exception as exc:
        return {"ok": False, "returncode": -1, "output": str(exc)}


def resolve_pdf_path(scope: str, filename: str) -> Path:
    """Safely resolve a receipt PDF in processed/ or archive/ without path traversal."""
    if scope not in ("processed", "archive"):
        raise ValueError("Invalid PDF scope")
    if not SAFE_FILENAME_RE.match(filename) or not filename.lower().endswith(".pdf"):
        raise ValueError("Invalid PDF filename")

    tracker_dir = get_tracker_dir()
    base_dir = (tracker_dir / scope).resolve()
    target = (base_dir / filename).resolve()
    if target.parent != base_dir or not target.is_file():
        raise FileNotFoundError("PDF file not found")
    return target
