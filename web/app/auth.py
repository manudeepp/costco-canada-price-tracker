"""Authentication, session management, and Web .env loader for Costco Tracker Web."""

import base64
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import time
from pathlib import Path

WEB_ROOT = Path(__file__).resolve().parent.parent
WEB_ENV_PATH = WEB_ROOT / ".env"
SECRET_FILE_PATH = WEB_ROOT / ".session_secret"
COOKIE_NAME = "costco_session"


def parse_env_file(env_path: Path) -> dict[str, str]:
    """Read key-value pairs from a .env file without mutating os.environ."""
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values

    with open(env_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            if "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
                val = val[1:-1]
            if key:
                values[key] = val
    return values


def update_env_file(env_path: Path, updates: dict[str, str]) -> None:
    """Atomically update key=value pairs in an existing .env file while preserving comments."""
    lines: list[str] = []
    seen_keys: set[str] = set()

    if env_path.is_file():
        with open(env_path, "r", encoding="utf-8") as f:
            raw_lines = f.readlines()
    else:
        raw_lines = []

    def _format_val(val: str) -> str:
        cleaned = str(val).replace("\r", "").replace("\n", "")
        if any(ch in cleaned for ch in (" ", "#", '"', "'", "\t")) or not cleaned:
            escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
            return f'"{escaped}"'
        return cleaned

    for raw in raw_lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            lines.append(raw if raw.endswith("\n") else raw + "\n")
            continue
        check = stripped[len("export "):].strip() if stripped.startswith("export ") else stripped
        key = check.split("=", 1)[0].strip()
        if key in updates:
            lines.append(f"{key}={_format_val(updates[key])}\n")
            seen_keys.add(key)
        else:
            lines.append(raw if raw.endswith("\n") else raw + "\n")

    for key, val in updates.items():
        if key not in seen_keys:
            if lines and lines[-1].strip():
                lines.append("\n")
            lines.append(f"{key}={_format_val(val)}\n")

    parent = env_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=str(parent), prefix=".tmp_env_", suffix=".env")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            tmp_file.writelines(lines)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, str(env_path))
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def get_web_config() -> dict[str, str]:
    cfg = parse_env_file(WEB_ENV_PATH)
    for k in (
        "WEB_HOST",
        "WEB_PORT",
        "COSTCO_TRACKER_DIR",
        "APP_ACCESS_PIN",
        "SESSION_TTL_HOURS",
        "ALLOWED_TAILSCALE_USERS",
        "TRUST_TAILSCALE_HEADER",
    ):
        if k in os.environ:
            cfg.setdefault(k, os.environ[k])
    return cfg


def _get_session_secret() -> bytes:
    if SECRET_FILE_PATH.is_file():
        raw = SECRET_FILE_PATH.read_bytes().strip()
        if len(raw) >= 32:
            return raw
    secret = secrets.token_hex(32).encode("utf-8")
    SECRET_FILE_PATH.write_bytes(secret)
    os.chmod(SECRET_FILE_PATH, 0o600)
    return secret


def verify_pin(candidate_pin: str) -> bool:
    cfg = get_web_config()
    expected = cfg.get("APP_ACCESS_PIN", "").strip()
    if not expected or expected == "change-this-pin-or-password":
        return False
    return hmac.compare_digest(str(candidate_pin or ""), expected)


def update_app_pin(current_pin: str, new_pin: str) -> None:
    if not verify_pin(current_pin):
        raise ValueError("Current PIN/password is incorrect")
    cleaned = str(new_pin or "").strip()
    if len(cleaned) < 4 or len(cleaned) > 128:
        raise ValueError("New PIN/password must be between 4 and 128 characters")
    update_env_file(WEB_ENV_PATH, {"APP_ACCESS_PIN": cleaned})


def create_session_token(user_label: str = "owner") -> str:
    cfg = get_web_config()
    try:
        ttl_hours = max(1, int(cfg.get("SESSION_TTL_HOURS", "168")))
    except ValueError:
        ttl_hours = 168

    payload = {
        "sub": user_label,
        "iat": int(time.time()),
        "exp": int(time.time()) + ttl_hours * 3600,
        "nonce": secrets.token_hex(8),
    }
    payload_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    b64_payload = base64.urlsafe_b64encode(payload_bytes).decode("ascii").rstrip("=")
    sig = hmac.new(_get_session_secret(), b64_payload.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64_payload}.{sig}"


def verify_session_token(token: str) -> dict | None:
    if not token or "." not in token:
        return None
    b64_payload, sig = token.split(".", 1)
    expected_sig = hmac.new(
        _get_session_secret(), b64_payload.encode("ascii"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None

    padding = "=" * (-len(b64_payload) % 4)
    try:
        raw = base64.urlsafe_b64decode(b64_payload + padding)
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        return None

    if not isinstance(data, dict) or int(data.get("exp", 0)) < int(time.time()):
        return None
    return data


def check_tailscale_header(headers, client_ip: str) -> str | None:
    """Return authenticated Tailscale user login if TRUST_TAILSCALE_HEADER is enabled via localhost proxy."""
    cfg = get_web_config()
    if cfg.get("TRUST_TAILSCALE_HEADER", "false").lower() not in ("true", "1", "yes"):
        return None
    if client_ip not in ("127.0.0.1", "::1"):
        return None
    ts_user = (headers.get("Tailscale-User-Login") or "").strip().lower()
    if not ts_user:
        return None
    allowed_raw = cfg.get("ALLOWED_TAILSCALE_USERS", "")
    allowed = {u.strip().lower() for u in allowed_raw.split(",") if u.strip()}
    if not allowed or ts_user in allowed:
        return ts_user
    return None
