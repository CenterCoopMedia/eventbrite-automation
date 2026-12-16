"""Tests for the webhook server: routing, validation, duplicate guards, and
failure visibility.

These pin the reliability contract added in the hardening pass:
  - failures set the record's Status to ERROR_STATUS and write the Logs field
  - a record that already has an Eventbrite event ID is repaired, not
    re-created (no duplicate drafts)
  - concurrent fires for the same record are rejected
  - a new draft and a failed draft send one Telegram notice each
"""

from types import SimpleNamespace

import pytest

import webhook_server
from airtable_client import AirtableClient
from config import DEFAULT_BANNER, ERROR_STATUS, PROCESSED_STATUS


@pytest.fixture
def client():
    webhook_server.app.config["TESTING"] = True
    with webhook_server.app.test_client() as c:
        yield c


@pytest.fixture(autouse=True)
def clean_state():
    def _clear():
        with webhook_server._status_lock:
            webhook_server.processing_status.clear()
        with webhook_server._in_flight_lock:
            webhook_server._in_flight.clear()
        webhook_server._created_events.clear()
        webhook_server._failures_told.clear()

    _clear()
    yield
    _clear()


class FakeAirtable:
    """Records every state-changing call so tests can assert on them."""

    def __init__(self, record=None):
        self.record = record
        self.status_updates = []
        self.log_entries = []
        self.marked = []
        self.mark_result = True

    def get_record_by_id(self, record_id):
        return self.record

    def update_status(self, record_id, status):
        self.status_updates.append((record_id, status))
        return True

    def update_log(self, record_id, message):
        self.log_entries.append((record_id, message))
        return True

    def mark_as_processed(self, record_id, url, event_id=None):
        self.marked.append((record_id, url, event_id))
        return self.mark_result

    def update_event_id(self, record_id, event_id):
        return True


