"""Read new event rows on a timer and hand them to the webhook service.

Run by deploy/event-rows.timer. Each run asks Airtable for the rows whose Status
asks for work and posts each record ID to the service on this machine. The
service does the work in its one process, so its duplicate guards also cover a
row that arrives from somewhere else at the same time.

Usage:
    python poll_rows.py             # One run
    python poll_rows.py --dry-run   # Print the record IDs, send nothing
"""
import argparse
import logging
import os
import subprocess
import sys
from pathlib import Path

import requests

from airtable_client import AirtableClient
from config import REGENERATE_STATUS, WEBHOOK_SECRET

logger = logging.getLogger("eventbrite.poll")

# "Needs review" is not here: a failed row gets that status, and the timer would
# repeat it forever. Staff set "Todo" to try again.
POLLED_STATUSES = ("Todo", REGENERATE_STATUS)
SERVICE_URL = "http://127.0.0.1:5000/webhook/airtable"
FAILURES_FILE = Path.home() / ".local" / "state" / "event-rows-failures"
NOTICE_AFTER = 6  # failed runs in a row; 30 minutes with the 5 minute timer
JAWN_OPS = str(Path.home() / ".local" / "bin" / "jawn-ops")


def send_rows(dry_run: bool) -> None:
    headers = {"X-Webhook-Secret": WEBHOOK_SECRET} if WEBHOOK_SECRET else {}
    skip = set(os.getenv("EVENT_ROWS_SKIP", "").replace(",", " ").split())
    for record_id in AirtableClient().get_record_ids_by_status(POLLED_STATUSES):
        if record_id in skip:
            continue
        if dry_run:
            print(record_id)
            continue
        response = requests.post(SERVICE_URL, json={"record_id": record_id}, headers=headers, timeout=30)
        response.raise_for_status()
        logger.info("Sent %s: %s", record_id, response.json().get("status"))


def _notify(text: str) -> bool:
    try:
        result = subprocess.run(
            [JAWN_OPS, "telegram", "notify", "--topic", "alerts", "--message", text],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.error("Telegram notice not sent: %s", type(e).__name__)
        return False
    if result.returncode != 0:
        logger.error("Telegram notice not sent: jawn-ops exit %d", result.returncode)
    return result.returncode == 0


def _failures() -> int:
    try:
        return int(FAILURES_FILE.read_text())
    except (OSError, ValueError):
        return 0


def record_result(error: Exception | None) -> None:
    """Count failed runs in a row. One notice goes out when the count reaches
    NOTICE_AFTER, and one when the runs work again after that. A notice that
    Telegram did not take is tried again on the next run."""
    failures = _failures()
    if error is None:
        if failures >= NOTICE_AFTER and not _notify("Eventbrite drafts: new event rows are read again."):
            return
        FAILURES_FILE.unlink(missing_ok=True)
        return
    failures += 1
    if failures == NOTICE_AFTER and not _notify(
        f"Eventbrite drafts: new event rows were not read for {failures} runs in a row "
        f"({type(error).__name__}). Staff requests wait. Details: journalctl -u event-rows"
    ):
        failures -= 1
    FAILURES_FILE.parent.mkdir(parents=True, exist_ok=True)
    FAILURES_FILE.write_text(str(failures))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print the record IDs and send nothing")
    args = parser.parse_args()
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    error = None
    try:
        send_rows(args.dry_run)
    except Exception as e:
        logger.exception("Run failed")
        error = e
    if not args.dry_run:
        record_result(error)
    return 1 if error else 0


if __name__ == "__main__":
    sys.exit(main())
