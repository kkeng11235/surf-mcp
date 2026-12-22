"""Config file locations, overridable by environment variables."""

import os
from pathlib import Path


def spots_path() -> Path:
    return Path(os.environ.get("SURF_MCP_SPOTS", "config/spots.yaml"))


def profiles_path() -> Path:
    return Path(os.environ.get("SURF_MCP_PROFILES", "config/profiles.yaml"))
