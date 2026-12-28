"""Put the two files that live outside the package into the built artefacts.

The dashboard is compiled by Node into ``frontend/build`` and the annotated
``.env`` template sits at the repository root, where people look for it. An
installed copy of QuantX needs both and has neither a ``frontend/`` directory
nor a repository root, so the wheel carries them inside the package:

    frontend/build   ->  quantx/web/spa
    .env.example     ->  quantx/env.example

Done in a hook rather than with ``force-include`` in pyproject.toml because the
dashboard build is optional: a fresh clone that runs ``pip install -e .`` has
no ``frontend/build`` yet, and a static ``force-include`` of a missing path
fails the install. Here, an absent build is simply not shipped — the
server-rendered pages still serve the whole dashboard, as they always have.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class CustomBuildHook(BuildHookInterface[Any]):
    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        if version == "editable":
            return  # a checkout finds both files where they already are
        root = Path(self.root)
        spa = root / "frontend" / "build"
        env = root / ".env.example"
        include: dict[str, str] = build_data.setdefault("force_include", {})
        if self.target_name == "wheel":
            if (spa / "index.html").is_file():
                include[str(spa)] = "quantx/web/spa"
            if env.is_file():
                include[str(env)] = "quantx/env.example"
        elif self.target_name == "sdist" and (spa / "index.html").is_file():
            # Ignored by git, so the sdist would drop it — and a wheel built
            # from that sdist would have no dashboard and no Node to build one.
            include[str(spa)] = "frontend/build"
