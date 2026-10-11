"""Ingress round-trip: what POST /vcon and POST /vcon/external-ingress store
in Redis must be what the client sent.

Measured against a live server on 2026-10-11: the stored vCon gained
``parties[].tel: null``, ``dialog[].url/mimetype/alg: null``,
``appended: null``, ``redacted: {}`` and ``group: []`` (pydantic defaults
for fields the client never sent), and ``created_at`` lost its sub-
microsecond digits. draft-ietf-vcon-vcon-core-04 refuses null for
``tel``/``url``/``amended`` and requires ``type`` inside ``redacted``.
"""

import copy
import json
from unittest.mock import AsyncMock, MagicMock, patch

import api
import pytest
from fastapi.testclient import TestClient
from settings import CONSERVER_HEADER_NAME
from vcon import Vcon as LinkVcon

INGRESS = "roundtrip_ingress"
KEY = "roundtrip-key"


def _sent_vcon():
    """A vCon shaped like the sipnab vCons measured on 2026-10-11.

    No ``tel`` on any party, no ``url``/``alg``/``mimetype`` on the dialog,
    no ``appended``/``redacted``/``group``, and a nanosecond ``created_at``.
    """
    return {
        "vcon": "0.4.0",
        "uuid": "01a12bfe-ec95-825d-a7d3-9e9984955096",
        "created_at": "2026-10-11T17:27:00.273606593+00:00",
        "subject": "SIP call ietf-call1-1-1@172.31.78.11",
        "extensions": ["sip-signaling", "CC"],
        "parties": [
            {"sip": "sip:alice@example.invalid", "validation": "none", "name": "alice"},
            {"sip": "sip:bob@example.invalid", "validation": "none"},
        ],
        "dialog": [
            {
                "type": "recording",
                "start": "2026-10-11T17:24:49.537247+00:00",
                "duration": 120.0,
                "parties": [0, 1],
                "mediatype": "audio/x-wav",
                "encoding": "base64url",
                "body": "UklGRg",
            }
        ],
        "attachments": [
            {
                "purpose": "sip-message-trace",
                "party": 1,
                "dialog": 0,
                "start": "2026-10-11T17:24:49.429870+00:00",
                "mediatype": "application/json",
                "encoding": "json",
                "body": "[]",
            }
        ],
        "analysis": [
            {
                "type": "report",
                "dialog": 0,
                "vendor": "sipnab",
                "mediatype": "application/json",
                "encoding": "json",
                "body": "{}",
            }
        ],
    }


def _minimal_vcon():
    """Only the two members core-04 requires, plus the syntax version."""
    return {
        "vcon": "0.4.0",
        "uuid": "01a12c00-e68e-8eb0-b3b9-738ce8091d76",
        "created_at": "2026-10-11T17:29:10.685747901Z",
    }


@pytest.fixture
def fake_redis():
    """Async Redis double that records what the API stored (the JSON text it
    SETs, as ordinary Redis document storage keeps it)."""
    stored = {}

    async def set_(key, payload, **kwargs):
        stored[key] = json.loads(payload)

    mock_redis = MagicMock()
    mock_redis.set = AsyncMock(side_effect=set_)
    mock_redis.expire = AsyncMock()
    mock_redis.sadd = AsyncMock()
    mock_redis.rpush = AsyncMock()
    mock_redis.zadd = AsyncMock()
    previous = getattr(api, "redis_async", None)
    api.redis_async = mock_redis
    try:
        yield mock_redis, stored
    finally:
        api.redis_async = previous


def _post_external(vcon):
    with patch("config.Configuration.get_ingress_auth", return_value={INGRESS: KEY}):
        return TestClient(api.app).post(
            f"/vcon/external-ingress?ingress_list={INGRESS}",
            json=vcon,
            headers={CONSERVER_HEADER_NAME: KEY},
        )


def _post_internal(vcon):
    with patch.object(api, "api_keys", [KEY]):
        return TestClient(api.app).post(
            "/vcon", json=vcon, headers={CONSERVER_HEADER_NAME: KEY}
        )


POSTERS = {"external-ingress": (_post_external, 204), "post_vcon": (_post_internal, 201)}


@pytest.mark.parametrize("route", sorted(POSTERS))
def test_stored_vcon_equals_sent_vcon(fake_redis, route):
    post, status = POSTERS[route]
    sent = _sent_vcon()
    response = post(copy.deepcopy(sent))
    assert response.status_code == status, response.text
    _, stored = fake_redis
    assert stored[f"vcon:{sent['uuid']}"] == sent


