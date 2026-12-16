"""Email alert fired by systemd when digest-cron fails.

Run by deploy/digest-failure-alert.service via OnFailure= on the cron unit,
so a non-zero exit (config failure, Airtable outage, or any per-event
failure) produces an email to staff instead of sitting silently in a failed
systemd state that nobody looks at.

Run as: `python -m digest.alert_failure`

Deliberately minimal and self-contained: it reads ONLY the SMTP + recipient
env vars and the SMTP password from pass, rather than going through
load_config() — the cron's most likely run-level failure is a missing/invalid
credential, and load_config() raising on (say) an unreadable Eventbrite token
would kill the alert for exactly the failure it exists to report. It also never
touches the email ledger, Airtable, or Eventbrite: the alert path must not
depend on the things whose failure it reports.

The cron and the alert send mail with the same account, so one bad password
stops both. When the alert email cannot be sent for any reason, a short notice
goes out with `jawn-ops telegram notify`. It names the host and the type of the
error only. The unit still ends as failed.

Recipients default to BCC_ALWAYS (the standing staff list); override with
ALERT_RECIPIENTS in .env.digest.
"""
from __future__ import annotations

import html
import logging
import os
import smtplib
import socket
import subprocess
import sys
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path

from dotenv import load_dotenv

from digest.credentials import SMTP_PASSWORD_ENTRY, read_pass_entry

# systemd provides the env via EnvironmentFile=; the dotenv load covers
# manual runs from the repo root. Same file + defaults as digest/config.py.
load_dotenv(Path(__file__).resolve().parent.parent / ".env.digest")

logger = logging.getLogger("digest.alert")

DEFAULT_BCC = "jamditis@gmail.com,etiennec@montclair.edu,advinculaa@montclair.edu"
JAWN_OPS = str(Path.home() / ".local" / "bin" / "jawn-ops")


def _split_addresses(raw: str) -> list[str]:
    return [a.strip() for a in raw.split(",") if a.strip()]


def _recent_journal(unit: str = "digest-cron.service", lines: int = 50) -> str:
    """Last journald lines for the failed unit, so the alert email is
    actionable without SSHing in first. Best-effort — journalctl may be
    unavailable (dev machines) or need permissions."""
    try:
        out = subprocess.run(
            ["journalctl", "-u", unit, "-n", str(lines), "--no-pager"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return out.stdout.strip() or "(journalctl returned no output)"
    except Exception as e:
        return f"(could not read journal: {type(e).__name__}: {e})"


def _html_body(text: str) -> str:
    """The same text as the plain part, escaped, in a width that fits a phone."""
    return (
        '<!doctype html><html><body style="margin:0;padding:16px">'
        '<div style="max-width:600px;margin:0 auto;font:14px/1.5 sans-serif;'
        'white-space:pre-wrap;overflow-wrap:anywhere">'
        f"{html.escape(text)}</div></body></html>"
    )


def _send_email() -> None:
    smtp_host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    smtp_user = os.environ.get("SMTP_USER", "")
    from_name = os.environ.get("SMTP_FROM_NAME", "Center for Cooperative Media")
    from_email = os.environ.get("SMTP_FROM_EMAIL", "") or smtp_user
    try:
        smtp_port = int(os.environ.get("SMTP_PORT", "465"))
    except ValueError:
        smtp_port = 465

    if not smtp_user:
        raise RuntimeError("SMTP_USER is missing")

    recipients = _split_addresses(os.environ.get("ALERT_RECIPIENTS", "")) or _split_addresses(
        os.environ.get("BCC_ALWAYS", DEFAULT_BCC)
    )
    if not recipients:
        raise RuntimeError("no alert recipients configured (ALERT_RECIPIENTS/BCC_ALWAYS empty)")

    smtp_password = read_pass_entry(SMTP_PASSWORD_ENTRY)
    host = socket.gethostname()
    now = datetime.now(UTC).astimezone().strftime("%Y-%m-%d %H:%M %Z")

    msg = EmailMessage()
    msg["From"] = f"{from_name} <{from_email}>"
    msg["To"] = ", ".join(recipients)
    msg["Subject"] = f"[ALERT] digest-cron failed on {host}"
    text = (
        f"The attendee digest cron failed on {host} at {now}.\n"
        "\n"
        "Today's digests may not have gone out. Check the runbook:\n"
        "docs/operations/digest-runbook.md\n"
        "\n"
        "Quick triage:\n"
        f"  ssh {host}\n"
        "  systemctl status digest-cron.service\n"
        "  journalctl -u digest-cron.service -n 200 --no-pager\n"
        "\n"
        "Recent journal output:\n"
        "----------------------------------------\n"
        f"{_recent_journal()}\n"
    )
    msg.set_content(text)
    msg.add_alternative(_html_body(text), subtype="html")

    with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=30) as smtp:
        smtp.login(smtp_user, smtp_password)
        smtp.send_message(msg)

    logger.info("failure alert sent to %s", ", ".join(recipients))


def _notify_telegram(text: str) -> None:
    # jawn-ops prefers these two variables to its own stored credentials, and
    # .env.digest can hold old values.
    env = {
        k: v for k, v in os.environ.items()
        if k not in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")
    }
    try:
        result = subprocess.run(
            [JAWN_OPS, "telegram", "notify", "--topic", "alerts",
             "--message", html.escape(text, quote=False)],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.error("Telegram notice not sent: %s", type(e).__name__)
        return
    if result.returncode != 0:
        logger.error("Telegram notice not sent: jawn-ops exit %d", result.returncode)
        return
    logger.info("Telegram notice sent")


def send_failure_alert() -> int:
    """Return 0 when the email was sent and 1 when it was not, even if the
    Telegram notice was: the unit must show that email is broken."""
    try:
        _send_email()
    except Exception as e:
        logger.exception("alert email not sent")
        _notify_telegram(
            f"digest-cron failed on {socket.gethostname()}, and the alert email was not "
            f"sent ({type(e).__name__}). Today's attendee digests may not have gone out. "
            "Details: journalctl -u digest-cron -u digest-failure-alert"
        )
        return 1
    return 0


if __name__ == "__main__":
    logging.basicConfig(
        level="INFO", format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    sys.exit(send_failure_alert())
