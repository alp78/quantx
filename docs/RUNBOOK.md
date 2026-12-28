# Runbook

What to do when something is wrong. Written to be followed at 3am by someone who
is tired and does not remember how any of this works.

**The order of these sections is the order to do them in.** Do not skip to
diagnosis. Stop the bleeding, then find out why.

Every command is run from your QuantX folder, `~/quantx` unless you chose
another. Where the nightly run is involved there are two forms, because there
are two ways to schedule it: **scheduled** means `quantx schedule install`, the
way the README sets it up, and **units** means the systemd units from `deploy/`.
In a checkout, `quantx` is `.venv/bin/quantx`.

---

## 0. The one thing to remember

> **The venue is the truth. This process is a cache.**

Every recovery procedure below is a way of asking the venue what is real and
making local state agree. When the two disagree, the venue wins — it has the
money.

---

## 1. Stop the bleeding

### Something is wrong and I do not know what

```bash
cd ~/quantx
quantx flatten --dry-run    # look first
quantx flatten --confirm    # then close everything
```

`quantx flatten` asks the **venue** what is open and closes it. It does not consult
the strategy or the journal's opinion of what should be held, so it still works
when those are the thing that is broken.

Exit code `0` means flat. **Non-zero means something is still open** — the
symbols are named in the output, and they must be closed by hand at the venue's
own web interface.

### Stop it trading again

```bash
# scheduled
quantx schedule remove                  # stops future cycles
quantx schedule status                  # confirm: "not registered"

# units
systemctl --user stop quantx.timer      # stops future cycles
systemctl --user status quantx.timer    # confirm it is dead
```

With the units, stopping the *timer* is what matters. Stopping only the service
lets the timer start it again at the next tick.

Start it again with `quantx schedule install --venue alpaca`, or
`systemctl --user start quantx.timer`.

---

## 2. Find out what happened

```bash
quantx status --venue alpaca
```

**Pass the venue the journal was actually written against.** `quantx status`
reconciles, and reconciliation *writes* — its method is to ask the broker "do
you have this order?" and treat "no" as proof the order never landed. Asked of
the wrong broker every answer is no. Run against the paper broker with live
Alpaca orders in the journal, it rewrote all ten from `submitted` to `intent`;
thirty-six hours later they would have been marked stale and placed a second
time, on top of positions the venue already held.

Every order now records its venue and reconciliation refuses the mismatch, so
this is a loud `REFUSED —` line rather than silent corruption. The default is
still `paper`, because that is the right default for a rehearsal.

Or open the dashboard at <http://127.0.0.1:8000> — same journal, same facts,
laid out for reading. It is **read-only and cannot place an order**, so nothing
on it can make a situation worse; if the two ever disagree, `quantx status` and the
journal are the truth and the dashboard has a bug.

| Page | Answers |
|---|---|
| `/` | Does anything need attention right now |
| `/book` | **How close each stop is**, position sizes, invested against cash |
| `/metrics` | Equity, drawdown, and every cycle that has run |
| `/trades` | Closed round trips, their return distribution, MFE and MAE |
| `/execution` | What each fill cost against the price the decision assumed |
| `/funnel` | Why candidates did not become entries |
| `/positions`, `/cycles`, `/runs` | Raw journal state, per-cycle orders, research runs |

There is also a richer SPA at <http://127.0.0.1:8000/app> — same data, same
read-only API, with candlestick charts. Its **`/app/inspect`** page is the one
worth knowing about: it draws the SMA200 the symbol had to clear, the ATR band
its stop was sized from, the live stop level, and every fill this account made
against it, on one chart. When you want to know *why* a position exists or what
has to happen for it to be sold, that is the page.

The SPA needs `npm run build` in `frontend/` once; without it the server-rendered
pages above are the whole dashboard and nothing breaks.

**Every table sorts** — click a column heading, or tab to it and press Enter.
Money, percentages, basis points and holding periods sort as numbers rather
than as text, so `100%` does not land before `9%`. Blank cells sink to the
bottom in both directions: a missing value is absent, not smallest, and a
descending sort must not open with a screen of dashes.

`/book` is the page to open first on an ordinary day. It is the only one that
says what might happen *tomorrow* — everything else is history.

`GET /health` is the same information as JSON, answering 503 when anything
needs attention. `/api/summary`, `/api/equity`, `/api/positions`, `/api/trades`,
`/api/exit-reasons` and `/api/cycles` serve the same views to anything that is
not a browser — a phone widget, a spreadsheet, a notebook. All read-only, all
localhost.

