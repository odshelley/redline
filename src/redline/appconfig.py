"""Settings for the whole app, in ``$REDLINE_HOME/config.toml``."""
from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field

from .store import atomic_write, home


@dataclass
class AppConfig:
    #: folders whose sub-folders are projects to look for papers in
    roots: list[str] = field(default_factory=lambda: ["~/Projects"])
    #: answer comments with a Claude run when no session is listening
    auto_answer: bool = False
    #: the Claude command
    claude: list[str] = field(default_factory=lambda: ["claude"])
    #: model for automatic answers; empty means Claude's default
    model: str = ""
    #: the most one automatic answer may cost, in dollars at API prices
    budget: float = 2.0


class ConfigError(ValueError):
    """The settings file exists but cannot be read as TOML."""


def _read(strict: bool = False) -> dict:
    path = home() / "config.toml"
    if not path.exists():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        if strict:
            raise ConfigError(f"{path} has a syntax error ({exc}); fix it by hand, it was not changed") from None
        return {}


def load() -> AppConfig:
    data = _read()
    cfg = AppConfig()
    if isinstance(data.get("roots"), list):
        cfg.roots = [str(r) for r in data["roots"]]
    cfg.auto_answer = bool(data.get("auto_answer", False))
    if isinstance(data.get("claude"), list) and data["claude"]:
        cfg.claude = [str(c) for c in data["claude"]]
    cfg.model = str(data.get("model", "") or "")
    try:
        cfg.budget = max(0.05, float(data.get("budget", 2.0)))
    except (TypeError, ValueError):
        pass
    return cfg


def _write(data: dict) -> None:
    lines = ["# Redline settings."]
    for key, value in data.items():
        if isinstance(value, bool):
            lines.append(f"{key} = {'true' if value else 'false'}")
        elif isinstance(value, (int, float)):
            lines.append(f"{key} = {value}")
        elif isinstance(value, list):
            lines.append(f"{key} = [{', '.join(json.dumps(str(v)) for v in value)}]")
        else:
            lines.append(f"{key} = {json.dumps(str(value))}")
    atomic_write(home() / "config.toml", "\n".join(lines) + "\n")


def set_auto_answer(on: bool) -> AppConfig:
    data = _read(strict=True)  # never write over a file that could not be read: its other settings would be lost
    data["auto_answer"] = bool(on)
    _write(data)
    return load()
