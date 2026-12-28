![QuantX](assets/logo.svg)

# QuantX

[![CI](https://github.com/alp78/quantx/actions/workflows/ci.yml/badge.svg)](https://github.com/alp78/quantx/actions/workflows/ci.yml)
[![Licence](https://img.shields.io/badge/licence-Apache_2.0-8F7BFF)](LICENSE)
![Python 3.13](https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-read--only_API-009688?logo=fastapi&logoColor=white)
![SvelteKit](https://img.shields.io/badge/SvelteKit-5-FF3E00?logo=svelte&logoColor=white)
![Claude recommends, you pick](https://img.shields.io/badge/AI-Claude_recommends%2C_you_pick-8F7BFF)
![Paper trading by default](https://img.shields.io/badge/orders-paper_by_default-10B981)

An AI-powered automated trading system for the US stock market. Claude finds the stocks, you pick the ones to trade, and the engine does the rest every trading day: it buys, sizes each position, lets profits run under a stop that only moves up, cuts losses when the stop is hit, and shuts itself down when the account falls too far.

- **AI stock selection:** say what you are looking for. Claude names candidates, QuantX measures each one against its real price history, and Claude returns a shortlist with a reason and a risk for each. You decide what is traded, and no model can send an order.
- **Automated trading from entry to exit:** buying, position sizing, trailing stops, selling and reconciliation with the broker run unattended through [Alpaca](https://alpaca.markets), on paper or with real money.
- **Second engine for the whole market:** it ranks every liquid US stock by trend rules and picks on its own. Backtested on 1995 to 2019 with delisted stocks included, it returned 12.1% a year with a worst drawdown of 21.2%.
- **Account kill switch:** three levels cut position sizes, stop buying, then close everything until you re-arm it.
- **Trading dashboard:** equity, profit and loss, positions, stops, AI suggestions and the cost of every fill, on seven pages.
- **Free software on your own machine:** one command installs QuantX on macOS, Linux and Windows, your broker keys and order journal stay with you, and the code is open under the [Apache 2.0 licence](LICENSE).

![The QuantX overview page: account equity, the kill switch meter, the positions closest to their stops and the recent cycles](docs/screenshots/overview.png)

> [!IMPORTANT]
> QuantX is software, not advice. Its suggestions come from a language model and are checked only against price history. It trades real money only when two separate switches are set by hand, and a backtest is a measurement of the past, not a promise. Every screenshot on this page shows the built-in demo, with invented tickers and simulated prices.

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

## Claude recommends, you pick, the engine trades

```mermaid
flowchart LR
    A[Your brief] --> B[Claude proposes<br/>candidates]
    B --> C[QuantX measures each<br/>against its prices]
    C --> D[Claude chooses,<br/>with a reason and a risk]
    D --> E{You pick}
    E -->|quantx picks add| F[The engine trades:<br/>size, stop, sell]
```

### 1. The request

Say what you are looking for, or say nothing and get established companies and broad funds in a steady uptrend.

```bash
quantx recommend "profitable US chip makers and one broad fund"
```

Claude names candidates. QuantX then fetches each one's daily prices and reduces them to a few measured facts: where it trades against its 200-day average, how far it has come, how hard it swings, how much of it changes hands. A ticker that does not exist, has no history or trades too thinly is dropped at this point. Claude then chooses only among what is left, and each choice is printed beside its measured numbers:

```text
QuantX recommendations   2026-12-28   claude-opus-5-6

  Brief     Established companies in a steady uptrend, suited to being held for months.

  1. CALD  Caldera Industrial
     Why       Above its 200-day average for the whole year with volatility under 20%, which
               is the profile a trailing stop holds well. It trades heavily enough that a
               small order does not move it.
     Risk      It is within 2% of its high, so a first pullback could be bought at the top.
     Measured  2026-12-24: close 333.51, +28.3% in 12 months, 14.1% above its 200-day
               average, volatility 15.8%, $282M traded a day

  2. FYRO  Fyro Networks
     Why       A slower climb than the first, with moderate volatility and deep liquidity.
               It adds a second industry to the list.
     Risk      Its 12-month gain is modest; in a flat market it may drift for a long time
               without reaching the stop or a new high.
     Measured  2026-12-24: close 118.20, +8.0% in 12 months, 7.2% above its 200-day average,
               volatility 20.2%, $470M traded a day

  Summary   Two candidates fit the brief. The third you asked about swings too widely for a
            20% stop.

  Dropped   XMPL (too thinly traded, or listed too recently to tell)

Nothing has been bought and nothing is on your list. To choose, name the
ones you want:

  quantx picks add CALD FYRO --from-ai

Suggestions from a language model, checked only against price history. What
it knows about a company is as old as its training. Not investment advice.
```

The tickers and the wording above are invented for this page. A real run names real companies.

### 2. Your pick

Choose the ones you want, from the shortlist or from your own head. This is the only command that puts a stock on the list, and only you run it.

```bash
quantx picks add NVDA MSFT          # downloads each stock's price history
quantx picks                        # the list, and what became of each pick
quantx picks remove NVDA            # stop trading it and sell the position
```

### 3. The trade

From the next cycle, each pick is bought with a tenth of the account and held under a stop 20% below its highest close. When a close falls to the stop, the position is sold, and the pick is not bought back unless you pick it again.

The request to Claude contains your brief, the symbols already on your list and the measured price table. It contains no broker key, no account number and no balance. Nothing in the trading cycle loads the AI code at all, and a test holds that as a fact.

## The dashboard

Seven pages, each built around one question. Light and dark themes, usable on a phone, read-only throughout.

| | |
|---|---|
| **Overview**, whether the account needs you<br/>![Overview](docs/screenshots/overview.png) | **Picks**, what you chose and what Claude suggests<br/>![Picks](docs/screenshots/picks.png) |
| **Book**, what is held and how close each stop is<br/>![Book](docs/screenshots/book.png) | **Inspect**, why the system holds a symbol<br/>![Inspect](docs/screenshots/inspect.png) |
| **Trades**, how the closed trades ended<br/>![Trades](docs/screenshots/trades.png) | **Execution**, what each fill cost against the plan<br/>![Execution](docs/screenshots/execution.png) |
| **System**, every cycle and why candidates fell away<br/>![System](docs/screenshots/system.png) | |

### The Inspect page

Inspect is the page the dashboard exists for. A candlestick chart with a moving average is available anywhere. What can only be drawn here is the rest: the 200-day average the symbol had to close above to be eligible, the ATR band its first stop was sized from, the stop currently in force, and every fill this account made, on the bar it happened. The indicators are computed by the same functions the strategy calls, so the chart cannot drift away from the system it explains.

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
    D -->|normal| E[Choose targets: your picks,<br/>or a ranking of the market]
    D -->|tripped| X[Reduce, halt<br/>or flatten]
    E --> F[Write intents<br/>to the journal]
    F --> G[Send orders]
    G --> H[Record metrics,<br/>send digest]
```

1. **Refresh**

   The scheduled job fetches the day's bars. A split or dividend rewrites a symbol's whole history at the vendor, so those symbols are fetched again in full rather than appended to.

2. **Reconcile**

   Before anything else, the cycle asks the venue what is really open. The venue is the truth and the local journal is a cache.

3. **Manage**

   Fills are collected and each stop ratchets up with the price. A stop never moves down.

4. **Check the kill switch**

   Drawdown from the recorded peak is compared with three levels. At the last one the book is closed and the system stays stopped until a person re-arms it.

5. **Decide**

   The candidates are the stocks you picked, in the order you picked them, or with the trend system a ranking of the whole market. Everything after that is the same code: a pure function from bars to target positions, which also drives the backtest, with a test that replays one against the other.

6. **Journal, then send**

   Every order is written to disk and synced before it leaves. If the process dies at the worst moment, the next run finds the intent and asks the venue what happened.

7. **Record**

   Equity, positions, execution cost and the reasons candidates were not taken go to a separate metrics database that the dashboard reads.

The process starts, runs one cycle and exits. A crash looks the same as a normal exit, so recovery needs no special path.

## The two ways to choose stocks

Two ways to decide what is held. Sizing, stops, the kill switch and everything about execution are shared.

### Your picks

`--strategy picks` trades the stocks you chose with `quantx picks add`, whether the idea was Claude's or yours.

**Universe**

- Any stock or fund listed in the US that you picked

**Entry**

- At the next cycle, first picked first, as slots and cash allow

**Book**

- Ten positions, a tenth of the account each

**Stop**

- 20% below the fill, then 20% below the highest close since

**Exit**

- A close at or below the stop sells at the next open.
- Removing a pick sells it too.

**Re-entry**

- A pick is never bought again on its own.
- A pick that was stopped out stays out until you pick it again.

**Kill switch**

- A flatten retires every pick, so that re-arming does not reopen the same positions at the bottom

There is no market filter and no setup rule: whether now is a good moment to own the stock is the judgement you made by picking it. What the engine adds is what a person is bad at, the same size every time, a stop that only moves up, and selling when it is hit.

There is no backtest of picks, and there cannot be one. Their result depends on choices that have not been made yet. The numbers below describe the trend system and say nothing about your picks.

### The trend system

`--strategy 4` chooses for you: a long-only trend system on liquid US stocks, after the "long trend, low volatility" rules published by Laurens Bensdorp. No AI is involved.

- **Universe:** US common stocks with more than $100M average daily dollar volume over 50 days
- **Market filter:** SPY above its 200-day average
- **Setup:** close above the stock's own 200-day average, annualised volatility between 10% and 40%
- **Ranking:** lowest 4-day RSI first
- **Book:** ten positions, 2% of equity at risk in each, capped at 10% of equity
- **First stop:** 1.5 × ATR(40) below the fill
- **Trailing stop:** 20% below the highest close since entry
- **Exit:** a close below the stop sells at the next open

Measured on 1995 to 2019 with delisted stocks included, this system returned 12.1% a year with a worst drawdown of 21.2%, against a published 13.3% and 21.1%. A permutation test over the whole pipeline put the result beyond every one of 200 shuffled markets. A second system from the same source was implemented, measured and dropped, because most of its record came from the late 1990s. [docs/LANDSCAPE.md](docs/LANDSCAPE.md) has the numbers, including the ones that did not flatter the system.

Use one way or the other in a folder, not both: they share the account and its ten slots.

## Run it on your own account

Start on paper, and stay there until you have watched it for a while.

### Accounts and equipment

**An EODHD account**

- It supplies the daily prices that every stop and every suggestion is checked against.
- QuantX downloads the history of what you pick, then the latest session every night, so the plan has to stay active while the system runs.
- It needs a paid end-of-day plan. The free plan has neither the history nor the bulk download QuantX uses.
- Sign up at [eodhd.com](https://eodhd.com).

**An Alpaca account**

- Alpaca is the broker that holds the positions and takes the orders.
- It is free. A paper account needs no deposit and trades pretend money at real prices.
- Sign up at [alpaca.markets](https://alpaca.markets).

**A Claude account, for suggestions**

- `quantx recommend` asks Claude. You do not need the account if you pick on your own or use the trend system.
- You pay per use: each `quantx recommend` is two requests. Nothing else calls Claude.
- Sign in once with `ant auth login` ([the ant CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)), or put an API key from [platform.claude.com](https://platform.claude.com) in `.env`.

**A computer that is on once a day**

- The nightly run is due after the US close and can be caught up until noon UTC the next trading day.
- A laptop that sleeps at night does the run when it is next opened.

**A Telegram account, optional**

- QuantX sends a message to your phone when a night needs you.
- It is free, and the steps are written in `.env`.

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
ANTHROPIC_API_KEY=your-claude-key      # or leave empty and sign in with: ant auth login
```

On Alpaca, generate the keys for the **Paper** account, and copy both straight away: the secret is shown once. Then let QuantX read the folder back. It says what is ready and what is missing, and never prints a key:

```bash
quantx init --check
```

### First run

1. **Ask for suggestions**, or skip this step and pick on your own.

   ```bash
   quantx recommend
   ```

2. **Pick:** each pick's price history is downloaded as you add it, which takes seconds.

   ```bash
   quantx picks add NVDA MSFT
   ```

3. **Decide without sending:** a dry run goes through a whole cycle and shows the orders it would place.

   ```bash
   quantx cycle --venue alpaca --strategy picks --dry-run
   ```

4. **Run one cycle on paper**, then compare what QuantX believes with what Alpaca says.

   ```bash
   quantx cycle --venue alpaca --strategy picks
   quantx status --venue alpaca
   ```

5. **Open the dashboard:** it reads the same folder.

   ```bash
   quantx web
   ```

### Every night from now on

```bash
quantx schedule install --venue alpaca --strategy picks
```

This registers one job with the system's own scheduler: launchd on macOS, a systemd user timer on Linux, Task Scheduler on Windows. Every fifteen minutes the job checks whether anything is due and exits. On weekdays it refreshes the prices from 23:00 UTC and runs the cycle from 23:45 UTC, well after the US close in both summer and winter.

```bash
quantx schedule status      # is it registered, when did it last check, what did the last nights do
quantx schedule remove      # stop it; the folder is untouched
```

**A night the computer slept through**

- The job catches up the next time the computer is on, until noon UTC on the next trading day.
- That is before the US market opens, so a late run still places its orders for the open.
- After that, the night is skipped.

**A cycle that fails**

- The cycle is tried once a night and is not retried.
- The next night starts by asking the broker what is really there.

**Calls to Claude**

- Claude is never called on a schedule: the nightly job trades the list as it stands.
- Asking for new suggestions and changing the list are things you do.

**The simulator**

- Without `--venue alpaca`, the schedule uses the built-in simulator, which fills at the last close and sends nothing to any broker.

**The folder on a Mac**

- Keep it out of Documents, Desktop and iCloud Drive, which macOS closes to background jobs.
- The default `~/quantx` is fine.

On a server, [deploy/README.md](deploy/README.md) has hand-written systemd units that also confine each process to the folders it needs.

### Or let the trend system choose

The rule-based system needs the price history of the whole market, which is the one long step: daily prices since 1995 for every US common stock, delisted ones included. It can be interrupted and run again, and it continues where it stopped.

```bash
quantx universe
quantx cycle --venue alpaca --strategy 4 --dry-run
quantx schedule install --venue alpaca --strategy 4
```

### Real money

A live order needs two switches set by hand: `--venue alpaca` on the command line and `ALPACA_PAPER=false` in `.env`, with the live account's keys beside it. One typo is not enough. Read [docs/RUNBOOK.md](docs/RUNBOOK.md) first, in particular "Going live on Alpaca". It is written to be followed at 3 am: stop the bleeding first, then find out why.

### Commands

- `quantx demo`: the dashboard on synthetic data
- `quantx init`: set up a folder, and say what is missing
- `quantx recommend`: ask Claude for stocks worth picking, with a reason and a risk for each
- `quantx picks`: the stocks you chose to trade, with commands to list, add and remove them
- `quantx web`: the read-only dashboard, on localhost
- `quantx cycle`: run one trading cycle and exit
- `quantx schedule`: register, inspect or remove the nightly job
- `quantx bars`, `quantx universe`: refresh the price history, or build it
- `quantx status`: what the journal believes against what the venue says
- `quantx flatten`: close every position at the venue
- `quantx rearm`: show or clear a halt left by the kill switch
- `quantx postmortem`: the weekly read of what needs attention

Each one explains itself with `--help`.

## Design choices worth reading in the code

**Crash recovery that is tested by killing the process**

- Order ids are derived from the decision, not generated when sending, so a replayed cycle computes the same ids and nothing is sent twice.
- `tests/test_recovery.py` sends a real `SIGKILL` at both dangerous instants and asserts exactly one fill.

**A kill switch that cannot be argued with**

- One setting defines the three levels.
- A flatten latches, and clearing it resets the peak in the same recorded step, so the system cannot restart into the same breach.

**Two switches before real money**

- A live order needs `--venue alpaca` and `ALPACA_PAPER=false`.
- A single typo cannot switch to real money.

**A dashboard that cannot write**

- Both databases are opened read-only, there is no `POST` route, and the systemd unit has no writable path and no network beyond localhost.

**A schedule that reads UTC, not the wall clock**

- The US close is not a local time, and a laptop is asleep at midnight.
- One job checks every fifteen minutes and decides in code what is due, so the same rules hold on launchd, systemd and Task Scheduler, and each night keeps its own id however late it runs.

**Data quality before strategy**

- A momentum ranker selects for corrupt bars.
- Bad prints, stub histories and recycled tickers are masked before anything is ranked.

**Research that tries to prove itself wrong**

- Walk-forward with purging and an embargo sized to the holding period
- Deflated Sharpe ratio, with trials counted off disk
- Permutation tests
- A tax gate for Swiss residents

**A model that can suggest and cannot trade**

- Claude proposes; plain arithmetic on prices throws out what does not hold up; a person picks.
- The AI package cannot import the pick list, the journal or a broker, the trading cycle never loads it, and both are tests, not intentions.
- A choice the model makes outside the measured table is discarded.

## Repository

```
src/quantx/
├── cli.py        the quantx command
├── tools/        one module per command: recommend, picks, status, flatten, schedule
├── ai/           what Claude is asked, and the checks around its answers
├── picks.py      the list of stocks a person chose: the one human input to the order path
├── data/         providers, quality masks, Parquet bar store, daily refresh
├── strategies/   indicators, the trend systems and the picks strategy, as pure functions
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

No test calls Claude, a broker or the data provider. Claude is replaced by a stand-in that returns what the test tells it to, so what is tested is everything around the model: what QuantX measures, what it throws out, and what it refuses to let an answer become.

Strategies and risk code are type-checked in strict mode. CI runs all of these on every push, runs the tests again on macOS and Windows, and then installs the freshly built wheel with the install scripts on a clean machine of each kind. Pushing a version tag publishes the release and the container image, and repeats the installation with the public one-line command.

## Licence

Apache 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

Designed and developed by [PERINGER](https://peringer.ch).
