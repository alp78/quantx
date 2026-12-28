#!/bin/sh
# QuantX installer for macOS and Linux.
#
#   curl -LsSf https://github.com/alp78/quantx/releases/latest/download/install.sh | sh
#
# What it does, in this order, and nothing else:
#
#   1. Installs uv (https://docs.astral.sh/uv/) if it is not already there.
#      uv is the tool that downloads Python and keeps QuantX in an environment
#      of its own, away from any Python you already have.
#   2. Installs QuantX with the exact dependency versions it was tested with.
#   3. Creates the folder ~/quantx with a .env file for your keys. An existing
#      .env is never overwritten.
#
# Nothing needs sudo. Run it again to upgrade or repair. To undo it:
#
#   quantx schedule remove               # only if you scheduled the nightly run
#   uv tool uninstall quantx-trader
#   rm -r ~/quantx                       # your keys and your order journal
#
# Settings, as environment variables:
#
#   QUANTX_HOME          the folder to create       (default: ~/quantx)
#   QUANTX_VERSION       the release to install     (default: the one below)
#   QUANTX_NO_INIT=1     skip step 3
#   QUANTX_WHEEL, QUANTX_CONSTRAINTS
#                        local files to install from, instead of the release's

set -eu

VERSION="${QUANTX_VERSION:-0.4.0}"
REPO="https://github.com/alp78/quantx"

say() {
    printf '\n\033[1m%s\033[0m\n' "$1"
}

fail() {
    printf '\nquantx install: %s\n' "$1" >&2
    exit 1
}

fetch() {
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf "$1"
    elif command -v wget >/dev/null 2>&1; then
        wget -qO- "$1"
    else
        fail "this needs curl or wget, and found neither. Install one and run it again."
    fi
}

find_uv() {
    command -v uv >/dev/null 2>&1 && return 0
    # Installed earlier by a shell that has not been restarted since.
    for candidate in "${XDG_BIN_HOME:-}" "$HOME/.local/bin" "$HOME/.cargo/bin"; do
        if [ -n "$candidate" ] && [ -x "$candidate/uv" ]; then
            PATH="$candidate:$PATH"
            export PATH
            return 0
        fi
    done
    return 1
}

# Everything runs from one function, called on the last line: a download cut
# off half way is then a script that does nothing, not half an installation.
main() {
    case "$(uname -s)" in
        Darwin | Linux) ;;
        *) fail "this script is for macOS and Linux. On Windows, run this in PowerShell instead:

  powershell -ExecutionPolicy ByPass -c \"irm $REPO/releases/latest/download/install.ps1 | iex\"" ;;
    esac

    say "1/3  uv"
    if find_uv; then
        echo "already installed: $(uv --version)"
    else
        echo "installing uv from https://astral.sh/uv"
        fetch https://astral.sh/uv/install.sh | sh
        find_uv || fail "uv was installed but cannot be found. Open a new terminal and run this again."
    fi

    say "2/3  QuantX $VERSION"
    wheel="${QUANTX_WHEEL:-$REPO/releases/download/v$VERSION/quantx_trader-$VERSION-py3-none-any.whl}"
    constraints="${QUANTX_CONSTRAINTS:-$REPO/releases/download/v$VERSION/constraints.txt}"
    # --force: a second run replaces the first, which is how an upgrade works.
    uv tool install --python 3.13 --force --constraints "$constraints" "$wheel" ||
        fail "the installation did not finish. The lines above say why; nothing else was changed."

    bin="$(uv tool dir --bin)"
    quantx="$bin/quantx"
    [ -x "$quantx" ] || fail "QuantX was installed but $quantx is missing."
    installed="$("$quantx" --version)"
    # So that quantx is found in every terminal opened from now on.
    uv tool update-shell >/dev/null 2>&1 || true

    say "3/3  Your folder"
    folder="${QUANTX_HOME:-$HOME/quantx}"
    if [ "${QUANTX_NO_INIT:-}" = "1" ]; then
        echo "skipped (QUANTX_NO_INIT=1)"
    else
        "$quantx" init "$folder"
    fi

    say "QuantX $installed is installed."
    if command -v quantx >/dev/null 2>&1; then
        run="quantx"
    else
        run="$quantx"
        echo "This terminal started before QuantX was installed, so it needs the full"
        echo "path below. A new terminal window only needs: quantx"
    fi
    cat <<EOF

  Try it now. No account and no key needed:

      $run demo

  When you want it on your own account, your folder is $folder
  and the steps are at $REPO#run-it-on-your-own-account

EOF
}

main "$@"
