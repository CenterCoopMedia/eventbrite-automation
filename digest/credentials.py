"""Read credentials from pass at run time.

The shared credentials are replaced from time to time. The digest keeps no copy
of them, so a replacement in pass is enough. This module imports nothing else
from digest/, because the failure alert uses it and must work when the rest of
the configuration is broken.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

PASS_GET = str(Path.home() / ".claude" / "pass-get")

AIRTABLE_PAT_ENTRY = "claude/eventbrite/airtable-pat"
EVENTBRITE_TOKEN_ENTRY = "claude/eventbrite/eventbrite-token"
SMTP_PASSWORD_ENTRY = "claude/services/gmail-app-password"
DASHBOARD_API_KEY_ENTRY = "claude/tokens/dashboard-api"


class ConfigError(RuntimeError):
    pass


def read_pass_entry(entry: str) -> str:
    """Return the first line of a pass entry, or raise ConfigError with its name."""
    try:
        result = subprocess.run(
            [PASS_GET, entry],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ConfigError(f"could not read pass entry {entry}: {type(e).__name__}") from e
    lines = result.stdout.splitlines()
    if result.returncode != 0 or not lines or not lines[0].strip():
        raise ConfigError(
            f"could not read pass entry {entry}: "
            f"pass-get exit {result.returncode}, {result.stderr.strip()[-200:] or 'no value'}"
        )
    return lines[0].strip()
