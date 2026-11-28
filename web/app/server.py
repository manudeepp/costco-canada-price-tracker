"""Threaded HTTP/REST & PWA server for Costco Tracker Web."""

import email.policy
import json
import logging
import mimetypes
import os
import sys
import urllib.parse
from email.parser import BytesParser
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

WEB_ROOT = Path(__file__).resolve().parent.parent
if str(WEB_ROOT) not in sys.path:
    sys.path.insert(0, str(WEB_ROOT))

from app.auth import (
    COOKIE_NAME,
    check_tailscale_header,
    create_session_token,
    get_web_config,
    update_app_pin,
    verify_pin,
    verify_session_token,
)
from app.settings_service import (
    get_public_settings,
    list_ollama_models,
    save_settings,
    send_test_email,
    test_ollama_model,
    test_scraper_site,
)
from app.tracker_service import (
    get_dashboard_data,
    resolve_pdf_path,
    set_item_claimed_adjustment,
    set_item_ignore_status,
    set_item_refund_status,
    trigger_price_matcher,
    trigger_process_inbox,
    update_receipt_items,
    upload_pdf_to_inbox,
)

STATIC_DIR = (WEB_ROOT / "static").resolve()
MAX_UPLOAD_BODY_BYTES = 60 * 1024 * 1024

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [costco-web] %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("costco-web")


def parse_multipart_files(
    content_type: str, body: bytes
) -> tuple[dict[str, str], list[tuple[str, bytes]]]:
    """Parse multipart/form-data using Python's standard email.parser.BytesParser."""
    header_bytes = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
    msg = BytesParser(policy=email.policy.default).parsebytes(header_bytes + body)
    fields: dict[str, str] = {}
    files: list[tuple[str, bytes]] = []

    if msg.is_multipart():
        for part in msg.iter_parts():
            cd = part.get("Content-Disposition", "")
            if "form-data" not in cd:
                continue
            name = part.get_param("name", header="content-disposition") or ""
            filename = part.get_param("filename", header="content-disposition")
            payload = part.get_payload(decode=True) or b""
            if filename is not None:
                files.append((str(filename), payload))
            elif name:
                fields[str(name)] = payload.decode("utf-8", errors="replace")
    return fields, files