def _record(**overrides):
    defaults = dict(
        record_id="rec1234567890",
        title="Test event",
        status="Todo",
        eventbrite_event_id=None,
        eventbrite_url=None,
        validation_warnings=[],
        is_virtual=True,
        brief_description="Brief",
        event_type="Virtual",
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


@pytest.fixture
def pipeline(monkeypatch):
    """Install fakes for the two clients and collect the Telegram notices."""
    def install(airtable, create_raises=None):
        def fake_upload(path):
            assert path == DEFAULT_BANNER and path.exists()
            return "logo-1"

        def fake_create(event, logo_id=None):
            if create_raises:
                raise create_raises
            install.created.append(event)
            return SimpleNamespace(event_id="999", url="https://eventbrite.com/e/999", warnings=[])

        class _FakeAirtableFactory:
            extract_event_id_from_url = staticmethod(AirtableClient.extract_event_id_from_url)

            def __new__(cls):
                return airtable

        monkeypatch.setattr(webhook_server, "AirtableClient", _FakeAirtableFactory)
        monkeypatch.setattr(webhook_server, "EventbriteClient", lambda: SimpleNamespace(
            upload_image=fake_upload, create_draft_event=fake_create))

    install.created, install.notices = [], []
    monkeypatch.setattr(webhook_server, "send_or_keep_notice", install.notices.append)
    return install


# --- Route validation -------------------------------------------------------

def test_missing_json_returns_400(client):
    resp = client.post("/webhook/airtable", data="", content_type="application/json")
    assert resp.status_code == 400


def test_invalid_record_id_returns_400(client):
    resp = client.post("/webhook/airtable", json={"record_id": "not-a-record"})
    assert resp.status_code == 400


def test_unknown_status_returns_404(client):
    resp = client.get("/webhook/status/recUNKNOWN123")
    assert resp.status_code == 404
    assert resp.get_json()["status"] == "unknown"


def test_health_check_reports_in_flight(client):
    resp = client.get("/")
    body = resp.get_json()
    assert resp.status_code == 200
    assert body["status"] == "ok"
    assert body["in_flight"] == 0


# --- Async accept + duplicate-fire rejection --------------------------------

def test_async_request_is_accepted(client, monkeypatch):
    submitted = []
    monkeypatch.setattr(webhook_server._executor, "submit", lambda fn, *a: submitted.append(a))
    resp = client.post("/webhook/airtable", json={"record_id": "rec1234567890"})
    assert resp.status_code == 202
    assert submitted == [("rec1234567890",)]
    assert webhook_server.processing_status["rec1234567890"]["status"] == "processing"


def test_duplicate_fire_while_processing_is_not_resubmitted(client, monkeypatch):
    submitted = []
    monkeypatch.setattr(webhook_server._executor, "submit", lambda fn, *a: submitted.append(a))
    client.post("/webhook/airtable", json={"record_id": "rec1234567890"})
    resp = client.post("/webhook/airtable", json={"record_id": "rec1234567890"})
    assert resp.status_code == 202
    assert resp.get_json()["status"] == "already_processing"
    assert len(submitted) == 1


def test_in_flight_claim_blocks_concurrent_processing(monkeypatch):
    assert webhook_server._try_claim("rec1234567890")
    result = webhook_server.process_record("rec1234567890")
    assert result == {
        "success": False,
        "error": "already_processing",
        "record_id": "rec1234567890",
    }
    webhook_server._release("rec1234567890")


# --- Pipeline behavior ------------------------------------------------------

def test_successful_processing_marks_record(pipeline):
    airtable = FakeAirtable(record=_record())
    pipeline(airtable)

    result = webhook_server.process_record("rec1234567890")

    assert result["success"] is True
    assert airtable.marked == [("rec1234567890", "https://eventbrite.com/e/999", "999")]


def test_failure_sets_error_status_and_log(pipeline):
    airtable = FakeAirtable(record=_record())
    pipeline(airtable, create_raises=RuntimeError("EB down"))

    result = webhook_server.process_record("rec1234567890")

    assert result["success"] is False
    assert (("rec1234567890", ERROR_STATUS)) in airtable.status_updates
    assert any("EB down" in msg for _, msg in airtable.log_entries)


def test_existing_event_id_repairs_instead_of_duplicating(pipeline):
    """A record with an Eventbrite event ID but unprocessed status must not
    get a second draft — that's the partial-failure scenario where the draft
    was created but the Airtable write failed."""
    airtable = FakeAirtable(
        record=_record(eventbrite_event_id="777", eventbrite_url="https://eventbrite.com/e/777")
    )
    pipeline(airtable)
    result = webhook_server.process_record("rec1234567890")

    assert result["success"] is True
    assert "repaired" in result["message"]
    assert pipeline.created == []
    assert airtable.marked == [("rec1234567890", "https://eventbrite.com/e/777", "777")]


def test_already_processed_record_is_skipped(pipeline):
    airtable = FakeAirtable(record=_record(status=PROCESSED_STATUS))
    pipeline(airtable)
    result = webhook_server.process_record("rec1234567890")
    assert result["success"] is True
    assert result["message"] == "Already processed"
    assert airtable.marked == []


def test_airtable_persistence_failure_reports_failure(pipeline):
    """Draft created but the Airtable status write failed: the result must be
    a failure (retryable), and the in-process cache must let the retry repair
    the record instead of creating a second draft."""
    webhook_server._created_events.clear()
    airtable = FakeAirtable(record=_record())
    airtable.mark_result = False
    pipeline(airtable)

    result = webhook_server.process_record("rec1234567890")

    assert result["success"] is False
    assert result["error"] == "airtable_update_failed"
    assert result["eventbrite_event_id"] == "999"
    # the draft is remembered in-process for the duplicate guard
    assert webhook_server._created_events["rec1234567890"] == (
        "999", "https://eventbrite.com/e/999"
    )

    # Retry with Airtable recovered: repair path, no second create
    airtable2 = FakeAirtable(record=_record())  # Airtable still has no event ID

    pipeline(airtable2)
    result2 = webhook_server.process_record("rec1234567890")
    assert result2["success"] is True
    assert "repaired" in result2["message"]
    assert airtable2.marked == [("rec1234567890", "https://eventbrite.com/e/999", "999")]
    webhook_server._created_events.clear()


# --- Status map bounds ------------------------------------------------------

def test_status_map_is_bounded():
    for i in range(webhook_server.MAX_STATUS_ENTRIES + 50):
        webhook_server._set_status(f"rec{i:013d}", {"status": "completed"})
    assert len(webhook_server.processing_status) == webhook_server.MAX_STATUS_ENTRIES
    # oldest entries evicted first
    assert "rec0000000000000" not in webhook_server.processing_status


# --- Optional auth ----------------------------------------------------------

def test_auth_enforced_when_enabled(client, monkeypatch):
    monkeypatch.setattr(webhook_server, "WEBHOOK_REQUIRE_AUTH", True)
    monkeypatch.setattr(webhook_server, "WEBHOOK_SECRET", "s3cret")

    resp = client.post("/webhook/airtable", json={"record_id": "rec1234567890"})
    assert resp.status_code == 401

    monkeypatch.setattr(webhook_server._executor, "submit", lambda fn, *a: None)
    resp = client.post(
        "/webhook/airtable", json={"record_id": "rec1234567890", "secret": "s3cret"}
    )
    assert resp.status_code == 202


def test_auth_not_enforced_by_default(client, monkeypatch):
    monkeypatch.setattr(webhook_server, "WEBHOOK_SECRET", "s3cret")
    monkeypatch.setattr(webhook_server._executor, "submit", lambda fn, *a: None)
    resp = client.post("/webhook/airtable", json={"record_id": "rec1234567890"})
    assert resp.status_code == 202


def test_late_request_does_not_clear_a_row_that_needs_review(pipeline):
    """The timer can read a row just before another request for it fails."""
    airtable = FakeAirtable(record=_record(status=ERROR_STATUS, eventbrite_event_id="999"))
    pipeline(airtable)

    assert webhook_server.process_record("rec1234567890")["success"] is False
    assert airtable.marked == [] and airtable.status_updates == []


def test_unlinked_draft_is_repaired_from_the_error_status(pipeline):
    airtable = FakeAirtable(record=_record(status=ERROR_STATUS))
    pipeline(airtable)
    webhook_server._created_events["rec1234567890"] = ("999", "https://eventbrite.com/e/999")

    assert webhook_server.process_record("rec1234567890")["success"] is True
    assert airtable.marked == [("rec1234567890", "https://eventbrite.com/e/999", "999")]


@pytest.mark.parametrize("stored", [
    {"eventbrite_event_id": "999"},
    {"eventbrite_url": "https://www.eventbrite.com/e/test-tickets-1234567890"},
])
def test_regenerate_request_asks_for_a_custom_banner(pipeline, stored):
    """No success and no second draft, also when the Airtable automation fires
    again on the new Status."""
    airtable = FakeAirtable(record=_record(status="Regenerate image", **stored))
    pipeline(airtable)

    assert webhook_server.process_record("rec1234567890")["success"] is False
    assert airtable.log_entries == [("rec1234567890", "Ask Pattern in Slack for a custom banner")]
    assert airtable.status_updates == [("rec1234567890", ERROR_STATUS)]

    airtable.record.status = ERROR_STATUS
    assert webhook_server.process_record("rec1234567890")["error"] == "needs_review"
    assert airtable.marked == [] and pipeline.notices == []


# --- Telegram notices -------------------------------------------------------

def test_new_draft_sends_one_notice(pipeline):
    airtable = FakeAirtable(record=_record())
    airtable.mark_result = False
    pipeline(airtable)
    webhook_server.process_record("rec1234567890")
    airtable.mark_result = True
    webhook_server.process_record("rec1234567890")  # repairs the row

    assert len(pipeline.notices) == 1
    assert "(unpublished): Test event\nhttps://eventbrite.com/e/999" in pipeline.notices[0]


def test_failed_draft_sends_one_notice_per_attempt_by_staff(pipeline):
    airtable = FakeAirtable(record=_record())
    pipeline(airtable, create_raises=RuntimeError("EB down"))
    webhook_server.process_record("rec1234567890")
    airtable.record.status = ERROR_STATUS
    webhook_server.process_record("rec1234567890")  # the Airtable automation

    assert len(pipeline.notices) == 1
    assert "not made: Test event" in pipeline.notices[0] and "EB down" not in pipeline.notices[0]

    airtable.record.status = "Todo"
    webhook_server.process_record("rec1234567890")
    assert len(pipeline.notices) == 2


def test_failed_draft_sends_one_notice_while_airtable_refuses_the_status(pipeline):
    airtable = FakeAirtable(record=_record(status=None))
    airtable.update_status = lambda record_id, status: False
    pipeline(airtable, create_raises=RuntimeError("EB down"))
    for _ in range(3):  # the timer sends the row again
        webhook_server.process_record("rec1234567890")

    assert len(pipeline.notices) == 1
    assert "could not be updated" in pipeline.notices[0]
