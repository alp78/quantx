# Deployment

A systemd **timer**, not a daemon. The process starts, runs one cycle, and
exits. That is deliberate:

* A crash is indistinguishable from a normal exit, so recovery needs no special
  path — the next tick reconciles and continues.
* There is no long-lived state in memory to go stale or leak.
* "Have you tried turning it off and on again" is already the design.

Everything durable lives in `state/`, and the whole recovery story is in
[`../docs/RUNBOOK.md`](../docs/RUNBOOK.md).

## Install (user units, no root)

```bash
mkdir -p ~/.config/systemd/user
cp deploy/quant-ingest.service deploy/quant-ingest.timer \
   deploy/quant.service deploy/quant.timer ~/.config/systemd/user/
systemctl --user daemon-reload

systemctl --user enable --now quant-ingest.timer   # refresh bars
systemctl --user enable --now quant.timer          # trade

# Survive logout — otherwise user units stop when the session ends, which on a
# VPS means the timer silently stops the first time you disconnect.
sudo loginctl enable-linger "$USER"
```

**Enable the ingest timer before the trading timer, and consider running with
only the first one for a while.** Refreshing bars touches no money; a mistake
there costs a re-run. The trading timer places orders unattended, and it is
worth having watched a few cycles by hand before nobody is watching.

## Two timers, and why they are not chained

`quant-ingest.timer` refreshes the bar store at 23:00 UTC. `quant.timer` runs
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
systemctl --user status quant.service        # last cycle
systemctl --user status quant-ingest.service # last refresh
journalctl --user -u quant.service -n 100 --no-pager
```

## Stop it trading

```bash
systemctl --user stop quant.timer
```

Stop the **timer**. Stopping only the service lets the timer restart it at the
next tick.

## The dashboard

```bash
cp deploy/quant-web.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now quant-web.service
```

Then <http://127.0.0.1:8000> for the server-rendered pages, or
<http://127.0.0.1:8000/app> for the SvelteKit dashboard once
`cd frontend && npm install && npm run build` has been run once.

The SPA is static files served by this same unit — no Node process in
production. That is deliberate: the box's job is the trading cycle, and a
second runtime that must be alive for the dashboard to work is a second thing
that can be down. If `frontend/build/` is absent the server-rendered pages
still serve the whole dashboard.

It is a separate unit from `quant.service` on purpose. The dashboard is a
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

`scripts/postmortem.py` is not a unit and deliberately not on a timer by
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
