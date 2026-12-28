"""Runtime configuration, loaded from environment / ``.env``.

Never put secrets in code or in committed files. ``.env`` is gitignored;
``.env.example`` documents the variables without values.

**There is exactly one live-trading gate and it is not in this file.** An
``is_live`` property used to sit here, derived from an ``environment`` setting
nothing read. It was dead, and dead config that names a safety property is
worse than none: the next person to need a live check would have found it,
used it, and shipped a gate that is always false. Going live requires
``--venue alpaca`` *and* ``ALPACA_PAPER=false``, both checked at the point of
use.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

__all__ = ["Settings", "settings"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    log_level: str = "INFO"

    #: EODHD token. SecretStr so it cannot be printed or logged by accident —
    #: call .get_secret_value() at the point of use.
    eodhd_api_key: SecretStr | None = None

    data_dir: Path = Path("data")

    #: Live trading state: the order journal and any broker's own record. Kept
    #: apart from ``data_dir`` because it is the one directory that cannot be
    #: regenerated — delete it and the process no longer knows what it has done.
    #: Gitignored, and backed up separately from the (re-downloadable) bars.
    state_dir: Path = Path("state")

    #: Telegram digest. Optional: with either unset, notifications are skipped
    #: and logged, never fatal. A missing notification is an annoyance; an
    #: exception out of a notifier is a position that stayed open.
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None

    #: Claude, for ``quantx recommend`` and for the prose of ``quantx
    #: postmortem``. Optional: with it unset the Anthropic client falls back to
    #: a sign-in on this machine (``ant auth login``), and without either those
    #: two commands say so and everything else runs as before.
    #:
    #: **No model sends an order** — standing rule. A model may suggest stocks
    #: and may put findings into prose; a person picks, and the engine sizes,
    #: stops and sells by rule. No code path in the trading cycle reads this
    #: key or imports the SDK, and ``tests/test_recommend.py`` checks both.
    anthropic_api_key: SecretStr | None = None

    #: Alpaca credentials. SecretStr so they cannot be logged by accident —
    #: call .get_secret_value() at the point of use, which is the broker
    #: constructor and nowhere else.
    alpaca_api_key: SecretStr | None = None
    alpaca_secret_key: SecretStr | None = None

    #: Live trading is opt-in twice: this flag *and* an explicit --venue.
    #: Defaulting to paper means a missing setting cannot send a real order.
    alpaca_paper: bool = True

    #: Hard stop, checked before every order submission (standing rule 4).
    #:
    #: Must sit *above* the drawdown the traded system produces on its own, or
    #: the switch stops a normal losing streak rather than a tail event. System 4
    #: draws down 20.8-25.9% across cost scenarios; the previous default of 10%
    #: would have fired eleven times between 1995 and 2019 and left the account
    #: halted on 22% of all trading days. A flatten latches and needs a manual
    #: re-arm, so a threshold set too tight does not make the system safer — it
    #: converts every ordinary drawdown into a realised loss and a stopped
    #: system.
    kill_switch_max_drawdown_pct: float = Field(default=30.0, gt=0, le=100)

    @property
    def parquet_dir(self) -> Path:
        return self.data_dir / "parquet"

    @property
    def eodhd_token(self) -> str:
        """The configured token, or ``"demo"`` when none is set.

        Falling back to the demo token means development works with no account
        at all, and never silently burns a free key's 20 daily calls.
        """
        return self.eodhd_api_key.get_secret_value() if self.eodhd_api_key else "demo"


settings = Settings()
