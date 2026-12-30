"""Safe reuse bridge for existing XYQuant validation, catalog, and download modules.

Loads existing modules from ``plugins/xyquant`` and ``plugins/xyquant/skills/factor-download/scripts``
without permanently mutating ``sys.path`` or duplicating security checks.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from types import ModuleType

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
FACTOR_DOWNLOAD_SCRIPTS = PLUGIN_ROOT / "skills" / "factor-download" / "scripts"
ENGINE_PACKAGE_PARENT = Path(__file__).resolve().parents[1]

_CACHE: dict[str, ModuleType] = {}


def _load_module(alias: str, path: Path, extra_paths: tuple[Path, ...] = ()) -> ModuleType:
    if alias in _CACHE:
        return _CACHE[alias]
    if alias in sys.modules:
        _CACHE[alias] = sys.modules[alias]
        return sys.modules[alias]
    if not path.is_file():
        raise ImportError(f"Required XYQuant module not found: {path}")
    added: list[str] = []
    for folder in extra_paths:
        text = str(folder)
        if text not in sys.path:
            sys.path.insert(0, text)
            added.append(text)
    try:
        spec = importlib.util.spec_from_file_location(alias, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load module spec for {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[alias] = module
        spec.loader.exec_module(module)
        _CACHE[alias] = module
        return module
    finally:
        for text in added:
            try:
                sys.path.remove(text)
            except ValueError:
                pass


def get_xyquant_data() -> ModuleType:
    return _load_module("xyquant_data", PLUGIN_ROOT / "xyquant_data.py", (PLUGIN_ROOT,))


def get_xyquant_catalog() -> ModuleType:
    get_xyquant_data()
    return _load_module("xyquant_catalog", PLUGIN_ROOT / "xyquant_catalog.py", (PLUGIN_ROOT,))


def get_xyquant_flat() -> ModuleType:
    get_xyquant_catalog()
    return _load_module("xyquant_flat", PLUGIN_ROOT / "xyquant_flat.py", (PLUGIN_ROOT,))


def get_factor_download() -> ModuleType:
    get_xyquant_data()
    return _load_module(
        "xyquant_factor_download",
        FACTOR_DOWNLOAD_SCRIPTS / "download.py",
        (PLUGIN_ROOT, FACTOR_DOWNLOAD_SCRIPTS),
    )


def get_mcp_receive() -> ModuleType:
    return _load_module(
        "xyquant_mcp_receive",
        FACTOR_DOWNLOAD_SCRIPTS / "mcp_receive.py",
        (FACTOR_DOWNLOAD_SCRIPTS,),
    )
