"""Real-world workspace actuators: CSV spreadsheets, ICS calendars, file moves, and message routing."""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

import httpx

from .database import AutopilotDatabase
from .models import ActionRecord, utc_now_iso

SHEET_HEADERS: dict[str, list[str]] = {
    "club_expenses.csv": [
        "run_id",
        "date",
        "invoice_id",
        "vendor",
        "expense_category",
        "amount_usd",
        "description",
        "source_file",
    ],
    "club_events.csv": [
        "run_id",
        "date",
        "start_time",
        "end_time",
        "title",
        "location",
        "organizer",
        "audience",
        "ics_file",
    ],
    "reimbursements.csv": [
        "run_id",
        "date",
        "receipt_id",
        "member_name",
        "member_email",
        "amount_usd",
        "purpose",
        "status",
    ],
}


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return cleaned[:48] or "item"


class WorkspaceTools:
    """Executes real side effects on local files, sheets, calendar ICS files, and outbox channels."""

    def __init__(self, workspace_dir: str | Path, db: AutopilotDatabase) -> None:
        self.root = Path(workspace_dir).resolve()
        self.db = db
        self.inbox_dir = self.root / "inbox"
        self.sheets_dir = self.root / "sheets"
        self.calendar_dir = self.root / "calendar"
        self.archive_dir = self.root / "archive"
        self.quarantine_dir = self.root / "quarantine"
        self.outbox_dir = self.root / "outbox"

        for d in (
            self.inbox_dir,
            self.sheets_dir,
            self.calendar_dir,
            self.archive_dir / "expenses",
            self.archive_dir / "events",
            self.archive_dir / "reimbursements",
            self.quarantine_dir,
            self.outbox_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

        self._ensure_sheets()

    def _ensure_sheets(self) -> None:
        for filename, headers in SHEET_HEADERS.items():
            path = self.sheets_dir / filename
            if not path.exists():
                with path.open("w", newline="", encoding="utf-8") as f:
                    writer = csv.writer(f)
                    writer.writerow(headers)

    def append_sheet_row(self, sheet_name: str, row_dict: dict[str, Any]) -> ActionRecord:
        """Append a structured row to a real CSV spreadsheet on disk."""
        headers = SHEET_HEADERS[sheet_name]
        path = self.sheets_dir / sheet_name
        with path.open("a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([row_dict.get(col, "") for col in headers])

        return ActionRecord(
            tool="sheet_writer",
            target=str(path.relative_to(self.root)),
            status="SUCCESS",
            detail=f"Appended row to {sheet_name}: {row_dict}",
        )

    def read_sheet_rows(self, sheet_name: str) -> list[dict[str, str]]:
        """Read rows from a CSV sheet for inspection and proof-of-work."""
        path = self.sheets_dir / sheet_name
        if not path.exists():
            return []
        with path.open("r", newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def create_calendar_ics(self, run_id: str, event: dict[str, Any]) -> tuple[str, ActionRecord]:
        """Generate a real RFC-5545 .ics calendar event file."""
        date_compact = str(event.get("date", "2026-12-15")).replace("-", "")
        start_compact = str(event.get("start_time", "18:00")).replace(":", "").zfill(4) + "00"
        end_compact = str(event.get("end_time", "19:30")).replace(":", "").zfill(4) + "00"
        title = str(event.get("title", "Club Event"))
        slug = _slugify(title)
        filename = f"{date_compact}-{slug}.ics"
        path = self.calendar_dir / filename
        if path.exists():
            filename = f"{date_compact}-{slug}-{run_id[-4:]}.ics"
            path = self.calendar_dir / filename

        ics_body = "\r\n".join(
            [
                "BEGIN:VCALENDAR",
                "VERSION:2.0",
                "PRODID:-//Vlinder ClubOps Autopilot//EN",
                "BEGIN:VEVENT",
                f"UID:{run_id}@clubops.autopilot",
                f"DTSTAMP:{date_compact}T{start_compact}Z",
                f"DTSTART:{date_compact}T{start_compact}",
                f"DTEND:{date_compact}T{end_compact}",
                f"SUMMARY:{title}",
                f"LOCATION:{event.get('location', 'Campus Room')}",
                f"DESCRIPTION:{event.get('description', '')} (Organizer: {event.get('organizer', '')})",
                "END:VEVENT",
                "END:VCALENDAR",
                "",
            ]
        )
        path.write_text(ics_body, encoding="utf-8")
        rel = str(path.relative_to(self.root))
        return filename, ActionRecord(
            tool="calendar_creator",
            target=rel,
            status="SUCCESS",
            detail=f"Created .ics calendar event '{title}' on {event.get('date')} at {event.get('location')}.",
        )

    def move_inbox_file(self, source_path: Path, subfolder: str) -> tuple[str, ActionRecord]:
        """Physically move an inbox file to its destination archive or quarantine folder."""
        dest_dir = (self.quarantine_dir if subfolder == "quarantine" else self.archive_dir / subfolder).resolve()
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_path = dest_dir / source_path.name
        if dest_path.exists():
            stem = source_path.stem
            suffix = source_path.suffix
            dest_path = dest_dir / f"{stem}_{uuid.uuid4().hex[:6]}{suffix}"

        shutil.move(str(source_path), str(dest_path))
        rel = str(dest_path.relative_to(self.root))
        return rel, ActionRecord(
            tool="file_organizer",
            target=rel,
            status="SUCCESS",
            detail=f"Moved '{source_path.name}' from inbox to '{rel}'.",
        )

    def route_message(
        self,
        *,
        run_id: str,
        recipient_role: str,
        recipient_address: str,
        subject: str,
        body: str,
    ) -> ActionRecord:
        """Route a notification to the right club officer/channel and persist to outbox."""
        msg_id = f"msg_{uuid.uuid4().hex[:10]}"
        now = utc_now_iso()
        channel = "outbox-file"

        webhook_url = os.getenv("AUTOPILOT_WEBHOOK_URL", "").strip()
        if webhook_url:
            try:
                httpx.post(
                    webhook_url,
                    json={"text": f"[{recipient_role}] {subject}\n{body}"},
                    timeout=5.0,
                )
                channel = "webhook+outbox"
            except Exception:
                channel = "outbox-file (webhook fallback)"

        payload = {
            "message_id": msg_id,
            "run_id": run_id,
            "recipient_role": recipient_role,
            "recipient_address": recipient_address,
            "subject": subject,
            "body": body,
            "delivery_channel": channel,
            "created_at": now,
        }
        outbox_file = self.outbox_dir / f"{_slugify(recipient_role)}.jsonl"
        with outbox_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload) + "\n")

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO outbox_messages (
                    message_id, run_id, recipient_role, recipient_address,
                    subject, body, delivery_channel, delivered, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (msg_id, run_id, recipient_role, recipient_address, subject, body, channel, now),
            )

        return ActionRecord(
            tool="message_router",
            target=f"{recipient_role} ({recipient_address})",
            status="SUCCESS",
            detail=f"Routed notification '{subject}' via {channel}.",
        )
