"""Tests for the timer that reads new event rows."""

from types import SimpleNamespace

import pytest

import poll_rows
from airtable_client import AirtableClient


@pytest.fixture
def run(monkeypatch, tmp_path):
    """Replace Airtable, the service and Telegram. Returns what each one got."""
    got = SimpleNamespace(statuses=None, posted=[], notices=[], rows=["recA", "recB"],
                          airtable_error=None, telegram_ok=True)

    class FakeAirtable:
        def get_record_ids_by_status(self, statuses):
            got.statuses = statuses
            if got.airtable_error:
                raise got.airtable_error
            return got.rows

    def post(url, json, headers, timeout):
        got.posted.append((url, json))
        got.headers = headers
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"status": "accepted"})

    def notify(text):
        got.notices.append(text)
        return got.telegram_ok

    monkeypatch.setattr(poll_rows, "AirtableClient", FakeAirtable)
    monkeypatch.setattr(poll_rows.requests, "post", post)
    monkeypatch.setattr(poll_rows, "_notify", notify)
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
    """get_unprocessed_records reads the whole table when the filter fails. The
    timer must not: it would send every row."""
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
