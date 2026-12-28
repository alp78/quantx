"""The dashboard, as a FastAPI app.

    quantx web            # http://127.0.0.1:8000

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

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from quantx.ai.recommend import load as load_recommendations
from quantx.config import settings
from quantx.demo import DEMO_VENUE
from quantx.picks import PickBook
from quantx.research.runs import RunStore
from quantx.risk.kill_switch import KillSwitch
from quantx.types import Symbol
from quantx.web.chart import bar_chart, histogram, line_chart, metric_diff, stacked_bar
from quantx.web.instrument import InstrumentReader
from quantx.web.metrics import MetricsView
from quantx.web.queries import JournalView

__all__ = ["create_app", "mount_spa"]

TEMPLATES = Path(__file__).resolve().parent / "templates"


def create_app(
    journal_path: Path | None = None,
    runs_root: Path | None = None,
    switch: KillSwitch | None = None,
    metrics_path: Path | None = None,
    parquet_dir: Path | None = None,
) -> FastAPI:
    """Build the app.

    Everything it reads is injected so the tests can point it at a temporary
    journal, rather than the app reaching for global settings at request time.
    """
    view = JournalView(journal_path or settings.state_dir / "orders.sqlite")
    # Where the picks and the recommendations live: beside the journal.
    state_dir = (journal_path or settings.state_dir / "orders.sqlite").parent
    metrics = MetricsView(metrics_path or settings.state_dir / "metrics.sqlite")
    runs = RunStore(runs_root or settings.state_dir / "runs")
    instruments = InstrumentReader(
        parquet_dir or settings.parquet_dir,
        journal_path or settings.state_dir / "orders.sqlite",
    )
    limits = switch or KillSwitch.from_max_drawdown(settings.kill_switch_max_drawdown_pct / 100.0)

    app = FastAPI(title="QuantX", docs_url=None, redoc_url=None)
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
            shortfall=metrics.shortfall_summary(),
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

    register_metrics_pages(app, page=page, metrics=metrics, view=view, limits=limits)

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

    register_api(
        app,
        view=view,
        metrics=metrics,
        limits=limits,
        instruments=instruments,
        state_dir=state_dir,
    )
    # The server-rendered pages link to the SPA only when there is one to link
    # to: a clone that has never run `npm run build` must not offer a 404.
    templates.env.globals["spa_mounted"] = mount_spa(app)
    return app


#: Where ``npm run build`` in ``frontend/`` puts the compiled SPA.
SPA_BUILD = Path(__file__).resolve().parents[3] / "frontend" / "build"

#: Where an installed wheel carries it. A copy of QuantX installed with pip has
#: no ``frontend/`` directory beside it, so the release build puts the compiled
#: dashboard inside the package (see ``hatch_build.py``).
SPA_PACKAGED = Path(__file__).resolve().parent / "spa"


def _spa_root() -> Path:
    """The packaged dashboard if this is an installed copy, else the checkout's."""
    return SPA_PACKAGED if (SPA_PACKAGED / "index.html").is_file() else SPA_BUILD


def mount_spa(app: FastAPI, build: Path | None = None) -> bool:
    """Serve the built SvelteKit app from this same process, if it exists.

    One process, not two. A separate Node server would double what has to be
    running for the dashboard to work on a box whose actual job is the trading
    cycle, and the SPA is static files — it needs a file server, not a runtime.

    Absent build directory is not an error: the Jinja2 pages above still serve
    the whole dashboard, so a clone that has never run ``npm install`` gets a
    working system rather than a stack trace. That fallback is the reason the
    server-rendered pages are kept rather than deleted.
    """
    root = (build or _spa_root()).resolve()
    index = root / "index.html"
    if not index.is_file():
        return False

    # Served under /app rather than at /, so the server-rendered pages keep
    # working and the two can be compared while the SPA is still new.
    #
    # One route rather than a StaticFiles mount: a mount shadows every path
    # beneath it, so `/app/inspect` — a client-side route with no file behind
    # it — would 404 on a hard refresh instead of returning the shell.
    @app.get("/app", include_in_schema=False)
    @app.get("/app/{path:path}", include_in_schema=False)
    def spa(path: str = "") -> FileResponse:
        candidate = (root / path).resolve()
        # The path comes from the URL, so it has to be proved to be inside the
        # build directory before anything is opened. Without this, `..` segments
        # would let a GET read any file the process can — and this process can
        # read the order journal and .env.
        inside = candidate == root or root in candidate.parents
        if inside and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(index)

    return True