class CostcoWebHandler(BaseHTTPRequestHandler):
    server_version = "CostcoTrackerWeb/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        logger.info("%s - %s", self.client_address[0], fmt % args)

    def _add_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "same-origin")

    def _send_json(
        self,
        payload: Any,
        status: int = HTTPStatus.OK,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self._add_security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self, max_bytes: int = MAX_UPLOAD_BODY_BYTES) -> bytes:
        length_str = self.headers.get("Content-Length", "0")
        try:
            length = int(length_str)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header") from exc
        if length < 0 or length > max_bytes:
            raise ValueError(f"Request body exceeds maximum size ({max_bytes // (1024 * 1024)} MB)")
        return self.rfile.read(length) if length > 0 else b""

    def _read_json(self) -> dict[str, Any]:
        raw = self._read_body(max_bytes=2 * 1024 * 1024)
        if not raw:
            return {}
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("JSON body must be an object")
        return parsed

    def _get_authenticated_user(self) -> str | None:
        ts_user = check_tailscale_header(self.headers, self.client_address[0])
        if ts_user:
            return f"tailscale:{ts_user}"

        cookie_header = self.headers.get("Cookie", "")
        if cookie_header:
            cookie = SimpleCookie()
            try:
                cookie.load(cookie_header)
                if COOKIE_NAME in cookie:
                    claims = verify_session_token(cookie[COOKIE_NAME].value)
                    if claims:
                        return str(claims.get("sub", "owner"))
            except Exception:
                pass

        auth_header = self.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[len("Bearer "):].strip()
            claims = verify_session_token(token)
            if claims:
                return str(claims.get("sub", "owner"))
        return None

    def _require_auth(self) -> str | None:
        user = self._get_authenticated_user()
        if not user:
            self._send_json(
                {"ok": False, "error": "Authentication required", "authenticated": False},
                status=HTTPStatus.UNAUTHORIZED,
            )
            return None
        return user

    def _serve_static_file(self, rel_path: str) -> None:
        if not rel_path or rel_path == "/":
            rel_path = "index.html"
        rel_path = rel_path.lstrip("/")
        target = (STATIC_DIR / rel_path).resolve()
        if not str(target).startswith(str(STATIC_DIR)) or not target.is_file():
            if not rel_path.startswith("api/"):
                target = STATIC_DIR / "index.html"
            else:
                self._send_json({"ok": False, "error": "Not found"}, status=HTTPStatus.NOT_FOUND)
                return

        content = target.read_bytes()
        ctype, _ = mimetypes.guess_type(str(target))
        if target.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif target.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif target.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        elif target.suffix == ".json":
            ctype = "application/manifest+json; charset=utf-8"
        elif target.suffix == ".svg":
            ctype = "image/svg+xml"

        self.send_response(HTTPStatus.OK)
        self._add_security_headers()
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache" if target.name in ("index.html", "sw.js") else "public, max-age=300")
        self.end_headers()
        self.wfile.write(content)

    def _serve_pdf(self, scope: str, filename: str) -> None:
        try:
            pdf_path = resolve_pdf_path(scope, urllib.parse.unquote(filename))
        except FileNotFoundError:
            self._send_json({"ok": False, "error": "PDF not found"}, status=HTTPStatus.NOT_FOUND)
            return
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return

        content = pdf_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self._add_security_headers()
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", f'inline; filename="{pdf_path.name}"')
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "private, max-age=3600")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            self._send_json({"ok": True, "service": "costco-tracker-web"})
            return

        if path == "/api/auth/status":
            user = self._get_authenticated_user()
            self._send_json({"ok": True, "authenticated": bool(user), "user": user})
            return

        if path == "/api/dashboard":
            if not self._require_auth():
                return
            try:
                self._send_json({"ok": True, **get_dashboard_data()})
            except Exception as exc:
                logger.exception("Error generating dashboard data")
                self._send_json(
                    {"ok": False, "error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR
                )
            return

        if path == "/api/settings":
            if not self._require_auth():
                return
            self._send_json({"ok": True, "settings": get_public_settings()})
            return

        if path == "/api/ollama/models":
            if not self._require_auth():
                return
            self._send_json({"ok": True, **list_ollama_models()})
            return

        if path.startswith("/api/pdfs/"):
            if not self._require_auth():
                return
            parts = path[len("/api/pdfs/"):].split("/", 1)
            if len(parts) != 2:
                self._send_json({"ok": False, "error": "Invalid PDF URL"}, status=HTTPStatus.BAD_REQUEST)
                return
            self._serve_pdf(parts[0], parts[1])
            return

        if path.startswith("/api/"):
            self._send_json({"ok": False, "error": "API endpoint not found"}, status=HTTPStatus.NOT_FOUND)
            return

        self._serve_static_file(path)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/auth/login":
            try:
                body = self._read_json()
                pin = str(body.get("pin", ""))
                if not verify_pin(pin):
                    self._send_json(
                        {"ok": False, "error": "Invalid PIN or password"},
                        status=HTTPStatus.UNAUTHORIZED,
                    )
                    return
                token = create_session_token("owner")
                cookie = (
                    f"{COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={168 * 3600}"
                )
                self._send_json(
                    {"ok": True, "authenticated": True, "user": "owner"},
                    extra_headers={"Set-Cookie": cookie},
                )
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/auth/logout":
            cookie = f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
            self._send_json(
                {"ok": True, "authenticated": False},
                extra_headers={"Set-Cookie": cookie},
            )
            return

        if path == "/share-upload":
            # Android PWA Web Share Target handler
            if not self._get_authenticated_user():
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", "/?share_error=auth_required")
                self.end_headers()
                return
            try:
                ctype = self.headers.get("Content-Type", "")
                raw = self._read_body()
                _, files = parse_multipart_files(ctype, raw)
                uploaded_count = 0
                for idx, (fname, fbytes) in enumerate(files):
                    if fbytes:
                        is_last = idx == len(files) - 1
                        upload_pdf_to_inbox(fname or "shared_receipt.pdf", fbytes, process_immediately=is_last)
                        uploaded_count += 1
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", f"/?shared_uploaded={uploaded_count}")
                self.end_headers()
            except Exception as exc:
                logger.error("Web share upload failed: %s", exc)
                msg = urllib.parse.quote(str(exc))
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", f"/?share_error={msg}")
                self.end_headers()
            return

        if not self._require_auth():
            return

        try:
            if path == "/api/auth/change-pin":
                body = self._read_json()
                update_app_pin(str(body.get("current_pin", "")), str(body.get("new_pin", "")))
                self._send_json({"ok": True, "message": "Access PIN/password updated"})
                return

            if path == "/api/upload":
                ctype = self.headers.get("Content-Type", "")
                raw = self._read_body()
                if "multipart/form-data" in ctype:
                    fields, files = parse_multipart_files(ctype, raw)
                    if not files:
                        raise ValueError("No PDF file provided in multipart upload")
                    process_now = fields.get("process_now", "true").lower() in ("true", "1", "yes")
                    results = []
                    for idx, (fname, fbytes) in enumerate(files):
                        should_run = process_now and (idx == len(files) - 1)
                        results.append(upload_pdf_to_inbox(fname, fbytes, process_immediately=should_run))
                    self._send_json({"ok": True, "uploads": results})
                else:
                    fname = self.headers.get("X-Filename", "receipt.pdf")
                    res = upload_pdf_to_inbox(fname, raw, process_immediately=True)
                    self._send_json({"ok": True, "uploads": [res]})
                return

            if path == "/api/actions/process-inbox":
                self._send_json(trigger_process_inbox())
                return

            if path == "/api/actions/run-matcher":
                self._send_json(trigger_price_matcher())
                return

            if path == "/api/items/refund":
                body = self._read_json()
                res = set_item_refund_status(
                    str(body.get("receipt_id", "")),
                    str(body.get("item_id", "")),
                    bool(body.get("refunded", True)),
                )
                self._send_json(res)
                return

            if path == "/api/items/ignore":
                body = self._read_json()
                res = set_item_ignore_status(
                    str(body.get("receipt_id", "")),
                    str(body.get("item_id", "")),
                    bool(body.get("ignored", True)),
                )
                self._send_json(res)
                return

            if path == "/api/items/claim-adjustment":
                body = self._read_json()
                res = set_item_claimed_adjustment(
                    str(body.get("receipt_id", "")),
                    str(body.get("item_id", "")),
                    bool(body.get("claimed", True)),
                    savings=body.get("savings"),
                    sale_price=body.get("sale_price"),
                )
                self._send_json(res)
                return

            if path == "/api/settings/test-ollama":
                body = self._read_json()
                self._send_json(test_ollama_model(body.get("model")))
                return

            if path == "/api/settings/test-scraper":
                body = self._read_json()
                self._send_json(test_scraper_site(body))
                return

            if path == "/api/settings/test-email":
                self._send_json(send_test_email())
                return

            self._send_json({"ok": False, "error": "Unknown endpoint"}, status=HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            logger.exception("Error handling POST %s", path)
            self._send_json(
                {"ok": False, "error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR
            )

    def do_PUT(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if not self._require_auth():
            return

        try:
            if path == "/api/settings":
                body = self._read_json()
                updated = save_settings(body)
                self._send_json({"ok": True, "settings": updated})
                return

            if path.startswith("/api/receipts/") and path.endswith("/items"):
                fname = urllib.parse.unquote(path[len("/api/receipts/") : -len("/items")]).strip("/")
                body = self._read_json()
                res = update_receipt_items(fname, body.get("items", []))
                self._send_json(res)
                return

            self._send_json({"ok": False, "error": "Unknown PUT endpoint"}, status=HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            logger.exception("Error handling PUT %s", path)
            self._send_json(
                {"ok": False, "error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR
            )


def run_server(host: str | None = None, port: int | None = None) -> None:
    cfg = get_web_config()
    bind_host = host or cfg.get("WEB_HOST", "127.0.0.1")
    bind_port = port or int(cfg.get("WEB_PORT", "8000") or 8000)
    server = ThreadingHTTPServer((bind_host, bind_port), CostcoWebHandler)
    logger.info("Costco Tracker Web running on http://%s:%d", bind_host, bind_port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down server...")
    finally:
        server.server_close()


if __name__ == "__main__":
    run_server()
