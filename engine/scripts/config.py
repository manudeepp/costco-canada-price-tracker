"""Shared configuration, logging, locking, and atomic I/O for Costco Tracker."""

import contextlib
import fcntl
import json
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlparse


def load_dotenv(env_path: Path) -> None:
    """Populate os.environ from a .env file without overriding existing env vars."""
    if not env_path.is_file():
        return

    with open(env_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            if "=" not in line:
                continue

            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()

            if len(value) >= 2 and (
                (value[0] == value[-1] == '"') or (value[0] == value[-1] == "'")
            ):
                value = value[1:-1]

            if key:
                os.environ.setdefault(key, value)


_PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(_PROJECT_ROOT / ".env")


def _get_int(name: str, default: int, min_value: int = 1) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid integer for environment variable {name}: {raw!r}") from exc
    if value < min_value:
        raise ValueError(f"Environment variable {name} must be >= {min_value}, got {value}")
    return value


BASE_DIR = os.environ.get("COSTCO_BASE_DIR") or str(_PROJECT_ROOT)
SCRIPTS_DIR = str(Path(__file__).resolve().parent)

INBOX_DIR = os.environ.get("INBOX_DIR") or os.path.join(BASE_DIR, "inbox")
PROCESSED_DIR = os.environ.get("PROCESSED_DIR") or os.path.join(BASE_DIR, "processed")
DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(BASE_DIR, "data")
ARCHIVE_DIR = os.environ.get("ARCHIVE_DIR") or os.path.join(BASE_DIR, "archive")

ALERTS_FILE = os.environ.get("ALERTS_FILE") or os.path.join(DATA_DIR, "alerts_history.json")
BLACKLIST_FILE = os.environ.get("BLACKLIST_FILE") or os.path.join(DATA_DIR, "refunded_items.json")
IGNORED_FILE = os.environ.get("IGNORED_FILE") or os.path.join(DATA_DIR, "ignored_alerts.json")
CLAIMED_FILE = os.environ.get("CLAIMED_FILE") or os.path.join(DATA_DIR, "claimed_adjustments.json")

PYTHON_BIN = os.environ.get("PYTHON_BIN") or os.path.join(BASE_DIR, "venv", "bin", "python3")
PROCESSOR_SCRIPT = os.path.join(SCRIPTS_DIR, "process_inbox.py")
MATCHER_SCRIPT = os.path.join(SCRIPTS_DIR, "price_matcher.py")

# Email / SMTP
SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = _get_int("SMTP_PORT", 587)
SMTP_SENDER = os.environ.get("SMTP_SENDER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_RECEIVER = os.environ.get("SMTP_RECEIVER", "")

# Ollama LLM
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5-coder:14b")
OLLAMA_CATEGORY_MODEL = os.environ.get("OLLAMA_CATEGORY_MODEL", OLLAMA_MODEL)
OLLAMA_ASSISTANT_MODEL = os.environ.get("OLLAMA_ASSISTANT_MODEL", OLLAMA_MODEL)

# Price matcher & watcher tuning
COCOEAST_BASE_URL = os.environ.get("COCOEAST_BASE_URL", "https://cocoeast.ca/")
SCRAPER_PATH_PREFIX = os.environ.get("SCRAPER_PATH_PREFIX", "/costco-").strip() or "/costco-"
SCRAPER_KEYWORDS = tuple(
    k.strip().lower()
    for k in os.environ.get("SCRAPER_KEYWORDS", "sale,weekend,weekly,treasure,super").split(",")
    if k.strip()
) or ("sale", "weekend", "weekly", "treasure", "super")
SCRAPER_ITEM_REGEX = (
    os.environ.get("SCRAPER_ITEM_REGEX", r"^(\d{5,8})\s+(.*)\$(\d+\.\d{2})").strip()
    or r"^(\d{5,8})\s+(.*)\$(\d+\.\d{2})"
)
PRICE_ADJUSTMENT_DAYS = _get_int("PRICE_ADJUSTMENT_DAYS", 30)
RETURN_WINDOW_DAYS = _get_int("RETURN_WINDOW_DAYS", 90)
WATCHER_POLL_INTERVAL = _get_int("WATCHER_POLL_INTERVAL", 5)
WATCHER_STABILITY_DELAY = _get_int("WATCHER_STABILITY_DELAY", 2)

# Safety & timeout settings
HTTP_TIMEOUT = _get_int("HTTP_TIMEOUT", 30)
OLLAMA_TIMEOUT = _get_int("OLLAMA_TIMEOUT", 180)
GS_TIMEOUT = _get_int("GS_TIMEOUT", 60)
MAX_PDF_SIZE_MB = _get_int("MAX_PDF_SIZE_MB", 25)
MAX_PDF_SIZE_BYTES = MAX_PDF_SIZE_MB * 1024 * 1024

_base_host = (urlparse(COCOEAST_BASE_URL).hostname or "cocoeast.ca").lower()
_bare_host = _base_host[4:] if _base_host.startswith("www.") else _base_host
ALLOWED_SCRAPER_HOSTS = frozenset({_bare_host, f"www.{_bare_host}"})


def setup_logging(name: str) -> logging.Logger:
    """Return a timestamped logger with immediate stdout flushing."""
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(line_buffering=True)
        except Exception:
            pass

    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] [%(name)s] %(message)s")
        )
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


@contextlib.contextmanager
def file_lock(lock_path: str) -> Iterator[None]:
    """Acquire an exclusive advisory lock on lock_path."""
    parent = os.path.dirname(lock_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def load_json_safe(path: str, default: Any, logger: logging.Logger | None = None) -> Any:
    """Load JSON from disk, returning default if missing or invalid."""
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:
        if logger:
            logger.warning("Failed to load JSON from %s: %s", path, exc)
        return default


def atomic_write_json(path: str, payload: Any) -> None:
    """Atomically write JSON to path using a temp file and os.replace."""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            json.dump(payload, tmp_file, indent=2)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise
