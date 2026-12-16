"""Tests for the timer that reads new event rows."""

from types import SimpleNamespace

import pytest

import poll_rows
import telegram_notice
from airtable_client import AirtableClient
from config import AIRTABLE_FIELDS


@pytest.fixture
def run(monkeypatch, tmp_path):
    """Replace Airtable, the service and Telegram. Returns what each one got."""
    got = SimpleNamespace(statuses=None, posted=[], notices=[], rows=["recA", "recB"],
                          form_rows=[], airtable_error=None, telegram_ok=True)

    class FakeAirtable:
        def get_record_ids_by_status(self, statuses):
            got.statuses = statuses
            if got.airtable_error:
                raise got.airtable_error
            return got.rows

        def get_new_form_row_ids(self, created_after):
            return got.form_rows

    def post(url, json, headers, timeout):
        got.posted.append((url, json))
        got.headers = headers
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"status": "accepted"})

    def notify(text):
        got.notices.append(text)
        return got.telegram_ok

    monkeypatch.setattr(poll_rows, "AirtableClient", FakeAirtable)
    monkeypatch.setattr(poll_rows.requests, "post", post)
    monkeypatch.setattr(poll_rows, "send_notice", notify)
    monkeypatch.setattr(telegram_notice, "WAITING_DIR", tmp_path / "notices")
    monkeypatch.setattr(telegram_notice, "send_notice", notify)
    monkeypatch.setattr(poll_rows, "FAILURES_FILE", tmp_path / "state" / "failures")
    monkeypatch.setattr(poll_rows, "WEBHOOK_SECRET", "test-secret")
    monkeypatch.delenv("EVENT_ROWS_SKIP", raising=False)

    def start(*args):
        monkeypatch.setattr(poll_rows.sys, "argv", ["poll_rows.py", *args])
        return poll_rows.main()

    got.start = start
    return got


def test_rows_go_to_the_service_on_this_machine(run):
    assert run.start() == 0
    assert run.posted == [
        ("http://127.0.0.1:5000/webhook/airtable", {"record_id": "recA"}),
        ("http://127.0.0.1:5000/webhook/airtable", {"record_id": "recB"}),
    ]
    assert run.headers == {"X-Webhook-Secret": "test-secret"}


def test_new_form_rows_are_sent_too(run):
    run.form_rows = ["recC"]
    run.start()
    assert [body["record_id"] for _, body in run.posted] == ["recA", "recB", "recC"]


def test_a_failed_row_is_not_polled_again(run):
    run.start()
    assert run.statuses == ("Todo", "Regenerate image")


def test_skipped_rows_and_dry_run_send_nothing(run, monkeypatch, capsys):
    monkeypatch.setenv("EVENT_ROWS_SKIP", "recA, recOther")
    assert run.start("--dry-run") == 0
    assert run.posted == []
    assert capsys.readouterr().out == "recB\n"
    run.start()
    assert [body["record_id"] for _, body in run.posted] == ["recB"]


def test_one_notice_after_six_failures_and_one_on_recovery(run):
    run.airtable_error = ConnectionError("private detail")
    assert [run.start() for _ in range(5)] == [1] * 5
    assert run.notices == []
    for _ in range(4):
        run.start()
    assert len(run.notices) == 1
    assert "ConnectionError" in run.notices[0] and "private detail" not in run.notices[0]
    run.airtable_error = None
    assert run.start() == 0
    run.start()
    assert len(run.notices) == 2


def test_a_notice_that_was_not_sent_is_tried_again(run):
    run.airtable_error = ConnectionError()
    run.telegram_ok = False
    for _ in range(7):
        run.start()
    assert len(run.notices) == 2
    run.telegram_ok = True
    run.start()
    run.start()
    assert len(run.notices) == 3


def test_short_failure_gives_no_notice(run):
    run.airtable_error = ConnectionError()
    run.start()
    run.airtable_error = None
    run.start()
    assert run.notices == []
    assert not poll_rows.FAILURES_FILE.exists()


def test_status_query_reads_ids_only_and_never_falls_back_to_all_rows():
    """A failed filter must stop the run: all rows would go to the service."""
    calls = []

    class Table:
        def all(self, **kwargs):
            calls.append(kwargs)
            if len(calls) > 1:
                raise RuntimeError("bad formula")
            return [{"id": "recA", "fields": {}}]

    airtable = AirtableClient.__new__(AirtableClient)
    airtable.table = Table()
    assert airtable.get_record_ids_by_status(("Todo", "Regenerate image")) == ["recA"]
    assert calls[0] == {
        "formula": "OR({Status} = 'Todo', {Status} = 'Regenerate image')", "fields": ["Status"],
    }
    with pytest.raises(RuntimeError):
        airtable.get_record_ids_by_status(("Todo",))
    assert len(calls) == 2


F = AIRTABLE_FIELDS
COMPLETE = {F["title"]: "Title", F["brief_description"]: "Brief", F["full_description"]: "Full",
            F["start_datetime"]: "2999-01-08T14:30:00.000Z", F["end_datetime"]: "2999-01-08T15:30:00.000Z"}


@pytest.mark.parametrize("created, changes, sent", [
    ("2026-12-20T10:00:00.000Z", {}, True),
    ("2026-12-20T10:00:00.000Z", {F["listing"]: "Eventbrite listing"}, True),
    ("2026-11-03T20:07:38.000Z", {}, False),
    *[("2026-12-20T10:00:00.000Z", {name: None}, False) for name in COMPLETE],
    ("2026-12-20T10:00:00.000Z", {F["start_datetime"]: "2020-01-08T14:30:00.000Z"}, False),
    ("2026-12-20T10:00:00.000Z", {F["eventbrite_event_id"]: "999"}, False),
    ("2026-12-20T10:00:00.000Z", {F["eventbrite_url"]: "https://eventbrite.com/e/999"}, False),
    ("2026-12-20T10:00:00.000Z", {F["listing"]: "No Eventbrite listing"}, False),
])
def test_only_complete_new_form_rows_get_a_draft(created, changes, sent):
    asked = {}

    class Table:
        def all(self, **kwargs):
            asked.update(kwargs)
            return [{"id": "recA", "createdTime": created, "fields": {**COMPLETE, **changes}}]

    airtable = AirtableClient.__new__(AirtableClient)
    airtable.table = Table()
    assert airtable.get_new_form_row_ids(poll_rows.FORM_ROWS_SINCE) == (["recA"] if sent else [])
    assert asked["formula"] == "{Status} = BLANK()"
    # Airtable refuses an unknown name in `fields`, so a renamed field fails the run.
    assert {*COMPLETE, F["listing"]} < set(asked["fields"])


def test_notice_text_is_escaped(monkeypatch):
    calls = []
    monkeypatch.setattr(telegram_notice.subprocess, "run",
                        lambda argv, **kwargs: calls.append(argv) or SimpleNamespace(returncode=0))
    assert telegram_notice.send_notice("<b>Title</b> & more") is True
    assert calls[0][-1] == "&lt;b&gt;Title&lt;/b&gt; &amp; more"
    telegram_notice.send_notice("\0" + "x" * 5000)
    assert calls[1][-1] == "x" * 1000


def test_a_draft_notice_that_was_not_sent_goes_out_on_a_later_run(run):
    run.telegram_ok = False
    telegram_notice.send_or_keep_notice("New draft")
    run.start("--dry-run")
    run.start()
    assert run.notices == ["New draft"] * 2
    run.telegram_ok = True
    run.airtable_error = ConnectionError()
    run.start()
    run.start()
    assert run.notices == ["New draft"] * 3
