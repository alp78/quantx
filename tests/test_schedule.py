"""The nightly schedule: when a night's work may run, and how often.

Everything here runs against a clock that is an argument and a runner that is a
list, so no test starts a process, registers anything with the operating
system, or waits. What is being pinned is the part that costs money when it is
wrong: a cycle that runs twice, a cycle that runs mid-session, a night that
shares its id with another.
"""

from __future__ import annotations

import plistlib
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree

import pytest

from quantx import cli
from quantx.run_cycle import STRATEGIES, build_parser
from quantx.strategies.targets import StopPolicy
from quantx.tools import schedule
from quantx.tools.schedule import Config, State, deadline, night, tick

MONDAY = date(2026, 12, 28)
FRIDAY = date(2027, 1, 1)


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)


# -- when a night is open ------------------------------------------------------


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (at(MONDAY, 11, 59), MONDAY - timedelta(days=3)),  # the Friday before, just
        (at(MONDAY, 22, 59), None),  # Friday's window shut at noon; tonight has not begun
        (at(MONDAY, 23, 0), MONDAY),
        (at(MONDAY, 23, 50), MONDAY),
        (at(MONDAY + timedelta(days=1), 8), MONDAY),  # caught up the next morning
        (at(MONDAY + timedelta(days=1), 11, 59), MONDAY),
        (at(MONDAY + timedelta(days=1), 12), None),  # too close to the open
        (at(MONDAY + timedelta(days=1), 15), None),  # mid-session: never
        (at(MONDAY + timedelta(days=1), 23, 0), MONDAY + timedelta(days=1)),
        (at(FRIDAY, 23, 30), FRIDAY),
        (at(FRIDAY + timedelta(days=1), 9), FRIDAY),  # Saturday
        (at(FRIDAY + timedelta(days=2), 20), FRIDAY),  # Sunday
        (at(FRIDAY + timedelta(days=3), 11), FRIDAY),  # Monday morning
        (at(FRIDAY + timedelta(days=3), 12), None),
    ],
)
def test_which_night_is_open(now: datetime, expected: date | None):
    assert night(now) == expected


def test_a_night_never_begins_at_the_weekend():
    saturday = FRIDAY + timedelta(days=1)
    assert night(at(saturday, 23, 30)) == FRIDAY, "Saturday evening still belongs to Friday"
    assert all(
        (night(at(saturday + timedelta(days=d), h)) or FRIDAY).weekday() < 5
        for d in range(2)
        for h in range(24)
    )


def test_the_catch_up_window_closes_before_the_earliest_us_open():
    # 09:30 in New York is 13:30 UTC in summer; the window must shut well before.
    assert deadline(MONDAY) == at(MONDAY + timedelta(days=1), 12)
    assert deadline(FRIDAY) == at(FRIDAY + timedelta(days=3), 12), "Friday's runs to Monday"


# -- what a tick does ----------------------------------------------------------


class Night:
    """A state file, a settable clock and a runner that only writes down."""

    def __init__(self, tmp_path: Path, *, bars: Sequence[int] = (0,), cycle: int = 0) -> None:
        self.state = State(tmp_path / "state" / "schedule.json")
        self.state.config = Config(venue="alpaca")
        self.now = at(MONDAY, 23, 0)
        self.ran: list[list[str]] = []
        self._bars = list(bars)
        self._cycle = cycle

    def run(self, job: str, arguments: Sequence[str]) -> int:
        self.ran.append(list(arguments))
        if job == "bars":
            return self._bars.pop(0) if len(self._bars) > 1 else self._bars[0]
        return self._cycle

    def tick(self, when: datetime, **options: bool) -> list[str]:
        self.now = when
        return tick(self.state, self.run, clock=lambda: self.now, say=lambda _: None, **options)

    @property
    def jobs(self) -> list[str]:
        return [arguments[0] for arguments in self.ran]


def test_an_ordinary_night_is_one_refresh_then_one_cycle(tmp_path: Path):
    evening = Night(tmp_path)

    assert evening.tick(at(MONDAY, 23, 0)) == ["bars"]
    assert evening.tick(at(MONDAY, 23, 15)) == []
    assert evening.tick(at(MONDAY, 23, 30)) == []
    assert evening.tick(at(MONDAY, 23, 45)) == ["cycle"]
    for minutes in range(0, 12 * 60, 15):  # and nothing more until the window closes
        assert evening.tick(at(MONDAY, 23, 45) + timedelta(minutes=15 + minutes)) == []

    assert evening.jobs == ["bars", "cycle"]


