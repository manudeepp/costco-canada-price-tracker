import os
import subprocess
import sys
import time

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPTS_DIR not in sys.path:
    sys.path.append(SCRIPTS_DIR)

import config
from email_util import send_email

logger = config.setup_logging("watcher")

INBOX_DIR = config.INBOX_DIR
PROCESSOR_SCRIPT = config.PROCESSOR_SCRIPT
PYTHON_BIN = config.PYTHON_BIN
PROCESSOR_TIMEOUT = max(300, config.OLLAMA_TIMEOUT * 3)


def get_stable_pdf_files() -> list[str]:
    """Return PDF file paths in INBOX_DIR whose sizes stay non-zero and unchanged."""
    os.makedirs(INBOX_DIR, exist_ok=True)
    pdfs = [f for f in os.listdir(INBOX_DIR) if f.lower().endswith(".pdf")]
    if not pdfs:
        return []

    initial_sizes: dict[str, int] = {}
    for name in pdfs:
        fp = os.path.join(INBOX_DIR, name)
        try:
            size = os.path.getsize(fp)
            if size > 0:
                initial_sizes[fp] = size
        except OSError:
            continue

    if not initial_sizes:
        return []

    time.sleep(config.WATCHER_STABILITY_DELAY)

    stable_files: list[str] = []
    for fp, size1 in initial_sizes.items():
        try:
            if os.path.getsize(fp) == size1:
                stable_files.append(fp)
        except OSError:
            continue
    return stable_files


def main() -> None:
    os.makedirs(INBOX_DIR, exist_ok=True)
    logger.info("Starting Costco Receipt Watcher on %s", INBOX_DIR)

    send_email(
        "🟢 Costco Tracker: Server Started",
        "The Costco Receipt Watcher service has successfully started on the Ubuntu server. "
        "It is now actively monitoring the inbox for new PDF uploads.",
    )

    while True:
        try:
            ready_files = get_stable_pdf_files()
            if ready_files:
                logger.info("Detected %d stable PDF(s) in inbox; launching processor", len(ready_files))
                try:
                    result = subprocess.run(
                        [PYTHON_BIN, PROCESSOR_SCRIPT],
                        timeout=PROCESSOR_TIMEOUT,
                        check=False,
                    )
                    if result.returncode != 0:
                        logger.error("process_inbox.py exited with status %d", result.returncode)
                except subprocess.TimeoutExpired:
                    logger.error(
                        "process_inbox.py timed out after %ds; continuing watch loop",
                        PROCESSOR_TIMEOUT,
                    )
                    send_email(
                        "🔴 Costco Tracker: Processor Timeout",
                        f"process_inbox.py timed out after {PROCESSOR_TIMEOUT}s while handling inbox PDFs.",
                    )
        except Exception as exc:
            logger.error("Unexpected error in watcher loop: %s", exc)

        time.sleep(config.WATCHER_POLL_INTERVAL)


if __name__ == "__main__":
    main()
