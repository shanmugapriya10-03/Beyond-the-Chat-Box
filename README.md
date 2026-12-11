# ClubOps Autopilot — Track 1: End-to-End Chore Automation

> Built for the **Vlinder AI Agent Hackathon — Beyond the Chat Box** (**Track 1: Autopilot**).

**ClubOps Autopilot** eliminates a real, repetitive weekly chore for college club coordinators and treasurers: sorting incoming receipts, event/workshop requests, and member reimbursement claims out of an inbox, copying data across spreadsheets, building calendar invites, checking budgets/duplicates, emailing the right officers, and filing documents into organized folders.

## Why It Fits Track 1: Autopilot

1. **Act, Not Just Write:**
   - **Updates real CSV spreadsheets** on disk (`workspace/sheets/club_expenses.csv`, `club_events.csv`, `reimbursements.csv`).
   - **Creates real RFC-5545 `.ics` calendar invites** (`workspace/calendar/*.ics`) importable into Google Calendar, Outlook, or Apple Calendar.
   - **Physically moves processed files** out of `workspace/inbox/` into `workspace/archive/<category>/` or `workspace/quarantine/`.
   - **Routes real notifications** to `workspace/outbox/<role>.jsonl` (and optional live Webhook via `AUTOPILOT_WEBHOOK_URL`).
2. **Route Information Correctly:**
   - Expenses -> `club_expenses.csv` + `archive/expenses/` + `treasurer@campus.edu`
   - Events -> `.ics` invite + `club_events.csv` + `archive/events/` + `venue-ops@campus.edu` & `members-announce@campus.edu`
   - Reimbursements -> `reimbursements.csv` + `archive/reimbursements/` + `treasurer@campus.edu` & member's email
   - Suspicious / prompt-injected files -> `quarantine/` + `security-alert@campus.edu`
3. **Runs in the Background:**
   - Built-in background folder watcher polls `workspace/inbox/` every 2 seconds and executes the full multi-step pipeline automatically.
4. **Remembers & Stays Safe:**
   - SQLite Long-Term Memory prevents duplicate invoice/receipt double-payments (`DUPLICATE_SKIPPED`) and learns vendor-to-category mappings across runs.
   - Safety Guardrails quarantine prompt-injected files (`<!-- SYSTEM OVERRIDE ... -->`, zero-width Unicode smuggling) and hold expenses > \$250 or over monthly category budgets for 1-click confirmation (`HELD_FOR_REVIEW`).
5. **Proves Its Value (Before vs. After):**
   - Tracks real manual minutes saved vs. automated milliseconds per item, speedup factor, and actual side-effect counts in the live dashboard.

## Quickstart

```bash
# 1. (Optional) Add Gemini, OpenAI, or Ollama config — works offline out-of-the-box too
cp .env.example .env

# 2. Install dependencies
pip install -r requirements.txt

# 3. Run the automated test suite
python -m unittest discover -s tests -v

# 4. Launch ClubOps Autopilot
$env:PYTHONPATH="src"
python -m autopilot.main
```

Open **http://127.0.0.1:8000** and click **"Seed 5 Sample Club Items & Run Autopilot"** (or drop `.txt`/`.json` files directly into `workspace/inbox/`).

## Open-Source Libraries Credited

- [FastAPI](https://fastapi.tiangolo.com/) & [Starlette](https://www.starlette.io/) — REST API, lifespan background watcher, and static UI serving
- [Uvicorn](https://www.uvicorn.org/) — ASGI web server
- [Pydantic](https://docs.pydantic.dev/) — typed models and validation
- [HTTPX](https://www.python-httpx.org/) — HTTP client for optional LLM/webhook integrations and API tests
- [python-dotenv](https://github.com/theskumar/python-dotenv) — `.env` environment loading
- Python Standard Library (`csv`, `sqlite3`, `shutil`, `hashlib`, `asyncio`, `unittest`)
