"""Dual-mode LLM Extractor & Router: Gemini / OpenAI / Ollama + deterministic offline engine."""

from __future__ import annotations

import json
import os
import re
from typing import Any

import httpx

from .models import ItemCategory

AMOUNT_RE = re.compile(r"(?:total|amount|cost|usd|\$)\s*[:=]?\s*\$?\s*(\d+(?:,\d{3})*(?:\.\d{1,2})?)", re.IGNORECASE)
DOLLAR_RE = re.compile(r"\$\s*(\d+(?:,\d{3})*(?:\.\d{1,2})?)")
DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
TIME_RANGE_RE = re.compile(r"\b(\d{1,2}:\d{2})\s*(?:-|to)\s*(\d{1,2}:\d{2})\b", re.IGNORECASE)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
INV_RE = re.compile(r"\b((?:INV|REC|RCPT|CLM|EVT)[-_]?\d{3,8})\b", re.IGNORECASE)


def _extract_field(text: str, labels: list[str]) -> str | None:
    for label in labels:
        pat = re.compile(rf"^\s*{re.escape(label)}\s*[:=]\s*(.+)$", re.IGNORECASE | re.MULTILINE)
        m = pat.search(text)
        if m:
            return m.group(1).strip()
    return None


def _guess_expense_category(text: str) -> str:
    lower = text.lower()
    if any(k in lower for k in ("pizza", "coffee", "snack", "catering", "lunch", "dinner", "food", "refreshment")):
        return "Food & Refreshments"
    if any(k in lower for k in ("poster", "flyer", "sticker", "shirt", "swag", "banner", "print")):
        return "Swag & Print"
    if any(k in lower for k in ("speaker", "honorarium", "keynote", "travel", "workshop host")):
        return "Guest Speaker"
    if any(k in lower for k in ("room", "auditorium", "hall", "venue", "av ", "projector", "stage")):
        return "Venue"
    if any(k in lower for k in ("cable", "mic", "camera", "adapter", "hardware", "equipment")):
        return "Equipment"
    return "General"


