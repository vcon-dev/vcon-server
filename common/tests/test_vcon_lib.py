"""lib.vcon_lib loads the PyPI vcon package without disturbing common/vcon.py."""

import sys

import pytest

import vcon as server_vcon
from lib import vcon_lib

V04 = {
    "vcon": "0.4.0",
    "uuid": "01928e10-193e-8231-b9a2-279e0d16bc46",
    "created_at": "2026-11-20T10:00:00+00:00",
    "parties": [{"tel": "+15551230001"}, {"tel": "+15551230002"}],
    "dialog": [
        {
            "type": "text",
            "start": "2026-11-20T10:00:00+00:00",
            "parties": [0, 1],
            "originator": 0,
            "mediatype": "text/plain",
            "encoding": "none",
            "body": "hello",
        }
    ],
    "analysis": [],
    "attachments": [],
}


def test_package_is_vcon_lib_and_common_vcon_stays_importable():
    package = vcon_lib.package()
    assert package.__file__.endswith("site-packages/vcon/__init__.py")
    assert hasattr(package, "migrate_0_4_0_to_0_5_0")
    # The server's module is still what ``import vcon`` returns.
    assert sys.modules["vcon"] is server_vcon
    import vcon

    assert vcon is server_vcon
    assert vcon.Vcon.__module__ == "vcon" and hasattr(vcon, "is_core_05")
    assert vcon_lib.package() is package  # loaded once


def test_version_is_at_least_1_0_6():
    major, minor, patch = (int(x) for x in vcon_lib.version().split(".")[:3])
    assert (major, minor, patch) >= (1, 0, 6)


def test_migrate_returns_a_0_5_0_vcon_and_a_report():
    result = vcon_lib.migrate_0_4_0_to_0_5_0(V04)
    assert result.vcon["vcon"] == "0.5.0"
    assert result.vcon["sessions"][0]["parties"] == [0, 1]
    assert result.vcon["dialog"][0]["parties"] == [0]  # contributors only
    assert "originator" not in result.vcon["dialog"][0]
    assert V04["vcon"] == "0.4.0"  # input untouched
    assert isinstance(result.report.summary(), str)


def test_migration_error_is_catchable():
    migrated = vcon_lib.migrate_0_4_0_to_0_5_0(V04).vcon
    with pytest.raises(vcon_lib.migration_error()):
        vcon_lib.migrate_0_4_0_to_0_5_0(migrated)


def test_extensions_in_use_and_validate():
    doc = vcon_lib.migrate_0_4_0_to_0_5_0(V04).vcon
    assert vcon_lib.extensions_in_use(doc) == set()
    doc["analysis"].append({"type": "wtf_transcription", "vendor": "x", "dialog": 0, "encoding": "json", "body": {}})
    assert vcon_lib.extensions_in_use(doc) == {"wtf_transcription"}
    errors, _warnings = vcon_lib.validate(doc)
    assert isinstance(errors, list)


def test_lazy_submodules_resolve_after_load():
    vcon_lib.package()
    # vcon-lib imports its extensions inside functions; they must be cached.
    assert "vcon.extensions.lawful_basis" in sys.modules
    assert "vcon.extensions.wtf" in sys.modules
