"""migrate_core_05 link: runs vcon-lib's migration on the stored vCon."""

import copy
from unittest.mock import patch

import pytest

from lib import server_vcon
from lib.vcon_redis import VconRedis
from links.migrate_core_05 import run

CREATED = "2026-11-20T10:00:00+00:00"
UUID = "01928e10-193e-8231-b9a2-279e0d16bc46"


TRANSFER = {
    "type": "transfer",
    "start": "2026-11-20T10:02:00+00:00",
    "transferee": 0,
    "transferor": 1,
    "transfer_target": 2,
    "original": 0,
    "target_dialog": 1,
}


def v04_as_the_api_stores_it(transfer=False):
    """A 0.4.0 vCon with the null and empty defaults the API model adds."""
    doc = {
        "vcon": "0.4.0",
        "uuid": UUID,
        "created_at": CREATED,
        "subject": None,
        "redacted": {},
        "appended": None,
        "group": [],
        "parties": [{"tel": "+15551230001"}, {"tel": "+15551230002"}, {"tel": "+15551230003"}],
        "dialog": [
            {
                "type": "recording",
                "start": CREATED,
                "duration": 30.0,
                "parties": [0, 1],
                "originator": 0,
                "mediatype": "audio/wav",
                "url": "https://example.com/a.wav",
                "content_hash": "sha512-" + "A" * 86,
                "alg": None,
                "mimetype": None,
                "party_history": [{"party": 1, "event": "join", "time": "2026-11-20T10:00:01+00:00"}],
            },
            {
                "type": "incomplete",
                "start": "2026-11-20T10:01:00+00:00",
                "parties": [0, 2],
                "originator": 0,
                "disposition": "no-answer",
                "duration": None,
                "url": None,
                "mimetype": None,
                "alg": None,
            },
        ],
        "analysis": [{"type": "summary", "dialog": 0, "vendor": "x", "encoding": "none", "body": "ok"}],
        "attachments": [{"purpose": "tags", "encoding": "json", "body": '["source:api"]'}],
    }
    if transfer:
        doc["dialog"].append(copy.deepcopy(TRANSFER))
    return doc


@pytest.fixture
def store():
    """Patch VconRedis reads and writes; keep the real write-path pass."""
    state = {"doc": None, "writes": []}

    def get_vcon_dict(self, vcon_id):
        return copy.deepcopy(state["doc"])

    def store_vcon_dict(self, vcon_dict, ttl=None):
        VconRedis._enforce_spec_on_write(vcon_dict)
        state["doc"] = copy.deepcopy(vcon_dict)
        state["writes"].append(state["doc"])

    with (
        patch.object(VconRedis, "get_vcon_dict", get_vcon_dict),
        patch.object(VconRedis, "store_vcon_dict", store_vcon_dict),
    ):
        yield state


def test_migrates_a_0_4_0_vcon(store):
    store["doc"] = v04_as_the_api_stores_it()

    assert run(UUID, "migrate") == UUID

    out = store["doc"]
    assert out["vcon"] == "0.5.0"
    assert out["sessions"] and out["events"]
    assert all(k not in out for k in ("subject", "redacted", "appended", "amended", "group"))
    assert all("originator" not in d and "party_history" not in d for d in out["dialog"])
    tags = next(a for a in out["attachments"] if a["purpose"] == "tags")
    assert tags["body"] == ["source:api"]
    assert len(out["sessions"]) == 1
    assert tags["session"] == 0  # the migration's T10c: the only Session
    assert tags["party"] == 0 and tags["start"] == CREATED and tags["mediatype"] == "application/json"
    errors, _ = server_vcon.validate(out)
    assert errors == []


def test_tags_get_every_session_when_the_migration_cannot_choose(store):
    store["doc"] = v04_as_the_api_stores_it(transfer=True)

    run(UUID, "migrate")

    out = store["doc"]
    assert len(out["sessions"]) == 3
    assert out["dialog"][2] == {}  # the transfer Dialog became Events
    assert any(e["type"] == "blind-transfer" for e in out["events"])
    tags = next(a for a in out["attachments"] if a["purpose"] == "tags")
    assert tags["session"] == [0, 1, 2]
    errors, _ = server_vcon.validate(out)
    assert errors == []