def test_the_cycle_is_given_the_night_as_its_id_not_the_day_it_ran(tmp_path: Path):
    """A night caught up after midnight must not take the next night's id."""
    morning = Night(tmp_path)

    assert morning.tick(at(MONDAY + timedelta(days=1), 7, 30)) == ["bars", "cycle"]

    arguments = morning.ran[-1]
    assert arguments[arguments.index("--cycle-id") + 1] == "20261228"
    assert build_parser().parse_args(arguments[1:]).venue == "alpaca", "the cycle accepts them"


def test_two_nights_never_share_an_id(tmp_path: Path):
    week = Night(tmp_path)
    for offset in range(5):
        day = MONDAY + timedelta(days=offset)
        week.tick(at(day, 23, 0))
        week.tick(at(day, 23, 45))

    ids = [a[a.index("--cycle-id") + 1] for a in week.ran if a[0] == "cycle"]
    assert ids == ["20261228", "20261229", "20261230", "20261231", "20270101"]


def test_a_failed_cycle_is_not_retried(tmp_path: Path):
    bad = Night(tmp_path, cycle=1)
    bad.tick(at(MONDAY, 23, 0))
    assert bad.tick(at(MONDAY, 23, 45)) == ["cycle"]

    for minutes in range(15, 12 * 60, 15):
        assert bad.tick(at(MONDAY, 23, 45) + timedelta(minutes=minutes)) == []
    assert bad.jobs.count("cycle") == 1


def test_a_cycle_that_never_finished_is_left_alone(tmp_path: Path):
    """Power lost mid-cycle: the attempt is on disk before the process exists."""
    cut = Night(tmp_path)
    cut.tick(at(MONDAY, 23, 0))

    def dies(job: str, arguments: Sequence[str]) -> int:
        raise KeyboardInterrupt  # stands in for the machine going away

    cut.now = at(MONDAY, 23, 45)
    with pytest.raises(KeyboardInterrupt):
        tick(cut.state, dies, clock=lambda: cut.now, say=lambda _: None)

    reopened = State(cut.state.path)
    assert reopened.attempts(MONDAY, "cycle")[0]["exit"] is None
    assert tick(reopened, cut.run, clock=lambda: at(MONDAY, 23, 59), say=lambda _: None) == []
    assert "cycle" not in cut.jobs


def test_the_refresh_is_retried_four_times_then_the_cycle_runs_anyway(tmp_path: Path):
    """A failed refresh must not cancel the cycle: stops still need managing."""
    down = Night(tmp_path, bars=(1,))

    assert down.tick(at(MONDAY, 23, 0)) == ["bars"]
    assert down.tick(at(MONDAY, 23, 15)) == ["bars"]
    assert down.tick(at(MONDAY, 23, 30)) == ["bars"]
    assert down.tick(at(MONDAY, 23, 45)) == ["bars", "cycle"]
    assert down.tick(at(MONDAY, 23, 59)) == []

    assert down.jobs == ["bars"] * schedule.BARS_ATTEMPTS + ["cycle"]


def test_the_cycle_waits_for_a_refresh_that_is_still_being_retried(tmp_path: Path):
    late = Night(tmp_path, bars=(1, 0))

    assert late.tick(at(MONDAY + timedelta(days=1), 6, 0)) == ["bars"], "failed: no cycle yet"
    assert late.tick(at(MONDAY + timedelta(days=1), 6, 15)) == ["bars", "cycle"]


def test_a_refresh_that_recovers_is_not_run_again(tmp_path: Path):
    flaky = Night(tmp_path, bars=(1, 0))

    flaky.tick(at(MONDAY, 23, 0))
    flaky.tick(at(MONDAY, 23, 15))
    flaky.tick(at(MONDAY, 23, 30))

    assert flaky.jobs == ["bars", "bars"]


def test_nothing_runs_once_the_window_has_closed(tmp_path: Path):
    asleep = Night(tmp_path)

    assert asleep.tick(at(MONDAY + timedelta(days=1), 12, 0)) == []
    assert asleep.tick(at(MONDAY + timedelta(days=1), 16, 0)) == []
    assert asleep.ran == []
    assert asleep.tick(at(MONDAY + timedelta(days=1), 23, 0)) == ["bars"], "tonight is its own"


def test_a_dry_run_says_what_is_due_and_touches_nothing(tmp_path: Path):
    look = Night(tmp_path)
    look.state.save()
    before = look.state.path.read_text(encoding="utf-8")

    assert look.tick(at(MONDAY, 23, 50), dry_run=True) == ["bars"]

    assert look.ran == []
    assert look.state.path.read_text(encoding="utf-8") == before


