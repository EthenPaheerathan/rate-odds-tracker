"""Load config/*.yaml. Paths are resolved relative to the repo root with pathlib."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"


@lru_cache(maxsize=None)
def load_yaml(name: str, config_dir: Path = CONFIG_DIR) -> dict[str, Any]:
    with (config_dir / name).open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def sources() -> dict[str, Any]:
    return load_yaml("sources.yaml")


def repo_path(relative: str) -> Path:
    """Resolve a path from sources.yaml (written with forward slashes) against the repo root."""
    return REPO_ROOT.joinpath(*relative.split("/"))
