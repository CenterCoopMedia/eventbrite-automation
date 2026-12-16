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

    set_body('[ "$1" = claude/eventbrite/airtable-pat ] && echo pat123')
    monkeypatch.setattr("digest.config.PASS_GET", str(script))
    return set_body
