"""The dashboard, as a FastAPI app.

    .quant/bin/python -m quant.web            # http://127.0.0.1:8000

**Bound to localhost, and that is the whole security model.** There is no
authentication here and no TLS, because there is nothing to authenticate to:
the process cannot place, cancel or amend an order, and the socket is not
reachable off the machine. If this ever needs to be reachable from a phone, the
answer is Tailscale — a private network — and not a login form. Adding an
account system would create a credential to steal without removing the reason
the page is sensitive.

**Server-rendered, no SPA.** One user on one machine does not need a build
toolchain, a second language and a bundle to render a table. Jinja2 templates
are the whole front end.

The routes answer the five questions that decide whether the operator has to do
anything today, and nothing else:

1. Did last night's cycle run, and did it end ``ok``?
2. What is held, and how far is each stop?
3. Where is equity against the kill switch?
4. Is anything unresolved?
5. What has research measured, and from which commit?
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from quant.config import settings
from quant.research.runs import RunStore
from quant.risk.kill_switch import KillSwitch
from quant.web.chart import line_chart, metric_diff
from quant.web.queries import JournalView

__all__ = ["create_app"]

TEMPLATES = Path(__file__).resolve().parent / "templates"


def create_app(
    journal_path: Path | None = None,
    runs_root: Path | None = None,
    switch: KillSwitch | None = None,
) -> FastAPI:
    """Build the app.

    Everything it reads is injected so the tests can point it at a temporary
    journal, rather than the app reaching for global settings at request time.
    """
    view = JournalView(journal_path or settings.state_dir / "orders.sqlite")
    runs = RunStore(runs_root or settings.state_dir / "runs")
    limits = switch or KillSwitch.from_max_drawdown(settings.kill_switch_max_drawdown_pct / 100.0)

    app = FastAPI(title="quant", docs_url=None, redoc_url=None)
    templates = Jinja2Templates(directory=str(TEMPLATES))
    templates.env.filters["money"] = _money
    templates.env.filters["pct"] = _pct
    templates.env.filters["when"] = _when

    def page(request: Request, name: str, **context: Any) -> HTMLResponse:
        health = view.health(switch=limits)
        return templates.TemplateResponse(
            request=request, name=name, context={"health": health, **context}
        )

    @app.get("/", response_class=HTMLResponse)
    def today(request: Request) -> HTMLResponse:
        now = datetime.now(UTC)
        return page(
            request,
            "today.html",
            positions=view.positions(),
            cycles=view.cycles(limit=5),
            unresolved=view.unresolved_orders(),
            now=now,
        )

    @app.get("/cycles", response_class=HTMLResponse)
    def cycles(request: Request) -> HTMLResponse:
        return page(request, "cycles.html", cycles=view.cycles(limit=200))

    @app.get("/cycle/{cycle_id}", response_class=HTMLResponse)
    def cycle(request: Request, cycle_id: str) -> HTMLResponse:
        summary = view.cycle(cycle_id)
        if summary is None:
            raise HTTPException(status_code=404, detail=f"no cycle {cycle_id}")
        return page(request, "cycle.html", cycle=summary, orders=view.orders(cycle_id))

    @app.get("/positions", response_class=HTMLResponse)
    def positions(request: Request) -> HTMLResponse:
        return page(request, "positions.html", positions=view.positions(), now=datetime.now(UTC))

    @app.get("/runs", response_class=HTMLResponse)
    def run_list(request: Request) -> HTMLResponse:
        return page(request, "runs.html", runs=runs.records())

    @app.get("/run/{run_id}", response_class=HTMLResponse)
    def run_detail(request: Request, run_id: str) -> HTMLResponse:
        try:
            record = runs.load(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        curve = runs.equity(run_id)
        return page(
            request,
            "run.html",
            run=record,
            history=runs.history(run_id),
            plot=line_chart({record.label: curve}) if curve is not None else None,
        )

    @app.get("/compare", response_class=HTMLResponse)
    def compare(request: Request, a: str, b: str) -> HTMLResponse:
        """Two runs on one axis, plus the metric-by-metric difference."""
        try:
            left, right = runs.load(a), runs.load(b)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        curves = {
            record.label: curve
            for record, curve in ((left, runs.equity(a)), (right, runs.equity(b)))
            if curve is not None
        }
        return page(
            request,
            "compare.html",
            left=left,
            right=right,
            plot=line_chart(curves) if curves else None,
            rows=metric_diff(left.metrics, right.metrics),
        )

    @app.get("/health")
    def health() -> JSONResponse:
        """Machine-readable, for uptime checks and the Telegram digest.

        Returns 503 when something needs attention, so a monitor can watch the
        status code without parsing the body.
        """
        report = view.health(switch=limits)
        payload = {
            "ok": report.ok,
            "problems": report.problems,
            "last_cycle": report.last_cycle.cycle_id if report.last_cycle else None,
            "last_cycle_outcome": report.last_cycle.outcome if report.last_cycle else None,
            "unresolved_orders": report.unresolved_orders,
            "positions": report.n_positions,
            "equity": str(report.equity) if report.equity is not None else None,
            "peak_equity": str(report.peak_equity) if report.peak_equity is not None else None,
            "drawdown": round(report.drawdown, 6),
            "state": report.state.name,
        }
        return JSONResponse(payload, status_code=200 if report.ok else 503)

    return app


def _money(value: Any) -> str:
    return "—" if value is None else f"{float(value):,.2f}"


def _pct(value: Any, places: int = 1) -> str:
    return "—" if value is None else f"{float(value):.{places}%}"


def _when(value: datetime | None) -> str:
    return "—" if value is None else value.strftime("%Y-%m-%d %H:%M")
