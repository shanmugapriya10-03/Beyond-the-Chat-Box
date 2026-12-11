"""FastAPI application for ClubOps Autopilot."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from .engine import AutopilotEngine
from .models import IntakeSubmitRequest, ReviewDecisionRequest

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(
    workspace_dir: str | Path | None = None,
    db_path: str | Path | None = None,
    *,
    enable_watcher: bool = True,
) -> FastAPI:
    ws = workspace_dir or os.getenv("AUTOPILOT_WORKSPACE_DIR", "workspace")
    db = db_path or os.getenv("AUTOPILOT_DB_PATH", str(Path(ws) / "autopilot.db"))
    engine = AutopilotEngine(workspace_dir=ws, db_path=db)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if enable_watcher:
            engine.start_watcher(interval_seconds=2.0)
        yield
        await engine.stop_watcher()

    app = FastAPI(
        title="Vlinder ClubOps Autopilot",
        description="Track 1: End-to-End Automated Campus Club Intake, Expense Ledger, Calendar & Routing Autopilot",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.engine = engine

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/metrics")
    async def get_metrics() -> dict[str, Any]:
        return engine.get_metrics()

    @app.post("/api/inbox/seed")
    async def seed_inbox() -> dict[str, Any]:
        created = engine.seed_sample_inbox()
        runs = engine.scan_inbox()
        return {
            "seeded_files": created,
            "processed_count": len(runs),
            "runs": [r.model_dump() for r in runs],
        }

    @app.post("/api/inbox/scan")
    async def scan_inbox() -> dict[str, Any]:
        runs = engine.scan_inbox()
        return {"processed_count": len(runs), "runs": [r.model_dump() for r in runs]}

    @app.post("/api/inbox/submit")
    async def submit_intake(req: IntakeSubmitRequest) -> dict[str, Any]:
        res = engine.submit_intake(req.filename, req.content, process_now=True)
        if isinstance(res, str):
            return {"queued": res}
        return res.model_dump()

    @app.get("/api/runs")
    async def list_runs() -> list[dict[str, Any]]:
        return [r.model_dump() for r in engine.list_runs()]

    @app.post("/api/runs/{run_id}/review")
    async def review_run(run_id: str, body: ReviewDecisionRequest) -> dict[str, Any]:
        try:
            updated = engine.resolve_held_run(
                run_id,
                approved=body.approved,
                reviewer=body.reviewer,
                note=body.note,
            )
            return updated.model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/sheets/{sheet_name}")
    async def get_sheet(sheet_name: str) -> dict[str, Any]:
        if sheet_name not in ("club_expenses.csv", "club_events.csv", "reimbursements.csv"):
            raise HTTPException(status_code=404, detail="Unknown sheet")
        return {
            "sheet_name": sheet_name,
            "rows": engine.tools.read_sheet_rows(sheet_name),
        }

    @app.get("/api/sheets/{sheet_name}/download")
    async def download_sheet(sheet_name: str) -> FileResponse:
        if sheet_name not in ("club_expenses.csv", "club_events.csv", "reimbursements.csv"):
            raise HTTPException(status_code=404, detail="Unknown sheet")
        path = engine.tools.sheets_dir / sheet_name
        return FileResponse(path, filename=sheet_name, media_type="text/csv")

    @app.get("/api/calendar/{ics_name}")
    async def download_ics(ics_name: str) -> PlainTextResponse:
        safe = Path(ics_name).name
        path = engine.tools.calendar_dir / safe
        if not path.exists():
            raise HTTPException(status_code=404, detail="Calendar event not found")
        return PlainTextResponse(
            path.read_text(encoding="utf-8"),
            media_type="text/calendar",
            headers={"Content-Disposition": f'attachment; filename="{safe}"'},
        )

    @app.get("/api/outbox")
    async def get_outbox(limit: int = Query(default=50, le=200)) -> list[dict[str, Any]]:
        return engine.db.list_outbox(limit=limit)

    @app.get("/api/memory")
    async def get_memory() -> dict[str, Any]:
        return {
            "budgets": engine.db.list_budgets(),
            "vendors": engine.db.list_vendors(),
        }

    @app.post("/api/watcher/toggle")
    async def toggle_watcher() -> dict[str, bool]:
        engine.watcher_enabled = not engine.watcher_enabled
        return {"watcher_enabled": engine.watcher_enabled}

    return app


app = create_app()
