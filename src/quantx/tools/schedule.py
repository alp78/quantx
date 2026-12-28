"""Run the nightly work on a schedule, on whatever computer this is.

    quantx schedule install --venue alpaca   # hand the job to the operating system
    quantx schedule status                   # is it registered, and what ran last
    quantx schedule remove                   # take it back out
    quantx schedule tick --dry-run           # what would run right now

One job is registered with the system's own scheduler — launchd on macOS, a
systemd user timer on Linux, Task Scheduler on Windows — and all it does is run
``quantx schedule tick`` every fifteen minutes. **The schedule itself lives
here, in the tick**, and that is the point of the design:

* **The US close is not a local time.** Bars are due from 23:00 UTC and the
  cycle from 23:45 UTC on weekdays. launchd and Task Scheduler only know the
  computer's own clock, so a fixed local time drifts by an hour twice a year
  and, east of Greenwich, lands on the wrong weekday. The tick reads UTC.
* **A laptop is asleep at midnight.** A night that was missed is caught up when
  the computer next wakes, as long as that is before noon UTC on the next
  trading day — comfortably ahead of the US open, so a late cycle still places
  its orders for the open and never in the middle of a session. After that the
  night is skipped, and tonight's comes round as usual.
* **One description of the schedule, tested once**, instead of three dialects
  of scheduler configuration that can each be wrong in their own way.

The rules the systemd units in ``deploy/`` encode are kept exactly:

* The bar refresh is retried, up to four attempts a night. It touches no money
  and fetching the same session twice writes the same bars.
* **The cycle is attempted once a night and never retried.** A fast retry
  against a venue in an unknown state turns one problem into several; the next
  night reconciles from whatever is really there.
* The cycle does not wait for a refresh that keeps failing. It still has to
  reconcile, collect fills and manage stops, and it refuses on its own to
  decide on stale bars.

Each night's cycle is given that night's date as its id. Left to itself the
cycle would take the date it happens to start on, and a night caught up the
next morning would then share an id with the following evening's run — which
the journal would, correctly, treat as a replay and send nothing for.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import shutil
import subprocess
import sys
import time as clock_time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

__all__ = [
    "BARS_AT",
    "BARS_ATTEMPTS",
    "CATCH_UP_UNTIL",
    "CYCLE_AT",
    "EVERY_MINUTES",
    "Config",
    "State",
    "deadline",
    "launchd_plist",
    "main",
    "night",
    "systemd_units",
    "tick",
    "windows_task",
]

#: When the vendor has reliably published the session. New York closes at 20:00
#: UTC in summer and 21:00 UTC in winter, so this is two hours after the close
#: in the worst case — see ``deploy/quantx-ingest.timer`` for the night that
#: taught the margin.
BARS_AT = time(23, 0)
#: Forty-five minutes later: the refresh (75 s observed) plus its retries.
CYCLE_AT = time(23, 45)
#: A missed night may be caught up until this hour, UTC, on the next trading
#: day. The earliest US open of the year is 13:30 UTC.
CATCH_UP_UNTIL = time(12, 0)
BARS_ATTEMPTS = 4
EVERY_MINUTES = 15

#: How long each job may run before the tick kills it. Being killed hard is a
#: tested recovery path; holding the lock for ever is a system that has
#: silently stopped.
_TIMEOUT = {"bars": 1800, "cycle": 3600}
_KEEP_NIGHTS = 30
_LOG_LIMIT = 5_000_000

LABEL = "ch.peringer.quantx"
SYSTEMD_UNIT = "quantx-schedule"
WINDOWS_TASK = "QuantX"

Runner = Callable[[str, Sequence[str]], int]


# -- when ----------------------------------------------------------------------


def deadline(night_of: date) -> datetime:
    """The last moment a night's work may still start."""
    following = night_of + timedelta(days=1)
    while following.weekday() >= 5:
        following += timedelta(days=1)
    return datetime.combine(following, CATCH_UP_UNTIL, tzinfo=UTC)


