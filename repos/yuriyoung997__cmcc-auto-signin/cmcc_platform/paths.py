"""Application code and persistent data locations."""
import os
import sys
from pathlib import Path


def code_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def data_dir():
    override = os.environ.get("CMCC_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    legacy = code_dir()
    if sys.platform == "win32":
        return legacy
    if not (sys.platform == "darwin" and getattr(sys, "frozen", False)) and any((legacy / name).exists() for name in ("gui_data", "configs", "configs_fj", "configs_bass", "configs_luck")):
        return legacy
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "中国移动自动签到"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share").expanduser() / "中国移动自动签到"


def dashboard_data_root(base=None, default_base=None):
    """Resolve the console's data root, honoring an explicitly supplied code base."""
    if os.environ.get("CMCC_DATA_DIR"):
        return data_dir()
    if base != default_base or (base is not None and sys.platform == "win32"):
        return base
    return data_dir()


def dashboard_data_dir(data_root=dashboard_data_root):
    return Path(os.environ.get("CMCC_DASHBOARD_DATA") or data_root() / "gui_data")