def test_every_check_leaves_a_heartbeat(tmp_path: Path):
    """``quantx schedule status`` reads this to tell a quiet night from a dead job."""
    idle = Night(tmp_path)

    idle.tick(at(MONDAY, 14, 0))

    assert State(idle.state.path).data["last_tick"] == "2026-12-28T14:00:00Z"


def test_a_tick_in_a_folder_with_no_schedule_refuses(tmp_path: Path):
    empty = State(tmp_path / "state" / "schedule.json")
    with pytest.raises(SystemExit, match="schedule install"):
        tick(empty, lambda _job, _arguments: 0)


def test_the_record_keeps_a_month_not_for_ever(tmp_path: Path):
    state = State(tmp_path / "schedule.json")
    for offset in range(60):
        state.attempts(MONDAY + timedelta(days=offset), "bars")
    state.save()

    assert len(State(state.path).data["nights"]) == 30


def test_an_unreadable_record_says_what_to_do(tmp_path: Path):
    path = tmp_path / "schedule.json"
    path.write_text("{ half a file", encoding="utf-8")
    with pytest.raises(SystemExit, match="schedule install"):
        State(path)


def test_only_one_check_runs_at_a_time(tmp_path: Path):
    lock = tmp_path / "schedule.lock"
    with schedule._only_one(lock) as first, schedule._only_one(lock) as second:
        assert first
        assert not second
    with schedule._only_one(lock) as again:
        assert again, "released when the holder is done"


# -- what the cycle is asked to do ---------------------------------------------


def test_the_choices_offered_are_the_ones_the_cycle_takes():
    """Spelled out in the schedule so a check costs no pandas import — kept honest here."""
    with pytest.raises(SystemExit) as stopped:
        schedule.main(["install", "--strategy", "nope"])
    assert stopped.value.code == 2

    for strategy in STRATEGIES:
        for policy in StopPolicy:
            arguments = Config("paper", strategy, policy.value).cycle_arguments(MONDAY)
            parsed = build_parser().parse_args(arguments[1:])
            assert (parsed.strategy, parsed.stop_policy) == (strategy, policy.value)

    offered = schedule.main.__code__.co_consts
    assert set(STRATEGIES) <= {c for group in offered if isinstance(group, tuple) for c in group}
    assert {p.value for p in StopPolicy} <= {
        c for group in offered if isinstance(group, tuple) for c in group
    }


def test_a_check_does_not_import_the_trading_stack():
    """Ninety-six checks a day on a laptop: each must cost milliseconds."""
    probe = (
        "import sys; import quantx.tools.schedule; "
        "heavy = {'pandas', 'numpy', 'pyarrow', 'alpaca', 'fastapi'} & set(sys.modules); "
        "print(sorted(heavy))"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=60
    )
    assert done.stdout.strip() == "[]"


# -- what is handed to each operating system -----------------------------------


COMMAND = ["/opt/quantx/bin/python", "-m", "quantx", "schedule", "tick"]


def test_the_macos_job_runs_in_the_folder_every_fifteen_minutes(tmp_path: Path):
    job = plistlib.loads(schedule.launchd_plist(tmp_path, COMMAND))

    assert job["Label"] == "ch.peringer.quantx"
    assert job["ProgramArguments"] == COMMAND
    assert job["WorkingDirectory"] == str(tmp_path)
    assert job["StartInterval"] == 900
    assert job["RunAtLoad"] is True, "so waking the computer checks at once"


def test_the_linux_timer_runs_in_the_folder_every_fifteen_minutes(tmp_path: Path):
    home = tmp_path / "my 100% folder"
    units = schedule.systemd_units(home, COMMAND)

    service, timer = units["quantx-schedule.service"], units["quantx-schedule.timer"]
    assert "WorkingDirectory=" + str(home).replace("%", "%%") in service
    assert 'ExecStart="/opt/quantx/bin/python" "-m" "quantx" "schedule" "tick"' in service
    assert "OnCalendar=*:0/15" in timer
    assert "Persistent=true" in timer
    assert "WantedBy=timers.target" in timer


def test_the_windows_task_runs_in_the_folder_every_fifteen_minutes(tmp_path: Path):
    home = tmp_path / "Tom & Jerry"
    xml = schedule.windows_task(home, [r"C:\Tools\pythonw.exe", *COMMAND[1:]], r"PC\tom")

    namespace = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    task = ElementTree.fromstring(xml.split("?>", 1)[1])
    action = task.find("t:Actions/t:Exec", namespace)
    assert action is not None
    assert action.findtext("t:Command", namespaces=namespace) == r"C:\Tools\pythonw.exe"
    assert action.findtext("t:Arguments", namespaces=namespace) == "-m quantx schedule tick"
    assert action.findtext("t:WorkingDirectory", namespaces=namespace) == str(home)
    assert (
        task.findtext("t:Triggers/t:CalendarTrigger/t:Repetition/t:Interval", namespaces=namespace)
        == "PT15M"
    )
    assert task.findtext("t:Settings/t:StartWhenAvailable", namespaces=namespace) == "true"
    assert task.findtext("t:Principals/t:Principal/t:UserId", namespaces=namespace) == r"PC\tom"


