"""Short Telegram notices through jawn-ops."""

import html
import logging
import os
import subprocess
from pathlib import Path

logger = logging.getLogger("eventbrite.telegram")

JAWN_OPS = str(Path.home() / ".local" / "bin" / "jawn-ops")


def send_notice(text: str) -> bool:
    """Send plain text. Returns False, and logs, when it was not sent."""
    # jawn-ops prefers these two variables to its own stored credentials, and an
    # .env file can hold old values.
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
