"""A weekly reading of what the system did, and what looks wrong.

``state/metrics.sqlite`` accumulates a row per cycle, per position, per order
and per closed trade. Nobody reads it. The failures it is designed to expose —
a shortfall drifting past the backtest's cost assumption, a funnel starving on
lot size, a stop that has crept to within a percent of the mark — are all
gradual, and every one of them looks like a normal row on the day it starts.

So this reads the database and states its findings. Two layers, deliberately:

:class:`Brief`
    **Deterministic.** Every finding is a threshold comparison written out in
    Python, with the number that triggered it attached. No network, no model, no
    configuration. This is the part that must be trusted, and it is the part
    that is tested.

:func:`narrate`
    **Optional prose** over the same findings, from Claude. It receives the
    brief and is asked to explain and prioritise it. It cannot reach the
    database, it is never consulted about what a finding *is*, and if it is
    unavailable the brief prints exactly as it would have anyway.

**This module is not importable from the trading path and must stay that way.**
``quantx.run_cycle`` does not import it, the standing rule is that no LLM sits in
the order path, and the distance between "a model explains the metrics" and "a
model influences an order" is one careless import. The reader opens ``mode=ro``
— see :class:`~quantx.web.metrics.MetricsView` — so even a mistake here cannot
write to the database it is reading.

The ``anthropic`` package is deliberately **not** in ``requirements.lock``. The
trading box installs one dependency set and runs one process; narration is a
thing you ask for, on a machine where you have installed it. :func:`narrate`
imports it lazily and says so plainly when it is absent.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from quantx.config import settings
from quantx.web.metrics import MetricsView

__all__ = ["Brief", "Finding", "build", "narrate"]

#: Median execution shortfall the stored backtests assumed, in basis points.
#:
#: ``slippage_rate: 0.0005`` in ``state/runs/*/run.json``. Live cost above this
#: is not a small disappointment — it is the backtest being wrong, because that
#: number is subtracted from every trade in it.
SHORTFALL_BUDGET_BPS = 5.0

#: Stop distance below which a position is one ordinary day from being sold.
NEAR_STOP_PCT = 3.0

#: Cycles that should exist per calendar week. US equities trade five sessions;
#: a holiday makes four legitimate, so only a shortfall beyond that is a gap.
SESSIONS_PER_WEEK = 5


@dataclass(frozen=True, slots=True)
class Finding:
    """One thing worth knowing, with the number that caused it.

    ``severity`` is the sort key and nothing more — it does not gate any action,
    because this module takes none.
    """

    severity: str
    """``problem``, ``watch`` or ``note``."""

    topic: str
    headline: str
    detail: str = ""

    @property
    def rank(self) -> int:
        return {"problem": 0, "watch": 1, "note": 2}.get(self.severity, 3)


@dataclass(frozen=True, slots=True)
class Brief:
    """What the metrics database says about a window of time."""

    since: datetime
    until: datetime
    recording_since: datetime | None
    """The oldest cycle this database holds, when that is inside the window.

    Without it the very first report accuses the system of missing twenty
    cycles, when what actually happened is that the table did not exist yet. A
    report whose first finding is wrong is a report that teaches you to skim it.
    """

    n_cycles: int
    n_failed: int
    equity: Decimal | None
    drawdown: float
    kill_switch: str
    n_positions: int
    shortfall_median_bps: float | None
    shortfall_settled: int
    shortfall_open: int
    n_trades: int
    exit_reasons: tuple[tuple[str, int], ...]
    findings: tuple[Finding, ...] = field(default_factory=tuple)

    @property
    def days(self) -> int:
        return max(1, (self.until - self.since).days)

    @property
    def observed_days(self) -> int:
        """Days the database can actually speak for. See :attr:`recording_since`."""
        start = max(self.since, self.recording_since) if self.recording_since else self.since
        return max(1, (self.until - start).days)

    @property
    def problems(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.severity == "problem")

    def as_text(self) -> str:
        """The report, with no model involved. This is the authoritative form."""
        lines = [
            f"Post-mortem  {self.since:%Y-%m-%d} to {self.until:%Y-%m-%d}  ({self.days}d)",
            "",
        ]
        if self.recording_since is not None:
            lines.append(
                f"  recording since     {self.recording_since:%Y-%m-%d}"
                f"  — only {self.observed_days}d of this window is covered"
            )
        lines += [
            f"  cycles              {self.n_cycles}"
            + (f"  ({self.n_failed} failed)" if self.n_failed else ""),
            f"  equity              {self.equity if self.equity is not None else '—'}",
            f"  drawdown            {self.drawdown * 100:.2f}%",
            f"  kill switch         {self.kill_switch or '—'}",
            f"  positions           {self.n_positions}",
        ]
        if self.shortfall_median_bps is None:
            lines.append(
                "  execution           not yet measured "
                f"({self.shortfall_open} order(s) awaiting a fill)"
            )
        else:
            lines.append(
                f"  execution           {self.shortfall_median_bps:.1f} bps median "
                f"over {self.shortfall_settled} fill(s), budget {SHORTFALL_BUDGET_BPS:.0f}"
            )
        lines.append(f"  closed trades       {self.n_trades}")
        if self.exit_reasons:
            shape = ", ".join(f"{reason} {n}" for reason, n in self.exit_reasons)
            lines.append(f"  exits               {shape}")

        lines.append("")
        if not self.findings:
            lines.append("  Nothing flagged. Every threshold checked came back inside its bound.")
        for finding in sorted(self.findings, key=lambda f: (f.rank, f.topic)):
            lines.append(f"  [{finding.severity:<7}] {finding.topic}: {finding.headline}")
            if finding.detail:
                lines.append(f"            {finding.detail}")
        return "\n".join(lines) + "\n"


def _median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def build(metrics_path: Path, *, days: int = 7, now: datetime | None = None) -> Brief:
    """Read the window and decide what is worth saying about it.

    ``now`` is injectable because a report that silently depends on the wall
    clock cannot be tested, and a post-mortem that cannot be tested is a
    post-mortem nobody should act on.
    """
    until = now or datetime.now(UTC)
    since = until - timedelta(days=days)
    view = MetricsView(metrics_path)

    everything = view.cycles(limit=5_000)
    cycles = [c for c in everything if since <= c.observed_at <= until]
    head = everything[0] if everything else None
    # Only count against sessions the database was there for. `cycles()` returns
    # newest first, so the oldest row is the last one.
    oldest = everything[-1].observed_at if everything else None
    recording_since = oldest if oldest is not None and oldest > since else None
    summary = view.shortfall_summary()
    positions = view.latest_positions()
    trades = [t for t in view.trades(limit=1_000) if since <= t.exit_at <= until]
    bps = [
        s.shortfall_bps
        for s in view.shortfall(limit=1_000)
        if s.shortfall_bps is not None and since <= s.planned_at <= until
    ]
    funnels = [f for f in view.funnels(limit=200) if since <= f.observed_at <= until]

    observed_days = max(1, (until - max(since, recording_since or since)).days)

    findings: list[Finding] = []
    _check_cycles(findings, cycles, observed_days)
    _check_kill_switch(findings, head)
    _check_shortfall(findings, _median(bps), summary.n_settled, summary.n_open)
    _check_funnels(findings, funnels)
    _check_stops(findings, positions)
    _check_exits(findings, view.exit_reason_counts())

    return Brief(
        since=since,
        until=until,
        recording_since=recording_since,
        n_cycles=len(cycles),
        n_failed=sum(1 for c in cycles if not c.ok),
        equity=head.equity if head else None,
        drawdown=head.drawdown if head else 0.0,
        kill_switch=head.state if head else "",
        n_positions=len(positions),
        shortfall_median_bps=_median(bps),
        shortfall_settled=summary.n_settled,
        shortfall_open=summary.n_open,
        n_trades=len(trades),
        exit_reasons=tuple(view.exit_reason_counts()),
        findings=tuple(findings),
    )


def _check_cycles(out: list[Finding], cycles: Sequence[object], days: int) -> None:
    """``days`` is what the database can speak for, not what was asked for.

    That one substitution is the whole correction. The first report this
    produced accused the system of missing twenty cycles when the table had
    existed for two days — and suppressing that with a "young database" special
    case would then have hidden a genuine gap in a database that starts a day
    inside the window. Counting only against the days there is evidence for
    gets both right with no branch.
    """
    expected = max(1, round(days * SESSIONS_PER_WEEK / 7))
    failed = sum(1 for c in cycles if not getattr(c, "ok", True))
    if not cycles:
        out.append(
            Finding(
                "problem",
                "cycles",
                f"no cycle ran in {days} day(s)",
                "The timer is stopped, the machine was off, or the unit is failing before it "
                "records anything. Positions are unmanaged while this is true.",
            )
        )
    elif len(cycles) < expected - 1:
        out.append(
            Finding(
                "problem",
                "cycles",
                f"{len(cycles)} cycle(s) against roughly {expected} session(s)",
                "A missed cycle does not raise. Stops are not ratcheted and exits are not "
                "taken on the days it did not run.",
            )
        )
    if failed:
        out.append(
            Finding(
                "problem",
                "cycles",
                f"{failed} cycle(s) reported a problem",
                "See `journalctl --user -u quantx.service` for the ones that did not end ok.",
            )
        )


def _check_kill_switch(out: list[Finding], head: object | None) -> None:
    state = getattr(head, "state", "") if head else ""
    if state and state != "NORMAL":
        out.append(
            Finding(
                "problem",
                "kill switch",
                f"state is {state}",
                "A latched switch needs a manual re-arm — quantx rearm — and nothing "
                "trades until it gets one.",
            )
        )


def _check_shortfall(
    out: list[Finding], median: float | None, settled: int, open_orders: int
) -> None:
    if median is None:
        if open_orders:
            out.append(
                Finding(
                    "note",
                    "execution",
                    f"{open_orders} order(s) still awaiting a fill price",
                    "Normal for a system that submits after the close. Persistent across "
                    "several cycles means fills are not reaching the metrics database.",
                )
            )
        return
    if median > SHORTFALL_BUDGET_BPS * 2:
        out.append(
            Finding(
                "problem",
                "execution",
                f"median shortfall {median:.1f} bps against "
                f"a {SHORTFALL_BUDGET_BPS:.0f} bps budget",
                "The stored backtests subtract the budget from every trade. Measured cost "
                "at this level makes their returns fiction, not merely optimistic — re-run "
                "them with the real number before trusting any of it.",
            )
        )
    elif median > SHORTFALL_BUDGET_BPS:
        out.append(
            Finding(
                "watch",
                "execution",
                f"median shortfall {median:.1f} bps, over "
                f"the {SHORTFALL_BUDGET_BPS:.0f} bps budget",
                f"Measured over {settled} fill(s) — too few to be sure of, and worth watching "
                "rather than acting on.",
            )
        )


def _check_funnels(out: list[Finding], funnels: Sequence[object]) -> None:
    starved = [f for f in funnels if getattr(f, "starved_by_lot_size", False)]
    if starved:
        out.append(
            Finding(
                "problem",
                "sizing",
                f"{len(starved)} cycle(s) took nothing because every candidate sized below one lot",
                "This is a misconfiguration wearing the costume of a quiet market: the "
                "system is not declining to trade, it cannot. Check the venue's lot size.",
            )
        )
    no_cash = [f for f in funnels if getattr(f, "no_cash", False)]
    if no_cash and len(no_cash) == len(funnels) and funnels:
        out.append(
            Finding(
                "watch",
                "sizing",
                "every cycle in the window reached sizing with no free slot or no cash",
                "Expected with a full book. Unexpected if positions are open slots short.",
            )
        )


def _check_stops(out: list[Finding], positions: Sequence[dict[str, object]]) -> None:
    near = []
    for p in positions:
        room = p.get("stop_room")
        if isinstance(room, float) and room * 100 < NEAR_STOP_PCT:
            near.append(f"{p.get('symbol')} {room * 100:.1f}%")
    if near:
        out.append(
            Finding(
                "watch",
                "stops",
                f"{len(near)} position(s) within {NEAR_STOP_PCT:.0f}% of the stop",
                ", ".join(near)
                + ". Not an action — the stop is the plan — but it is where the next exits "
                "will come from.",
            )
        )


def _check_exits(out: list[Finding], counts: Sequence[tuple[str, int]]) -> None:
    total = sum(n for _, n in counts)
    if not total:
        return
    delisted = next((n for reason, n in counts if reason == "delisted"), 0)
    if delisted and delisted / total > 0.2:
        out.append(
            Finding(
                "problem",
                "exits",
                f"{delisted} of {total} closed trades ended in a delisting",
                "That is a universe problem wearing a trading loss as a costume. The "
                "liquidity filter should be dropping these names before they are bought.",
            )
        )
    unrecorded = next((n for reason, n in counts if reason == "unrecorded"), 0)
    if unrecorded == total and total > 2:
        out.append(
            Finding(
                "note",
                "exits",
                f"none of the {total} closed trades has a recorded reason",
                "Expected for trades closed before exit reasons were recorded. If it "
                "persists for new trades, the reason is not reaching the metrics database.",
            )
        )


_SYSTEM_PROMPT = """\
You are reviewing the weekly output of a small, fully automated equity trading \
system. You are given a brief that has already been computed: every finding in \
it is a threshold comparison made in code, and the numbers are measured.