def night(now: datetime) -> date | None:
    """The weekday night whose work may be done at ``now``, if there is one.

    The most recent night that has begun, as long as its catch-up window is
    still open. An older night is never reached for: once a window has closed
    the bars it would have decided on are a session out of date.
    """
    today = now.astimezone(UTC).date()
    for back in range(4):  # from a Monday morning, Friday is three days back
        candidate = today - timedelta(days=back)
        if candidate.weekday() >= 5:
            continue
        if now < datetime.combine(candidate, BARS_AT, tzinfo=UTC):
            continue
        return candidate if now < deadline(candidate) else None
    return None


# -- what has been done --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Config:
    """What the nightly cycle trades, fixed when the schedule is installed."""

    venue: str = "paper"
    strategy: str = "4"
    stop_policy: str = "evaluated"

    @property
    def trades(self) -> str:
        return "your picks" if self.strategy == "picks" else f"system {self.strategy}"

    def cycle_arguments(self, night_of: date) -> list[str]:
        return [
            "cycle",
            "--venue",
            self.venue,
            "--strategy",
            self.strategy,
            "--stop-policy",
            self.stop_policy,
            "--cycle-id",
            f"{night_of:%Y%m%d}",
        ]


class State:
    """``state/schedule.json``: the configuration, and what each night has seen.

    Beside the order journal because it is the same kind of thing: a record of
    what this system has already done, which the next run must not have to
    guess. Written whole and swapped into place, so a crash leaves the previous
    version rather than half of a new one.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, Any] = {"nights": {}}
        if path.is_file():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise SystemExit(
                    f"{path} is not readable ({exc}). Run `quantx schedule install` "
                    "again to write a fresh one; the order journal is a separate file."
                ) from exc
            self.data.setdefault("nights", {})

    @property
    def config(self) -> Config | None:
        raw = self.data.get("config")
        return Config(**raw) if raw else None

    @config.setter
    def config(self, value: Config) -> None:
        self.data["config"] = {
            "venue": value.venue,
            "strategy": value.strategy,
            "stop_policy": value.stop_policy,
        }

    def attempts(self, night_of: date, job: str) -> list[dict[str, Any]]:
        nights: dict[str, Any] = self.data["nights"]
        record = nights.setdefault(night_of.isoformat(), {"bars": [], "cycle": []})
        return record[job]

    def save(self) -> None:
        nights: dict[str, Any] = self.data["nights"]
        for stale in sorted(nights)[:-_KEEP_NIGHTS]:
            del nights[stale]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        for attempt in range(5):
            try:
                temporary.replace(self.path)
                return
            except PermissionError:
                # Windows refuses to replace a file another process has open,
                # and `quantx schedule status` reads this one.
                if attempt == 4:
                    raise
                clock_time.sleep(0.2)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# -- the tick ------------------------------------------------------------------


def tick(
    state: State,
    run: Runner,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    dry_run: bool = False,
    say: Callable[[str], None] = print,
) -> list[str]:
    """Do whatever is due. Returns the jobs that were started.

    ``run`` takes a job name and the ``quantx`` arguments for it and returns an
    exit code; it is a parameter so the whole schedule can be tested against a
    clock and a list, with no process and no scheduler.
    """
    config = state.config
    if config is None:
        raise SystemExit(
            "no schedule is configured in this folder — run `quantx schedule install` here first"
        )
    now = clock()
    if not dry_run:
        state.data["last_tick"] = _stamp(now)
        state.save()

    night_of = night(now)
    if night_of is None:
        say("nothing due: the next night starts at 23:00 UTC on a weekday")
        return []

    work = _Tick(state, run, clock, dry_run, say)
    refreshing, settled = work.refresh(night_of)
    started = ["bars"] if refreshing else []
    if settled and work.cycle(night_of, config):
        started.append("cycle")
    return started


@dataclass(frozen=True, slots=True)
class _Tick:
    """One check: the two jobs, and the rule each has about being run again."""

    state: State
    run: Runner
    clock: Callable[[], datetime]
    dry_run: bool
    say: Callable[[str], None]

    def refresh(self, night_of: date) -> tuple[bool, bool]:
        """Whether the refresh was started now, and whether it is settled.

        Settled means it has succeeded or used up its attempts — either way the
        cycle no longer waits for it.
        """
        bars = self.state.attempts(night_of, "bars")
        if any(a.get("exit") == 0 for a in bars) or len(bars) >= BARS_ATTEMPTS:
            return False, True
        self.say(f"{night_of}: refreshing bars (attempt {len(bars) + 1} of {BARS_ATTEMPTS})")
        if self.dry_run:
            return True, False
        settled = self._attempt(bars, "bars", ["bars"]) == 0 or len(bars) >= BARS_ATTEMPTS
        if not settled:
            self.say(f"{night_of}: the refresh failed; it is tried again at the next check")
        return True, settled

    def cycle(self, night_of: date, config: Config) -> bool:
        """Start tonight's cycle if it is time and it has never been started."""
        attempts = self.state.attempts(night_of, "cycle")
        if attempts:
            self.say(f"{night_of}: the cycle has already been attempted; it is not retried")
            return False
        due = datetime.combine(night_of, CYCLE_AT, tzinfo=UTC)
        if self.clock() < due:
            self.say(f"{night_of}: bars are in; the cycle is due from {due:%H:%M} UTC")
            return False
        self.say(f"{night_of}: running the cycle on {config.venue}")
        if not self.dry_run:
            self._attempt(attempts, "cycle", config.cycle_arguments(night_of))
        return True

    def _attempt(self, attempts: list[dict[str, Any]], job: str, arguments: Sequence[str]) -> int:
        """Run one job, with the attempt on disk before the process exists.

        Recorded first because of the cycle: if the computer loses power while
        it runs, the next check must find that tonight's cycle was started and
        leave it alone, not conclude that nothing happened and send a second.
        """
        began = self.clock()
        entry: dict[str, Any] = {"started": _stamp(began), "exit": None}
        attempts.append(entry)
        self.state.save()
        code = self.run(job, arguments)
        entry["exit"] = code
        entry["seconds"] = round((self.clock() - began).total_seconds())
        self.state.save()
        return code


