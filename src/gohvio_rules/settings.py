"""Environment settings. Gohvio MCP was called Lumi MCP until 0.2.0, so every GOHVIO_MCP_* setting
still accepts its old LUMI_* name and says once, on stderr, that it was renamed."""
import os
import sys
from typing import Mapping, Optional

NEW, OLD = "GOHVIO_MCP_", "LUMI_"
_told: set = set()


def setting(name: str, env: Optional[Mapping[str, str]] = None, default: Optional[str] = None) -> Optional[str]:
    """GOHVIO_MCP_<name>, else the old LUMI_<name>, else default."""
    env = os.environ if env is None else env
    if env.get(NEW + name):
        return env[NEW + name]
    if env.get(OLD + name):
        if name not in _told:
            _told.add(name)
            print(f"{OLD}{name} is now {NEW}{name}. The old name still works; rename it when you can.", file=sys.stderr)
        return env[OLD + name]
    return default