def register_metrics_pages(
    app: FastAPI,
    *,
    page: Callable[..., HTMLResponse],
    metrics: MetricsView,
    view: JournalView,
    limits: KillSwitch,
) -> None:
    """The pages backed by ``state/metrics.sqlite`` rather than the journal.

    Split out from :func:`create_app` for readability rather than for reuse —
    it renders the same ``page`` closure, so health and navigation stay
    identical to every other route.
    """

    @app.get("/metrics", response_class=HTMLResponse)
    def metrics_page(request: Request) -> HTMLResponse:
        """The equity curve, drawdown, and what execution has cost."""
        return page(
            request,
            "metrics.html",
            rows=metrics.cycles(limit=60),
            shortfall=metrics.shortfall_summary(),
            stats=metrics.trade_stats(),
            equity_plot=_plot({"equity": metrics.equity_curve()}, log=False),
            drawdown_plot=_plot({"drawdown": metrics.drawdown_curve()}, log=False, normalise=False),
        )

    @app.get("/trades", response_class=HTMLResponse)
    def trades_page(request: Request) -> HTMLResponse:
        return page(
            request,
            "trades.html",
            trades=metrics.trades(),
            stats=metrics.trade_stats(),
            distribution=histogram(metrics.returns(), fmt="{:.0%}", low_is="loss", high_is="gain"),
        )

    @app.get("/execution", response_class=HTMLResponse)
    def execution_page(request: Request) -> HTMLResponse:
        """Planned price against realised fill — the cost nothing else reports."""
        return page(
            request,
            "execution.html",
            rows=metrics.shortfall(),
            summary=metrics.shortfall_summary(),
            distribution=histogram(
                metrics.shortfall_bps(),
                fmt="{:+,.0f}",
                # Inverted against the trade histogram on purpose: there, right
                # is a gain; here, right is paying more than planned. The legend
                # says which, because the colours alone would imply otherwise.
                low_is="better than planned",
                high_is="worse than planned",
            ),
        )

    @app.get("/book", response_class=HTMLResponse)
    def book_page(request: Request) -> HTMLResponse:
        """How the money is spread, and which stops are closest.

        Both questions are about the book as a whole rather than about one
        position, which is why they are one page and not a column on another.
        """
        book = metrics.latest_positions()
        withstops = sorted(
            ((str(p["symbol"]), p["stop_room"]) for p in book if p["stop_room"] is not None),
            key=lambda row: row[1],
        )
        invested = sum((p["value"] for p in book if p["value"] is not None), Decimal(0))
        health = view.health(switch=limits)
        cash = (health.equity or Decimal(0)) - invested
        return page(
            request,
            "book.html",
            book=book,
            invested=invested,
            cash=cash,
            stops=bar_chart(
                withstops,
                fmt="{:.1%}",
                threshold=0.03,
                threshold_label="3%",
            ),
            # Per-position value is a *comparison*, not a part-to-whole: ten
            # slots sized to roughly the same amount is the case a pie reads
            # worst, and the question being asked is "is anything oversized",
            # which bars on a common baseline answer directly.
            sizes=bar_chart(
                sorted(
                    ((str(p["symbol"]), float(p["value"])) for p in book if p["value"] is not None),
                    key=lambda row: row[1],
                    reverse=True,
                ),
                fmt="{:,.2f}",
            ),
            # This one genuinely is a part-to-whole, and it has two parts.
            allocation=stacked_bar(
                [("invested", float(invested)), ("cash", float(max(cash, Decimal(0))))]
            ),
        )

    @app.get("/funnel", response_class=HTMLResponse)
    def funnel_page(request: Request) -> HTMLResponse:
        """Why candidates did not become entries."""
        return page(request, "funnel.html", rows=metrics.funnels())

    @app.get("/position/{symbol}", response_class=HTMLResponse)
    def position_detail(request: Request, symbol: str) -> HTMLResponse:
        history = metrics.position_history(Symbol(symbol))
        if not history:
            raise HTTPException(status_code=404, detail=f"no history for {symbol}")
        series = {
            "price": [(h["at"], float(h["price"])) for h in history if h["price"] is not None],
            "stop": [(h["at"], float(h["stop"])) for h in history],
        }
        return page(
            request,
            "position.html",
            symbol=symbol,
            history=list(reversed(history)),
            plot=_plot(series, log=False, normalise=False),
        )


