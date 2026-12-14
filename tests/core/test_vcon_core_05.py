"""lib.server_vcon on core-05 (syntax 0.5.0) and core-04 (0.4.0) vCons."""

import json
from unittest.mock import patch

import pytest

from lib import server_vcon
from lib.server_vcon import Vcon

CREATED = "2026-11-20T10:00:00+00:00"


def v04(dialogs=1, parties=2):
    return Vcon(
        {
            "vcon": "0.4.0",
            "uuid": "01928e10-193e-8231-b9a2-279e0d16bc46",
            "created_at": CREATED,
            "parties": [{"tel": f"+1555123000{i}"} for i in range(parties)],
            "dialog": [{"type": "recording", "start": CREATED, "parties": [0, 1]} for _ in range(dialogs)],
            "analysis": [],
            "attachments": [],
        }
    )


def v05(sessions=2, parties=2):
    return Vcon(
        {
            "vcon": "0.5.0",
            "uuid": "01928e10-193e-8231-b9a2-279e0d16bc47",
            "created_at": CREATED,
            "parties": [{"tel": f"+1555123000{i}"} for i in range(parties)],
            "sessions": [{"start": CREATED, "parties": [0, 1], "dialog": [0]} for _ in range(sessions)],
            "dialog": [{"type": "recording", "start": CREATED, "parties": [0]}] if sessions else [],
            "analysis": [],
            "attachments": [],
        }
    )


@pytest.mark.parametrize(
    "doc, expected",
    [
        ({"vcon": "0.5.0"}, True),
        ({"vcon": "0.4.0"}, False),
        ({"vcon": "0.4.0", "sessions": []}, False),  # the declared version wins
        ({}, False),
        ({"sessions": []}, True),  # vcon is optional in 0.5.0
        ({"events": []}, True),
        ({"redacted_from": {}}, True),
        ({"vcon": "0.0.1", "sessions": [{}]}, True),  # an egress copy read back
        ({"vcon": "0.0.1"}, False),
        ("not a dict", False),
    ],
)
def test_is_core_05(doc, expected):
    assert server_vcon.is_core_05(doc) is expected


def test_sessions_and_events_accessors():
    v = v05(sessions=1)
    v.vcon_dict["events"] = [{"type": "join", "time": CREATED, "sessions": 0, "party": 1}]
    assert v.is_core_05
    assert len(v.sessions) == 1 and len(v.events) == 1
    assert v04().sessions == [] and v04().events == []


def test_add_tag_on_0_4_0_scopes_to_dialog_0_and_keeps_string_body():
    v = v04()
    v.add_tag("a", "1")
    v.add_tag("b", "2")
    tags = v.find_attachment_by_purpose("tags")
    assert tags["body"] == json.dumps(["a:1", "b:2"])
    assert tags["encoding"] == "json"
    assert tags["mediatype"] == "application/json"
    assert tags["start"] == CREATED
    assert tags["party"] == 0
    assert tags["dialog"] == 0
    assert "session" not in tags
    assert v.get_tag("b") == "2"


def test_add_tag_on_0_4_0_without_dialog_sets_no_scope():
    v = v04(dialogs=0)
    v.add_tag("a", "1")
    tags = v.find_attachment_by_purpose("tags")
    assert "dialog" not in tags and "session" not in tags


def test_add_tag_on_0_5_0_scopes_to_every_session_with_a_json_body():
    v = v05(sessions=2)
    v.add_tag("a", "1")
    v.add_tag("b", "2")
    tags = v.find_attachment_by_purpose("tags")
    assert tags["body"] == ["a:1", "b:2"]
    assert tags["session"] == [0, 1]
    assert "dialog" not in tags
    assert tags["party"] == 0 and tags["start"] == CREATED and tags["mediatype"] == "application/json"
    assert v.get_tag("a") == "1"


def test_add_tag_on_0_5_0_without_sessions_adds_a_placeholder_session():
    v = v05(sessions=0)
    v.add_tag("a", "1")
    assert v.sessions == [{}]
    assert v.find_attachment_by_purpose("tags")["session"] == [0]


def test_add_tag_completes_an_existing_unscoped_tags_attachment():
    v = v05(sessions=1)
    v.vcon_dict["attachments"].append({"purpose": "tags", "encoding": "json", "body": json.dumps(["old:1"])})
    v.add_tag("new", "2")
    tags = v.find_attachment_by_purpose("tags")
    assert tags["body"] == ["old:1", "new:2"]
    assert tags["session"] == [0]


def test_add_tag_keeps_a_scope_the_producer_set():
    v = v05(sessions=2)
    v.vcon_dict["attachments"].append({"purpose": "tags", "encoding": "json", "body": [], "dialog": 0, "party": 1})
    v.add_tag("a", "1")
    tags = v.find_attachment_by_purpose("tags")
    assert tags["dialog"] == 0 and tags["party"] == 1 and "session" not in tags


def test_add_tag_without_parties_sets_no_party():
    v = v05(sessions=1, parties=0)
    v.add_tag("a", "1")
    assert "party" not in v.find_attachment_by_purpose("tags")


def test_add_attachment_on_0_5_0_uses_purpose_and_the_only_session():
    v = v05(sessions=1)
    v.add_attachment(body={"k": "v"}, type="note", party=1, mediatype="application/json")
    att = v.vcon_dict["attachments"][-1]
    assert att == {
        "purpose": "note",
        "body": {"k": "v"},
        "encoding": "json",
        "mediatype": "application/json",
        "start": CREATED,  # vcon-lib defaults start to created_at
        "party": 1,
        "session": 0,
    }


def test_add_attachment_on_0_5_0_with_several_sessions_does_not_guess():
    v = v05(sessions=2)
    with patch.object(server_vcon._logger, "warning") as warning:
        v.add_attachment(body="x", type="note")
    att = v.vcon_dict["attachments"][-1]
    assert "session" not in att and "dialog" not in att
    warning.assert_called_once()


def test_add_attachment_writes_an_explicit_scope_on_either_version():
    v = v04()
    v.add_attachment(body="x", type="note", dialog=0, party=0, start=CREATED)
    att = v.vcon_dict["attachments"][-1]
    assert att["type"] == "note" and att["dialog"] == 0 and att["party"] == 0 and att["start"] == CREATED
    w = v05(sessions=2)
    w.add_attachment(body="x", type="note", session=[0, 1])
    assert w.vcon_dict["attachments"][-1]["session"] == [0, 1]