# -- running a job -------------------------------------------------------------


@contextmanager
def _only_one(path: Path) -> Iterator[bool]:
    """Hold an exclusive lock for the length of a tick; False if another has it.

    A lock the operating system owns, not a file whose existence means
    "locked": this one is released when the process ends for any reason, so a
    tick that is killed cannot leave the schedule locked out for ever.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        handle.seek(0)
        try:
            if sys.platform == "win32":
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def _python() -> str:
    """The interpreter that has QuantX installed — this one."""
    return sys.executable


def _subprocess_runner(home: Path, log: Path) -> Runner:
    def run(job: str, arguments: Sequence[str]) -> int:
        command = [_python(), "-m", "quantx", *arguments]
        # UTF-8 mode, so a digest with an arrow in it cannot crash a cycle on a
        # Windows machine whose console code page has never heard of one.
        env = {**os.environ, "PYTHONUTF8": "1"}
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with log.open("a", encoding="utf-8") as out:
            out.write(f"\n=== {_stamp(datetime.now(UTC))} quantx {' '.join(arguments)}\n")
            out.flush()
            try:
                done = subprocess.run(
                    command,
                    cwd=home,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    timeout=_TIMEOUT[job],
                    creationflags=flags,
                    check=False,
                )
                code = done.returncode
            except subprocess.TimeoutExpired:
                out.write(f"=== killed after {_TIMEOUT[job]} seconds\n")
                code = 124
            out.write(f"=== exit {code}\n")
        return code

    return run


def _rotate(log: Path) -> None:
    if log.is_file() and log.stat().st_size > _LOG_LIMIT:
        with suppress(OSError):
            log.replace(log.with_suffix(".log.1"))


# -- registering with the operating system -------------------------------------


def _tick_command() -> list[str]:
    python = Path(_python())
    if sys.platform == "win32":
        # The windowless interpreter: a console flashing up on the desktop
        # every fifteen minutes is how a scheduled job gets uninstalled.
        windowless = python.with_name("pythonw.exe")
        if windowless.is_file():
            python = windowless
    return [str(python), "-m", "quantx", "schedule", "tick"]


def launchd_plist(home: Path, command: Sequence[str]) -> bytes:
    """A LaunchAgent: runs while the user is logged in, and again on wake.

    No ``ProcessType``. Declaring the job ``Background`` is the documented
    courtesy for periodic work, and it throttles disk reads so hard that
    importing the trading stack took over a minute instead of four seconds —
    measured, on the first real run of this agent. A cycle that slow holds
    its place in the queue for the opening auction for no reason.
    """
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": list(command),
            "WorkingDirectory": str(home),
            "StartInterval": EVERY_MINUTES * 60,
            "RunAtLoad": True,
            "StandardOutPath": str(home / "logs" / "schedule.out"),
            "StandardErrorPath": str(home / "logs" / "schedule.out"),
        }
    )


def systemd_units(home: Path, command: Sequence[str]) -> dict[str, str]:
    """A user service and the timer that starts it. No root, no sandbox.

    The units in ``deploy/`` confine each process to the paths it needs. These
    do not, because they have to start on any distribution: user-level
    sandboxing depends on unprivileged namespaces, and where those are off a
    confined unit fails before the process exists. A server that wants the
    confinement installs the ``deploy/`` units by hand instead.
    """
    quoted = " ".join('"' + part.replace("%", "%%").replace('"', '\\"') + '"' for part in command)
    folder = str(home).replace("%", "%%")
    service = f"""[Unit]