**Every closed trade says how it ended.** `stop` is the system working as
designed; `delisted` means the position was closed because the symbol stopped
trading, at whatever the last mark happened to be. Without the distinction a
round trip is a bare P&L number and those two are indistinguishable, which
matters because they call for opposite responses — one is nothing, the other
says the liquidity filter is letting names through it should be dropping. A
trade this process did not close, such as a manual sale or a `quantx flatten` run,
reads `unrecorded`. The distribution on `/trades` is the thing to look at, not
any single row.

**`/execution` is the page with a number nobody else reports.** The gap between
the price a decision assumed and the price it actually paid is deducted from
every trade before the strategy sees a cent, and it is not a parameter you can
tune. Measured on the first live submission it was 2.5% — larger than anything
in the system. If `mean bps` climbs, the cause is upstream: stale bars, a late
cycle, or a market that gaps.

Read it in this order:

| Line | Means |
|---|---|
| `DRIFT <symbol>: journal X, venue Y` | Something moved the account that this process did not do. **Investigate before trading again.** |
| `STALE <id>` | An order sat unsent for more than 36 hours. The signal is old; decide by hand whether it still applies. |
| `orders awaiting resolution` | Non-empty after a clean run is abnormal. |
| `cycles that never finished` | The process died mid-cycle. Normally harmless — see §3. |

Logs:

```bash
tail -n 200 logs/schedule.log                            # scheduled
journalctl --user -u quantx.service -n 200 --no-pager    # units
```

`quantx schedule status` lists the last nights with the exit code of each
refresh and each cycle.

Every decision is logged, **including the ones that did not fire**. If you are
asking "why didn't it buy?", search for `decision skipped`.

---

## 3. The process died mid-cycle

**This is designed for and needs no intervention.** The next night's cycle
reconciles before it does anything else. To run one sooner, by hand:

```bash
quantx status --venue alpaca                        # confirm state first

# scheduled, or no schedule at all
quantx schedule status                              # which night died, e.g. 2026-12-28
quantx cycle --venue alpaca --strategy 4 --cycle-id 20261228

# units
systemctl --user start quantx.service
```

**Give the cycle the id of the night that died**: its date, without dashes.
Replaying an id is the recovery path and sends nothing twice. Without
`--cycle-id` the cycle takes today's date in UTC, and after midnight UTC that
is the id the coming evening's run will use — the evening run would then treat
its own orders for the same symbols as already sent.

The schedule itself never retries a cycle: a second attempt on the same night
is a decision for a person who has looked at the state, which is this section.

Reconciliation runs before anything else and resolves every unfinished order by
asking the venue:

* venue **has** the order → the journal adopts it. Nothing is re-sent.
* venue **does not** have it → it is placed normally, once.

The `client_order_id` is derived from the decision, not generated at submission,
so a replayed cycle computes the same id and both the journal and the venue
reject the duplicate. This is covered by `tests/test_recovery.py`, which kills a
real process with `SIGKILL` at both dangerous instants.

**Do not** delete the journal to "start clean". It is the only record of what
was sent. Deleting it converts a recoverable situation into an unrecoverable
one.

---

## 4. Specific failures

### Position drift

The venue holds something the journal cannot explain. Causes, in order of
likelihood: a manual trade, a venue-side liquidation, a fill that arrived after
the last `collect_fills`, or a genuine bug.

**Do not** trade to close the gap automatically. Establish the cause first —
`quantx status` names the symbol and both quantities, and the venue's own trade
history is authoritative for the "when".

Once you know what caused it and have decided the position is not this
process's to manage, record it as the baseline:

```bash
quantx status --accept-drift
```

That stores the *residual* — the venue's position minus what the journal
already explains — so accepting drift never double-counts orders the system
placed itself, and a genuinely new unexplained position is still caught
afterwards. It is deliberately a separate, explicit command: adopting a
baseline turns "something moved the account" into "this is expected", which is
the one conclusion that must never be reached automatically.

### An order shows OVERFILL in the log

The venue filled more than was ordered — a duplicate that got through, or a
venue-side error. **This needs a human and does not resolve itself.** Check the
venue's trade history against `state/orders.sqlite` before the next cycle; the
extra quantity is a real position the system does not think it has.

### An order is stuck in `UNKNOWN`

The submission neither succeeded nor was rejected — a timeout or a dropped
connection. The venue may or may not have it. Reconciliation asks on the next
cycle and resolves it. If it is still `UNKNOWN` after a cycle, the venue is
unreachable; treat that as an outage (§5).

### The kill switch has tripped

`quantx status` prints the state. `FLATTEN` means the cycle closes everything and
**cancels every resting order** — that is the design, not a fault. Cancelling
matters as much as selling: this system submits after the close, so for most of
the day the whole book is unfilled orders and nothing else. Selling positions
while leaving those to fill would re-open the book at the next open.