def register_api(
    app: FastAPI,
    *,
    view: JournalView,
    metrics: MetricsView,
    limits: KillSwitch,
    instruments: InstrumentReader,
    state_dir: Path,
) -> None:
    """The connector: JSON for anything that is not a browser.

    A phone widget, a spreadsheet, a notebook, an uptime monitor. Read-only like
    everything else here — these are the same views the pages render, without
    the HTML, and they exist so that wanting the numbers somewhere else never
    becomes a reason to give this process write access.
    """

    @app.get("/api/summary")
    def api_summary() -> JSONResponse:
        report = view.health(switch=limits)
        shortfall = metrics.shortfall_summary()
        stats = metrics.trade_stats()
        latest = metrics.latest_cycle()
        venue = latest.venue if latest and latest.venue else None
        return JSONResponse(
            {
                "ok": report.ok,
                "problems": report.problems,
                # Which account this is. `demo` is stated outright rather than
                # left for the client to infer from a venue string: a page of
                # invented numbers has to say so on its face, every time.
                "venue": venue,
                "system": latest.system if latest and latest.system else None,
                "demo": venue == DEMO_VENUE,
                # The levels the drawdown is measured against, so a consumer can
                # draw "1.8% of a 30% limit" instead of a bare percentage.
                "limits": {
                    "reduce": limits.reduce_at,
                    "halt": limits.halt_entries_at,
                    "flatten": limits.flatten_at,
                },
                "equity": _num(report.equity),
                "peak_equity": _num(report.peak_equity),
                "drawdown": round(report.drawdown, 6),
                "state": report.state.name,
                "positions": report.n_positions,
                "unresolved_orders": report.unresolved_orders,
                "last_cycle": report.last_cycle.cycle_id if report.last_cycle else None,
                "execution": {
                    "settled": shortfall.n_settled,
                    "open": shortfall.n_open,
                    "mean_bps": round(shortfall.mean_bps, 2),
                    "worst_bps": round(shortfall.worst_bps, 2),
                    "total_cash": _num(shortfall.total_cash),
                },
                "trades": {
                    "n": stats.n,
                    "win_rate": round(stats.win_rate, 4),
                    "mean_return": round(stats.mean_return, 6),
                    "total_pnl": _num(stats.total_pnl),
                    "mean_days": round(stats.mean_days, 1),
                    # Stated in the payload, not just on the page: a consumer
                    # that plots a win rate off four trades should be able to
                    # see that it is four trades.
                    "enough_to_infer": stats.enough_to_infer,
                },
            }
        )

    @app.get("/api/equity")
    def api_equity() -> JSONResponse:
        return JSONResponse(
            [{"at": at.isoformat(), "equity": value} for at, value in metrics.equity_curve()]
        )

    @app.get("/api/positions")
    def api_positions() -> JSONResponse:
        now = datetime.now(UTC)
        return JSONResponse(
            [
                {
                    "symbol": str(p.symbol),
                    "units": str(p.units),
                    "entry_price": str(p.entry_price),
                    "stop": str(p.stop),
                    "high_water": str(p.high_water),
                    "stop_distance": round(p.stop_distance, 6),
                    "days_held": p.days_held(now),
                }
                for p in view.positions()
            ]
        )

    @app.get("/api/book")
    def api_book() -> JSONResponse:
        """The book at the last cycle's marks, and invested against cash.

        The same figures the ``/book`` page draws. ``/api/positions`` is the
        journal's stop state and knows no prices; this is the snapshot the cycle
        took, which does — value, unrealised P/L, and room to the stop measured
        from the mark rather than from the high-water level.
        """
        book = metrics.latest_positions()
        invested = sum((p["value"] for p in book if p["value"] is not None), Decimal(0))
        equity = view.health(switch=limits).equity
        return JSONResponse(
            {
                "positions": [
                    {
                        "symbol": str(p["symbol"]),
                        "units": _num(p["units"]),
                        "entry_price": _num(p["entry_price"]),
                        "price": _num(p["price"]),
                        "stop": _num(p["stop"]),
                        "high_water": _num(p["high_water"]),
                        "stop_room": p["stop_room"],
                        "unrealised": _num(p["unrealised"]),
                        "value": _num(p["value"]),
                    }
                    for p in book
                ],
                "invested": float(invested),
                "cash": None if equity is None else float(equity - invested),
                "equity": _num(equity),
            }
        )

    @app.get("/api/execution")
    def api_execution() -> JSONResponse:
        """Planned price against realised fill, per order, with the aggregate."""
        summary = metrics.shortfall_summary()
        return JSONResponse(
            {
                "summary": {
                    "settled": summary.n_settled,
                    "open": summary.n_open,
                    "mean_bps": round(summary.mean_bps, 2),
                    "worst_bps": round(summary.worst_bps, 2),
                    "total_cash": _num(summary.total_cash),
                },
                "rows": [
                    {
                        "client_order_id": r.client_order_id,
                        "cycle_id": r.cycle_id,
                        "symbol": str(r.symbol),
                        "side": r.side,
                        "quantity": _num(r.quantity),
                        "planned_price": _num(r.planned_price),
                        "fill_price": _num(r.fill_price),
                        "shortfall_bps": r.shortfall_bps,
                        "shortfall_cash": _num(r.shortfall_cash),
                        "planned_at": r.planned_at.isoformat(),
                        "filled_at": None if r.filled_at is None else r.filled_at.isoformat(),
                    }
                    for r in metrics.shortfall(limit=2_000)
                ],
            }
        )

    @app.get("/api/funnel")
    def api_funnel() -> JSONResponse:
        """Per cycle: how many candidates were ranked, and where the rest went."""
        return JSONResponse(
            [
                {
                    "cycle_id": f.cycle_id,
                    "at": f.observed_at.isoformat(),
                    "ranked": f.ranked,
                    "slots_free": f.slots_free,
                    "taken": f.taken,
                    "already_held": f.already_held,
                    "already_exiting": f.already_exiting,
                    "no_quote": f.no_quote,
                    "no_usable_stop": f.no_usable_stop,
                    "untradeable": f.untradeable,
                    "below_one_lot": f.below_one_lot,
                    "no_cash": f.no_cash,
                }
                for f in metrics.funnels()
            ]
        )

    @app.get("/api/trades")
    def api_trades() -> JSONResponse:
        return JSONResponse(
            [
                {
                    "symbol": str(t.symbol),
                    "quantity": str(t.quantity),
                    "entry_at": t.entry_at.isoformat(),
                    "exit_at": t.exit_at.isoformat(),
                    "entry_price": str(t.entry_price),
                    "exit_price": str(t.exit_price),
                    "pnl": str(t.pnl),
                    "return_pct": round(t.return_pct, 6),
                    "days_held": t.days_held,
                    "mfe": t.mfe,
                    "mae": t.mae,
                    "exit_reason": t.exit_reason,
                }
                for t in metrics.trades()
            ]
        )

    @app.get("/api/exit-reasons")
    def api_exit_reasons() -> JSONResponse:
        """How closed trades ended. The shape of this distribution is the point
        — see :meth:`~quantx.web.metrics.MetricsView.exit_reason_counts`."""
        return JSONResponse(
            [{"reason": reason, "n": n} for reason, n in metrics.exit_reason_counts()]
        )

    @app.get("/api/instruments")
    def api_instruments() -> JSONResponse:
        """Symbols worth inspecting: held first, then everything ever ordered."""
        names = instruments.traded_symbols()
        quotes = instruments.quotes(names)
        held = {str(p.symbol) for p in view.positions()}
        return JSONResponse(
            [
                {
                    "symbol": name,
                    "held": name in held,
                    **quotes.get(name, {}),
                }
                for name in names
            ]
        )

    @app.get("/api/instrument/{symbol}")
    def api_instrument(symbol: str, bars: int = 500) -> JSONResponse:
        """OHLC, the strategy's own indicators, the stop, and every fill.

        ``bars`` is clamped rather than trusted: the reader loads a 260-bar
        warmup on top of whatever is asked for, so an unbounded value would
        read a symbol's entire history to draw a chart nobody can see.
        """
        payload = instruments.load(Symbol(symbol), bars=max(50, min(bars, 2_000)))
        if payload is None:
            raise HTTPException(status_code=404, detail=f"no stored bars for {symbol}")
        return JSONResponse(payload.as_dict())

    @app.get("/api/picks")
    def api_picks() -> JSONResponse:
        """The stocks the owner chose, and the latest shortlist Claude gave them.

        Two files read as they are. There is no route that adds or removes a
        pick, and there will not be one on this server: it has no
        authentication because it cannot change anything, and a page that could
        put a symbol on the list the cycle trades would be a way to place
        orders from a browser tab. Picking is ``quantx picks add``, in a
        terminal, by the person whose account it is.
        """
        try:
            book = list(PickBook(state_dir / "picks.json"))
        except SystemExit as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        held = {str(p.symbol) for p in view.positions()}
        runs = load_recommendations(state_dir / "recommendations.json")
        return JSONResponse(
            {
                "picks": [
                    {
                        "symbol": str(pick.symbol),
                        "status": pick.status,
                        "held": str(pick.symbol) in held,
                        "added": pick.added,
                        "source": pick.source,
                        "note": pick.note,
                        "closed": pick.closed,
                        "closed_reason": pick.closed_reason,
                    }
                    for pick in book
                ],
                "recommendation": runs[0] if runs else None,
            }
        )

    @app.get("/api/cycles")
    def api_cycles() -> JSONResponse:
        return JSONResponse(
            [
                {
                    "cycle_id": c.cycle_id,
                    "at": c.observed_at.isoformat(),
                    "equity": _num(c.equity),
                    "drawdown": round(c.drawdown, 6),
                    "state": c.state,
                    "positions": c.n_positions,
                    "entries": c.n_entries,
                    "exits": c.n_exits,
                    "submitted": c.n_submitted,
                    "failed": c.n_failed,
                    "panel_last_bar": c.panel_last_bar,
                    "duration_ms": c.duration_ms,
                    "outcome": c.outcome,
                    "halted": c.halted,
                }
                # Years of nightly cycles, not the page of them the HTML table shows:
                # the consumer of this endpoint draws history, and a silent cap at
                # 200 would read as "the system is 200 days old".
                for c in metrics.cycles(limit=5_000)
            ]
        )


def _num(value: Any) -> float | None:
    return None if value is None else float(value)


def _plot(
    series: dict[str, list[tuple[datetime, float]]], *, log: bool = True, normalise: bool = True
) -> Any:
    """Turn plain (time, value) pairs into a chart, or nothing.

    Returns ``None`` rather than an empty axis when there is not enough history
    to draw — one point is not a line, and a chart with a single dot on it
    invites reading a trend into one observation.
    """
    curves = {
        label: pd.Series([v for _, v in points], index=pd.DatetimeIndex([t for t, _ in points]))
        for label, points in series.items()
        if len(points) >= 2
    }
    if not curves:
        return None
    return line_chart(curves, log=log, normalise=normalise)


def _money(value: Any) -> str:
    return "—" if value is None else f"{float(value):,.2f}"


def _pct(value: Any, places: int = 1) -> str:
    return "—" if value is None else f"{float(value):.{places}%}"


def _when(value: datetime | None) -> str:
    return "—" if value is None else value.strftime("%Y-%m-%d %H:%M")
