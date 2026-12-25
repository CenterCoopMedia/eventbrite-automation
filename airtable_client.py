"""
Airtable API client for event automation.

Handles fetching new event requests and updating records with Eventbrite URLs.
"""

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from pyairtable import Api

from config import (
    AIRTABLE_BASE_ID,
    AIRTABLE_FIELDS,
    AIRTABLE_PAT,
    AIRTABLE_TABLE_ID,
    PROCESSED_STATUS,
)

logger = logging.getLogger("eventbrite.airtable")

NO_LISTING = "No Eventbrite listing"


@dataclass
class EventRecord:
    """Represents an event record from Airtable."""

    record_id: str
    title: str
    brief_description: str
    full_description: str
    start_datetime: datetime | None
    end_datetime: datetime | None
    event_type: str  # "In-person" or "Virtual"
    pricing: str  # "Free" or "Paid"
    speaker_info: str | None = None
    location: str | None = None
    requester: str | None = None
    status: str | None = None
    eventbrite_status: str | None = None
    # Eventbrite tracking
    eventbrite_event_id: str | None = None  # For updating existing events
    eventbrite_url: str | None = None  # URL of the created event

    @property
    def has_valid_brief_description(self) -> bool:
        """Check if brief_description is valid (not empty, not a URL)."""
        if not self.brief_description:
            return False
        # Check if it looks like a URL
        if self.brief_description.startswith(("http://", "https://", "www.")):
            return False
        return True

    @property
    def has_valid_full_description(self) -> bool:
        """Check if full_description is valid (not empty)."""
        return bool(self.full_description and self.full_description.strip())

    @property
    def validation_warnings(self) -> list[str]:
        """Get list of validation warnings for this record."""
        warnings = []
        if not self.has_valid_brief_description:
            warnings.append("Brief description is missing or invalid (contains URL)")
        if not self.has_valid_full_description:
            warnings.append("Full description is missing")
        if not self.start_datetime:
            warnings.append("Start date/time is missing")
        return warnings

    @property
    def is_virtual(self) -> bool:
        """Check if event is virtual/online."""
        if not self.event_type:
            return False
        return "virtual" in self.event_type.lower()

    @property
    def is_free(self) -> bool:
        """Check if event is free."""
        if not self.pricing:
            return True
        return "free" in self.pricing.lower()

    @property
    def speaker_info_html(self) -> str | None:
        """Format speaker information for HTML display."""
        if not self.speaker_info:
            return None
        # Return as-is since it's already a combined field
        return self.speaker_info.replace("\n", "<br>")


