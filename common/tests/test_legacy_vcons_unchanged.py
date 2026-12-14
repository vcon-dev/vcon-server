"""vCons older than 0.5.0 come out of the server byte for byte as they did before vcon-lib.

``legacy_vcons_golden.json`` holds what the server's own ``Vcon`` class
(``common/vcon.py``, removed when the server moved to vcon-lib) produced for
each vCon in ``CORPUS`` under ``run_script``: the JSON after loading, after
every write a link makes, what the Redis write path stores, and what each
lookup returns. ``lib.server_vcon.Vcon`` must produce the same strings.

Regenerate the file only for a deliberate change to what the server writes for
older vCons, with ``write_golden(Vcon)``.
"""

import copy
import json
import logging
import pathlib
import warnings
from unittest.mock import patch

import pytest

import vcon as vcon_lib
from lib.server_vcon import Vcon
from lib.vcon_redis import VconRedis

GOLDEN = pathlib.Path(__file__).parent / "fixtures" / "legacy_vcons_golden.json"

T = "2024-03-01T12:00:00.000+00:00"


def _parties():
    return [{"tel": "+15551230001", "x_party_custom": "a"}, {"tel": "+15551230002", "role": "agent"}]


def _recording():
    return {
        "type": "recording",
        "start": T,
        "parties": [0, 1],
        "duration": 30,
        "mimetype": "audio/x-wav",
        "url": "https://example.com/a.wav",
        "x_dialog_custom": 1,
        "originator": 0,
    }


#: Older vCons in the shapes the server has stored or received. None of them
#: is 0.5.0. Synthetic data; only ``v040_lawful_basis`` carries a lawful basis.
CORPUS = {
    # What Vcon.build_new produced before the switch.
    "v001_build_new": {
        "uuid": "018e0000-0000-8000-8000-000000000001",
        "vcon": "0.0.1",
        "created_at": T,
        "redacted": {},
        "group": [],
        "parties": _parties(),
        "dialog": [_recording()],
        "attachments": [],
        "analysis": [],
    },
    # Keys out of order, custom keys, 0.4.0-era names, a stringified tags body.
    "v001_custom_keys": {
        "x_top": {"k": 1},
        "dialog": [_recording()],
        "parties": _parties(),
        "vcon": "0.0.1",
        "uuid": "018e0000-0000-8000-8000-000000000002",
        "created_at": T,
        "appended": {"uuid": "018e0000-0000-8000-8000-0000000000ff"},
        "attachments": [{"type": "tags", "body": '["a:1", "t:10:30:00"]', "encoding": "json"}],
        "analysis": [
            {"type": "transcript", "dialog": 0, "vendor": "v", "body": {"text": "hi"}, "encoding": "json", "x_an": 2}
        ],
    },
    # A dict tags body (CON-737) under the legacy type key.
    "v030_dict_tags": {
        "uuid": "018e0000-0000-8000-8000-000000000003",
        "vcon": "0.3.0",
        "created_at": T,
        "must_support": ["x"],
        "parties": _parties(),
        "dialog": [_recording()],
        "attachments": [{"type": "tags", "body": {"source": "siprec"}, "encoding": "json"}],
        "analysis": [],
    },
    # 0.4.0 with a list tags body, a lawful basis, and a bare-string analysis body.
    "v040_lawful_basis": {
        "uuid": "018e0000-0000-8000-8000-000000000004",
        "vcon": "0.4.0",
        "created_at": T,
        "parties": _parties(),
        "dialog": [_recording()],
        "attachments": [
            {"purpose": "tags", "body": ["a:1"], "encoding": "json", "dialog": 0},
            {"purpose": "lawful_basis", "body": {"lawful_basis": "consent"}, "encoding": "json", "dialog": 0},
        ],
        "analysis": [{"type": "summary", "dialog": 0, "vendor": "v", "body": "42"}],
    },
    # Analysis bodies that are JSON-looking strings with no encoding.
    "v001_unencoded_strings": {
        "uuid": "018e0000-0000-8000-8000-000000000005",
        "vcon": "0.0.1",
        "created_at": T,
        "parties": _parties(),
        "dialog": [_recording()],
        "attachments": [],
        "analysis": [
            {"type": "summary", "dialog": 0, "vendor": "v", "body": '{"a": 1}'},
            {"type": "score", "dialog": 0, "vendor": "v", "body": "true"},
        ],
    },
    # No vcon, no created_at: a producer that sent the bare minimum.
    "no_version": {
        "uuid": "018e0000-0000-8000-8000-000000000006",
        "parties": _parties(),
        "dialog": [_recording()],
        "attachments": [],
        "analysis": [],
    },
    # 0.4.0 with no parties and no dialog yet.
    "v040_empty": {
        "uuid": "018e0000-0000-8000-8000-000000000007",
        "vcon": "0.4.0",
        "created_at": T,
        "parties": [],
        "dialog": [],
        "attachments": [],
        "analysis": [],
    },
}


