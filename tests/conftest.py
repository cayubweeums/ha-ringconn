"""Load ringconn modules without importing Home Assistant."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = ROOT / "custom_components" / "ringconn"

if "ringconn" not in sys.modules:
    pkg = types.ModuleType("ringconn")
    pkg.__path__ = [str(PKG_DIR)]
    pkg.__package__ = "ringconn"
    sys.modules["ringconn"] = pkg


def load_module(name: str):
    full = f"ringconn.{name}"
    if full in sys.modules:
        return sys.modules[full]
    path = PKG_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(full, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {full}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[full] = module
    spec.loader.exec_module(module)
    return module


# Protocol is a dependency of session/debug/pairing.
load_module("protocol")
for _name in ("debug", "pairing"):
    try:
        load_module(_name)
    except FileNotFoundError:
        pass
