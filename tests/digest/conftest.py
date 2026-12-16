import os
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def env(monkeypatch):
    """Scrub project-prefixed env vars so tests start clean, then return monkeypatch."""
    for key in list(os.environ):
        if key.startswith(
            (
                "EVENTBRITE_",
                "AIRTABLE_",
                "DASHBOARD_",
                "SMTP_",
                "BCC_",
                "GEMINI_",
                "CODEX_",
                "TELEGRAM_",
                "LOGO_URL",
                "JAWN_OPS_",
            )
        ):
            monkeypatch.delenv(key, raising=False)
    return monkeypatch


@pytest.fixture(autouse=True)
def pass_get(monkeypatch, tmp_path):
    """Replace pass-get with a small script, so no test reads a real credential.
    Returns a function that sets the script's body."""
    script = tmp_path / "pass-get"

    def set_body(body):
        script.write_text(f"#!/bin/sh\n{body}\n")
        script.chmod(0o700)

    set_body("""case "$1" in
claude/eventbrite/airtable-pat) echo pat123 ;;
claude/eventbrite/eventbrite-token) echo tok123 ;;
claude/services/gmail-app-password) echo smtp123 ;;
claude/tokens/dashboard-api) echo dash123 ;;
*) exit 1 ;;
esac""")
    monkeypatch.setattr("digest.credentials.PASS_GET", str(script))
    return set_body


@pytest.fixture(autouse=True)
def telegram_notices(monkeypatch, tmp_path):
    """Replace jawn-ops with a script that records its arguments and Telegram
    variables, so no test sends a message. Returns a function that reads them."""
    log = tmp_path / "jawn-ops.log"
    script = tmp_path / "jawn-ops"
    script.write_text(
        "#!/bin/sh\n"
        f"exec >> '{log}'\n"
        'for arg in "$@"; do echo "$arg"; done\n'
        'echo "telegram variables: [$TELEGRAM_BOT_TOKEN$TELEGRAM_CHAT_ID]"\n'
    )
    script.chmod(0o700)
    monkeypatch.setattr("digest.alert_failure.JAWN_OPS", str(script))
    return lambda: log.read_text() if log.exists() else ""