Description=QuantX: do whatever the nightly schedule has due

[Service]
Type=oneshot
WorkingDirectory={folder}
ExecStart={quoted}
TimeoutStartSec=7200
"""
    timer = f"""[Unit]
Description=QuantX: check the nightly schedule every {EVERY_MINUTES} minutes

[Timer]
OnCalendar=*:0/{EVERY_MINUTES}
RandomizedDelaySec=60
Persistent=true
Unit={SYSTEMD_UNIT}.service

[Install]
WantedBy=timers.target
"""
    return {f"{SYSTEMD_UNIT}.service": service, f"{SYSTEMD_UNIT}.timer": timer}


def windows_task(home: Path, command: Sequence[str], user: str | None = None) -> str:
    """A Task Scheduler task, as the XML ``schtasks /Create /XML`` reads.

    XML and not ``/TR`` because only the XML can say where the task starts —
    QuantX finds its keys and its journal in the working directory — and that
    a run missed while the computer slept should happen when it wakes.
    """
    program, *arguments = command
    principal = f"\n      <UserId>{escape(user)}</UserId>" if user else ""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>QuantX: check the nightly schedule every {EVERY_MINUTES} minutes.</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <Repetition>
        <Interval>PT{EVERY_MINUTES}M</Interval>
        <Duration>P1D</Duration>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">{principal}
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT2H</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(program)}</Command>
      <Arguments>{escape(subprocess.list2cmdline(arguments))}</Arguments>
      <WorkingDirectory>{escape(str(home))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _call(*command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, check=False)


def _launch_agent() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _systemd_folder() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "systemd" / "user"


def _uid() -> int:
    return 0 if sys.platform == "win32" else os.getuid()


def _register_macos(home: Path) -> str:
    target = _launch_agent()
    target.parent.mkdir(parents=True, exist_ok=True)
    uid = _uid()
    _call("launchctl", "bootout", f"gui/{uid}/{LABEL}")
    _call("launchctl", "bootout", f"user/{uid}/{LABEL}")
    target.write_bytes(launchd_plist(home, _tick_command()))
    # The desktop session's domain first. Over SSH on a Mac nobody is logged in
    # to there is no such domain, and the per-user one takes the job instead.
    refusal = ""
    for domain in (f"gui/{uid}", f"user/{uid}"):
        loaded = _call("launchctl", "bootstrap", domain, str(target))
        if loaded.returncode == 0:
            return f"launchd ({target})"
        refusal = loaded.stderr.strip() or loaded.stdout.strip()
    raise SystemExit(f"launchctl would not load {target}:\n{refusal}")


def _register_linux(home: Path) -> str:
    if (
        shutil.which("systemctl") is None
        or _call("systemctl", "--user", "show-environment").returncode
    ):
        line = f"*/{EVERY_MINUTES} * * * * cd {home} && {' '.join(_tick_command())}"
        raise SystemExit(
            "this account has no systemd user session to hold a timer.\n"
            "Add this line with `crontab -e` instead, and `quantx schedule status` "
            "will show the checks arriving:\n\n  " + line
        )
    if _call("systemctl", "--user", "is-enabled", "quantx.timer").stdout.strip() == "enabled":
        raise SystemExit(
            "quantx.timer from deploy/ is enabled on this account. Two schedules "
            "would both trade it — disable that one first:\n\n"
            "  systemctl --user disable --now quantx.timer quantx-ingest.timer"
        )
    folder = _systemd_folder()
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in systemd_units(home, _tick_command()).items():
        (folder / name).write_text(text, encoding="utf-8")
    _call("systemctl", "--user", "daemon-reload")
    enabled = _call("systemctl", "--user", "enable", "--now", f"{SYSTEMD_UNIT}.timer")
    if enabled.returncode:
        raise SystemExit(f"systemctl would not enable the timer:\n{enabled.stderr.strip()}")
    note = ""
    user = os.environ.get("USER", "")
    if "Linger=no" in _call("loginctl", "show-user", user, "--property=Linger").stdout:
        note = (
            "\n\nThis account's timers stop when you log out. On a server, keep "
            f"them running with:\n\n  sudo loginctl enable-linger {user}"
        )
    return f"systemd ({folder / (SYSTEMD_UNIT + '.timer')}){note}"


def _register_windows(home: Path) -> str:
    user = None
    if os.environ.get("USERNAME"):
        user = "\\".join(p for p in (os.environ.get("USERDOMAIN"), os.environ["USERNAME"]) if p)
    definition = home / "state" / "schedule-task.xml"
    definition.parent.mkdir(parents=True, exist_ok=True)
    definition.write_text(windows_task(home, _tick_command(), user), encoding="utf-16")
    made = _call("schtasks", "/Create", "/TN", WINDOWS_TASK, "/XML", str(definition), "/F")
    if made.returncode:
        raise SystemExit(
            f"Task Scheduler refused the task:\n{made.stderr.strip() or made.stdout.strip()}"
        )
    return f'Task Scheduler (task "{WINDOWS_TASK}")'


def _registered() -> bool:
    if sys.platform == "darwin":
        uid = _uid()
        return any(
            _call("launchctl", "print", f"{domain}/{uid}/{LABEL}").returncode == 0
            for domain in ("gui", "user")
        )
    if sys.platform == "win32":
        return _call("schtasks", "/Query", "/TN", WINDOWS_TASK).returncode == 0
    if shutil.which("systemctl") is None:
        return False
    active = _call("systemctl", "--user", "is-active", f"{SYSTEMD_UNIT}.timer")
    return active.stdout.strip() == "active"


def _registered_folder() -> Path | None:
    """The folder the registered job runs in, read back from the scheduler."""
    found: str | None = None
    with suppress(OSError, ValueError, plistlib.InvalidFileException):
        if sys.platform == "darwin":
            found = plistlib.loads(_launch_agent().read_bytes()).get("WorkingDirectory")
        elif sys.platform == "win32":
            text = _call("schtasks", "/Query", "/TN", WINDOWS_TASK, "/XML").stdout
            if "<WorkingDirectory>" in text:
                found = text.split("<WorkingDirectory>")[1].split("</WorkingDirectory>")[0]
        else:
            unit = (_systemd_folder() / f"{SYSTEMD_UNIT}.service").read_text(encoding="utf-8")
            for line in unit.splitlines():
                if line.startswith("WorkingDirectory="):
                    found = line.partition("=")[2].replace("%%", "%")
    return Path(found) if found else None


def _unregister() -> None:
    if sys.platform == "darwin":
        uid = _uid()
        for domain in ("gui", "user"):
            _call("launchctl", "bootout", f"{domain}/{uid}/{LABEL}")
        _launch_agent().unlink(missing_ok=True)
    elif sys.platform == "win32":
        _call("schtasks", "/Delete", "/TN", WINDOWS_TASK, "/F")
    elif shutil.which("systemctl") is not None:
        _call("systemctl", "--user", "disable", "--now", f"{SYSTEMD_UNIT}.timer")
        for name in systemd_units(Path(), ()):
            (_systemd_folder() / name).unlink(missing_ok=True)
        _call("systemctl", "--user", "daemon-reload")


# -- the command ---------------------------------------------------------------


def _local(moment: time, on: date) -> str:
    return f"{datetime.combine(on, moment, tzinfo=UTC).astimezone():%H:%M}"


def _ago(stamp: str, now: datetime) -> str:
    minutes = int((now - datetime.fromisoformat(stamp)).total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 120:
        return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    return f"{minutes // 60} hours ago"


def _outcome(attempts: list[dict[str, Any]], job: str) -> str:
    if not attempts:
        return f"{job} not run"
    last = attempts[-1]
    if last.get("exit") is None:
        return f"{job} started and did not finish"
    if last["exit"] == 0:
        return f"{job} ok ({last.get('seconds', 0)} s)"
    tries = f", {len(attempts)} attempts" if len(attempts) > 1 else ""
    return f"{job} FAILED (exit {last['exit']}{tries})"


def _is_live(home: Path) -> bool:
    env = home / ".env"
    if not env.is_file():
        return False
    for raw in env.read_text(encoding="utf-8").splitlines():
        key, _, value = raw.strip().partition("=")
        if key.strip() == "ALPACA_PAPER":
            return value.split(" #", 1)[0].strip().strip("'\"").lower() == "false"
    return False


def _install(home: Path, config: Config) -> int:
    if not (home / ".env").is_file():
        print(
            f"quantx schedule: {home} is not a QuantX folder (it has no .env).\n"
            "Change to yours first — the installer made ~/quantx — or run `quantx init` here.",
            file=sys.stderr,
        )
        return 1
    state = State(home / "state" / "schedule.json")
    state.config = config
    state.save()
    (home / "logs").mkdir(exist_ok=True)

    if sys.platform == "darwin":
        where = _register_macos(home)
    elif sys.platform == "win32":
        where = _register_windows(home)
    else:
        where = _register_linux(home)

    today = datetime.now(UTC).date()
    print(f"Scheduled with {where}")
    print(f"  folder   {home}")
    print(f"  trades   {config.venue}, {config.trades}")
    print(
        f"  nightly  bars from {BARS_AT:%H:%M} UTC ({_local(BARS_AT, today)} here), "
        f"cycle from {CYCLE_AT:%H:%M} UTC ({_local(CYCLE_AT, today)} here), Monday to Friday"
    )
    print("  missed   caught up when the computer wakes, until 12:00 UTC the next trading day")
    if config.venue == "alpaca" and _is_live(home):
        print("\n  LIVE — ALPACA_PAPER=false in .env. This schedule sends real orders.")
    elif config.venue == "paper":
        print("\n  The built-in simulator: nothing is sent to any broker.")
    if config.strategy == "picks":
        if not (home / "state" / "picks.json").is_file():
            print(
                "\n  No picks yet. `quantx recommend` proposes stocks; `quantx picks add` chooses."
            )
    elif not (home / "data" / "universe" / "bensdorp_us.json").is_file():
        print("\n  No bar store yet. Run `quantx universe` once, or every night will fail.")
    print("\nCheck on it with `quantx schedule status`; stop it with `quantx schedule remove`.")
    return 0


def _status(home: Path) -> int:
    path = home / "state" / "schedule.json"
    registered = _registered()
    folder = _registered_folder() if registered else None
    print(
        f"Schedule    {'registered with the operating system' if registered else 'not registered'}"
    )
    if folder and folder.resolve() != home.resolve():
        print(f"            for another folder: {folder} — run this command there")
        return 1
    if not path.is_file():
        print(f"Folder      {home} has no schedule — run `quantx schedule install` here")
        return 0
    state = State(path)
    config = state.config
    now = datetime.now(UTC)
    print(f"Folder      {home}")
    if config:
        live = "  (LIVE — real orders)" if config.venue == "alpaca" and _is_live(home) else ""
        print(f"Trades      {config.venue}, {config.trades}{live}")
    last = state.data.get("last_tick")
    print(f"Last check  {_ago(last, now) if last else 'never'}")
    if registered and last and now - datetime.fromisoformat(last) > timedelta(hours=3):
        print("            The computer was off or asleep, or the job is not firing.")
    current = night(now)
    if current:
        print(f"In progress the night of {current}")
    for day in sorted(state.data["nights"], reverse=True)[:5]:
        record = state.data["nights"][day]
        print(f"  {day}  {_outcome(record['bars'], 'bars')}, {_outcome(record['cycle'], 'cycle')}")
    print(f"Log         {home / 'logs' / 'schedule.log'}")
    return 0


def _quiet(_message: str) -> None:
    return None


def _tick(home: Path, *, dry_run: bool) -> int:
    path = home / "state" / "schedule.json"
    if not path.is_file():
        print(
            f"quantx schedule: no schedule in {home} — run `quantx schedule install` here first",
            file=sys.stderr,
        )
        return 1
    with _only_one(home / "state" / "schedule.lock") as mine:
        if not mine:
            print("another check is still running; leaving it to finish")
            return 0
        log = home / "logs" / "schedule.log"
        log.parent.mkdir(exist_ok=True)
        _rotate(log)
        # Every fifteen minutes, for ever: a line per check would be a log
        # nobody can read. What each job did is in schedule.log regardless.
        watched = dry_run or bool(sys.stdout and sys.stdout.isatty())
        say: Callable[[str], None] = print if watched else _quiet
        tick(State(path), _subprocess_runner(home, log), dry_run=dry_run, say=say)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="quantx schedule", description=(__doc__ or "").split("\n\n")[0]
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    install = commands.add_parser("install", help="register the nightly job for this folder")
    install.add_argument(
        "--venue",
        choices=("paper", "alpaca"),
        default="paper",
        help="paper is the built-in simulator and sends nothing anywhere. alpaca "
        "is your Alpaca account: its paper side unless ALPACA_PAPER=false in .env",
    )
    install.add_argument(
        "--strategy",
        choices=("1", "4", "picks"),
        default="4",
        help="4 is the rule-based trend system; picks trades the stocks you chose "
        "with quantx picks",
    )
    install.add_argument("--stop-policy", choices=("evaluated", "resting"), default="evaluated")
    commands.add_parser("status", help="whether it is registered, and what ran last")
    commands.add_parser("remove", help="unregister the nightly job")
    run = commands.add_parser("tick", help="do whatever is due now; what the scheduler calls")
    run.add_argument("--dry-run", action="store_true", help="say what is due; run nothing")
    args = parser.parse_args(argv)

    home = Path.cwd()
    if args.command == "install":
        return _install(home, Config(args.venue, args.strategy, args.stop_policy))
    if args.command == "status":
        return _status(home)
    if args.command == "remove":
        _unregister()
        print("Removed. Nothing runs on a schedule now; the folder is untouched.")
        return 0
    return _tick(home, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
