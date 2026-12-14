"""VconRedis._enforce_spec_on_write keeps 0.5.0 vCons on 0.5.0 and 0.4.0 on 0.4.0."""

import copy

from lib.vcon_redis import VconRedis

CREATED = "2026-11-20T10:00:00+00:00"

V05 = {
    "vcon": "0.5.0",
    "uuid": "01928e10-193e-8231-b9a2-279e0d16bc47",
    "created_at": CREATED,
    "parties": [{"tel": "+15551230001"}, {"tel": "+15551230002"}],
    "sessions": [{"start": CREATED, "parties": [0, 1], "dialog": [0, 1]}],
    "dialog": [{"type": "recording", "start": CREATED, "parties": [0]}, {}],
    "analysis": [],
    "attachments": [],
}


def enforce(doc):
    return VconRedis._enforce_spec_on_write(copy.deepcopy(doc))


def test_0_5_0_is_not_stamped_0_4_0():
    out = enforce(V05)
    assert out["vcon"] == "0.5.0"
    assert out["dialog"][1] == {}  # placeholder Dialog stays empty
    assert out["sessions"] == V05["sessions"]


def test_0_5_0_without_vcon_gets_0_5_0():
    doc = copy.deepcopy(V05)
    del doc["vcon"]
    assert enforce(doc)["vcon"] == "0.5.0"


def test_0_4_0_and_legacy_are_still_stamped_0_4_0():
    assert enforce({"vcon": "0.0.1", "uuid": "x", "dialog": []})["vcon"] == "0.4.0"
    assert enforce({"uuid": "x", "dialog": []})["vcon"] == "0.4.0"


def test_0_5_0_drops_api_defaults_and_nulls():
    doc = copy.deepcopy(V05)
    doc.update({"subject": None, "redacted": {}, "appended": None, "group": []})
    doc["dialog"][0].update({"url": None, "alg": None, "mimetype": None})
    doc["parties"][0]["tel"] = "+15551230001"
    doc["parties"][1]["mailto"] = None
    out = enforce(doc)
    for key in ("subject", "redacted", "appended", "amended", "group"):
        assert key not in out
    assert out["dialog"][0] == {"type": "recording", "start": CREATED, "parties": [0]}
    assert "mailto" not in out["parties"][1]


def test_0_5_0_keeps_a_populated_0_4_0_key_for_a_person_to_review():
    doc = copy.deepcopy(V05)
    doc["redacted"] = {"uuid": "abc"}
    assert enforce(doc)["redacted"] == {"uuid": "abc"}


def test_0_5_0_extensions_follow_the_content():
    doc = copy.deepcopy(V05)
    doc["extensions"] = ["vendor_ext"]
    doc["analysis"].append({"type": "wtf_transcription", "vendor": "x", "dialog": 0, "encoding": "json", "body": {}})
    doc["attachments"].append(
        {"purpose": "lawful_basis", "party": 0, "session": 0, "start": CREATED, "encoding": "json", "body": {}}
    )
    out = enforce(doc)
    assert out["extensions"] == ["vendor_ext", "lawful_basis", "wtf_transcription"]
    assert enforce(out)["extensions"] == out["extensions"]  # stable on rewrite


def test_0_5_0_without_extensions_in_use_gets_no_extensions_key():
    assert "extensions" not in enforce(V05)


def test_0_4_0_gets_no_extensions_pass():
    doc = {
        "vcon": "0.4.0",
        "uuid": "x",
        "dialog": [],
        "analysis": [{"type": "wtf_transcription", "vendor": "x", "dialog": 0, "encoding": "json", "body": {}}],
    }
    assert "extensions" not in enforce(doc)
