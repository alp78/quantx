"""The ``quantx`` command, and the setup it offers a new install.

The dispatcher is small on purpose, so these are mostly about the two promises
it makes on behalf of everything behind it: an installed copy needs nothing but
itself, and the first command anyone runs cannot damage what is already there.

No test here runs a tool for real. ``flatten`` closes positions and ``status``
writes to the journal; the suite asks each of them for ``--help`` and nothing
more. That is only safe because every tool has an argument parser — the first
run of this file found one that did not, and started it.
"""

from __future__ import annotations

import socket
import stat
import sys
from importlib import import_module
from pathlib import Path

import pytest
from fastapi import FastAPI

from quantx import __version__, cli
from quantx.tools import init
from quantx.web import __main__ as web_main
from quantx.web import app as web_app


def test_it_says_which_version_it_is(capsys: pytest.CaptureFixture[str]):
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == __version__


def test_no_arguments_is_help_not_an_error(capsys: pytest.CaptureFixture[str]):
    assert cli.main([]) == 0
    out = capsys.readouterr().out
    assert all(name in out for name in cli.COMMANDS)


def test_an_unknown_command_fails_and_lists_the_real_ones(capsys: pytest.CaptureFixture[str]):
    assert cli.main(["flaten"]) == 2
    assert "no such command 'flaten'" in capsys.readouterr().err


@pytest.mark.parametrize("name", sorted(cli.COMMANDS))
def test_every_command_exists_inside_the_package(name: str):
    """An installed wheel has no ``scripts/`` directory to fall back on."""
    module = import_module(cli.COMMANDS[name].module)
    assert callable(module.main)
    assert Path(module.__file__ or "").is_relative_to(Path(cli.__file__).parent)


