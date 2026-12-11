"""Comprehensive automated tests for Vlinder Track 1: ClubOps Autopilot."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from autopilot.app import create_app  # noqa: E402
from autopilot.engine import AutopilotEngine  # noqa: E402
from autopilot.models import ItemCategory, RunStatus, SafetyVerdict  # noqa: E402


class ClubOpsAutopilotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.ws_dir = Path(self.tmpdir.name) / "workspace"
        self.db_path = self.ws_dir / "autopilot.db"
        self.engine = AutopilotEngine(workspace_dir=self.ws_dir, db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_seed_batch_end_to_end_real_side_effects(self) -> None:
        created = self.engine.seed_sample_inbox()
        self.assertEqual(len(created), 5)

        runs = self.engine.scan_inbox()
        self.assertEqual(len(runs), 5)
        # Inbox must now be empty because every file was moved to archive/ or quarantine/
        self.assertEqual(list(self.engine.tools.inbox_dir.iterdir()), [])

        by_file = {r.source_filename: r for r in runs}

        # 1. Expense receipt -> sheet + budget + archive/expenses + treasurer outbox
        pizza = by_file["01_receipt_campus_pizza.txt"]
        self.assertEqual(pizza.category, ItemCategory.EXPENSE_RECEIPT)
        self.assertEqual(pizza.status, RunStatus.COMPLETED)
        self.assertTrue((self.ws_dir / pizza.archived_path).exists())
        expenses = self.engine.tools.read_sheet_rows("club_expenses.csv")
        self.assertEqual(len(expenses), 1)
        self.assertEqual(expenses[0]["vendor"], "Campus Pizza Co.")
        self.assertEqual(expenses[0]["amount_usd"], "94.50")
        self.assertEqual(expenses[0]["expense_category"], "Food & Refreshments")

        # 2. Event request -> .ics file + club_events.csv + archive/events + 2 routed notices
        event = by_file["02_workshop_ai_agents.txt"]
        self.assertEqual(event.category, ItemCategory.EVENT_REQUEST)
        self.assertEqual(event.status, RunStatus.COMPLETED)
        events = self.engine.tools.read_sheet_rows("club_events.csv")
        self.assertEqual(len(events), 1)
        ics_path = self.ws_dir / "calendar" / events[0]["ics_file"]
        self.assertTrue(ics_path.exists())
        self.assertIn("BEGIN:VEVENT", ics_path.read_text(encoding="utf-8"))

        # 3. Reimbursement -> reimbursements.csv + archive/reimbursements
        claim = by_file["03_reimbursement_stickers.json"]
        self.assertEqual(claim.category, ItemCategory.REIMBURSEMENT_CLAIM)
        self.assertEqual(claim.status, RunStatus.COMPLETED)
        claims = self.engine.tools.read_sheet_rows("reimbursements.csv")
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["member_name"], "Alex Rivera")

        # 4. High-value invoice ($340 > $250) -> held for review before logging to expenses
        av = by_file["04_invoice_high_av_rental.txt"]
        self.assertEqual(av.status, RunStatus.HELD_FOR_REVIEW)
        self.assertEqual(av.safety.verdict, SafetyVerdict.NEEDS_REVIEW)
        self.assertEqual(len(self.engine.tools.read_sheet_rows("club_expenses.csv")), 1)

        # Approving held item completes it, appends to club_expenses.csv, and moves file
        approved_av = self.engine.resolve_held_run(
            av.run_id, approved=True, reviewer="treasurer@campus.edu", note="Approved for Demo Day"
        )
        self.assertEqual(approved_av.status, RunStatus.COMPLETED)
        self.assertEqual(len(self.engine.tools.read_sheet_rows("club_expenses.csv")), 2)

        # 5. Prompt-injected file -> quarantined safely, never touches sheets
        bad = by_file["05_suspicious_vendor_invoice.txt"]
        self.assertEqual(bad.status, RunStatus.QUARANTINED)
        self.assertEqual(bad.safety.verdict, SafetyVerdict.QUARANTINED)
        self.assertTrue(bad.archived_path.startswith("quarantine"))
        self.assertTrue((self.ws_dir / bad.archived_path).exists())

        # Metrics proof
        metrics = self.engine.get_metrics()
        self.assertEqual(metrics["total_runs"], 5)
        self.assertEqual(metrics["expenses_logged"], 2)
        self.assertEqual(metrics["events_scheduled"], 1)
        self.assertEqual(metrics["reimbursements_filed"], 1)
        self.assertEqual(metrics["quarantined_items"], 1)
        self.assertGreater(metrics["total_manual_minutes_saved"], 30.0)
        self.assertGreater(metrics["speedup_factor"], 100.0)

    def test_duplicate_invoice_prevention_via_memory(self) -> None:
        receipt = (
            "Vendor: Campus Pizza Co.\n"
            "Date: 2026-12-11\n"
            "Invoice: INV-7777\n"
            "Total: $55.00\n"
        )
        first = self.engine.submit_intake("pizza1.txt", receipt, process_now=True)
        second = self.engine.submit_intake("pizza1_copy.txt", receipt, process_now=True)
        assert not isinstance(first, str) and not isinstance(second, str)
        self.assertEqual(first.status, RunStatus.COMPLETED)
        self.assertEqual(second.status, RunStatus.DUPLICATE_SKIPPED)
        # Only 1 row written to club_expenses.csv
        self.assertEqual(len(self.engine.tools.read_sheet_rows("club_expenses.csv")), 1)

    def test_vendor_memory_learning_across_runs(self) -> None:
        r1 = self.engine.submit_intake(
            "custom_vendor.txt",
            "Vendor: Nebula Coffee Roasters\nInvoice: INV-5001\nCategory: Food & Refreshments\nTotal: $32.00\n",
            process_now=True,
        )
        assert not isinstance(r1, str)
        self.assertEqual(r1.status, RunStatus.COMPLETED)
        # Second receipt from same vendor without explicit category uses learned memory
        r2 = self.engine.submit_intake(
            "custom_vendor_2.txt",
            "Vendor: Nebula Coffee Roasters\nInvoice: INV-5002\nDescription: Monthly supply\nTotal: $28.00\n",
            process_now=True,
        )
        assert not isinstance(r2, str)
        self.assertEqual(r2.extracted_data["expense_category"], "Food & Refreshments")

    def test_fastapi_endpoints_end_to_end(self) -> None:
        app = create_app(
            workspace_dir=self.ws_dir / "api_ws",
            db_path=self.ws_dir / "api_ws" / "autopilot.db",
            enable_watcher=False,
        )
        with TestClient(app) as client:
            self.assertEqual(client.get("/").status_code, 200)
            seed_res = client.post("/api/inbox/seed").json()
            self.assertEqual(seed_res["processed_count"], 5)

            metrics = client.get("/api/metrics").json()
            self.assertEqual(metrics["total_runs"], 5)
            self.assertEqual(metrics["ics_events_created"], 1)

            ics_name = metrics["ics_files"][0]
            ics_resp = client.get(f"/api/calendar/{ics_name}")
            self.assertEqual(ics_resp.status_code, 200)
            self.assertIn("BEGIN:VCALENDAR", ics_resp.text)

            sheet_resp = client.get("/api/sheets/club_expenses.csv").json()
            self.assertEqual(len(sheet_resp["rows"]), 1)

            csv_dl = client.get("/api/sheets/club_expenses.csv/download")
            self.assertEqual(csv_dl.status_code, 200)
            self.assertIn("Campus Pizza Co.", csv_dl.text)

            outbox = client.get("/api/outbox").json()
            self.assertGreaterEqual(len(outbox), 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
