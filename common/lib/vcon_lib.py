"""Access to vcon-lib, the ``vcon`` package on PyPI.

The import path holds ``common/``, so ``import vcon`` resolves to
``common/vcon.py`` and the installed package is unreachable by name. This
module finds the installed package on ``sys.path``, loads it under its own
name with ``common/vcon.py`` moved aside, and then puts ``common/vcon.py``
back. Code that needs vcon-lib itself (the core-05 migration, validation)
goes through here. Everything else keeps using ``common/vcon.py``.

The package loads on first use, so deployments that never touch core-05 pay
nothing for it.
"""

from __future__ import annotations

import importlib
import importlib.util
import pkgutil
import sys
import threading
from importlib.machinery import PathFinder
from types import ModuleType
from typing import Any, Dict, List, Set, Tuple

try:  # CPython's global import lock. It keeps other threads from importing
    import _imp  # while ``sys.modules["vcon"]`` points at vcon-lib.
except ImportError:  # pragma: no cover - other interpreters
    _imp = None

_lock = threading.Lock()
_package: ModuleType | None = None


class VconLibUnavailable(ImportError):
    """The installed vcon-lib package could not be found or loaded."""


def _find_spec():
    """Return the import spec of the installed ``vcon`` package, not ``common/vcon.py``."""
    for entry in sys.path:
        spec = PathFinder.find_spec("vcon", [entry or "."])
        if spec is not None and spec.submodule_search_locations:
            return spec
    raise VconLibUnavailable(
        "vcon-lib is not installed: no 'vcon' package on sys.path (only the common/vcon.py module)"
    )


def _is_vcon_key(name: str) -> bool:
    return name == "vcon" or name.startswith("vcon.")


def _load() -> ModuleType:
    spec = _find_spec()
    if _imp is not None:
        _imp.acquire_lock()
    saved = {k: sys.modules.pop(k) for k in list(sys.modules) if _is_vcon_key(k)}
    try:
        module = importlib.util.module_from_spec(spec)
        sys.modules["vcon"] = module
        spec.loader.exec_module(module)
        # Import every submodule now. vcon-lib imports some of them lazily
        # (``from .extensions.wtf import ...`` inside a function), and once
        # ``sys.modules["vcon"]`` is ``common/vcon.py`` again a submodule that
        # is not already cached cannot be found.
        for info in pkgutil.walk_packages(module.__path__, prefix="vcon.", onerror=lambda _name: None):
            try:
                importlib.import_module(info.name)
            except Exception:  # an optional extra; the core API does not need it
                pass
    finally:
        loaded = {k: sys.modules.pop(k) for k in list(sys.modules) if _is_vcon_key(k)}
        sys.modules.update(saved)
        # Keep the submodules under their own names so the lazy relative
        # imports inside vcon-lib resolve from the cache.
        for name, mod in loaded.items():
            if name != "vcon":
                sys.modules.setdefault(name, mod)
        if _imp is not None:
            _imp.release_lock()
    return loaded.get("vcon", module)


def package() -> ModuleType:
    """Return the vcon-lib package, loading it on the first call."""
    global _package
    if _package is None:
        with _lock:
            if _package is None:
                _package = _load()
    return _package


def _submodule(name: str) -> ModuleType:
    package()
    return sys.modules[f"vcon.{name}"]


def version() -> str:
    """The installed vcon-lib version."""
    from importlib.metadata import version as _version

    return _version("vcon")


def migrate_0_4_0_to_0_5_0(vcon_dict: Dict[str, Any], *, strict: bool = False):
    """Run vcon-lib's ``migrate_0_4_0_to_0_5_0``. Returns ``MigrationResult(vcon, report)``."""
    return package().migrate_0_4_0_to_0_5_0(vcon_dict, strict=strict)


def migration_error() -> type:
    """vcon-lib's ``MigrationError`` class, for ``except`` clauses."""
    return package().MigrationError


def extensions_in_use(vcon_dict: Dict[str, Any]) -> Set[str]:
    """Names of the extensions vcon-lib recognizes in ``vcon_dict``."""
    names, _unnamed = _submodule("validation").extensions_in_use(vcon_dict)
    return set(names)


def validate(vcon_dict: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """Check ``vcon_dict`` against core-05 with vcon-lib. Returns ``(errors, warnings)``."""
    return _submodule("validation").validate_vcon_dict(vcon_dict, _submodule("dialog").Dialog.MIME_TYPES)