class AutopilotLLM:
    """Classifies incoming inbox items and extracts structured fields for real-world actions."""

    def __init__(self) -> None:
        self.provider_pref = os.getenv("AUTOPILOT_LLM_PROVIDER", "auto").lower()
        self.gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
        self.gemini_model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
        self.openai_key = os.getenv("OPENAI_API_KEY", "").strip()
        self.openai_model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        self.openai_base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        self.ollama_base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
        self.ollama_model = os.getenv("OLLAMA_MODEL", "llama3.2")

    def active_provider(self) -> str:
        if self.provider_pref == "offline":
            return "offline-deterministic"
        if self.provider_pref in ("gemini", "auto") and self.gemini_key:
            return f"gemini:{self.gemini_model}"
        if self.provider_pref in ("openai", "auto") and self.openai_key:
            return f"openai:{self.openai_model}"
        if self.provider_pref == "ollama":
            return f"ollama:{self.ollama_model}"
        return "offline-deterministic"

    def _call_llm_json(self, system_prompt: str, user_text: str) -> dict[str, Any] | None:
        provider = self.active_provider()
        if provider == "offline-deterministic":
            return None

        raw_text = ""
        try:
            if provider.startswith("gemini:"):
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{self.gemini_model}:generateContent?key={self.gemini_key}"
                )
                resp = httpx.post(
                    url,
                    json={
                        "system_instruction": {"parts": [{"text": system_prompt}]},
                        "contents": [{"parts": [{"text": user_text}]}],
                        "generationConfig": {
                            "temperature": 0.1,
                            "responseMimeType": "application/json",
                        },
                    },
                    timeout=12.0,
                )
                resp.raise_for_status()
                raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
            elif provider.startswith("openai:"):
                resp = httpx.post(
                    f"{self.openai_base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.openai_key}"},
                    json={
                        "model": self.openai_model,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_text},
                        ],
                        "temperature": 0.1,
                    },
                    timeout=12.0,
                )
                resp.raise_for_status()
                raw_text = resp.json()["choices"][0]["message"]["content"]
            elif provider.startswith("ollama:"):
                resp = httpx.post(
                    f"{self.ollama_base_url}/api/chat",
                    json={
                        "model": self.ollama_model,
                        "stream": False,
                        "format": "json",
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_text},
                        ],
                    },
                    timeout=12.0,
                )
                resp.raise_for_status()
                raw_text = resp.json().get("message", {}).get("content", "")
            if raw_text:
                return json.loads(raw_text)
        except Exception:
            return None
        return None

    def classify_and_extract(
        self, filename: str, content: str, known_vendor_category: str | None = None
    ) -> tuple[ItemCategory, dict[str, Any]]:
        """Classify a raw inbox item and extract structured fields."""
        # Try JSON input directly if the dropped file is already structured JSON
        stripped = content.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
                raw_type = str(parsed.get("type", "")).lower()
                if raw_type in ("expense", "expense_receipt", "receipt", "invoice"):
                    return ItemCategory.EXPENSE_RECEIPT, self._normalize_expense(parsed, content, known_vendor_category)
                if raw_type in ("event", "event_request", "workshop", "meeting"):
                    return ItemCategory.EVENT_REQUEST, self._normalize_event(parsed, filename)
                if raw_type in ("reimbursement", "reimbursement_claim", "claim"):
                    return ItemCategory.REIMBURSEMENT_CLAIM, self._normalize_reimbursement(parsed)
            except json.JSONDecodeError:
                pass

        # Try configured LLM first
        llm_data = self._call_llm_json(
            (
                "You are ClubOps Autopilot. Classify the input text into one category: "
                "'expense_receipt', 'event_request', or 'reimbursement_claim'. "
                "Return JSON with keys: category, and extracted fields "
                "(vendor, amount_usd, expense_category, date, invoice_id, description for expenses; "
                "title, date, start_time, end_time, location, organizer, audience, description for events; "
                "member_name, member_email, amount_usd, purpose, receipt_id, date for reimbursements)."
            ),
            f"Filename: {filename}\n\n{content}",
        )
        if isinstance(llm_data, dict) and llm_data.get("category") in {
            "expense_receipt",
            "event_request",
            "reimbursement_claim",
        }:
            cat = ItemCategory(llm_data["category"])
            if cat == ItemCategory.EXPENSE_RECEIPT:
                return cat, self._normalize_expense(llm_data, content, known_vendor_category)
            if cat == ItemCategory.EVENT_REQUEST:
                return cat, self._normalize_event(llm_data, filename)
            return cat, self._normalize_reimbursement(llm_data)

        # Deterministic offline extraction
        lower = f"{filename}\n{content}".lower()
        if any(k in lower for k in ("reimbursement", "reimburse", "claim", "paid out of pocket", "member_name")):
            return ItemCategory.REIMBURSEMENT_CLAIM, self._extract_reimbursement_offline(content)
        if any(k in lower for k in ("event", "workshop", "talk", "seminar", "hackathon", "room", "location", "rsvp", "speaker")):
            return ItemCategory.EVENT_REQUEST, self._extract_event_offline(filename, content)
        return ItemCategory.EXPENSE_RECEIPT, self._extract_expense_offline(filename, content, known_vendor_category)

    def _parse_amount(self, text: str) -> float:
        m = AMOUNT_RE.search(text) or DOLLAR_RE.search(text)
        if m:
            return round(float(m.group(1).replace(",", "")), 2)
        return 0.0

    def _normalize_expense(
        self, raw: dict[str, Any], text: str, known_vendor_category: str | None
    ) -> dict[str, Any]:
        vendor = str(raw.get("vendor") or "Campus Vendor").strip()
        exp_cat = raw.get("expense_category") or known_vendor_category or _guess_expense_category(f"{vendor} {text}")
        return {
            "vendor": vendor,
            "amount_usd": round(float(raw.get("amount_usd") or self._parse_amount(text)), 2),
            "expense_category": exp_cat,
            "date": str(raw.get("date") or "2026-12-11"),
            "invoice_id": str(raw.get("invoice_id") or f"INV-{abs(hash(text)) % 9000 + 1000}"),
            "description": str(raw.get("description") or "Club expense receipt"),
        }

    def _extract_expense_offline(
        self, filename: str, content: str, known_vendor_category: str | None
    ) -> dict[str, Any]:
        vendor = _extract_field(content, ["Vendor", "Merchant", "From", "Payee"])
        if not vendor:
            first_line = next((ln.strip() for ln in content.splitlines() if ln.strip()), filename)
            vendor = first_line[:60]
        date_m = DATE_RE.search(content)
        inv_m = INV_RE.search(content)
        exp_cat = (
            _extract_field(content, ["Category", "Budget Category"])
            or known_vendor_category
            or _guess_expense_category(f"{vendor} {content}")
        )
        desc = _extract_field(content, ["Description", "Items", "Memo", "Notes"]) or f"Processed from {filename}"
        return {
            "vendor": vendor,
            "amount_usd": self._parse_amount(content),
            "expense_category": exp_cat,
            "date": date_m.group(1) if date_m else "2026-12-11",
            "invoice_id": inv_m.group(1).upper() if inv_m else f"INV-{abs(hash(content)) % 9000 + 1000}",
            "description": desc,
        }

    def _normalize_event(self, raw: dict[str, Any], filename: str) -> dict[str, Any]:
        return {
            "title": str(raw.get("title") or filename.rsplit(".", 1)[0].replace("_", " ").title()),
            "date": str(raw.get("date") or "2026-12-15"),
            "start_time": str(raw.get("start_time") or "18:00"),
            "end_time": str(raw.get("end_time") or "19:30"),
            "location": str(raw.get("location") or "Engineering Hall 204"),
            "organizer": str(raw.get("organizer") or "Club Events Team"),
            "audience": str(raw.get("audience") or "All Club Members"),
            "description": str(raw.get("description") or "Scheduled automatically by ClubOps Autopilot"),
        }

    def _extract_event_offline(self, filename: str, content: str) -> dict[str, Any]:
        title = _extract_field(content, ["Event", "Title", "Workshop", "Subject"]) or filename.rsplit(".", 1)[0].replace("_", " ").title()
        date_m = DATE_RE.search(content)
        time_m = TIME_RANGE_RE.search(content)
        start_t = _extract_field(content, ["Start", "Start Time"]) or (time_m.group(1) if time_m else "18:00")
        end_t = _extract_field(content, ["End", "End Time"]) or (time_m.group(2) if time_m else "19:30")
        location = _extract_field(content, ["Location", "Room", "Venue"]) or "Student Union Room 302"
        organizer = _extract_field(content, ["Organizer", "Host", "Speaker", "From"]) or "Club Coordinator"
        audience = _extract_field(content, ["Audience", "Target"]) or "All Club Members"
        desc = _extract_field(content, ["Description", "Summary", "Details"]) or f"Event details imported from {filename}"
        return {
            "title": title,
            "date": date_m.group(1) if date_m else "2026-12-15",
            "start_time": start_t.zfill(5),
            "end_time": end_t.zfill(5),
            "location": location,
            "organizer": organizer,
            "audience": audience,
            "description": desc,
        }

    def _normalize_reimbursement(self, raw: dict[str, Any]) -> dict[str, Any]:
        return {
            "member_name": str(raw.get("member_name") or "Club Member"),
            "member_email": str(raw.get("member_email") or "member@campus.edu"),
            "amount_usd": round(float(raw.get("amount_usd") or 0.0), 2),
            "purpose": str(raw.get("purpose") or "Club supplies reimbursement"),
            "receipt_id": str(raw.get("receipt_id") or f"RCPT-{abs(hash(str(raw))) % 9000 + 1000}"),
            "date": str(raw.get("date") or "2026-12-11"),
        }

    def _extract_reimbursement_offline(self, content: str) -> dict[str, Any]:
        member = _extract_field(content, ["Member", "Name", "Submitted By", "From"]) or "Alex Rivera"
        email_m = EMAIL_RE.search(content)
        inv_m = INV_RE.search(content)
        date_m = DATE_RE.search(content)
        purpose = _extract_field(content, ["Purpose", "Reason", "For", "Description"]) or "Club event supplies"
        return {
            "member_name": member,
            "member_email": email_m.group(0) if email_m else "member@campus.edu",
            "amount_usd": self._parse_amount(content),
            "purpose": purpose,
            "receipt_id": inv_m.group(1).upper() if inv_m else f"RCPT-{abs(hash(content)) % 9000 + 1000}",
            "date": date_m.group(1) if date_m else "2026-12-11",
        }
