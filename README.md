![QuantX](assets/logo.svg)

# QuantX

[![CI](https://github.com/alp78/quantx/actions/workflows/ci.yml/badge.svg)](https://github.com/alp78/quantx/actions/workflows/ci.yml)
[![Licence](https://img.shields.io/badge/licence-Apache_2.0-8F7BFF)](LICENSE)
![Python 3.13](https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-read--only_API-009688?logo=fastapi&logoColor=white)
![SvelteKit](https://img.shields.io/badge/SvelteKit-5-FF3E00?logo=svelte&logoColor=white)
![Paper trading by default](https://img.shields.io/badge/orders-paper_by_default-10B981)

**A small automated trend-following system for US stocks, with a dashboard that shows its reasoning.** Once a day, after the close, QuantX ranks the market, decides what to hold, moves a stop up under every position and sends the orders. Each decision is recorded with what the system saw when it made it, so the dashboard can explain why a position is held and what has to happen for it to be sold.

- **Free and open source**, under the [Apache 2.0 licence](LICENSE)
- **One Python process and a timer** on Linux or macOS, or one container. No daemon, no message queue, no cloud account
- **Your broker keys and your order journal stay on your machine.** The dashboard cannot place an order and listens on localhost only

![The QuantX overview page: account equity, the kill switch meter, the positions closest to their stops and the recent cycles](docs/screenshots/overview.png)

> [!IMPORTANT]
> QuantX is software, not advice. It trades real money only when two separate switches are set by hand, and a backtest is a measurement of the past, not a promise. Every screenshot on this page shows the built-in demo, with invented tickers and simulated prices.

## Try it in two minutes

The demo builds a synthetic market and nineteen months of simulated trading, then serves the dashboard from it. It needs no broker account and no data subscription, and it writes nothing outside a temporary folder of its own.

**With [uv](https://docs.astral.sh/uv/)**, nothing to clone and nothing to build. This runs the released wheel, which carries the compiled dashboard inside it:

```bash
uvx --from https://github.com/alp78/quantx/releases/download/v0.2.0/quantx_trader-0.2.0-py3-none-any.whl quantx demo
```

**With Docker:**

```bash
docker run --rm -p 127.0.0.1:8000:8000 ghcr.io/alp78/quantx
```

Then open <http://127.0.0.1:8000/app>.

**From a clone**, if you want to read or change the code:

```bash
git clone https://github.com/alp78/quantx.git
cd quantx
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.lock -e .
(cd frontend && npm install && npm run build)   # optional
.venv/bin/quantx demo
```

Without the `npm` step, <http://127.0.0.1:8000> serves the same data as plain server-rendered pages, so a machine with no Node still has a working dashboard.

> [!NOTE]
> The package is published as `quantx-trader`. The name `quantx` on PyPI belongs to an unrelated project, so `pip install quantx` installs something else. The command is `quantx` either way.

## The dashboard

Six pages, each built around one question. Light and dark themes, usable on a phone, read-only throughout.

| | |
|---|---|
| **Overview**, whether today needs you<br/>![Overview](docs/screenshots/overview.png) | **Book**, what is held and how close each stop is<br/>![Book](docs/screenshots/book.png) |
| **Inspect**, why the system holds a symbol<br/>![Inspect](docs/screenshots/inspect.png) | **Trades**, how the closed trades ended<br/>![Trades](docs/screenshots/trades.png) |
| **Execution**, what each fill cost against the plan<br/>![Execution](docs/screenshots/execution.png) | **System**, every cycle and why candidates fell away<br/>![System](docs/screenshots/system.png) |

**Inspect is the page the dashboard exists for.** A candlestick chart with a moving average is available anywhere. What can only be drawn here is the rest: the 200-day average the symbol had to close above to be eligible, the ATR band its first stop was sized from, the stop currently in force, and every fill this account made, on the bar it happened. The indicators are computed by the same functions the strategy calls, so the chart cannot drift away from the system it explains.

<p>
  <img src="docs/screenshots/overview-light.png" alt="The overview page in the light theme" width="66%" />
  <img src="docs/screenshots/overview-phone.png" alt="The overview page on a phone" width="22%" />
</p>

The server-rendered pages add the research side: saved backtest runs, their equity curves and a side-by-side comparison of any two.

![A server-rendered research page comparing the equity curves and metrics of two saved runs](docs/screenshots/classic.png)

## How a night goes

```mermaid
flowchart LR
    A[Refresh bars<br/>23:00 UTC] --> B[Reconcile with<br/>the venue]
    B --> C[Collect fills,<br/>move stops up]
    C --> D{Kill switch}
    D -->|normal| E[Rank the market,<br/>pick targets]
    D -->|tripped| X[Reduce, halt<br/>or flatten]
    E --> F[Write intents<br/>to the journal]
    F --> G[Send orders]
    G --> H[Record metrics,<br/>send digest]
```

1. **Refresh.** A timer fetches the day's bars. A split or dividend rewrites a symbol's whole history at the vendor, so those symbols are fetched again in full rather than appended to.
2. **Reconcile.** Before anything else, the cycle asks the venue what is really open. The venue is the truth and the local journal is a cache.
3. **Manage.** Fills are collected and each stop ratchets up with the price. A stop never moves down.
4. **Check the kill switch.** Drawdown from the recorded peak is compared with three levels. At the last one the book is closed and the system stays stopped until a person re-arms it.
5. **Decide.** The strategy is a pure function from bars to target positions. The same function drives the backtest and the live cycle, and a test replays one against the other.
6. **Journal, then send.** Every order is written to disk and synced before it leaves. If the process dies at the worst moment, the next run finds the intent and asks the venue what happened.
7. **Record.** Equity, positions, execution cost and the reasons candidates were not taken go to a separate metrics database that the dashboard reads.

The process starts, runs one cycle and exits. A crash looks the same as a normal exit, so recovery needs no special path.

## What it trades

The traded system is a long-only trend system on liquid US stocks, after the "long trend, low volatility" rules published by Laurens Bensdorp.

| Rule | Value |
|---|---|
| Universe | US common stocks with more than $100M average daily dollar volume over 50 days |
| Market filter | SPY above its 200-day average |
| Setup | Close above the stock's own 200-day average, annualised volatility between 10% and 40% |
| Ranking | Lowest 4-day RSI first |
| Book | Ten positions, 2% of equity at risk in each, capped at 10% of equity |
| First stop | 1.5 × ATR(40) below the fill |
| Trailing stop | 20% below the highest close since entry |
| Exit | A close below the stop sells at the next open |

Measured on 1995 to 2019 with delisted stocks included, this system returned 12.1% a year with a worst drawdown of 21.2%, against a published 13.3% and 21.1%. A permutation test over the whole pipeline put the result beyond every one of 200 shuffled markets. A second system from the same source was implemented, measured and dropped, because most of its record came from the late 1990s. [docs/LANDSCAPE.md](docs/LANDSCAPE.md) has the numbers, including the ones that did not flatter the system.

## What is worth reading in the code

- **Crash recovery that is tested by killing the process.** Order ids are derived from the decision, not generated when sending, so a replayed cycle computes the same ids and nothing is sent twice. `tests/test_recovery.py` sends a real `SIGKILL` at both dangerous instants and asserts exactly one fill.
- **A kill switch that cannot be argued with.** Three levels from one setting. A flatten latches, and clearing it resets the peak in the same recorded step, so the system cannot restart into the same breach.
- **Two switches before real money.** A live order needs `--venue alpaca` and `ALPACA_PAPER=false`. One typo is not enough.
- **A dashboard that cannot write.** Both databases are opened read-only, there is no `POST` route, and the systemd unit has no writable path and no network beyond localhost.
- **Data quality before strategy.** A momentum ranker selects for corrupt bars. Bad prints, stub histories and recycled tickers are masked before anything is ranked.
- **Research that tries to prove itself wrong.** Walk-forward with purging and an embargo sized to the holding period, deflated Sharpe with trials counted off disk, permutation tests, and a tax gate for Swiss residents.
- **No model in the order path.** The optional weekly review can ask Claude to narrate findings that plain Python already computed. Nothing generated ever decides a trade.

## Running it on your own account

Start on paper, and stay there until you have watched it for a while.

One system lives in one folder: `.env` for keys, `data/` for bars, `state/` for the order journal. Every command works in the folder it is run from.

1. **Set up the folder.** `quantx init` creates it, writes an annotated `.env` that only you can read, and lists what is still missing. It never overwrites an existing `.env`.

   ```bash
   quantx init ~/trading && cd ~/trading
   ```

2. **Add keys.** An [EODHD](https://eodhd.com) key supplies daily bars and an [Alpaca](https://alpaca.markets) paper key supplies a broker. Create broker keys with withdrawals disabled. `quantx init --check` reads the folder back.

3. **Build the bar store**, then keep it current.

   ```bash
   quantx universe     # once: the symbol list and its history, delisted stocks included
   quantx bars         # nightly: the latest sessions
   ```

4. **Run one cycle** without sending anything, then one on paper.

   ```bash
   quantx cycle --venue alpaca --strategy 4 --dry-run
   quantx cycle --venue alpaca --strategy 4
   ```

5. **Schedule it.** [deploy/README.md](deploy/README.md) installs three systemd user units for the bar refresh, the trading cycle and the dashboard. With Docker, [compose.yaml](compose.yaml) runs the same three from the image.

[docs/RUNBOOK.md](docs/RUNBOOK.md) is the page to read before any of this goes near money. It is written to be followed at 3 am: stop the bleeding first, then find out why.

| Command | What it does |
|---|---|
| `quantx demo` | The dashboard on synthetic data |
| `quantx init` | Set up a folder, and say what is missing |
| `quantx web` | The read-only dashboard, on localhost |
| `quantx cycle` | Run one trading cycle and exit |
| `quantx bars`, `quantx universe` | Refresh the bar store, or build it |
| `quantx status` | What the journal believes against what the venue says |
| `quantx flatten` | Close every position at the venue |
| `quantx rearm` | Show or clear a halt left by the kill switch |
| `quantx postmortem` | The weekly read of what needs attention |

## Repository

```
src/quantx/
├── cli.py        the quantx command
├── tools/        one module per operator command: status, flatten, re-arm, bars
├── data/         providers, quality masks, Parquet bar store, daily refresh
├── strategies/   indicators and the trend systems, as pure functions
├── risk/         position sizing and the kill switch
├── research/     backtest engine, walk-forward, permutation tests, tax gate
├── execution/    order journal, broker adapters, reconciliation, the cycle
├── ops/          metrics store, closed-trade matching, weekly post-mortem
├── notify/       Telegram digest
├── web/          read-only FastAPI app, JSON API, server-rendered pages
└── demo.py       the synthetic dataset behind quantx demo
frontend/         SvelteKit dashboard, built to static files and shipped in the wheel
deploy/           systemd units and their rationale
docs/             runbook and research notes
scripts/          research only: the backtests behind docs/LANDSCAPE.md
tests/            the gates: recovery, parity, accounting, null tests
```


## Development

```bash
uv pip install --python .venv/bin/python -r requirements.lock -r requirements-dev.lock -e .

.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests
.venv/bin/pyright
.venv/bin/pytest -q -m "not network"

cd frontend && npm run check
```

Strategies and risk code are type-checked in strict mode. CI runs all of these on every push, plus a build of the dashboard. Pushing a version tag builds the wheel, runs it in an empty directory the way a stranger would, and publishes the release and the container image.

## Licence

Apache 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

Designed and developed by [PERINGER](https://peringer.ch).