# -- the command ---------------------------------------------------------------


def test_install_refuses_a_folder_that_is_not_a_quantx_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.chdir(tmp_path)
    registered: list[Path] = []
    for name in ("_register_macos", "_register_linux", "_register_windows"):
        monkeypatch.setattr(schedule, name, lambda home: registered.append(home) or "test")

    assert cli.main(["schedule", "install"]) == 1

    assert "not a QuantX folder" in capsys.readouterr().err
    assert registered == []
    assert not (tmp_path / "state").exists()


def test_install_records_what_to_trade_and_registers_this_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("ALPACA_PAPER=true\n", encoding="utf-8")
    registered: list[Path] = []
    for name in ("_register_macos", "_register_linux", "_register_windows"):
        monkeypatch.setattr(schedule, name, lambda home: registered.append(home) or "the test")

    assert cli.main(["schedule", "install", "--venue", "alpaca"]) == 0

    assert registered == [tmp_path]
    assert State(tmp_path / "state" / "schedule.json").config == Config(venue="alpaca")
    out = capsys.readouterr().out
    assert "23:00 UTC" in out
    assert "LIVE" not in out
    assert "quantx universe" in out, "no bar store yet, and the reader is told"


def test_install_says_so_loudly_when_the_account_is_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("ALPACA_PAPER=false  # real money\n", encoding="utf-8")
    for name in ("_register_macos", "_register_linux", "_register_windows"):
        monkeypatch.setattr(schedule, name, lambda _home: "the test")

    assert cli.main(["schedule", "install", "--venue", "alpaca"]) == 0

    assert "LIVE" in capsys.readouterr().out


def test_the_default_schedule_sends_nothing_to_a_broker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("ALPACA_PAPER=false\n", encoding="utf-8")
    for name in ("_register_macos", "_register_linux", "_register_windows"):
        monkeypatch.setattr(schedule, name, lambda _home: "the test")

    assert cli.main(["schedule", "install"]) == 0

    assert State(tmp_path / "state" / "schedule.json").config == Config(venue="paper")
    assert "simulator" in capsys.readouterr().out


def test_status_reads_back_the_last_nights(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(schedule, "_registered", lambda: True)
    monkeypatch.setattr(schedule, "_registered_folder", lambda: tmp_path)
    done = Night(tmp_path, bars=(1, 0), cycle=3)
    done.tick(at(MONDAY, 23, 0))
    done.tick(at(MONDAY, 23, 15))
    done.tick(at(MONDAY, 23, 45))

    assert cli.main(["schedule", "status"]) == 0

    out = capsys.readouterr().out
    assert "registered" in out
    assert "alpaca, system 4" in out
    assert "2026-12-28  bars ok" in out
    assert "cycle FAILED (exit 3)" in out


def test_status_points_at_the_folder_the_schedule_belongs_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(schedule, "_registered", lambda: True)
    monkeypatch.setattr(schedule, "_registered_folder", lambda: tmp_path / "elsewhere")

    assert cli.main(["schedule", "status"]) == 1

    assert str(tmp_path / "elsewhere") in capsys.readouterr().out


def test_a_scheduled_tick_runs_the_real_command_in_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The one test that starts a process: ``python -m quantx`` exists and is used."""
    monkeypatch.chdir(tmp_path)
    state = State(tmp_path / "state" / "schedule.json")
    state.config = Config()
    state.save()
    seen: list[Sequence[str]] = []

    make_real = schedule._subprocess_runner

    def runner(home: Path, log: Path) -> Callable[[str, Sequence[str]], int]:
        real = make_real(home, log)

        def run(job: str, arguments: Sequence[str]) -> int:
            seen.append(arguments)
            return real(job, ["--version"])

        return run

    monkeypatch.setattr(schedule, "_subprocess_runner", runner)
    monkeypatch.setattr(schedule, "night", lambda _now: MONDAY)

    assert cli.main(["schedule", "tick"]) == 0

    assert seen[0] == ["bars"]
    log = (tmp_path / "logs" / "schedule.log").read_text(encoding="utf-8")
    assert "quantx --version" in log
    assert "=== exit 0" in log
