"""The two install scripts, as far as they can be checked without running them.

Running them is CI's job, on a clean machine of each kind: see the ``install``
job in ``.github/workflows/ci.yml``. What is checked here is cheap and would
otherwise only be noticed by a stranger: a script that installs last month's
release, or one that tells people to install somebody else's package.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from quantx import __version__

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = {
    "install.sh": r'VERSION="\$\{QUANTX_VERSION:-([^}"]+)\}"',
    "install.ps1": r"else \{ '([0-9][^']*)' \}",
}


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_the_script_installs_the_version_it_ships_with(name: str):
    text = (ROOT / name).read_text(encoding="utf-8")
    found = re.search(SCRIPTS[name], text)
    assert found is not None, f"{name} no longer states which version it installs"
    assert found.group(1) == __version__, (
        f"{name} would install {found.group(1)} but this is {__version__}. "
        "The release attaches this file, so the two must move together."
    )


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_the_script_never_installs_the_unrelated_package(name: str):
    """``quantx`` on PyPI is somebody else's project; ours comes from our release."""
    text = (ROOT / name).read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "uv tool install" in code
    assert not re.search(r"(pip|uv tool|uvx)\s+install\s+quantx\b(?!-trader)", code)
    assert "quantx_trader-$" in code, "installs the wheel attached to the release"
    assert "constraints" in code, "with the dependency versions that were tested"


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_the_script_is_plain_ascii(name: str):
    """Piped through a shell on a machine whose locale nobody chose."""
    assert (ROOT / name).read_bytes().isascii()


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_the_script_does_nothing_until_its_last_line(name: str):
    """A download cut off half way must not be half an installation."""
    lines = [
        line
        for line in (ROOT / name).read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert lines[-1] in {'main "$@"', "Install-QuantX"}


@pytest.mark.parametrize("shell", ["sh", "dash", "bash"])
def test_the_unix_script_is_valid_in_every_common_shell(shell: str):
    if sys.platform == "win32":
        # `bash` there is the launcher for a Linux subsystem that may not be
        # installed, and nobody runs this script on Windows: it has its own.
        pytest.skip("the Unix installer is checked on Unix")
    if shutil.which(shell) is None:
        pytest.skip(f"no {shell} on this machine")
    checked = subprocess.run(
        [shell, "-n", str(ROOT / "install.sh")], capture_output=True, text=True, check=False
    )
    assert checked.returncode == 0, checked.stderr