def run_script(cls, doc):
    """Load ``doc`` with ``cls``, make the writes links make, and record every result."""
    out = []

    def record(label, fn):
        try:
            out.append([label, repr(fn())])
        except Exception as e:  # recorded, so a change in what raises shows up too
            out.append([label, f"RAISE {type(e).__name__}: {e}"])

    v = cls(copy.deepcopy(doc))
    out.append(["load", v.to_json()])
    out.append(["load hash", v.hash])
    record("get_tag a", lambda: v.get_tag("a"))
    record("get_tag t", lambda: v.get_tag("t"))
    record("find_attachment_by_purpose tags", lambda: v.find_attachment_by_purpose("tags"))
    record("find_analysis_by_type summary", lambda: v.find_analysis_by_type("summary"))
    record("find_party_index", lambda: v.find_party_index("tel", "+15551230002"))
    record("find_dialog", lambda: v.find_dialog("type", "recording"))
    for i, entry in enumerate(v.analysis):
        record(f"decoded_body analysis {i}", lambda entry=entry: cls.decoded_body(entry))
    for i, entry in enumerate(v.attachments):
        record(f"with_decoded_body attachment {i}", lambda entry=entry: cls.with_decoded_body(entry))

    writes = [
        ("add_tag", lambda: v.add_tag("k", "v:1")),
        ("add_tag again", lambda: v.add_tag("k2", "x")),
        (
            "add_analysis dict body and extra",
            lambda: v.add_analysis(
                type="summary2", dialog=0, vendor="acme", body={"s": 1}, extra={"product": "p", "vendor_schema": {}}
            ),
        ),
        (
            "add_analysis str body",
            lambda: v.add_analysis(type="transcript2", dialog=[0], vendor="acme", body="text", encoding="none"),
        ),
        (
            "add_analysis json string body",
            lambda: v.add_analysis(type="j", dialog=0, vendor="acme", body='{"x": 1}', encoding="json"),
        ),
        ("add_attachment dict body", lambda: v.add_attachment(type="notes", body={"n": 1}, encoding="json", dialog=0)),
        ("add_attachment str body", lambda: v.add_attachment(type="raw", body="abc", encoding="none")),
        ("add_party", lambda: v.add_party({"name": "Cy", "x": 1})),
        (
            "add_dialog",
            lambda: v.add_dialog({"type": "text", "start": T, "parties": [2], "body": "b", "encoding": "none"}),
        ),
    ]
    for label, fn in writes:
        try:
            fn()
            out.append([label, v.to_json()])
        except Exception as e:
            out.append([label, f"RAISE {type(e).__name__}: {e}"])
    record("get_tag k", lambda: v.get_tag("k"))
    out.append(["hash", v.hash])

    stored = VconRedis._enforce_spec_on_write(v.to_dict())
    out.append(["stored", json.dumps(stored)])
    reloaded = cls(copy.deepcopy(stored))
    out.append(["reloaded", reloaded.to_json()])
    out.append(["reloaded hash", reloaded.hash])
    return out


def write_golden(cls):
    """Write ``GOLDEN`` from ``cls``. For a deliberate change only; see the module docstring."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        golden = {name: run_script(cls, doc) for name, doc in CORPUS.items()}
    GOLDEN.write_text(json.dumps(golden, indent=1) + "\n")


@pytest.fixture(scope="module")
def golden():
    return json.loads(GOLDEN.read_text())


def test_the_golden_file_covers_the_corpus(golden):
    assert set(golden) == set(CORPUS)
    assert not any(value.startswith("RAISE") for steps in golden.values() for _, value in steps)


@pytest.mark.parametrize("name", sorted(CORPUS))
def test_an_older_vcon_is_handled_byte_for_byte_as_before(name, golden):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        steps = run_script(Vcon, CORPUS[name])
    assert [label for label, _ in steps] == [label for label, _ in golden[name]]
    for (label, value), (_, expected) in zip(steps, golden[name]):
        assert value == expected, f"{name}: {label} differs from the server's previous output"


@pytest.mark.parametrize("name", sorted(CORPUS))
def test_loading_an_older_vcon_keeps_it_exactly(name):
    doc = CORPUS[name]
    v = Vcon(copy.deepcopy(doc))
    assert v.to_json() == json.dumps(doc)
    assert v.migration_report is None


def test_a_vcon_with_no_attachments_is_kept_and_takes_tags():
    # The previous class raised KeyError here; loading must still add nothing.
    doc = {"uuid": "018e0000-0000-8000-8000-000000000008", "parties": _parties(), "dialog": [_recording()]}
    v = Vcon(copy.deepcopy(doc))
    assert v.to_json() == json.dumps(doc)
    v.add_tag("k", "v")
    assert v.get_tag("k") == "v"
    assert v.attachments[0]["body"] == '["k:v"]'


def test_a_signed_vcon_is_kept_exactly():
    doc = {"payload": "eyJ2Y29uIjoiMC40LjAifQ", "signatures": [{"protected": "e30", "signature": "c2ln"}]}
    assert Vcon(copy.deepcopy(doc)).to_json() == json.dumps(doc)


def test_vcon_lib_would_have_changed_them():
    # Why the server holds older vCons itself: vcon-lib's loader reorders keys
    # and fills in created_at, so the stored bytes and Vcon.hash would change.
    logging.getLogger("vcon").setLevel(logging.ERROR)
    doc = CORPUS["no_version"]
    lib = vcon_lib.vcon.Vcon(copy.deepcopy(doc))
    assert "created_at" in lib.vcon_dict
    assert lib.to_json() != Vcon(copy.deepcopy(doc)).to_json()


def test_storing_a_vcon_vcon_lib_migrated_on_load_is_refused():
    # Only code that reaches past vcon.Vcon to vcon-lib's own class gets here.
    migrated = vcon_lib.vcon.Vcon(copy.deepcopy(CORPUS["v040_lawful_basis"]))
    assert migrated.vcon == "0.5.0" and migrated.migration_report is not None
    with patch("lib.vcon_redis.json_set") as json_set:
        with pytest.raises(ValueError, match="migrated from 0.4.0"):
            VconRedis().store_vcon(migrated)
    json_set.assert_not_called()


def test_storing_the_server_vcon_of_an_older_vcon_keeps_its_version():
    with patch("lib.vcon_redis.json_set") as json_set:
        VconRedis().store_vcon(Vcon(copy.deepcopy(CORPUS["v040_lawful_basis"])))
    stored = json_set.call_args.args[2]
    assert stored["vcon"] == "0.4.0" and "sessions" not in stored
