"""Configuration, Ollama model discovery, and live scraper/email testing service."""

import fcntl
import ipaddress
import json
import os
import re
import socket
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from app.auth import get_web_config, parse_env_file, update_env_file


def get_tracker_dir() -> Path:
    cfg = get_web_config()
    default_dir = Path(__file__).resolve().parent.parent.parent / "engine"
    raw = cfg.get("COSTCO_TRACKER_DIR") or str(default_dir)
    return Path(raw).resolve()


def get_tracker_env_path() -> Path:
    return get_tracker_dir() / ".env"


def _is_private_or_loopback_host(hostname: str) -> bool:
    host = (hostname or "").strip().lower()
    if not host:
        return True
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return (
            ip.is_loopback
            or ip.is_private
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        )
    except ValueError:
        return False


def validate_scraper_url(url: str) -> str:
    """Ensure scraper base URL is HTTPS and not pointing to internal/loopback hosts (SSRF guard)."""
    cleaned = str(url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme != "https":
        raise ValueError("Scraper website URL must use https://")
    if not parsed.hostname or "." not in parsed.hostname:
        raise ValueError("Scraper website URL must have a valid public domain name")
    if _is_private_or_loopback_host(parsed.hostname):
        raise ValueError("Scraper website URL cannot point to localhost or a private IP address")
    if not cleaned.endswith("/"):
        cleaned += "/"
    return cleaned


def validate_ollama_url(url: str) -> str:
    """Ensure Ollama URL points only to localhost or a private LAN host."""
    cleaned = str(url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Ollama URL must start with http:// or https://")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("Ollama URL must include a hostname")

    is_allowed = host in ("localhost", "127.0.0.1", "::1") or host.endswith(".ts.net") or host.endswith(".local")
    if not is_allowed:
        try:
            ip = ipaddress.ip_address(host)
            is_allowed = ip.is_loopback or ip.is_private
        except ValueError:
            is_allowed = False

    if not is_allowed:
        raise ValueError(
            "For security, OLLAMA_URL must point to localhost, a private LAN IP, or a Tailscale (.ts.net) host"
        )
    return cleaned


def get_public_settings() -> dict[str, Any]:
    """Return tracker settings with SMTP_PASSWORD masked."""
    env_vals = parse_env_file(get_tracker_env_path())
    web_cfg = get_web_config()
    ollama_model = env_vals.get("OLLAMA_MODEL", "qwen2.5-coder:14b")

    return {
        "smtp_host": env_vals.get("SMTP_HOST", "smtp.gmail.com"),
        "smtp_port": int(env_vals.get("SMTP_PORT", "587") or 587),
        "smtp_sender": env_vals.get("SMTP_SENDER", ""),
        "smtp_receiver": env_vals.get("SMTP_RECEIVER", ""),
        "smtp_password_configured": bool(env_vals.get("SMTP_PASSWORD", "").strip()),
        "cocoeast_base_url": env_vals.get("COCOEAST_BASE_URL", "https://cocoeast.ca/"),
        "scraper_path_prefix": env_vals.get("SCRAPER_PATH_PREFIX", "/costco-"),
        "scraper_keywords": env_vals.get(
            "SCRAPER_KEYWORDS", "sale,weekend,weekly,treasure,super"
        ),
        "scraper_item_regex": env_vals.get(
            "SCRAPER_ITEM_REGEX", r"^(\d{5,8})\s+(.*)\$(\d+\.\d{2})"
        ),
        "ollama_url": env_vals.get("OLLAMA_URL", "http://localhost:11434/api/generate"),
        "ollama_model": ollama_model,
        "ollama_category_model": env_vals.get("OLLAMA_CATEGORY_MODEL", ollama_model),
        "ollama_assistant_model": env_vals.get("OLLAMA_ASSISTANT_MODEL", ollama_model),
        "price_adjustment_days": int(env_vals.get("PRICE_ADJUSTMENT_DAYS", "30") or 30),
        "return_window_days": int(env_vals.get("RETURN_WINDOW_DAYS", "90") or 90),
        "watcher_poll_interval": int(env_vals.get("WATCHER_POLL_INTERVAL", "5") or 5),
        "watcher_stability_delay": int(env_vals.get("WATCHER_STABILITY_DELAY", "2") or 2),
        "http_timeout": int(env_vals.get("HTTP_TIMEOUT", "30") or 30),
        "ollama_timeout": int(env_vals.get("OLLAMA_TIMEOUT", "180") or 180),
        "gs_timeout": int(env_vals.get("GS_TIMEOUT", "60") or 60),
        "max_pdf_size_mb": int(env_vals.get("MAX_PDF_SIZE_MB", "25") or 25),
        "trust_tailscale_header": web_cfg.get("TRUST_TAILSCALE_HEADER", "false").lower()
        in ("true", "1", "yes"),
        "allowed_tailscale_users": web_cfg.get("ALLOWED_TAILSCALE_USERS", ""),
    }


def save_settings(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and atomically save settings to costco-tracker/.env (and web .env)."""
    tracker_dir = get_tracker_dir()
    tracker_env_path = get_tracker_env_path()
    lock_path = tracker_dir / "data" / ".state.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    updates: dict[str, str] = {}

    if "cocoeast_base_url" in payload:
        updates["COCOEAST_BASE_URL"] = validate_scraper_url(payload["cocoeast_base_url"])

    if "scraper_path_prefix" in payload:
        prefix = str(payload["scraper_path_prefix"] or "/").strip()
        if not prefix.startswith("/"):
            prefix = "/" + prefix
        updates["SCRAPER_PATH_PREFIX"] = prefix

    if "scraper_keywords" in payload:
        kw = ",".join(
            k.strip().lower() for k in str(payload["scraper_keywords"]).split(",") if k.strip()
        )
        if not kw:
            raise ValueError("Scraper keywords cannot be empty")
        updates["SCRAPER_KEYWORDS"] = kw

    if "scraper_item_regex" in payload:
        pattern = str(payload["scraper_item_regex"] or "").strip()
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"Invalid scraper item regex: {exc}") from exc
        if compiled.groups < 3:
            raise ValueError(
                "Scraper item regex must have at least 3 capture groups: (item_id), (name), (price)"
            )
        updates["SCRAPER_ITEM_REGEX"] = pattern

    if "ollama_url" in payload:
        updates["OLLAMA_URL"] = validate_ollama_url(payload["ollama_url"])

    for field, env_key in (
        ("ollama_model", "OLLAMA_MODEL"),
        ("ollama_category_model", "OLLAMA_CATEGORY_MODEL"),
        ("ollama_assistant_model", "OLLAMA_ASSISTANT_MODEL"),
        ("smtp_host", "SMTP_HOST"),
        ("smtp_sender", "SMTP_SENDER"),
        ("smtp_receiver", "SMTP_RECEIVER"),
    ):
        if field in payload:
            val = str(payload[field] or "").strip()
            if field == "ollama_model" and not val:
                raise ValueError("Receipt parsing LLM model cannot be empty")
            updates[env_key] = val

    # Only update SMTP_PASSWORD if user explicitly provided a non-empty password
    new_password = str(payload.get("smtp_password", "") or "").strip()
    if new_password:
        updates["SMTP_PASSWORD"] = new_password

    int_bounds = {
        "smtp_port": ("SMTP_PORT", 1, 65535),
        "price_adjustment_days": ("PRICE_ADJUSTMENT_DAYS", 1, 365),
        "return_window_days": ("RETURN_WINDOW_DAYS", 1, 730),
        "watcher_poll_interval": ("WATCHER_POLL_INTERVAL", 1, 3600),
        "watcher_stability_delay": ("WATCHER_STABILITY_DELAY", 1, 120),
        "http_timeout": ("HTTP_TIMEOUT", 5, 300),
        "ollama_timeout": ("OLLAMA_TIMEOUT", 10, 1800),
        "gs_timeout": ("GS_TIMEOUT", 5, 600),
        "max_pdf_size_mb": ("MAX_PDF_SIZE_MB", 1, 200),
    }
    for field, (env_key, low, high) in int_bounds.items():
        if field in payload and payload[field] is not None and str(payload[field]).strip() != "":
            try:
                num = int(payload[field])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{field} must be an integer") from exc
            if not (low <= num <= high):
                raise ValueError(f"{field} must be between {low} and {high}")
            updates[env_key] = str(num)

    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            update_env_file(tracker_env_path, updates)
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    web_updates: dict[str, str] = {}
    if "trust_tailscale_header" in payload:
        web_updates["TRUST_TAILSCALE_HEADER"] = (
            "true" if bool(payload["trust_tailscale_header"]) else "false"
        )
    if "allowed_tailscale_users" in payload:
        web_updates["ALLOWED_TAILSCALE_USERS"] = str(payload["allowed_tailscale_users"]).strip()
    if web_updates:
        from app.auth import WEB_ENV_PATH

        update_env_file(WEB_ENV_PATH, web_updates)

    return get_public_settings()


def _get_ollama_base_url(generate_url: str) -> str:
    parsed = urlparse(generate_url)
    return f"{parsed.scheme}://{parsed.netloc}"


def list_ollama_models() -> dict[str, Any]:
    """Query local Ollama /api/tags to list all installed models on the server."""
    settings = get_public_settings()
    base = _get_ollama_base_url(settings["ollama_url"])
    tags_url = f"{base}/api/tags"
    try:
        req = urllib.request.Request(tags_url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        models = []
        for m in data.get("models", []):
            details = m.get("details") or {}
            size_bytes = int(m.get("size") or 0)
            models.append(
                {
                    "name": m.get("name", ""),
                    "size_gb": round(size_bytes / (1024**3), 2) if size_bytes else 0.0,
                    "family": details.get("family", ""),
                    "parameter_size": details.get("parameter_size", ""),
                    "quantization_level": details.get("quantization_level", ""),
                    "modified_at": m.get("modified_at", ""),
                }
            )
        return {"online": True, "endpoint": base, "models": models}
    except Exception as exc:
        return {"online": False, "endpoint": base, "models": [], "error": str(exc)}


def test_ollama_model(model_name: str | None = None) -> dict[str, Any]:
    """Run a quick structured JSON extraction test against the selected Ollama model."""
    settings = get_public_settings()
    model = (model_name or settings["ollama_model"]).strip()
    url = settings["ollama_url"]
    prompt = (
        "Parse this sample receipt line into JSON with root key 'items' "
        "containing item_id, name, final_price:\n"
        "2003373 FAIRLIFE 49.99\nTPD/2003373 10.00-"
    )
    payload = {"model": model, "prompt": prompt, "format": "json", "stream": False}
    start = time.time()
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=min(60, settings["ollama_timeout"])) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        elapsed = round(time.time() - start, 2)
        parsed = json.loads(result.get("response", "{}"))
        return {
            "ok": True,
            "model": model,
            "elapsed_seconds": elapsed,
            "sample_output": parsed,
        }
    except Exception as exc:
        return {
            "ok": False,
            "model": model,
            "elapsed_seconds": round(time.time() - start, 2),
            "error": str(exc),
        }


def test_scraper_site(override: dict[str, Any] | None = None) -> dict[str, Any]:
    """Live-test the configured regional Costco deals website and preview extracted items."""
    settings = get_public_settings()
    override = override or {}
    base_url = validate_scraper_url(override.get("cocoeast_base_url") or settings["cocoeast_base_url"])
    path_prefix = str(override.get("scraper_path_prefix") or settings["scraper_path_prefix"]).strip().lower()
    keywords_raw = str(override.get("scraper_keywords") or settings["scraper_keywords"])
    keywords = tuple(k.strip().lower() for k in keywords_raw.split(",") if k.strip())
    regex_str = str(override.get("scraper_item_regex") or settings["scraper_item_regex"]).strip()
    item_re = re.compile(regex_str)

    parsed_base = urlparse(base_url)
    base_host = (parsed_base.hostname or "").lower()
    bare_host = base_host[4:] if base_host.startswith("www.") else base_host
    allowed_hosts = {bare_host, f"www.{bare_host}"}

    start = time.time()
    req = urllib.request.Request(
        base_url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        html = resp.read().decode("utf-8", errors="replace")
    soup = BeautifulSoup(html, "html.parser")

    post_urls: list[str] = []
    for a in soup.find_all("a", href=True):
        full = urljoin(base_url, a["href"].strip())
        p = urlparse(full)
        h = (p.hostname or "").lower()
        path = p.path.lower()
        if (
            p.scheme == "https"
            and h in allowed_hosts
            and path.startswith(path_prefix)
            and any(k in path for k in keywords)
        ):
            clean = p._replace(fragment="").geturl()
            if clean not in post_urls:
                post_urls.append(clean)

    sample_items: list[dict[str, Any]] = []
    inspected_post = post_urls[0] if post_urls else None
    if inspected_post:
        post_req = urllib.request.Request(
            inspected_post, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        )
        with urllib.request.urlopen(post_req, timeout=15) as presp:
            phtml = presp.read().decode("utf-8", errors="replace")
        psoup = BeautifulSoup(phtml, "html.parser")
        seen_ids: set[str] = set()
        for el in psoup.find_all(["p", "div", "figcaption", "li", "h3", "h4", "td", "span"]):
            text = re.sub(r"\s+", " ", el.get_text(separator=" ", strip=True))
            m = item_re.search(text)
            if m:
                item_id = m.group(1).strip()
                if item_id in seen_ids:
                    continue
                seen_ids.add(item_id)
                sample_items.append(
                    {
                        "item_id": item_id,
                        "description": m.group(2).strip()[:80],
                        "sale_price": float(m.group(3)),
                    }
                )
                if len(sample_items) >= 10:
                    break

    return {
        "ok": True,
        "base_url": base_url,
        "elapsed_seconds": round(time.time() - start, 2),
        "matched_posts_count": len(post_urls),
        "recent_posts": post_urls[:4],
        "inspected_post": inspected_post,
        "sample_items_count": len(sample_items),
        "sample_items": sample_items,
    }


def send_test_email() -> dict[str, Any]:
    """Send a test email using the configured SMTP credentials in costco-tracker/.env."""
    import smtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    env_vals = parse_env_file(get_tracker_env_path())
    sender = env_vals.get("SMTP_SENDER", "").strip()
    password = env_vals.get("SMTP_PASSWORD", "").strip()
    receiver = env_vals.get("SMTP_RECEIVER", "").strip()
    host = env_vals.get("SMTP_HOST", "smtp.gmail.com").strip()
    port = int(env_vals.get("SMTP_PORT", "587") or 587)

    if not all([sender, password, receiver]):
        return {
            "ok": False,
            "error": "Missing SMTP_SENDER, SMTP_PASSWORD, or SMTP_RECEIVER in .env",
        }

    try:
        msg = MIMEMultipart()
        msg["From"] = sender
        msg["To"] = receiver
        msg["Subject"] = "🟢 Costco Tracker Web: Test Email Successful"
        msg.attach(
            MIMEText(
                f"Your Costco Tracker Web configuration test succeeded on host '{socket.gethostname()}'.\n\n"
                f"Scraper URL: {env_vals.get('COCOEAST_BASE_URL', 'https://cocoeast.ca/')}\n"
                f"Receipt Model: {env_vals.get('OLLAMA_MODEL', 'qwen2.5-coder:14b')}",
                "plain",
                "utf-8",
            )
        )
        with smtplib.SMTP(host, port, timeout=20) as server:
            server.starttls()
            server.login(sender, password)
            server.send_message(msg)
        return {"ok": True, "receiver": receiver}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
