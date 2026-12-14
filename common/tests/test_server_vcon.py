"""lib.server_vcon: the server's Vcon is vcon-lib's Vcon, with 0.4.0 kept as 0.4.0."""

import copy
import importlib.util
import json

import pytest

import settings
import vcon
from lib import server_vcon
from lib.server_vcon import Vcon

CREATED = "2026-11-20T10:00:00+00:00"

V04 = {
    "vcon": "0.4.0",
    "uuid": "01928e10-193e-8231-b9a2-279e0d16bc46",
    "created_at": CREATED,
    "parties": [{"tel": "+15551230001"}, {"tel": "+15551230002"}],
    "dialog": [
        {
            "type": "text",
            "start": CREATED,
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


def v05(**overrides):
    doc = server_vcon.migrate_0_4_0_to_0_5_0(V04).vcon
    doc.update(overrides)
    return doc


def test_import_vcon_is_vcon_lib():
    assert vcon.__file__.endswith("site-packages/vcon/__init__.py")
    assert issubclass(Vcon, vcon.vcon.Vcon) and Vcon is not vcon.vcon.Vcon
    assert hasattr(vcon, "migrate_0_4_0_to_0_5_0")


def test_the_name_vcon_vcon_is_the_server_class():
    # Links from other packages, and a downstream image's links, write
    # ``from vcon import Vcon``. Before the switch that was the server's class.
    from vcon import Vcon as AddOnVcon

    assert AddOnVcon is Vcon and vcon.Vcon is Vcon


def test_an_add_on_link_that_copies_a_0_4_0_vcon_keeps_it_0_4_0():
    # A downstream redact link: vcon.Vcon(original.to_dict()), then store_vcon.
    copied = vcon.Vcon(Vcon(V04).to_dict())
    copied.vcon_dict["redacted"] = {"uuid": V04["uuid"]}
    assert copied.vcon == "0.4.0" and copied.migration_report is None
    assert copied.to_dict() == {**V04, "redacted": {"uuid": V04["uuid"]}}


def test_an_add_on_link_can_build_a_new_vcon_with_dict_parties():
    # A downstream attempt-log link: build_new, add_party with dicts, add_tag.
    v = vcon.Vcon.build_new()
    v.add_party({"tel": "+15551230001"})
    v.add_tag(tag_name="attempt_log", tag_value="2026-11-25")
    assert v.vcon == "0.0.1" and "sessions" not in v.vcon_dict
    assert v.parties == [{"tel": "+15551230001"}] and v.get_tag("attempt_log") == "2026-11-25"


def _fresh_settings():
    """A new copy of common/settings.py, read from the current environment."""
    spec = importlib.util.spec_from_file_location("settings_copy", settings.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _domain_bits(uuid_str):
    # The last group is the low 48 bits of the domain hash; time, version and
    # variant never reach it.
    return uuid_str.rsplit("-", 1)[-1]


def test_build_new_hashes_conserver_io_when_vcon_uuid8_domain_is_unset(monkeypatch):
    monkeypatch.delenv("VCON_UUID8_DOMAIN", raising=False)
    domain = _fresh_settings().VCON_UUID8_DOMAIN
    assert domain == "conserver.io"
    monkeypatch.setattr(settings, "VCON_UUID8_DOMAIN", domain)
    assert _domain_bits(Vcon.build_new().uuid) == _domain_bits(Vcon.uuid8_domain_name("conserver.io"))


def test_build_new_hashes_vcon_uuid8_domain_when_it_is_set(monkeypatch):
    monkeypatch.setenv("VCON_UUID8_DOMAIN", "example.org")
    domain = _fresh_settings().VCON_UUID8_DOMAIN
    assert domain == "example.org"
    monkeypatch.setattr(settings, "VCON_UUID8_DOMAIN", domain)
    bits = _domain_bits(Vcon.build_new().uuid)
    assert bits == _domain_bits(Vcon.uuid8_domain_name("example.org"))
    assert bits != _domain_bits(Vcon.uuid8_domain_name("conserver.io"))


def test_lib_version_is_at_least_1_0_6():
    major, minor, patch = (int(x) for x in server_vcon.lib_version().split(".")[:3])
    assert (major, minor, patch) >= (1, 0, 6)


def test_a_0_4_0_vcon_is_not_migrated_on_load():
    v = Vcon(V04)
    assert v.vcon == "0.4.0" and "sessions" not in v.vcon_dict
    assert v.dialog[0]["originator"] == 0
    assert v.migration_report is None
    assert Vcon.build_from_json(json.dumps(V04)).vcon == "0.4.0"


def test_plain_vcon_lib_would_migrate_it():
    # The reason the server subclass exists: vcon-lib migrates on load by default.
    assert vcon.vcon.Vcon(copy.deepcopy(V04)).vcon == "0.5.0"


def test_the_callers_dict_is_not_changed():
    doc = {"uuid": "x", "vcon": "0.5.0", "parties": []}
    Vcon(doc)
    assert doc == {"uuid": "x", "vcon": "0.5.0", "parties": []}


def test_a_json_string_is_coerced():
    assert Vcon(json.dumps(V04)).uuid == V04["uuid"]
    assert Vcon("not json").vcon_dict.get("uuid") is None


def test_migrate_returns_a_0_5_0_vcon_and_a_report():
    result = server_vcon.migrate_0_4_0_to_0_5_0(V04)
    assert result.vcon["vcon"] == "0.5.0"
    assert result.vcon["sessions"][0]["parties"] == [0, 1]
    assert result.vcon["dialog"][0]["parties"] == [0]  # contributors only
    assert "originator" not in result.vcon["dialog"][0]
    assert V04["vcon"] == "0.4.0"  # input untouched
    assert isinstance(result.report.summary(), str)


def test_migration_error_is_catchable():
    with pytest.raises(server_vcon.MigrationError):
        server_vcon.migrate_0_4_0_to_0_5_0(v05())


def test_extensions_in_use_and_validate():
    doc = v05()
    assert server_vcon.extensions_in_use(doc) == set()
    doc["analysis"].append({"type": "wtf_transcription", "vendor": "x", "dialog": 0, "encoding": "json", "body": {}})
    assert server_vcon.extensions_in_use(doc) == {"wtf_transcription"}
    errors, _warnings = server_vcon.validate(doc)
    assert isinstance(errors, list)


def test_add_analysis_takes_the_server_extra_dict_and_jsons_a_dict_body():
    v = Vcon(V04)
    v.add_analysis(type="summary", dialog=0, vendor="x", body={"a": 1}, extra={"product": "p", "vendor_schema": {}})
    entry = v.analysis[-1]
    assert entry["encoding"] == "json" and entry["product"] == "p" and entry["vendor_schema"] == {}
    assert "extra" not in entry


def test_add_analysis_without_dialog():
    v = Vcon(v05())
    v.add_analysis(type="summary", vendor="x", body="text")
    assert "dialog" not in v.analysis[-1]


def test_add_attachment_takes_type_or_purpose():
    v = Vcon(V04)
    v.add_attachment(type="notes", body="hi", dialog=0)
    assert v.attachments[-1] == {"type": "notes", "body": "hi", "encoding": "none", "dialog": 0}

    v = Vcon(v05())  # one Session
    v.add_attachment("notes", body={"a": 1})
    att = v.attachments[-1]
    assert att["purpose"] == "notes" and att["session"] == 0 and att["encoding"] == "json"
    assert att["mediatype"] == "application/json" and att["start"] == CREATED


def test_add_attachment_on_several_sessions_without_scope_warns_instead_of_raising(monkeypatch):
    doc = v05()
    doc["sessions"].append({})
    v = Vcon(doc)
    warned = []
    monkeypatch.setattr(server_vcon._logger, "warning", lambda *a, **k: warned.append(a))
    v.add_attachment(type="notes", body="hi")
    assert "session" not in v.attachments[-1] and warned


def test_add_party_and_add_dialog_take_dicts():
    v = Vcon(v05())
    v.add_party({"name": "Cy", "x_custom": 1})
    assert v.parties[-1] == {"name": "Cy", "x_custom": 1}
    index = v.add_dialog({"type": "text", "start": CREATED, "parties": [2], "body": "b", "encoding": "none"}, session=0)
    assert v.sessions[0]["dialog"][-1] == index == len(v.dialog) - 1


def test_get_tag_keeps_a_value_with_colons():
    v = Vcon(v05())
    v.add_tag("seen_at", "10:30:00")
    assert v.get_tag("seen_at") == "10:30:00"


def test_add_tag_on_0_5_0_is_vcon_libs_shape():
    v = Vcon(v05())
    v.add_tag("a", "1")
    v.add_tag("b", "2")
    tags = v.find_attachment_by_purpose("tags")
    assert tags["body"] == ["a:1", "b:2"] and tags["encoding"] == "json"
    assert tags["party"] == 0 and tags["session"] == [0] and tags["start"] == CREATED
    assert tags["mediatype"] == "application/json"


def test_add_tag_on_0_5_0_keeps_a_dict_body_and_finds_a_legacy_type_key():
    doc = v05(attachments=[{"type": "tags", "body": {"source": "siprec"}, "encoding": "json"}])
    v = Vcon(doc)
    v.add_tag("a", "1")
    tags = v.attachments[0]
    assert tags["purpose"] == "tags" and "type" not in tags
    assert tags["body"] == ["source:siprec", "a:1"]
    assert tags["party"] == 0 and tags["session"] == [0]


def test_add_tag_on_0_5_0_without_parties_omits_party():
    v = Vcon(v05(parties=[]))
    v.add_tag("a", "1")
    tags = v.find_attachment_by_purpose("tags")
    assert "party" not in tags and tags["body"] == ["a:1"]


def test_add_tag_on_0_4_0_keeps_the_0_4_0_shape():
    v = Vcon(V04)
    v.add_tag("a", "1")
    v.add_tag("b", "2")
    tags = v.find_attachment_by_purpose("tags")
    assert tags["body"] == json.dumps(["a:1", "b:2"]) and tags["dialog"] == 0
    assert "sessions" not in v.vcon_dict and v.get_tag("b") == "2"


def test_0_4_0_properties_read_the_0_4_0_names():
    v = Vcon({**V04, "redacted": {"uuid": "r"}, "appended": {"uuid": "a"}})
    assert v.redacted == {"uuid": "r"} and v.appended == {"uuid": "a"}
    assert len(v.hash) == 64
