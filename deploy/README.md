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
cp deploy/quant.service deploy/quant.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now quant.timer

# Survive logout — otherwise user units stop when the session ends, which on a
# VPS means the timer silently stops the first time you disconnect.
sudo loginctl enable-linger "$USER"
```

## Check

```bash
systemctl --user list-timers quant.timer     # when it next fires
systemctl --user status quant.service        # last run
journalctl --user -u quant.service -n 100 --no-pager
```

## Stop it trading

```bash
systemctl --user stop quant.timer
```

Stop the **timer**. Stopping only the service lets the timer restart it at the
next tick.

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