def test_logs_only_the_problems_left_after_completion(store):
    store["doc"] = v04_as_the_api_stores_it()
    with patch("links.migrate_core_05.logger") as logger:
        run(UUID, "migrate")
    assert logger.warning.call_count == 0
    summary = logger.info.call_args_list[0].args
    assert (summary[0] % summary[1:]).endswith("; 0 validation error(s) after completion)")


def test_a_legacy_tags_list_under_encoding_none_becomes_valid(store):
    doc = v04_as_the_api_stores_it()
    doc["attachments"] = [{"type": "tags", "body": ["legacy:1"], "encoding": "none"}]
    store["doc"] = doc

    run(UUID, "migrate")

    tags = store["doc"]["attachments"][0]
    assert tags["encoding"] == "json" and tags["mediatype"] == "application/json"
    assert tags["body"] == ["legacy:1"]
    assert server_vcon.validate(store["doc"])[0] == []


def test_keeps_a_lawful_basis_attachment_as_its_producer_scoped_it(store):
    doc = v04_as_the_api_stores_it()
    basis = {
        "purpose": "lawful_basis",
        "party": 0,
        "dialog": 0,
        "start": CREATED,
        "encoding": "json",
        "body": {"lawful_basis": "consent"},
    }
    doc["attachments"].append(copy.deepcopy(basis))
    store["doc"] = doc

    run(UUID, "migrate")

    out = store["doc"]
    assert [a for a in out["attachments"] if a["purpose"] == "lawful_basis"] == [basis]
    assert "lawful_basis" in out["extensions"]


def test_already_0_5_0_is_not_migrated_again(store):
    store["doc"] = v04_as_the_api_stores_it()
    run(UUID, "migrate")
    first = copy.deepcopy(store["doc"])

    with patch.object(server_vcon, "migrate_0_4_0_to_0_5_0") as migrate:
        assert run(UUID, "migrate") == UUID
    migrate.assert_not_called()
    assert store["doc"] == first


def test_legacy_0_0_1_is_brought_to_0_4_0_first(store):
    doc = v04_as_the_api_stores_it()
    doc["vcon"] = "0.0.1"
    doc["attachments"] = [{"type": "tags", "encoding": "json", "body": '["a:b"]'}]
    store["doc"] = doc

    run(UUID, "migrate")

    assert store["doc"]["vcon"] == "0.5.0"


def test_missing_vcon_halts_the_chain(store):
    store["doc"] = None
    assert run(UUID, "migrate") is None
    assert store["writes"] == []


@pytest.mark.parametrize("on_error, expected", [("continue", UUID), ("halt", None)])
def test_migration_error_follows_on_error(store, on_error, expected):
    store["doc"] = v04_as_the_api_stores_it()
    error = server_vcon.MigrationError("boom")
    with patch.object(server_vcon, "migrate_0_4_0_to_0_5_0", side_effect=error):
        assert run(UUID, "migrate", {"on_error": on_error}) == expected
    assert store["writes"] == []
    assert store["doc"]["vcon"] == "0.4.0"


def test_migration_error_can_go_to_the_dead_letter_queue(store):
    store["doc"] = v04_as_the_api_stores_it()
    with patch.object(server_vcon, "migrate_0_4_0_to_0_5_0", side_effect=server_vcon.MigrationError("boom")):
        with pytest.raises(server_vcon.MigrationError):
            run(UUID, "migrate", {"on_error": "raise"})


def test_unexpected_error_also_follows_on_error(store):
    store["doc"] = v04_as_the_api_stores_it()
    with patch.object(server_vcon, "migrate_0_4_0_to_0_5_0", side_effect=TypeError("bug")):
        assert run(UUID, "migrate", {}) == UUID


def test_strict_is_passed_through(store):
    store["doc"] = v04_as_the_api_stores_it()
    real = server_vcon.migrate_0_4_0_to_0_5_0
    with patch.object(server_vcon, "migrate_0_4_0_to_0_5_0", side_effect=real) as migrate:
        run(UUID, "migrate", {"strict": True})
    assert migrate.call_args.kwargs["strict"] is True


def test_bad_on_error_value_raises(store):
    store["doc"] = v04_as_the_api_stores_it()
    with pytest.raises(ValueError):
        run(UUID, "migrate", {"on_error": "ignore"})


def test_none_options_use_the_defaults(store):
    store["doc"] = v04_as_the_api_stores_it()
    assert run(UUID, "migrate", None) == UUID
    assert store["doc"]["vcon"] == "0.5.0"
