"""Locate the bundled read-only assets and the separate portable data directory."""
from pathlib import Path
import sys


def install_root():
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent


def resource_root():
    return Path(sys._MEIPASS) if getattr(sys, "frozen", False) else install_root()


def data_root():
    return install_root() / "data"
