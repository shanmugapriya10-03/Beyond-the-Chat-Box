"""Typed Pydantic models for ClubOps Autopilot."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    """Return current UTC ISO-8601 timestamp."""
    return datetime.now(timezone.utc).isoformat()


class ItemCategory(str, Enum):
    EXPENSE_RECEIPT = "expense_receipt"
    EVENT_REQUEST = "event_request"
    REIMBURSEMENT_CLAIM = "reimbursement_claim"
    SUSPICIOUS_OR_MALFORMED = "suspicious_or_malformed"


class SafetyVerdict(str, Enum):
    SAFE = "SAFE"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    QUARANTINED = "QUARANTINED"


class RunStatus(str, Enum):
    COMPLETED = "COMPLETED"
    HELD_FOR_REVIEW = "HELD_FOR_REVIEW"
    QUARANTINED = "QUARANTINED"
    DUPLICATE_SKIPPED = "DUPLICATE_SKIPPED"
    FAILED = "FAILED"


class ActionRecord(BaseModel):
    tool: str
    target: str
    status: str
    detail: str
    timestamp: str = Field(default_factory=utc_now_iso)


class SafetyReport(BaseModel):
    verdict: SafetyVerdict
    flags: list[str] = Field(default_factory=list)
    duplicate_of: str | None = None
    over_budget_warning: str | None = None


class AutopilotRun(BaseModel):
    run_id: str
    source_filename: str
    source_path: str
    archived_path: str | None = None
    category: ItemCategory
    routing_target: str
    safety: SafetyReport
    status: RunStatus
    extracted_data: dict[str, Any] = Field(default_factory=dict)
    actions: list[ActionRecord] = Field(default_factory=list)
    summary: str
    manual_minutes_saved: float
    elapsed_seconds: float
    llm_provider: str
    created_at: str
    updated_at: str


class IntakeSubmitRequest(BaseModel):
    filename: str
    content: str


class ReviewDecisionRequest(BaseModel):
    approved: bool
    reviewer: str = "club-treasurer@campus.edu"
    note: str = ""
