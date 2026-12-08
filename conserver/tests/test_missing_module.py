"""A module named in the configuration that is not installed fails loudly and is never installed.

The conserver used to run ``pip install`` for a link, tracer or ``imports`` module it could not
import. It now imports only what is already in the environment. These tests cover the missing
module, a missing dependency inside a module that is present, the ignored ``pip_name`` key, a link
whose module is missing (the vCon goes to the dead letter queue) and an ``imports`` entry whose module
is missing (the worker stops).

Every test patches ``subprocess.Popen``, which every ``subprocess`` helper goes through, so any
attempt to start ``pip`` fails the test. The vCon fixture is minimal and carries no lawful_basis
attachment: nothing here reads or depends on one.
"""

import logging
from unittest.mock import MagicMock, patch

import pytest

MISSING = "conserver_test_module_that_is_not_installed"
VCON_UUID = "0192f0f0-0000-7000-8000-0000000000c1"


@pytest.fixture(autouse=True)
def keep_loggers_enabled():
    """Importing main runs fileConfig, which disables loggers that already exist. Put them back so
    other test modules still see their log output."""
    manager = logging.root.manager
    before = {name: getattr(lg, "disabled", False) for name, lg in manager.loggerDict.items()}
    yield
    for name, disabled in before.items():
        manager.loggerDict[name].disabled = disabled


@pytest.fixture
def main():
    """main with an empty module cache and warning record, and no way to start a subprocess."""
    import main

    def no_subprocess(*args, **kwargs):
        raise AssertionError(f"the conserver started a subprocess: {args!r}")

    with (
        patch.dict(main.imported_modules, clear=True),
        patch.object(main, "_pip_name_warned", set()),
        patch("subprocess.Popen", side_effect=no_subprocess) as popen,
    ):
        main.popen = popen
        yield main
    del main.popen


class _ListHandler(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


@pytest.fixture
def records(main):
    """Records from main's logger, which does not propagate to the root logger that caplog listens on."""
    handler = _ListHandler()
    main.logger.addHandler(handler)
    level = main.logger.level
    main.logger.setLevel(logging.DEBUG)
    try:
        yield handler.records
    finally:
        main.logger.removeHandler(handler)
        main.logger.setLevel(level)


def _at(records, level):
    return [r.getMessage() for r in records if r.levelno == level]


def test_missing_module_raises_logs_one_line_and_installs_nothing(main, records):
    with pytest.raises(ModuleNotFoundError):
        main.load_module("links", "my_link", MISSING, "some-package==1.0")

    [error] = _at(records, logging.ERROR)
    assert MISSING in error
    assert "links entry my_link" in error
    assert "does not install" in error
    assert MISSING not in main.imported_modules
    main.popen.assert_not_called()


def test_missing_parent_package_is_reported_as_the_named_module(main, records):
    module_name = f"{MISSING}.main"

    with pytest.raises(ModuleNotFoundError):
        main.load_module("tracers", "my_tracer", module_name)

    [error] = _at(records, logging.ERROR)
    assert f"Module {module_name}, named by tracers entry my_tracer, is not installed" in error
    main.popen.assert_not_called()


def test_missing_dependency_names_the_dependency_and_the_entry(main, records, tmp_path, monkeypatch):
    (tmp_path / "conserver_test_link_with_missing_dep.py").write_text(f"import {MISSING}\n")
    monkeypatch.syspath_prepend(str(tmp_path))

    with pytest.raises(ModuleNotFoundError):
        main.load_module("links", "dep_link", "conserver_test_link_with_missing_dep")

    [error] = _at(records, logging.ERROR)
    assert "conserver_test_link_with_missing_dep" in error
    assert "links entry dep_link" in error
    assert f"needs {MISSING}" in error
    main.popen.assert_not_called()


def test_pip_name_is_ignored_and_warned_once_per_entry(main, records):
    import json

    for _ in range(3):
        assert main.load_module("links", "first", "json", "json-but-from-an-index==9.9") is json
    assert main.load_module("links", "second", "json", "json-but-from-an-index==9.9") is json
    assert main.load_module("links", "third", "json") is json

    warnings = _at(records, logging.WARNING)
    assert len(warnings) == 2, warnings
    assert "links entry first sets pip_name json-but-from-an-index==9.9, which is ignored" in warnings[0]
    assert "links entry second" in warnings[1]
    main.popen.assert_not_called()


def test_loaded_module_is_cached(main):
    sentinel = MagicMock()
    main.imported_modules["already_loaded"] = sentinel

    assert main.load_module("links", "cached", "already_loaded") is sentinel


def test_missing_imports_module_stops_the_worker_with_one_error_line(main, records):
    imports = {
        "json_import": {"module": "json"},
        "legacy_form": "json",
        "missing_import": {"module": MISSING, "pip_name": "some-package"},
    }

    with pytest.raises(ModuleNotFoundError):
        main.load_imports(imports, "Worker-1")

    [error] = _at(records, logging.ERROR)
    assert "imports entry missing_import" in error
    assert "json" in main.imported_modules
    main.popen.assert_not_called()


def test_imports_entry_without_a_module_stops_the_worker(main, records):
    with pytest.raises(ValueError, match="imports entry broken names no module"):
        main.load_imports({"broken": {"pip_name": "some-package"}}, "Worker-1")

    main.popen.assert_not_called()


def test_link_with_a_missing_module_sends_the_vcon_to_the_dlq(main, records):
    chain = {
        "name": "missing_module_chain",
        "links": ["missing_link"],
        "storages": [],
        "egress_lists": [],
        "ingress_lists": ["missing_ingress"],
    }
    config = {"links": {"missing_link": {"module": MISSING, "pip_name": "some-package", "options": {}}}}
    queue = MagicMock()

    with (
        patch.object(main, "config", config),
        patch("main.VconRedis", MagicMock()),
        patch("main.r", MagicMock()),
        patch("main.queue", queue),
        patch("main.retrieve_context", return_value=None),
        patch("main.Storage", MagicMock()),
    ):
        main._handle_vcon("Worker-1", "missing_ingress", VCON_UUID, chain)

    queue.enqueue_dlq.assert_called_once_with("missing_ingress", VCON_UUID)
    module_errors = [m for m in _at(records, logging.ERROR) if m.startswith(f"Module {MISSING}")]
    assert len(module_errors) == 1, module_errors
    assert "links entry missing_link" in module_errors[0]
    main.popen.assert_not_called()


def test_main_has_no_installer_left():
    """The decision is that the conserver never installs at run time. Guard against the code coming back."""
    import main

    assert not hasattr(main, "import_or_install")
    assert not hasattr(main, "subprocess")
