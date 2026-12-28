# Deployment on a server

**On your own computer you do not need this page.** `quantx schedule install`
registers the nightly run with launchd, systemd or Task Scheduler in one
command, and the [README](../README.md#every-night-from-now-on) explains it.

This page is the other way, for a Linux server that does nothing else:
hand-written systemd units, one per role, each confined to the folders it
needs. Use one way or the other, never both — two schedules would trade the
same account.

A systemd **timer**, not a daemon. The process starts, runs one cycle, and
exits. That is deliberate:

* A crash is indistinguishable from a normal exit, so recovery needs no special
  path — the next tick reconciles and continues.
* There is no long-lived state in memory to go stale or leak.
* "Have you tried turning it off and on again" is already the design.

Everything durable lives in `state/`, and the whole recovery story is in
[`../docs/RUNBOOK.md`](../docs/RUNBOOK.md).

## Install (user units, no root)

The units find the system at `~/quantx` (`%h/quantx` in the unit files): the
checkout, its environment in `.venv`, and beside them `.env`, `data/` and
`state/`. Set it up there, or change the paths in each unit before copying it:

```bash
git clone https://github.com/alp78/quantx.git ~/quantx && cd ~/quantx
uv venv --python 3.13 .venv
# The lockfile, not the package's own ranges: a box installs the exact set the
# test suite ran against, and never resolves anything on its own.
uv pip install --python .venv/bin/python -r requirements.lock -e .
.venv/bin/quantx init          # writes .env, creates data/ and state/
```

```bash
mkdir -p ~/.config/systemd/user
cp deploy/quantx-ingest.service deploy/quantx-ingest.timer \
   deploy/quantx.service deploy/quantx.timer ~/.config/systemd/user/
systemctl --user daemon-reload

systemctl --user enable --now quantx-ingest.timer   # refresh bars
systemctl --user enable --now quantx.timer          # trade

# Survive logout — otherwise user units stop when the session ends, which on a
# VPS means the timer silently stops the first time you disconnect.
sudo loginctl enable-linger "$USER"
```

**Enable the ingest timer before the trading timer, and consider running with
only the first one for a while.** Refreshing bars touches no money; a mistake
there costs a re-run. The trading timer places orders unattended, and it is
worth having watched a few cycles by hand before nobody is watching.

## With Docker instead

[`compose.yaml`](../compose.yaml) runs the same three roles from the published
image, against the folder it is started in:

```bash
cd ~/quantx                          # the folder with .env, data/ and state/
docker compose up -d web             # dashboard on 127.0.0.1:8000
docker compose run --rm bars         # refresh the bar store
docker compose run --rm cycle        # one trading cycle
```

There is no scheduler in the compose file, for the reason the units are timers
and not daemons: the cycle is a one-shot, and something outside it decides when.
Schedule the two `run` lines with cron or a systemd timer, bars forty-five
minutes before the cycle.

## Two timers, and why they are not chained

`quantx-ingest.timer` refreshes the bar store at 23:00 UTC. `quantx.timer` runs
the cycle at 23:45. The gap is the point: the cycle decides on the last stored
bar, so a refresh that has not finished means the cycle either trades
yesterday's signal or refuses to trade at all.

They are deliberately **not** joined with `Before=`/`Requires=`. A failed
refresh must not cancel the cycle — the cycle still has to reconcile, collect
fills and manage stops on positions that are already open, and it refuses by
itself to *decide* on stale bars (`MAX_BAR_AGE`, four days). Chaining them
would turn "the vendor was down" into "nothing managed the open positions".

Without the ingest timer the store simply stops being updated, and the failure
is quiet: the cycle refuses to trade, correctly, in a log nobody reads, while
the account does nothing for a week and everything looks fine.

## Check

```bash
systemctl --user list-timers --all           # when each next fires
systemctl --user status quantx.service        # last cycle
systemctl --user status quantx-ingest.service # last refresh
journalctl --user -u quantx.service -n 100 --no-pager
```

## Stop it trading

```bash
systemctl --user stop quantx.timer
```

Stop the **timer**. Stopping only the service lets the timer restart it at the
next tick.

## The dashboard

```bash
cp deploy/quantx-web.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now quantx-web.service
```

Then <http://127.0.0.1:8000> for the server-rendered pages, or
<http://127.0.0.1:8000/app> for the SvelteKit dashboard once
`cd frontend && npm install && npm run build` has been run once.

The SPA is static files served by this same unit — no Node process in
production. That is deliberate: the box's job is the trading cycle, and a
second runtime that must be alive for the dashboard to work is a second thing
that can be down. If `frontend/build/` is absent the server-rendered pages
still serve the whole dashboard.

It is a separate unit from `quantx.service` on purpose. The dashboard is a
long-running reader; the cycle is a one-shot writer. Stopping, restarting or
crashing the dashboard has no effect on trading, and it has no `ReadWritePaths`
at all — it opens both databases `mode=ro`, and the sandbox enforces the same
thing independently of the code.

That read-only property is also why the front page polls `/api/summary` instead
of the page being pushed to. There is no websocket and no write path, so the
worst a stuck browser tab can do is issue a GET every thirty seconds. If the
poll fails the page says so rather than leaving the last good numbers on screen
— a dead dashboard that still looks healthy is the failure worth designing
against.

`IPAddressDeny=any` with `IPAddressAllow=localhost` means the unit cannot reach
the network even if something in it tried. **Do not** change `--host` to expose
it: the page has no authentication because it does not need any while it is
unreachable, and it shows your positions and equity. For access from a phone,
use Tailscale — a private network — rather than a login form, which would only
add a credential to steal.

`GET /health` returns JSON and answers 503 when anything needs attention, so an
uptime monitor can watch the status code without parsing the body.

## The weekly read

`quantx postmortem` is not a unit and deliberately not on a timer by
default. It exits non-zero when something needs attention, so if you do want it
scheduled, a third timer running it weekly is enough — it opens both databases
read-only and is safe to run while a cycle is in flight.

Its `--narrate` flag needs `anthropic`, which is in `requirements-dev.in` and
**not** in `requirements.lock`. That is the point: the box installs one
dependency set and runs one process, and the standing rule is that no model
goes anywhere near the order path. Narration is prose over findings that have
already been computed, on a machine where you chose to install it.

## Notes on the unit

* `OnCalendar` is set for after the US close plus a margin for the data vendor
  to publish. `RandomizedDelaySec` avoids hitting an API at exactly the same
  second as everyone else with the same idea.
* `Persistent=true` runs a missed cycle after the machine was off. This is safe
  precisely because cycles are idempotent — a replayed `cycle_id` re-derives the
  same order ids and sends nothing twice.
* `Restart=no`. A failed cycle must **not** be retried automatically at speed;
  the next scheduled tick will reconcile. Automatic fast retries against a venue
  in an unknown state is how one problem becomes several.
* `TimeoutStopSec=30` then `SIGKILL`. Being killed hard is a tested path, not an
  emergency (`tests/test_recovery.py`).
* `Restart=on-failure` **on the ingest unit only**, and the contrast is
  deliberate: fetching bars is idempotent and touches no money, so a transient
  vendor error should just be tried again. A trading cycle must not be.
* Neither unit lists `logs/` in `ReadWritePaths`. Nothing writes files there —
  output goes to the journal — and because `logs/` is gitignored it does not
  exist on a fresh clone, so naming it made systemd fail the mount namespace
  with `226/NAMESPACE` before the process even started. That error reads like a
  permissions problem and is really a missing `mkdir`.

## A checkout from before the project was called QuantX

This section concerns only a machine set up before the first public release,
when the project was called `quant`. Nobody who installed QuantX from this
repository needs it. Such a machine has the
checkout at `~/quant`, an environment in `.quant`, units named `quant*` and a
package imported as `quant`. None of that stops working on its own — installed
units are copies — but the two must not run side by side: both would trade the
same account from the same journal.

**Do it between cycles, with the timers stopped, and take the backup first.**

```bash
# 1. Stop the old system and confirm nothing is mid-cycle.
systemctl --user disable --now quant.timer quant-ingest.timer quant-web.service
systemctl --user status quant.service          # must not be running

# 2. Back up the one irreplaceable file.
sqlite3 ~/quant/state/orders.sqlite ".backup '$HOME/orders.before-rename.sqlite'"

# 3. Move the folder. state/, data/ and .env move with it, untouched.
mv ~/quant ~/quantx && cd ~/quantx

# 4. Point it at the new repository and take the new code.
git remote set-url origin https://github.com/alp78/quantx.git
git fetch origin && git checkout main && git reset --hard origin/main

# 5. A fresh environment under the new name. The old one has the old path
#    written into every script in it, so it is replaced rather than moved.
rm -rf .quant
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.lock -e .

# 6. Look before trading. Nothing here sends an order.
.venv/bin/quantx init --check
.venv/bin/quantx status --venue alpaca
.venv/bin/quantx cycle --venue alpaca --strategy 4 --dry-run

# 7. Swap the units, then start the timers again.
rm ~/.config/systemd/user/quant.service ~/.config/systemd/user/quant.timer \
   ~/.config/systemd/user/quant-ingest.service ~/.config/systemd/user/quant-ingest.timer \
   ~/.config/systemd/user/quant-web.service
cp deploy/quantx*.service deploy/quantx*.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now quantx-ingest.timer quantx.timer quantx-web.service
```

Step 4 uses `reset --hard` because the public repository's history was rewritten
before publication: the old `main` and the new one share no commits, so a pull
cannot fast-forward. `state/`, `data/` and `.env` are ignored by git and are not
touched by it.

The journal needs no migration. Order ids are derived from the cycle, the system
name, the symbol and the side, none of which changed, so a cycle replayed after
the move computes the ids it would have computed before it.
