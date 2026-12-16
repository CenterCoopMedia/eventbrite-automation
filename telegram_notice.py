"""Short Telegram notices through jawn-ops."""

import html
import logging
import os
import subprocess
import uuid
from pathlib import Path

logger = logging.getLogger("eventbrite.telegram")

JAWN_OPS = str(Path.home() / ".local" / "bin" / "jawn-ops")
WAITING_DIR = Path.home() / ".local" / "state" / "eventbrite-notices"


def send_notice(text: str) -> bool:
    """Send plain text. Returns False, and logs, when it was not sent."""
    # jawn-ops prefers these two variables to its own stored credentials, and an
    # .env file can hold old values.
    # A text that Telegram or the command line refuses would block the kept notices.
    text = text.replace("\0", "")[:1000]
    env = {k: v for k, v in os.environ.items() if k not in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")}
    try:
        result = subprocess.run(
            [JAWN_OPS, "telegram", "notify", "--topic", "alerts", "--message", html.escape(text, quote=False)],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=60, env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.error("Telegram notice not sent: %s", type(e).__name__)
        return False
    if result.returncode != 0:
        logger.error("Telegram notice not sent: jawn-ops exit %d", result.returncode)
    return result.returncode == 0


def send_or_keep_notice(text: str) -> None:
    """Send plain text. Keep it for send_waiting_notices when it was not sent."""
    if send_notice(text):
        return
    try:
        WAITING_DIR.mkdir(parents=True, exist_ok=True)
        part = WAITING_DIR / f"{uuid.uuid4().hex}.part"
        part.write_text(text)
        part.rename(part.with_suffix(".txt"))
    except OSError as e:
        logger.error("Telegram notice not kept: %s", type(e).__name__)


def send_waiting_notices() -> None:
    """Try the kept notices again. poll_rows.py calls this on each run."""
    for path in WAITING_DIR.glob("*.txt"):
        if not send_notice(path.read_text()):
            return
        path.unlink()
