import os
import re
import smtplib
import sys
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPTS_DIR not in sys.path:
    sys.path.append(SCRIPTS_DIR)

import config

logger = config.setup_logging("email_util")


def _sanitize_header(value: str) -> str:
    """Strip CR/LF characters to prevent email header injection."""
    return re.sub(r"[\r\n]+", " ", str(value)).strip()


def send_email(subject: str, body: str) -> bool:
    if not all([config.SMTP_SENDER, config.SMTP_PASSWORD, config.SMTP_RECEIVER]):
        logger.error(
            "[EMAIL ERROR] Missing SMTP_SENDER, SMTP_PASSWORD, or SMTP_RECEIVER in environment/.env"
        )
        return False

    clean_subject = _sanitize_header(subject)
    try:
        msg = MIMEMultipart()
        msg["From"] = _sanitize_header(config.SMTP_SENDER)
        msg["To"] = _sanitize_header(config.SMTP_RECEIVER)
        msg["Subject"] = clean_subject
        msg.attach(MIMEText(str(body), "plain", "utf-8"))

        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=config.HTTP_TIMEOUT) as server:
            server.starttls()
            server.login(config.SMTP_SENDER, config.SMTP_PASSWORD)
            server.send_message(msg)

        logger.info("[EMAIL SUCCESS] Sent: %s", clean_subject)
        return True
    except Exception as exc:
        logger.error("[EMAIL ERROR] Failed to send email '%s': %s", clean_subject, exc)
        return False
