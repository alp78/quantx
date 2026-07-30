"""Runtime configuration, loaded from environment / ``.env``.

Never put secrets in code or in committed files. ``.env`` is gitignored;
``.env.example`` documents the variables without values.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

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

    environment: Literal["research", "paper", "live"] = "research"
    log_level: str = "INFO"

    #: Venue used for *historical* data. Binance honours `since` and paginates
    #: back to 2017; Kraken silently caps at ~720 bars and must not be used here.
    data_exchange: str = "binance"

    #: EODHD token. SecretStr so it cannot be printed or logged by accident —
    #: call .get_secret_value() at the point of use.
    eodhd_api_key: SecretStr | None = None

    data_dir: Path = Path("data")

    #: Hard stop, checked before every order submission (standing rule 4).
    kill_switch_max_drawdown_pct: float = Field(default=10.0, gt=0, le=100)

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

    @property
    def is_live(self) -> bool:
        return self.environment == "live"


settings = Settings()
