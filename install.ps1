# QuantX installer for Windows.
#
#   powershell -ExecutionPolicy ByPass -c "irm https://github.com/alp78/quantx/releases/latest/download/install.ps1 | iex"
#
# What it does, in this order, and nothing else:
#
#   1. Installs uv (https://docs.astral.sh/uv/) if it is not already there.
#      uv is the tool that downloads Python and keeps QuantX in an environment
#      of its own, away from any Python you already have.
#   2. Installs QuantX with the exact dependency versions it was tested with.
#   3. Creates the folder "quantx" in your user folder, with a .env file for
#      your keys. An existing .env is never overwritten.
#
# Nothing needs administrator rights. Run it again to upgrade or repair.
# To undo it:
#
#   quantx schedule remove               # only if you scheduled the nightly run
#   uv tool uninstall quantx-trader
#   Remove-Item -Recurse ~\quantx        # your keys and your order journal
#
# Settings, as environment variables:
#
#   QUANTX_HOME          the folder to create       (default: ~\quantx)
#   QUANTX_VERSION       the release to install     (default: the one below)
#   QUANTX_NO_INIT=1     skip step 3
#   QUANTX_WHEEL, QUANTX_CONSTRAINTS
#                        local files to install from, instead of the release's

$ErrorActionPreference = 'Stop'

# Everything runs from one function, called on the last line: a download cut
# off half way is then a script that does nothing, not half an installation.
function Install-QuantX {
    $version = if ($env:QUANTX_VERSION) { $env:QUANTX_VERSION } else { '0.3.0' }
    $repo = 'https://github.com/alp78/quantx'
    $release = "$repo/releases/download/v$version"

    function Find-Uv {
        if (Get-Command uv -ErrorAction SilentlyContinue) { return $true }
        # Installed earlier by a window that has not been reopened since.
        foreach ($candidate in @($env:XDG_BIN_HOME, (Join-Path $HOME '.local\bin'), (Join-Path $HOME '.cargo\bin'))) {
            if ($candidate -and (Test-Path (Join-Path $candidate 'uv.exe'))) {
                $env:Path = "$candidate;$env:Path"
                return $true
            }
        }
        return $false
    }

    Write-Host "`n1/3  uv" -ForegroundColor White
    if (Find-Uv) {
        Write-Host "already installed: $(uv --version)"
    }
    else {
        Write-Host 'installing uv from https://astral.sh/uv'
        powershell -NoProfile -ExecutionPolicy ByPass -Command "irm https://astral.sh/uv/install.ps1 | iex"
        if (-not (Find-Uv)) {
            throw 'uv was installed but cannot be found. Open a new PowerShell window and run this again.'
        }
    }

    Write-Host "`n2/3  QuantX $version" -ForegroundColor White
    $wheel = if ($env:QUANTX_WHEEL) { $env:QUANTX_WHEEL } else { "$release/quantx_trader-$version-py3-none-any.whl" }
    $constraints = if ($env:QUANTX_CONSTRAINTS) { $env:QUANTX_CONSTRAINTS } else { "$release/constraints.txt" }
    # --force: a second run replaces the first, which is how an upgrade works.
    uv tool install --python 3.13 --force --constraints $constraints $wheel
    if ($LASTEXITCODE -ne 0) {
        throw 'The installation did not finish. The lines above say why; nothing else was changed.'
    }

    $bin = (uv tool dir --bin | Select-Object -First 1).Trim()
    $quantx = Join-Path $bin 'quantx.exe'
    if (-not (Test-Path $quantx)) { throw "QuantX was installed but $quantx is missing." }
    $installed = (& $quantx --version | Select-Object -First 1).Trim()
    # So that quantx is found in every window opened from now on. Windows
    # PowerShell turns anything a program writes to a redirected error stream
    # into an error of its own, so "stop on error" is lifted for this one line.
    $ErrorActionPreference = 'Continue'
    try { uv tool update-shell 2>&1 | Out-Null } catch { }
    $ErrorActionPreference = 'Stop'

    Write-Host "`n3/3  Your folder" -ForegroundColor White
    $folder = if ($env:QUANTX_HOME) { $env:QUANTX_HOME } else { Join-Path $HOME 'quantx' }
    if ($env:QUANTX_NO_INIT -eq '1') {
        Write-Host 'skipped (QUANTX_NO_INIT=1)'
    }
    else {
        & $quantx init $folder
        if ($LASTEXITCODE -ne 0) { throw "quantx init could not set up $folder." }
    }

    Write-Host "`nQuantX $installed is installed." -ForegroundColor White
    $run = 'quantx'
    if (-not (Get-Command quantx -ErrorAction SilentlyContinue)) {
        $run = "& `"$quantx`""
        Write-Host 'This window started before QuantX was installed, so it needs the full'
        Write-Host 'path below. A new PowerShell window only needs: quantx'
    }
    Write-Host @"

  Try it now. No account and no key needed:

      $run demo

  When you want it on your own account, your folder is $folder
  and the steps are at $repo#run-it-on-your-own-account

"@
}

Install-QuantX