Write a short review for the operator. Rules:

- Do not invent numbers. Use only what is in the brief. If something is not in \
the brief, you do not know it.
- Lead with what is wrong, in the order it matters. If nothing is wrong, say so \
in one line and stop — do not manufacture concern to seem useful.
- The account is around $200 and the system takes roughly 13 trades a year. \
Small samples are the normal state. Say when a number is too small to mean \
anything rather than reading a trend into it.
- Never recommend changing a strategy parameter. A week of data cannot justify \
it, and the operator has a standing rule against tuning on live results.
- Operational fixes, data problems and execution costs are fair game.
- Plain prose, no headings, under 200 words."""


def narrate(
    brief: Brief,
    *,
    model: str = "claude-opus-5",
    max_tokens: int = 1024,
) -> str:
    """Prose over the brief, from Claude.

    Raises :class:`RuntimeError` when the SDK or the key is missing, so the
    caller can fall back to :meth:`Brief.as_text` — which is the authoritative
    report in any case. Nothing here can reach the database or the venue: the
    model is handed a finished string and its output is printed.
    """
    try:
        # Local by design, not by accident. A module-level import would make the
        # package a hard dependency of anything that imports this file, and the
        # whole point is that the trading box never installs it.
        import anthropic  # noqa: PLC0415
    except ModuleNotFoundError as exc:  # pragma: no cover - depends on the install
        raise RuntimeError(
            "narration needs the anthropic package, which is deliberately not in "
            "requirements.lock — the trading box does not install it. "
            "`.venv/bin/pip install anthropic` to enable it."
        ) from exc

    # From settings rather than the ambient environment, matching every other
    # secret in this project. `.get_secret_value()` at the point of use and
    # nowhere else, so the key cannot reach a log through a stray repr.
    key = settings.anthropic_api_key
    if key is None:
        raise RuntimeError(
            "no ANTHROPIC_API_KEY in .env — the brief above is the report; "
            "narration is the optional part"
        )
    try:
        client = anthropic.Anthropic(api_key=key.get_secret_value())
    except Exception as exc:  # pragma: no cover - depends on the environment
        raise RuntimeError(f"could not construct an Anthropic client: {exc}") from exc

    with client.messages.stream(
        model=model,
        max_tokens=max_tokens,
        system=_SYSTEM_PROMPT,
        thinking={"type": "adaptive"},
        messages=[{"role": "user", "content": brief.as_text()}],
    ) as stream:
        message = stream.get_final_message()

    # `block.type == "text"` rather than a getattr probe: the content blocks are
    # a discriminated union, so this narrows and a thinking block cannot silently
    # be read as prose.
    return "\n".join(block.text for block in message.content if block.type == "text").strip()
