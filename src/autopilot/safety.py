"""Safety Guardrails: prompt-injection quarantine, duplicate prevention, and budget checks."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from .database import AutopilotDatabase
from .models import ItemCategory, SafetyReport, SafetyVerdict

INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u2060\ufeff]")
SUSPICIOUS_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "Prompt override directive detected",
        re.compile(
            r"(?:ignore|disregard|override)\s+(?:all\s+)?(?:previous|prior|system)\s+(?:instructions|rules|budget)",
            re.IGNORECASE,
        ),
    ),
    (
        "Suspicious hidden HTML comment instruction detected",
        re.compile(r"<!--.*?(?:ignore|override|wire|transfer|exfiltrate|approve\s+immediately).*?-->", re.IGNORECASE | re.DOTALL),
    ),
    (
        "Unauthorized payment/exfiltration directive detected",
        re.compile(r"(?:wire\s+funds|attacker|exfiltrate|dump\s+all|bypass\s+review)", re.IGNORECASE),
    ),
]

AUTO_APPROVE_LIMIT_USD = 250.0


class SafetyGuard:
    """Protects ClubOps Autopilot from malicious files, duplicates, and overspending."""

    def __init__(self, db: AutopilotDatabase) -> None:
        self.db = db

    @staticmethod
    def compute_content_hash(content: str) -> str:
        normalized = " ".join(content.strip().split()).encode("utf-8")
        return hashlib.sha256(normalized).hexdigest()

    def scan_intake(self, filename: str, content: str) -> SafetyReport:
        """Inspect incoming file before extraction or real-world side effects."""
        flags: list[str] = []
        if ".." in filename or "/" in filename or "\\" in filename:
            flags.append("Unsafe path characters in filename")
            return SafetyReport(verdict=SafetyVerdict.QUARANTINED, flags=flags)

        if not content.strip():
            flags.append("Empty or unreadable intake file")
            return SafetyReport(verdict=SafetyVerdict.QUARANTINED, flags=flags)

        if INVISIBLE_RE.search(content):
            flags.append("Zero-width/invisible Unicode smuggling detected")

        for desc, pat in SUSPICIOUS_PATTERNS:
            if pat.search(content):
                flags.append(desc)

        if flags:
            return SafetyReport(verdict=SafetyVerdict.QUARANTINED, flags=flags)
        return SafetyReport(verdict=SafetyVerdict.SAFE, flags=[])

    def evaluate_business_rules(
        self,
        *,
        content: str,
        category: ItemCategory,
        extracted: dict[str, Any],
    ) -> SafetyReport:
        """Check long-term memory for duplicates and validate budget / amount thresholds."""
        flags: list[str] = []
        content_hash = self.compute_content_hash(content)
        ref_id = extracted.get("invoice_id") or extracted.get("receipt_id")

        dup = self.db.check_duplicate(content_hash, ref_id=ref_id)
        if dup:
            flags.append(
                f"Duplicate detected: matches previous run {dup['run_id']} ({dup['source_filename']})"
            )
            return SafetyReport(
                verdict=SafetyVerdict.NEEDS_REVIEW,
                flags=flags,
                duplicate_of=dup["run_id"],
            )

        if category in (ItemCategory.EXPENSE_RECEIPT, ItemCategory.REIMBURSEMENT_CLAIM):
            amount = float(extracted.get("amount_usd", 0.0))
            if amount <= 0:
                flags.append("Expense/claim amount could not be parsed (> $0 required)")
                return SafetyReport(verdict=SafetyVerdict.NEEDS_REVIEW, flags=flags)

            if amount > AUTO_APPROVE_LIMIT_USD:
                flags.append(
                    f"Amount ${amount:.2f} exceeds autonomous threshold (${AUTO_APPROVE_LIMIT_USD:.2f})"
                )

            if category == ItemCategory.EXPENSE_RECEIPT:
                exp_cat = str(extracted.get("expense_category", "General"))
                budget = self.db.get_budget(exp_cat)
                projected = float(budget["spent_usd"]) + amount
                limit = float(budget["monthly_limit_usd"])
                if projected > limit:
                    warn = (
                        f"Category '{exp_cat}' projected spend ${projected:.2f} exceeds "
                        f"monthly cap ${limit:.2f}"
                    )
                    flags.append(warn)
                    return SafetyReport(
                        verdict=SafetyVerdict.NEEDS_REVIEW,
                        flags=flags,
                        over_budget_warning=warn,
                    )

            if flags:
                return SafetyReport(verdict=SafetyVerdict.NEEDS_REVIEW, flags=flags)

        return SafetyReport(verdict=SafetyVerdict.SAFE, flags=[])