@pytest.mark.parametrize("route", sorted(POSTERS))
def test_no_null_or_default_members_added(fake_redis, route):
    post, status = POSTERS[route]
    sent = _sent_vcon()
    assert post(sent).status_code == status
    _, stored = fake_redis
    got = stored[f"vcon:{sent['uuid']}"]
    for member in ("appended", "amended", "redacted", "group"):
        assert member not in got, member
    for party in got["parties"]:
        assert "tel" not in party
    for dialog in got["dialog"]:
        for member in ("url", "mimetype", "alg"):
            assert member not in dialog, member


@pytest.mark.parametrize("route", sorted(POSTERS))
def test_created_at_string_is_stored_unchanged(fake_redis, route):
    post, status = POSTERS[route]
    sent = _sent_vcon()
    assert post(sent).status_code == status
    _, stored = fake_redis
    assert stored[f"vcon:{sent['uuid']}"]["created_at"] == "2026-10-11T17:27:00.273606593+00:00"


def test_created_at_still_drives_the_sorted_set_score(fake_redis):
    sent = _sent_vcon()
    assert _post_external(sent).status_code == 204
    redis, _ = fake_redis
    # 2026-10-11T17:27:00Z as Unix seconds.
    redis.zadd.assert_awaited_once()
    args = redis.zadd.await_args.args
    assert args[1] == {f"vcon:{sent['uuid']}": 1791739620}


@pytest.mark.parametrize(
    "bad", ["not-a-date", "2026-13-11T17:27:00Z", "2026-10-11T17:27:60Z", None]
)
def test_created_at_is_still_validated(fake_redis, bad):
    sent = _sent_vcon()
    sent["created_at"] = bad
    assert _post_external(sent).status_code == 422


def test_created_at_non_rfc3339_input_is_normalized_as_before(fake_redis):
    # Pydantic accepts a Unix epoch; the stored value stays the ISO form the
    # server always produced for such input (only valid RFC 3339 strings are
    # kept verbatim).
    sent = _sent_vcon()
    sent["created_at"] = 1791739620
    assert _post_external(sent).status_code == 204
    _, stored = fake_redis
    assert stored[f"vcon:{sent['uuid']}"]["created_at"] == "2026-10-11T17:27:00+00:00"


@pytest.mark.parametrize("route", sorted(POSTERS))
def test_vcon_without_arrays_gets_only_empty_arrays(fake_redis, route):
    # parties/dialog/analysis/attachments are the four members the server's
    # own readers index directly (common/vcon.py, storage backends, links), so
    # the server adds them as empty arrays when absent -- an empty array is
    # valid core-04. Nothing else is added.
    post, status = POSTERS[route]
    sent = _minimal_vcon()
    assert post(copy.deepcopy(sent)).status_code == status
    _, stored = fake_redis
    expected = dict(sent, parties=[], dialog=[], analysis=[], attachments=[])
    assert stored[f"vcon:{sent['uuid']}"] == expected


def test_vcon_without_arrays_works_through_the_tag_link(fake_redis):
    from links.tag import run

    sent = _minimal_vcon()
    assert _post_external(sent).status_code == 204
    _, stored = fake_redis
    stored_dict = stored[f"vcon:{sent['uuid']}"]
    with patch("links.tag.VconRedis") as vcon_redis_cls:
        vcon_redis_cls.return_value.get_vcon.return_value = LinkVcon(stored_dict)
        assert run(sent["uuid"], "tag", {"tags": ["a:1"]}) == sent["uuid"]
        tagged = vcon_redis_cls.return_value.store_vcon.call_args.args[0]
    assert tagged.get_tag("a") == "1"


def test_client_sent_values_are_kept_including_explicit_null(fake_redis):
    # exclude_unset (not exclude_none): a member the client did send is kept
    # exactly, so the server never drops data it was given.
    sent = _sent_vcon()
    sent["parties"][0]["tel"] = "+15551234567"
    sent["parties"][1]["tel"] = None
    sent["dialog"][0]["alg"] = "SHA-512"
    assert _post_external(copy.deepcopy(sent)).status_code == 204
    _, stored = fake_redis
    assert stored[f"vcon:{sent['uuid']}"] == sent