@pytest.mark.parametrize("name", sorted(set(cli.COMMANDS) - {"demo"}))
def test_every_command_explains_itself(name: str, capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as stopped:
        cli.main([name, "--help"])
    assert stopped.value.code == 0
    assert f"quantx {name}" in capsys.readouterr().out


def test_a_tool_gets_its_arguments_and_argv_is_put_back(monkeypatch: pytest.MonkeyPatch):
    seen: list[list[str]] = []
    monkeypatch.setattr("quantx.tools.status.main", lambda: seen.append(sys.argv) or 3)
    before = sys.argv

    assert cli.main(["status", "--venue", "alpaca"]) == 3

    assert seen == [["quantx status", "--venue", "alpaca"]]
    assert sys.argv is before


def test_the_demo_builds_outside_the_working_directory():
    target = cli.demo_dir().resolve()
    here = Path.cwd().resolve()
    assert target != here
    assert here not in target.parents, "the demo should not leave a folder where it was run"


# -- quantx init ---------------------------------------------------------------


def test_init_creates_a_folder_to_run_from(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    home = tmp_path / "trading"

    assert init.main([str(home)]) == 0

    assert (home / "data").is_dir()
    assert (home / "state").is_dir()
    env = home / ".env"
    assert "ALPACA_API_KEY=" in env.read_text()
    if sys.platform != "win32":  # a Windows profile folder is private by its own means
        assert stat.S_IMODE(env.stat().st_mode) == 0o600, "keys live here; only the owner reads it"
    out = capsys.readouterr().out
    assert "missing EODHD_API_KEY" in out
    assert "paper" in out


def test_init_never_overwrites_an_env_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    (tmp_path / ".env").write_text("ALPACA_API_KEY=the-real-one\n")

    assert init.main([str(tmp_path)]) == 0

    assert (tmp_path / ".env").read_text() == "ALPACA_API_KEY=the-real-one\n"
    assert "never overwritten" in capsys.readouterr().out


def test_init_reports_what_is_ready(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    (tmp_path / ".env").write_text(
        "EODHD_API_KEY=abc\nALPACA_API_KEY=key\nALPACA_SECRET_KEY=secret\nTELEGRAM_BOT_TOKEN=\n"
    )

    assert init.main([str(tmp_path), "--check"]) == 0

    out = capsys.readouterr().out
    assert "[x] Daily bars" in out
    assert "[x] Paper trading" in out
    assert "[ ] Digest" in out, "a blank value is not a key"
    assert "quantx picks add" in out
    assert "quantx cycle --venue alpaca --strategy picks --dry-run" in out
    assert "quantx schedule install --venue alpaca --strategy picks" in out
    assert "quantx cycle --venue alpaca --strategy 4 --dry-run" in out, "the other way is named too"
    assert "[ ] Suggestions" in out, "optional, so its absence does not block trading"
    assert "abc" not in out, "a status report must not echo a key"
    assert "secret" not in out


def test_init_says_loudly_when_orders_are_live(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    (tmp_path / ".env").write_text("ALPACA_PAPER=false\n")
    init.main([str(tmp_path), "--check"])
    assert "LIVE — real money" in capsys.readouterr().out


def test_check_writes_nothing(tmp_path: Path):
    assert init.main([str(tmp_path / "nowhere"), "--check"]) == 1
    assert not (tmp_path / "nowhere").exists()


def test_the_env_template_is_findable():
    found = init.template()
    assert found is not None
    assert "KILL_SWITCH_MAX_DRAWDOWN_PCT" in found.read_text(encoding="utf-8")


def test_the_env_template_opens_cleanly_in_any_editor():
    """Plain ASCII: Notepad on an old Windows guesses the encoding, and guesses wrong."""
    found = init.template()
    assert found is not None
    assert found.read_bytes().isascii()


def test_the_env_template_names_only_settings_that_are_read():
    """A key in the template that nothing reads is a key someone fills in for nothing."""
    from quantx.config import Settings  # noqa: PLC0415

    found = init.template()
    assert found is not None
    offered = {
        line.lstrip("# ").partition("=")[0]
        for line in found.read_text(encoding="utf-8").splitlines()
        if "=" in line and line.lstrip("# ").partition("=")[0].isupper()
    }
    read = {name.upper() for name in Settings.model_fields}
    assert offered <= read, f"not read by anything: {sorted(offered - read)}"
    assert {"EODHD_API_KEY", "ALPACA_API_KEY", "ALPACA_SECRET_KEY", "ALPACA_PAPER"} <= offered


def test_init_says_where_each_missing_key_comes_from(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    assert init.main([str(tmp_path / "new")]) == 0

    out = capsys.readouterr().out
    assert "https://eodhd.com" in out
    assert "https://app.alpaca.markets" in out
    assert str((tmp_path / "new" / ".env").resolve()) in out, "and which file they go in"


# -- the dashboard an installed copy serves -------------------------------------


def test_a_packaged_dashboard_wins_over_a_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    packaged = tmp_path / "spa"
    packaged.mkdir()
    (packaged / "index.html").write_text("<!doctype html><title>packaged</title>")
    monkeypatch.setattr(web_app, "SPA_PACKAGED", packaged)

    assert web_app._spa_root() == packaged  # pyright: ignore[reportPrivateUsage]
    assert web_app.mount_spa(FastAPI()) is True


def test_without_a_packaged_dashboard_the_checkout_is_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(web_app, "SPA_PACKAGED", tmp_path / "absent")
    assert web_app._spa_root() == web_app.SPA_BUILD  # pyright: ignore[reportPrivateUsage]


# -- starting the dashboard ------------------------------------------------------


def test_a_busy_port_is_explained_before_the_server_starts(monkeypatch: pytest.MonkeyPatch):
    """The second ``quantx demo`` of the evening: a sentence, not a stack trace."""
    monkeypatch.setattr(web_main.uvicorn, "run", lambda *_a, **_k: pytest.fail("started anyway"))
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        assert web_main.main(["--port", str(taken.getsockname()[1])]) == 1


def test_no_browser_is_opened_for_someone_who_is_not_there(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SSH_CONNECTION", "203.0.113.7 50000 203.0.113.8 22")
    assert web_main._at_a_desk() is False  # pyright: ignore[reportPrivateUsage]