class AirtableClient:
    """Client for interacting with Airtable event request table."""

    def __init__(self):
        # Bounded requests so a hung Airtable call can't stall a worker thread.
        # pyairtable retries 429 rate limits internally.
        self.api = Api(AIRTABLE_PAT, timeout=(10, 60))
        self.table = self.api.table(AIRTABLE_BASE_ID, AIRTABLE_TABLE_ID)

    def get_row_ids_to_send(self, statuses: tuple[str, ...], created_after: datetime) -> list[str]:
        """IDs of the rows with one of these statuses, then of the new form rows, from one read.

        The form leaves Status blank. A row without a Status counts when it is complete,
        was made after `created_after` and still needs a draft. Raises when Airtable fails
        or a field name changed, so that new rows are never ignored without a sign."""
        f = AIRTABLE_FIELDS
        status = f["status"]
        required = [f[k] for k in ("title", "brief_description", "full_description",
                                   "start_datetime", "end_datetime")]
        existing = [f["eventbrite_event_id"], f["eventbrite_url"]]
        asked = ", ".join(f"{{{status}}} = {value!r}" for value in statuses)
        rows = self.table.all(formula=f"OR({asked}, {{{status}}} = BLANK())",
                              fields=[status, *required, *existing, f["listing"]])

        def when(text: str) -> datetime:
            return datetime.fromisoformat(text.replace("Z", "+00:00"))

        form_rows = [
            row["id"] for row in rows
            if not row["fields"].get(status)
            and when(row["createdTime"]) > created_after
            and all(row["fields"].get(name) for name in required)
            and not any(row["fields"].get(name) for name in existing)
            and row["fields"].get(f["listing"]) != NO_LISTING
            and when(row["fields"][f["start_datetime"]]) > datetime.now(UTC)
        ]
        return [row["id"] for row in rows if row["fields"].get(status) in statuses] + form_rows

    def get_record_by_id(self, record_id: str) -> EventRecord | None:
        """Fetch a specific record by ID."""
        try:
            record = self.table.get(record_id)
            return self._parse_record(record)
        except Exception as e:
            logger.error("Error fetching record %s: %s", record_id, e)
            return None

    def mark_as_processed(
        self,
        record_id: str,
        eventbrite_url: str,
        eventbrite_event_id: str | None = None,
    ) -> bool:
        """
        Mark a record as processed by updating the Status field.

        Args:
            record_id: Airtable record ID
            eventbrite_url: URL of the created Eventbrite draft event
            eventbrite_event_id: Eventbrite event ID (for later updates)

        Returns:
            True if update succeeded, False otherwise
        """
        status_field = AIRTABLE_FIELDS.get("status")
        url_field = AIRTABLE_FIELDS.get("eventbrite_url")
        event_id_field = AIRTABLE_FIELDS.get("eventbrite_event_id")

        if not status_field:
            logger.warning("No Status field configured, cannot mark as processed")
            return False

        try:
            # Build update payload
            update_data = {status_field: PROCESSED_STATUS}

            # Add URL if field exists
            if url_field:
                update_data[url_field] = eventbrite_url

            # Add event ID if field exists and ID provided
            if event_id_field and eventbrite_event_id:
                update_data[event_id_field] = eventbrite_event_id

            self.table.update(record_id, update_data)
            logger.info(
                "Marked record %s as '%s' (url=%s, event_id=%s)",
                record_id, PROCESSED_STATUS, eventbrite_url, eventbrite_event_id,
            )
            return True
        except Exception:
            logger.exception(
                "Error updating record %s — make sure '%s' is a valid option in the Status field",
                record_id, PROCESSED_STATUS,
            )
            return False

    def update_status(self, record_id: str, new_status: str) -> bool:
        """
        Update just the Status field of a record.

        Args:
            record_id: Airtable record ID
            new_status: New status value to set

        Returns:
            True if update succeeded, False otherwise
        """
        status_field = AIRTABLE_FIELDS.get("status")

        if not status_field:
            logger.warning("No Status field configured")
            return False

        try:
            self.table.update(record_id, {status_field: new_status})
            logger.info("Updated record %s status to '%s'", record_id, new_status)
            return True
        except Exception:
            logger.exception("Error updating status for %s", record_id)
            return False

    def update_log(self, record_id: str, message: str) -> bool:
        """Append a timestamped message to the Automation log field."""
        log_field = AIRTABLE_FIELDS.get("automation_log")
        if not log_field:
            logger.warning("No Automation log field configured")
            return False

        try:
            # Get existing log content to append
            record = self.table.get(record_id)
            existing = record.get("fields", {}).get(log_field, "")

            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            entry = f"[{timestamp}] {message}"
            updated = f"{existing}\n{entry}".strip()

            # Keep only the last 50 lines to avoid hitting Airtable's char limit
            lines = updated.split("\n")
            if len(lines) > 50:
                updated = "\n".join(lines[-50:])

            self.table.update(record_id, {log_field: updated})
            return True
        except Exception:
            logger.exception("Error updating log for %s", record_id)
            return False

    def update_event_id(self, record_id: str, event_id: str) -> bool:
        """Store the Eventbrite event ID for a record."""
        field = AIRTABLE_FIELDS.get("eventbrite_event_id")
        if not field:
            return False
        try:
            self.table.update(record_id, {field: event_id})
            logger.info("Stored event ID %s for record %s", event_id, record_id)
            return True
        except Exception:
            logger.exception("Error storing event ID for %s", record_id)
            return False

    @staticmethod
    def extract_event_id_from_url(url: str) -> str | None:
        """Extract Eventbrite event ID from a URL like .../tickets-1234567890."""
        if not url:
            return None
        match = re.search(r'(\d{10,})', url)
        return match.group(1) if match else None

    def _parse_record(self, record: dict) -> EventRecord:
        """Parse an Airtable record into an EventRecord dataclass."""
        fields = record["fields"]

        # Parse start datetime if present
        start_datetime = None
        datetime_str = fields.get(AIRTABLE_FIELDS["start_datetime"])
        if datetime_str:
            try:
                start_datetime = datetime.fromisoformat(datetime_str.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                logger.warning("Could not parse start datetime: %s", datetime_str)

        # Parse end datetime if present
        end_datetime = None
        end_datetime_str = fields.get(AIRTABLE_FIELDS.get("end_datetime", ""))
        if end_datetime_str:
            try:
                end_datetime = datetime.fromisoformat(end_datetime_str.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                logger.warning("Could not parse end datetime: %s", end_datetime_str)

        return EventRecord(
            record_id=record["id"],
            title=fields.get(AIRTABLE_FIELDS["title"], "Untitled Event"),
            brief_description=fields.get(AIRTABLE_FIELDS["brief_description"], ""),
            full_description=fields.get(AIRTABLE_FIELDS["full_description"], ""),
            start_datetime=start_datetime,
            end_datetime=end_datetime,
            event_type=fields.get(AIRTABLE_FIELDS["event_type"], "In-person"),
            pricing=fields.get(AIRTABLE_FIELDS["pricing"], "Free"),
            speaker_info=fields.get(AIRTABLE_FIELDS.get("speaker_info", ""), None),
            location=fields.get(AIRTABLE_FIELDS.get("location", ""), None),
            requester=fields.get(AIRTABLE_FIELDS.get("requester", ""), None),
            status=fields.get(AIRTABLE_FIELDS.get("status", ""), None),
            eventbrite_status=fields.get(AIRTABLE_FIELDS.get("eventbrite_status", ""), None),
            # Eventbrite tracking
            eventbrite_event_id=fields.get(AIRTABLE_FIELDS.get("eventbrite_event_id", ""), None),
            eventbrite_url=fields.get(AIRTABLE_FIELDS.get("eventbrite_url", ""), None),
        )
