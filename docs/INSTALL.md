# Installing QuantX

The [README](../README.md#install) has the one-line install. This page is what sits behind it: the same steps by hand, the other ways to run QuantX, where everything is put, how to remove it and what to do when something goes wrong.

## What the installer does

**macOS and Linux:**

```bash
curl -LsSf https://github.com/alp78/quantx/releases/latest/download/install.sh | sh
```

**Windows**, in PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://github.com/alp78/quantx/releases/latest/download/install.ps1 | iex"
```

Both scripts are short and meant to be read: [install.sh](../install.sh) and [install.ps1](../install.ps1). They do three things.

1. **Install uv** if it is missing, with uv's own installer. [uv](https://docs.astral.sh/uv/) downloads Python 3.13 and builds an isolated environment for QuantX. A Python you already have is neither used nor changed.
2. **Install QuantX** from the wheel attached to the release, with every dependency held to the version in that release's `constraints.txt`. Those are the versions the test suite ran against, so an install next year gets what was tested this year.
3. **Create your folder**, `~/quantx`, with `data/`, `state/` and a `.env` for your keys. An existing `.env` is never overwritten.

The install includes Anthropic's SDK, which `quantx recommend` uses to ask Claude. The trading cycle never loads it.

Nothing needs `sudo` or administrator rights, and nothing is installed outside your home folder.

| Setting | Effect |
|---|---|
| `QUANTX_HOME=/some/folder` | Create the folder there, not at `~/quantx` |
| `QUANTX_VERSION=0.4.0` | Install that release, not the one the script shipped with |
| `QUANTX_NO_INIT=1` | Install the command only; create no folder |

```bash
curl -LsSf https://github.com/alp78/quantx/releases/latest/download/install.sh | QUANTX_HOME=~/trading sh
```

### What it is tested on

Every push installs the freshly built wheel with these scripts on a clean Linux, macOS and Windows machine, starts the demo and registers the nightly job with the real scheduler. Every release repeats the installation with the public one-line command. The machines are GitHub's current hosted images: Ubuntu, macOS on Apple Silicon and Windows Server, the last with the Windows PowerShell 5.1 that every Windows 10 and 11 has.

## The same steps by hand

If you would sooner not pipe a script into a shell, these three commands are the whole of it. Replace `0.4.0` with the release you want.

```bash
# 1. uv: see https://docs.astral.sh/uv/getting-started/installation/
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. QuantX
uv tool install --python 3.13 \
  --constraints https://github.com/alp78/quantx/releases/download/v0.4.0/constraints.txt \
  https://github.com/alp78/quantx/releases/download/v0.4.0/quantx_trader-0.4.0-py3-none-any.whl

# 3. your folder
quantx init ~/quantx
```

> [!WARNING]
> Do not `pip install quantx`. That name on PyPI belongs to an unrelated project. QuantX is installed from this repository's releases, and its package is called `quantx-trader`.

## Where things are

| What | macOS and Linux | Windows |
|---|---|---|
| The `quantx` command | `~/.local/bin/quantx` | `%USERPROFILE%\.local\bin\quantx.exe` |
| QuantX and its dependencies, about 350 MB | `uv tool dir` prints it | `uv tool dir` prints it |
| Python 3.13, about 70 MB | `uv python dir` prints it | `uv python dir` prints it |
| Your keys, prices and order journal | `~/quantx` | `%USERPROFILE%\quantx` |
| The nightly job, once you schedule it | see below | see below |

## Upgrade and remove

**Upgrade:** run the install command again. It replaces the program and leaves your folder alone.

**Remove:**

```bash
quantx schedule remove               # only if you scheduled the nightly run
uv tool uninstall quantx-trader
```

Your folder is yours and is not deleted. It holds your keys and the order journal, so remove it only when no position depends on it.

## The nightly job on each system

`quantx schedule install` registers one job that runs `quantx schedule tick` every fifteen minutes in your folder. The check decides in UTC what is due, so nothing here depends on your time zone. `quantx schedule status` is the same on every system; the table is for looking at the job with the system's own tools.

| | Registered as | Look at it | Runs when |
|---|---|---|---|
| **macOS** | `~/Library/LaunchAgents/ch.peringer.quantx.plist` | `launchctl print gui/$(id -u)/ch.peringer.quantx` | You are logged in. A check missed during sleep runs on wake |
| **Linux** | `~/.config/systemd/user/quantx-schedule.timer` | `systemctl --user list-timers` | Your user session exists. On a server run `sudo loginctl enable-linger $USER` once, or the timer stops when you log out |
| **Windows** | The task `QuantX` in Task Scheduler | `schtasks /Query /TN QuantX /V /FO LIST` | You are signed in. A check missed during sleep runs on wake |

What each run printed is in `logs/schedule.log` in your folder.

- **macOS:** keep the folder out of Documents, Desktop, Downloads and iCloud Drive. macOS closes those to background jobs until you grant access by hand, and the job would fail without saying why.
- **Linux without systemd**, including WSL where systemd is not enabled: `quantx schedule install` says so and prints the one `crontab` line to add instead.
- **A laptop:** nothing needs to be awake at midnight. A night is caught up when the computer is next on, until noon UTC on the next trading day.
- **A server:** [deploy/README.md](../deploy/README.md) has hand-written systemd units that confine each process to the folders it needs. Use those or `quantx schedule`, never both: two schedules would trade the same account.

## Other ways to run it

### Without installing: uvx

For a look at the demo on a machine that already has uv:

```bash
uvx --from https://github.com/alp78/quantx/releases/download/v0.4.0/quantx_trader-0.4.0-py3-none-any.whl quantx demo
```

### Docker

The image runs the demo by default:

```bash
docker run --rm -p 127.0.0.1:8000:8000 ghcr.io/alp78/quantx
```

Then open <http://127.0.0.1:8000/app>. For your own account, [compose.yaml](../compose.yaml) runs the dashboard, the price refresh and the cycle from the same image, against the folder it is started in:

```bash
cd ~/quantx                          # the folder with .env, data/ and state/
docker compose up -d web             # the dashboard on 127.0.0.1:8000
docker compose run --rm bars         # refresh the prices
docker compose run --rm cycle        # one trading cycle
```

There is no scheduler in the compose file. Schedule the two `run` lines yourself, the refresh forty-five minutes before the cycle.

### From a clone

To read or change the code:

```bash
git clone https://github.com/alp78/quantx.git && cd quantx
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.lock -e .
(cd frontend && npm install && npm run build)   # the dashboard; optional
.venv/bin/quantx demo
```

## When something goes wrong

**`quantx: command not found`, or "not recognized" on Windows.** The terminal you installed from started before the command existed. Open a new window. If it is still missing, `uv tool update-shell` adds the folder to your `PATH`, and the installer's last lines print the full path, which always works.

**The install stops at "the installation did not finish".** The lines above it are uv's own and name the cause, most often no network or a proxy. Run the command again: it continues from what it has already downloaded. Behind a proxy that inspects TLS, set `UV_SYSTEM_CERTS=1` first so that uv trusts your system's certificates.

**PowerShell refuses to run the script.** Use the command exactly as given: `-ExecutionPolicy ByPass` applies to that one command and changes no setting on your machine.

**`port 8000 is already in use`.** A dashboard is still running in another window. Stop it there with Ctrl+C, or start this one elsewhere: `quantx demo --port 8001`.

**`quantx schedule status` says the last check was hours ago.** The computer was off or asleep, or the job is not firing. Check it with the system's own tool from the table above, read `logs/schedule.log`, and run `quantx schedule install` again from your folder: it replaces the registration.

**`quantx recommend` says there are no Claude credentials.** Sign in once on this computer with `ant auth login` ([the ant CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)), or create an API key at [platform.claude.com](https://platform.claude.com) and put it in `.env` as `ANTHROPIC_API_KEY`. Only that command and `quantx postmortem --narrate` use it.

**`quantx recommend` says the account may not use the model.** The default model, Claude Opus 5.6, needs an Anthropic account that keeps data for 30 days; an organisation set to zero data retention cannot use it. Name another: `quantx recommend --model claude-opus-5-5`.

**A command says a file or key is missing.** You are probably in another folder. Every command works on the folder it is run from: `cd ~/quantx` first, then `quantx init --check`.

**Anything else:** [open an issue](https://github.com/alp78/quantx/issues) with the command you ran and what it printed. Leave your keys out.
