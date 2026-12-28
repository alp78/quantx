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
- **Runs on macOS, Linux and Windows.** One command installs it, and one more hands the nightly run to the system's own scheduler. No daemon, no message queue, no cloud account
- **Your broker keys and your order journal stay on your machine.** The dashboard cannot place an order and listens on localhost only

![The QuantX overview page: account equity, the kill switch meter, the positions closest to their stops and the recent cycles](docs/screenshots/overview.png)

> [!IMPORTANT]
> QuantX is software, not advice. It trades real money only when two separate switches are set by hand, and a backtest is a measurement of the past, not a promise. Every screenshot on this page shows the built-in demo, with invented tickers and simulated prices.

## Install

One command. It needs no administrator rights and takes a minute or two.

**macOS and Linux**, in Terminal:

```bash
curl -LsSf https://github.com/alp78/quantx/releases/latest/download/install.sh | sh
```

**Windows**, in PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://github.com/alp78/quantx/releases/latest/download/install.ps1 | iex"
```

The script does three things and prints each one as it goes:

1. **Installs [uv](https://docs.astral.sh/uv/)** if you do not have it. uv downloads Python 3.13 and keeps QuantX in an environment of its own, so nothing you already have installed is touched.
2. **Installs QuantX**, with the exact dependency versions the test suite ran against.
3. **Creates the folder `quantx` in your home folder**, with a `.env` file for your keys. It is not needed for the demo, and an existing `.env` is never overwritten.

It uses about 500 MB of disk. Run the same command again to upgrade. [docs/INSTALL.md](docs/INSTALL.md) has the manual steps, the other ways to run QuantX, how to remove it and what to do when something goes wrong.

## Try the demo

```bash
quantx demo
```

This builds a synthetic market and nineteen months of simulated trading, serves the dashboard from it and opens your browser at <http://127.0.0.1:8000/app>. It needs no account and no key, and it writes only to a temporary folder of its own. The first start takes about twenty seconds. Press Ctrl+C to stop it.

If `quantx` is not found, open a new terminal window: the one you installed from started before the command existed.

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

1. **Refresh.** The scheduled job fetches the day's bars. A split or dividend rewrites a symbol's whole history at the vendor, so those symbols are fetched again in full rather than appended to.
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

## Run it on your own account

Start on paper, and stay there until you have watched it for a while.

### What you need

| What | Why | Cost | Where |
|---|---|---|---|
| **An EODHD account** | The daily prices the system decides on. QuantX downloads the history once and the latest session every night, so the plan has to stay active while the system runs | A paid end-of-day plan. The free plan has neither the history, the delisted stocks nor the bulk download QuantX uses | [eodhd.com](https://eodhd.com) |
| **An Alpaca account** | The broker that holds the positions and takes the orders | Free. A paper account needs no deposit and trades pretend money at real prices | [alpaca.markets](https://alpaca.markets) |
| **A computer that is on once a day** | The nightly run is due after the US close and can be caught up until noon UTC the next trading day. A laptop that sleeps at night does it when it is next opened | | |
| **A Telegram account**, optional | A message on your phone when a night needs you | Free | The steps are written in `.env` |

Live trading needs the same Alpaca account, funded, and its separate live keys.

### Where the keys go

Everything for one system lives in one folder, which the installer created at `~/quantx`:

```
~/quantx/
├── .env      your keys and settings, readable by you only
├── data/     the price history
├── state/    the order journal: the one thing that cannot be downloaded again
└── logs/     what the scheduled runs printed
```

Every `quantx` command works on the folder it is run from, so **change to that folder first**:

```bash
cd ~/quantx
```

Open `.env` in a text editor and paste each key after its `=` sign, with no quotes and no spaces. The file explains each one.

```bash
open -e .env        # macOS
nano .env           # Linux
notepad .env        # Windows
```

```ini
EODHD_API_KEY=your-eodhd-token
ALPACA_API_KEY=your-alpaca-paper-key
ALPACA_SECRET_KEY=your-alpaca-paper-secret
ALPACA_PAPER=true
```

On Alpaca, generate the keys for the **Paper** account, and copy both straight away: the secret is shown once. Then let QuantX read the folder back. It says what is ready and what is missing, and never prints a key:

```bash
quantx init --check
```

### First run

1. **Download the price history**, once. This is the long step: daily prices since 1995 for every US common stock, delisted ones included. It can be interrupted and run again, and it continues where it stopped.

   ```bash
   quantx universe
   ```

2. **Decide without sending.** A dry run goes through a whole cycle and shows the orders it would place.

   ```bash
   quantx cycle --venue alpaca --strategy 4 --dry-run
   ```

3. **Run one cycle on paper**, then compare what QuantX believes with what Alpaca says.

   ```bash
   quantx cycle --venue alpaca --strategy 4
   quantx status --venue alpaca
   ```

4. **Look at it.** The dashboard reads the same folder.

   ```bash
   quantx web
   ```

### Every night from now on

```bash
quantx schedule install --venue alpaca
```

This registers one job with the system's own scheduler: launchd on macOS, a systemd user timer on Linux, Task Scheduler on Windows. Every fifteen minutes the job checks whether anything is due and exits. On weekdays it refreshes the prices from 23:00 UTC and runs the cycle from 23:45 UTC, well after the US close in both summer and winter.

```bash
quantx schedule status      # is it registered, when did it last check, what did the last nights do
quantx schedule remove      # stop it; the folder is untouched
```

- **A night the computer slept through is caught up** the next time it is on, until noon UTC on the next trading day. That is before the US market opens, so a late run still places its orders for the open. After that the night is skipped.
- **The cycle is tried once a night.** If it fails it is not retried: the next night starts by asking the broker what is really there.
- **Without `--venue alpaca`** the schedule uses the built-in simulator and sends nothing to any broker.
- **On a Mac**, keep the folder out of Documents, Desktop and iCloud Drive, which macOS closes to background jobs. The default `~/quantx` is fine.

On a server, [deploy/README.md](deploy/README.md) has hand-written systemd units that also confine each process to the folders it needs.

### Real money

A live order needs two switches set by hand: `--venue alpaca` on the command line and `ALPACA_PAPER=false` in `.env`, with the live account's keys beside it. One typo is not enough. Read [docs/RUNBOOK.md](docs/RUNBOOK.md) first, in particular "Going live on Alpaca". It is written to be followed at 3 am: stop the bleeding first, then find out why.

### Commands

| Command | What it does |
|---|---|
| `quantx demo` | The dashboard on synthetic data |
| `quantx init` | Set up a folder, and say what is missing |
| `quantx web` | The read-only dashboard, on localhost |
| `quantx cycle` | Run one trading cycle and exit |
| `quantx schedule` | Register, inspect or remove the nightly job |
| `quantx bars`, `quantx universe` | Refresh the price history, or build it |
| `quantx status` | What the journal believes against what the venue says |
| `quantx flatten` | Close every position at the venue |
| `quantx rearm` | Show or clear a halt left by the kill switch |
| `quantx postmortem` | The weekly read of what needs attention |

Each one explains itself with `--help`.

## What is worth reading in the code

- **Crash recovery that is tested by killing the process.** Order ids are derived from the decision, not generated when sending, so a replayed cycle computes the same ids and nothing is sent twice. `tests/test_recovery.py` sends a real `SIGKILL` at both dangerous instants and asserts exactly one fill.
- **A kill switch that cannot be argued with.** Three levels from one setting. A flatten latches, and clearing it resets the peak in the same recorded step, so the system cannot restart into the same breach.
- **Two switches before real money.** A live order needs `--venue alpaca` and `ALPACA_PAPER=false`. One typo is not enough.
- **A dashboard that cannot write.** Both databases are opened read-only, there is no `POST` route, and the systemd unit has no writable path and no network beyond localhost.
- **A schedule that reads UTC, not the wall clock.** The US close is not a local time, and a laptop is asleep at midnight. One job checks every fifteen minutes and decides in code what is due, so the same rules hold on launchd, systemd and Task Scheduler, and each night keeps its own id however late it runs.
- **Data quality before strategy.** A momentum ranker selects for corrupt bars. Bad prints, stub histories and recycled tickers are masked before anything is ranked.
- **Research that tries to prove itself wrong.** Walk-forward with purging and an embargo sized to the holding period, deflated Sharpe with trials counted off disk, permutation tests, and a tax gate for Swiss residents.
- **No model in the order path.** The optional weekly review can ask Claude to narrate findings that plain Python already computed. Nothing generated ever decides a trade.

## Repository

```
src/quantx/
├── cli.py        the quantx command
├── tools/        one module per operator command: status, flatten, re-arm, schedule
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
deploy/           systemd units for a server, and their rationale
docs/             installation, runbook and research notes
install.sh        the one-line installer for macOS and Linux
install.ps1       the same for Windows
scripts/          research only: the backtests behind docs/LANDSCAPE.md
tests/            the gates: recovery, parity, accounting, null tests
```


## Development

```bash
git clone https://github.com/alp78/quantx.git && cd quantx
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.lock -r requirements-dev.lock -e .
(cd frontend && npm install && npm run build)   # the dashboard; optional

.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests
.venv/bin/pyright
.venv/bin/pytest -q -m "not network"

cd frontend && npm run check
```

Without the `npm` step, <http://127.0.0.1:8000> serves the same data as plain server-rendered pages.

Strategies and risk code are type-checked in strict mode. CI runs all of these on every push, runs the tests again on macOS and Windows, and then installs the freshly built wheel with the install scripts on a clean machine of each kind. Pushing a version tag publishes the release and the container image, and repeats the installation with the public one-line command.

## Licence

Apache 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

Designed and developed by [PERINGER](https://peringer.ch).