Do not restart it with wider thresholds to "let it recover". The threshold was
set when you were calm.

Drawdown is measured against the **peak equity recorded in the journal**, not
against the session's starting equity, so it survives restarts. That is what
makes the switch able to fire at all — see §6 on why `state/` must not be
deleted. If the journal is ever rebuilt, the peak resets to current equity and
the switch is blind until a new peak is set; seed it deliberately with
`--peak-equity` rather than letting it start from a drawdown.

### Trading again after a flatten

A flatten **latches**. Every later cycle reports `HALTED`, trades nothing, and
exits non-zero until you clear it:

```bash
quantx rearm                        # what happened
quantx rearm --clear "what you concluded"
```

The latch exists because without it the switch is a one-way door. Flattening
turns the book into cash at roughly `1 - flatten_at` of peak; cash does not
recover and the peak does not fall, so the drawdown is frozen above the
threshold and every later cycle flattens an empty book, places nothing, and
exits `0` — stopped permanently, and reporting success while doing it.

**Clearing resets the drawdown peak to current equity**, and that is the
substantive part: leave the old peak and the switch re-trips on the next cycle.
So "clear the halt" and "accept this equity as the new baseline" are one
decision, taken once, with a note that is stored. Before clearing, answer *why*
the drawdown happened — a normal losing streak is a different decision from a
broken feed or a sizing bug.

### Data looks wrong

Bars are re-downloadable; the journal is not. Safe to do:

```bash
mv data/parquet/eodhd data/parquet/eodhd.suspect
quantx universe
```

Never do this to `state/`.

### The bars are stale / "refusing to trade on stale data"

```bash
quantx bars --dry-run   # which sessions are missing
quantx bars             # fetch them
quantx schedule status                                # scheduled: why last night's refresh failed
systemctl --user status quantx-ingest.service         # units: the same
```

The store is refreshed at 23:00 UTC on weekdays, 45 minutes before the cycle,
by the scheduled job or by `quantx-ingest.timer`. Three API calls a session,
plus one per symbol that had a split or dividend.

**Both times are in UTC and the US close is not.** New York closes at 20:00
UTC on EDT and 21:00 UTC on EST, so a fixed UTC time sits a different distance
after the close through the year — 23:00 leaves three hours in summer and two
in winter. The earlier 21:40 left only forty minutes in winter, likely too
little for the vendor to publish, and the resulting failure would have been
silent: the store keeps yesterday's bar and the cycle trades a day-old signal,
which a four-day staleness window happily accepts.

That is now caught rather than merely scheduled around — `check_freshness`
asks the venue for its most recent *closed session* and refuses any bar older
than it. A holiday is still fine; a bar behind the market is not.

That last part is not an optimisation. `adjusted_close` is derived backwards
from the latest price, so a split rewrites *every historical bar at the vendor*
while the copy on disk keeps the old basis. Appending one post-split bar to
pre-split history puts a 2:1 split into the series as a 50% overnight fall — a
crash that never happened, which a trend system stops out on without anything
looking wrong. The refresh watches the vendor's daily splits and dividends feed
and refetches those symbols' whole history. On the first live run that was 11
symbols, including CAG, CFG and STZ.

A store more than ten days behind is a **restore, not a refresh** — the refresh
caps its catch-up rather than walking back forever, and `quantx universe`
fetches deep history far more efficiently.

---

## 4b. Going live on Alpaca

The venue is chosen per run and paper is the default. **Two independent
switches must agree before a real order can leave this machine:**

```bash
quantx cycle --venue alpaca --strategy 4   # paper
```

That is still paper. Live also requires `ALPACA_PAPER=false` in `.env`. One
typo is not enough to send a real order, which is the point.

Credentials live in `.env` (gitignored) as `ALPACA_API_KEY` and
`ALPACA_SECRET_KEY`, and are held as `SecretStr` so they cannot be logged by
accident. Before enabling live keys, at the venue: **withdrawals off,
IP-allowlisted, separate keys per environment.**

**No stop order is ever sent.** Alpaca will not hold a bracket or OCO stop on a
fractional position, so stops are evaluated by this process at the close and
executed at the next open — `--stop-policy evaluated`, which is also the
better-performing policy. It follows that **if this process does not run, your
stops do not exist.** A missed cycle is not neutral; check the timer.

> **Not yet rehearsed against the real venue.** The adapter is tested against a
> fake and has never seen Alpaca. Before real money: run it on paper for a full
> cycle, confirm fills reconcile, and add a line to the rehearsal log in §7.

---

## 5. Outage

If the venue is unreachable, the correct behaviour is to **do nothing**. Missing
a day of a system that holds for months costs almost nothing; trading on stale
prices or resubmitting into an unknown state costs a lot.

