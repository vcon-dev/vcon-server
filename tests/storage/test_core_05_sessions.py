"""Storage backends index core-05 Sessions where they index Dialogs, and skip placeholder Dialogs."""

from datetime import datetime
from unittest.mock import MagicMock, patch

import storage.elasticsearch as es_storage
import storage.mongo as mongo_storage
import storage.utopia as utopia
from lib.server_vcon import Vcon

START = "2026-11-20T10:00:00+00:00"

V05 = {
    "vcon": "0.5.0",
    "uuid": "01928e10-193e-8231-b9a2-279e0d16bc47",
    "created_at": START,
    "parties": [{"name": "Ann"}, {"name": "Bob"}, {"name": "Cy"}],
    "sessions": [
        {"start": START, "duration": 180, "parties": [0, 1, 2], "dialog": [0, 2]},
        {"start": "2026-11-20T10:05:00+00:00", "parties": [0, 1], "dialog": [2]},
    ],
    "dialog": [
        {"type": "recording", "start": START, "duration": 30, "parties": [0]},
        {},
        {"type": "text", "start": "2026-11-20T10:05:00+00:00", "parties": [1], "encoding": "none", "body": "hi"},
    ],
    "events": [{"type": "join", "time": START, "sessions": 0, "party": 2}],
    "analysis": [],
    "attachments": [],
}


def _es_save(doc):
    vcon = MagicMock()
    vcon.to_dict.return_value = doc
    vcon.find_attachment_by_purpose.return_value = None
    with patch.object(es_storage, "VconRedis") as redis_cls, patch.object(es_storage, "elasticsearch") as es_lib:
        redis_cls.return_value.get_vcon.return_value = vcon
        es = es_lib.Elasticsearch.return_value
        es_storage.save(doc["uuid"], {"url": "http://es:9200", "username": "u", "password": "p"})
    return [(c.kwargs["index"], c.kwargs["id"], c.kwargs["document"]) for c in es.index.call_args_list]


def test_elasticsearch_indexes_sessions_and_skips_placeholder_dialogs():
    calls = _es_save({**V05, "parties": [], "dialog": list(V05["dialog"])})
    sessions = [(i, d) for idx, i, d in calls if idx == "vcon_sessions"]
    dialogs = [i for idx, i, _ in calls if idx == "vcon_dialog"]
    assert [i for i, _ in sessions] == [f"{V05['uuid']}_0", f"{V05['uuid']}_1"]
    assert sessions[0][1]["parties"] == [0, 1, 2] and sessions[0][1]["vcon_id"] == V05["uuid"]
    assert dialogs == [f"{V05['uuid']}_0", f"{V05['uuid']}_2"]  # dialog[1] is {}


def test_elasticsearch_started_at_skips_a_placeholder_first_dialog():
    doc = {**V05, "parties": [], "dialog": [{}, {"type": "text", "start": "2026-01-01T00:00:00Z"}]}
    calls = _es_save(doc)
    assert {d["started_at"] for _, _, d in calls} == {"2026-01-01T00:00:00Z"}


def test_elasticsearch_indexes_a_0_5_0_vcon_with_sessions_but_no_dialog():
    calls = _es_save({**V05, "parties": [], "dialog": []})
    assert [idx for idx, _, _ in calls] == ["vcon_sessions", "vcon_sessions"]
    assert calls[0][2]["started_at"] == START


def test_elasticsearch_still_skips_a_vcon_with_no_dialog_and_no_sessions():
    assert (
        _es_save({"uuid": "x", "vcon": "0.4.0", "dialog": [], "parties": [], "attachments": [], "analysis": []}) == []
    )


def test_mongo_converts_session_starts_and_tolerates_placeholder_dialogs():
    out = mongo_storage.prepare_vcon_for_mongo(Vcon(V05))
    assert isinstance(out["sessions"][0]["start"], datetime)
    assert isinstance(out["sessions"][1]["start"], datetime)
    assert isinstance(out["dialog"][0]["start"], datetime)
    assert out["dialog"][1] == {}


def test_utopia_names_every_receiver_from_the_sessions():
    text, _ = utopia.render({**V05, "amended_from": {"uuid": "older-uuid"}})
    lines = text.splitlines()
    assert "On 2026-11-20 at 10:00, Ann, Bob and Cy were in the conversation, which lasted 180 seconds." in lines
    assert "On 2026-11-20 at 10:05, Ann and Bob were in the conversation." in lines
    assert "On 2026-11-20 at 10:00, Ann had a recorded call lasting 30 seconds." in lines
    assert "There was a conversation." not in lines  # the placeholder Dialog says nothing
    assert "amended from vCon older-uuid" in text


def test_utopia_dates_a_vcon_without_created_at_from_its_sessions():
    doc = {k: v for k, v in V05.items() if k != "created_at"}
    doc["dialog"] = []
    assert utopia.render(doc)[0].startswith("2026-11-20\n")