```bash
quantx schedule remove                  # scheduled
systemctl --user stop quantx.timer      # units
```

Put the schedule back when the venue is confirmed healthy. Reconciliation on the
next cycle handles whatever accumulated.

---

## 6. Backups

`state/orders.sqlite` is the only irreplaceable file. `data/` can be
re-downloaded and the code is in git.

```bash
sqlite3 state/orders.sqlite ".backup 'state/orders.backup.sqlite'"
```

Use `.backup`, not `cp` — copying a SQLite file while it is being written can
capture a torn page. This is safe to run while the system is live.

`state/metrics.sqlite` sits beside it and is **not** in the same category. It is
observability — the equity curve, execution cost, closed trades — and it is
deliberately a separate database so that nothing reporting-related can share a
transaction with the order journal. Losing it costs history, not money, and the
trade table can be re-derived from the journal's fills. Back it up if you want
the charts; do not let it complicate backing up the journal.

The same separation is why every metrics write is wrapped and swallowed. A
failure logs `metrics: ... failed — trading is unaffected` and the cycle
continues. If you ever want it off entirely, `--no-metrics`.

New columns are added to `state/metrics.sqlite` on the next cycle, by
`_MIGRATIONS` in `quantx/ops/metrics.py`. Migrations there are **additive only**
— `position_metrics` is a daily sample that cannot be recovered once lost, so
nothing that could drop a row belongs in a constructor. The dashboard opens the
file `mode=ro` and therefore cannot migrate it; started against a database
older than itself it degrades to "unknown" rather than failing.

---

## 6b. The weekly read

```bash
quantx postmortem            # last 7 days
quantx postmortem --days 30
quantx postmortem --narrate  # + prose, if a key is set
```

Read-only, safe while a cycle is in flight, and **exits non-zero when something
needs attention** so a timer can run it and be noticed without anyone reading
the output.

The findings are threshold comparisons written in Python — see
`quantx/ops/postmortem.py` for each one and where its bound comes from. The ones
worth knowing:

| Finding | Fires when | Why it is set there |
|---|---|---|
| `execution` | median shortfall over 5 bps | The stored backtests subtract exactly that from every trade. Twice it and their returns are not optimistic, they are wrong |
| `cycles` | fewer cycles than sessions | A missed cycle does not raise. Stops are not ratcheted and exits are not taken |
| `sizing` | a cycle took nothing and everything died below one lot | Misconfiguration wearing the costume of a quiet market |
| `stops` | a position within 3% of its stop | Not an action — the stop is the plan — but it is where the next exits come from |
| `exits` | over a fifth of trades ended in a delisting | A universe problem wearing a trading loss as a costume |

Counting is against **the days the database can speak for**, not the days asked
for. The first version of this report accused the system of missing twenty
cycles when the table had existed for two days, and a report whose first finding
is wrong is a report that teaches you to skim it.

`--narrate` adds a written review from Claude over those same findings. It is
optional in every sense that matters: `anthropic` is not in `requirements.lock`,
the model never touches the database, it is never asked what a finding *is*, and
the computed brief above it is the authoritative report. **No model sits in the
order path** — `quantx.run_cycle` does not import `quantx.ops.postmortem` and must
not start.

---

## 7. Rehearsal log

The plan requires this runbook to be **rehearsed**, not merely written.

Rehearse against a scratch directory, never live state:

```bash
quantx status  --state-dir /tmp/rehearse
quantx flatten --state-dir /tmp/rehearse --dry-run
```

| Date | Rehearsed | Result |
|---|---|---|
| 2026-07-30 | §1 flatten, dry-run then confirm, 3-position book | **Passed.** All three closed; venue showed 6 fills (3 open + 3 close); second `--confirm` reported "nothing open" rather than double-selling |
| 2026-07-30 | §3 kill mid-cycle and recover | **Passed.** Automated as `tests/test_recovery.py` — real `SIGKILL` at both dangerous instants, exactly one fill after recovery |
| 2026-07-30 | §2 status against an account holding positions the journal never saw | **Passed.** All three reported as drift, exit code 1, positions untouched |
| 2026-07-30 | §2 status after flattening that account | **Passed, with the limitation above** — drift inverted to `journal -10, venue none` and persists |

Two defects were found by rehearsing rather than by writing:

1. The scripts read the default state directory and ignored the environment,
   so a rehearsal would have operated on live state. `--state-dir` was added.
2. Drift, once created, is permanent (see §4).

**Not yet rehearsed** (needs a live venue, so deferred until one exists):

- §5 outage handling against a venue that is genuinely unreachable
- §4 an order that genuinely stays `UNKNOWN` across cycles
- §1 flatten against a venue that rejects a close order
