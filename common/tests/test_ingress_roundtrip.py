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
    _, stored = fake_redis
    assert stored[f"vcon:{sent['uuid']}"] == sent


# --- Readers of the stored vCon ---------------------------------------------
# Before 62ba6b4 every DialogEntry/PartyEntry field was stored, as null when
# the client did not send it, so readers that index those keys with [] or test
# them with ``in`` relied on the null. These tests drive the readers with
# exactly what the API now stores.


def _stored_after_post(fake_redis, sent):
    assert _post_external(copy.deepcopy(sent)).status_code == 204
    _, stored = fake_redis
    return stored[f"vcon:{sent['uuid']}"]


def _signed_url_dialog(fake_redis, signature, **extra):
    sent = _sent_vcon()
    dialog = sent["dialog"][0]
    dialog.pop("body")
    dialog.pop("encoding")
    dialog["url"] = "https://media.example.invalid/a.wav"
    dialog["signature"] = signature
    dialog.update(extra)
    return _stored_after_post(fake_redis, sent)["dialog"][0]


def _get_file_content(module_name, dialog, content=b"RIFF"):
    import importlib

    module = importlib.import_module(f"links.{module_name}")
    response = MagicMock(status_code=200, content=content)
    with patch.object(module.requests, "get", return_value=response):
        return module.get_file_content(dialog)


WHISPER_LINKS = ["groq_whisper", "hugging_face_whisper"]


@pytest.mark.parametrize("module_name", WHISPER_LINKS)
def test_signed_url_dialog_without_alg_is_refused(fake_redis, module_name):
    # A dialog that carries a signature must be verified, or refused. Before
    # 62ba6b4 alg was stored as null, so the check ran and refused "None";
    # with alg absent, ``"signature" in d and "alg" in d`` was False and the
    # downloaded content came back unverified.
    dialog = _signed_url_dialog(fake_redis, "not-the-hash")
    assert "alg" not in dialog
    with pytest.raises(Exception, match="Unsupported hash algorithm: None"):
        _get_file_content(module_name, dialog)


@pytest.mark.parametrize("module_name", WHISPER_LINKS)
def test_signed_url_dialog_with_null_alg_is_refused(fake_redis, module_name):
    # 62ba6b4 keeps a member the client sent as null.
    dialog = _signed_url_dialog(fake_redis, "not-the-hash", alg=None)
    assert dialog["alg"] is None
    with pytest.raises(Exception, match="Unsupported hash algorithm: None"):
        _get_file_content(module_name, dialog)


@pytest.mark.parametrize("module_name", WHISPER_LINKS)
def test_signed_url_dialog_with_sha512_is_still_verified(fake_redis, module_name):
    import base64
    import hashlib

    good = base64.urlsafe_b64encode(hashlib.sha512(b"RIFF").digest()).decode()
    assert _get_file_content(
        module_name, _signed_url_dialog(fake_redis, good, alg="SHA-512")) == b"RIFF"
    with pytest.raises(Exception, match="File signature verification failed"):
        _get_file_content(
            module_name, _signed_url_dialog(fake_redis, "not-the-hash", alg="SHA-512"))


@pytest.mark.parametrize("module_name", WHISPER_LINKS)
def test_unsigned_url_dialog_is_returned(fake_redis, module_name):
    sent = _sent_vcon()
    sent["dialog"][0].pop("body")
    sent["dialog"][0].pop("encoding")
    sent["dialog"][0]["url"] = "https://media.example.invalid/a.wav"
    dialog = _stored_after_post(fake_redis, sent)["dialog"][0]
    assert _get_file_content(module_name, dialog) == b"RIFF"


def test_deepgram_skips_an_inline_recording_without_url(fake_redis):
    # sipnab sends type=recording with an inline body and no url. Before
    # 62ba6b4 url was stored as null and the link skipped the dialog; it must
    # still skip it, not raise KeyError and fail the chain.
    from links import deepgram_link

    sent = _sent_vcon()
    stored_dict = _stored_after_post(fake_redis, sent)
    assert "url" not in stored_dict["dialog"][0]
    with patch.object(deepgram_link, "VconRedis") as vcon_redis_cls, \
         patch.object(deepgram_link, "transcribe_dg") as transcribe:
        vcon_redis_cls.return_value.get_vcon.return_value = LinkVcon(stored_dict)
        result = deepgram_link.run(sent["uuid"], "deepgram", {"DEEPGRAM_KEY": "k"})
    assert result == sent["uuid"]
    transcribe.assert_not_called()


def test_elasticsearch_indexes_a_first_dialog_without_start(fake_redis):
    # core-04 section 4.3.2: "The start parameter is optional for the
    # "transfer" type Dialog Object". Before 62ba6b4 the API stored start as
    # null; now it is absent, and dialog[0]["start"] raised KeyError.
    from storage import elasticsearch as es_storage

    sent = _minimal_vcon()
    sent["parties"] = [{"name": "a"}]
    sent["dialog"] = [{"type": "transfer", "transferee": 0}]
    stored_dict = _stored_after_post(fake_redis, sent)
    assert "start" not in stored_dict["dialog"][0]
    opts = {"url": "http://es.example.invalid:9200", "username": "u", "password": "p"}
    with patch.object(es_storage, "VconRedis") as vcon_redis_cls, \
         patch.object(es_storage, "elasticsearch") as es_module:
        vcon_redis_cls.return_value.get_vcon.return_value = LinkVcon(stored_dict)
        es_storage.save(sent["uuid"], opts)
    indexed = {c.kwargs["index"]: c.kwargs["document"]
               for c in es_module.Elasticsearch.return_value.index.call_args_list}
    assert indexed["vcon_dialog"]["started_at"] is None
    assert indexed["vcon_dialog"]["type"] == "transfer"


# --- created_at letter case ---------------------------------------------------


@pytest.mark.parametrize("sent_created_at, stored_created_at", [
    # RFC 3339 section 5.6 NOTE allows lower-case t/z. core-04's Date type
    # (RFC 8620 section 1.4) requires upper case, and Python 3.12
    # datetime.fromisoformat (the server's own readers) rejects lower case.
    # Upper-casing keeps every digit the client sent.
    ("2026-10-11t17:27:00.273606593z", "2026-10-11T17:27:00.273606593Z"),
    ("2026-10-11T17:27:00z", "2026-10-11T17:27:00Z"),
    ("2026-10-11t17:27:00.273606593+00:00", "2026-10-11T17:27:00.273606593+00:00"),
])
@pytest.mark.parametrize("route", sorted(POSTERS))
def test_lower_case_t_and_z_are_upper_cased_not_truncated(
    fake_redis, route, sent_created_at, stored_created_at
):
    from datetime import datetime

    post, status = POSTERS[route]
    sent = _sent_vcon()
    sent["created_at"] = sent_created_at
    assert post(copy.deepcopy(sent)).status_code == status
    _, stored = fake_redis
    got = stored[f"vcon:{sent['uuid']}"]["created_at"]
    assert got == stored_created_at
    datetime.fromisoformat(got)


# --- duration ------------------------------------------------------------------


@pytest.mark.parametrize("duration, stored_json", [
    (120, "120"),
    (120.5, "120.5"),
    (120.0, "120.0"),
    (0, "0"),
])
@pytest.mark.parametrize("route", sorted(POSTERS))
def test_duration_is_stored_as_the_number_sent(fake_redis, route, duration, stored_json):
    # core-04 section 4.3.3: duration is "UnsignedInt" | "UnsignedFloat".
    # Python's 120 == 120.0, so the dict-equality tests above cannot see an
    # int turned into a float; compare the JSON text.
    post, status = POSTERS[route]
    sent = _sent_vcon()
    sent["dialog"][0]["duration"] = duration
    assert post(copy.deepcopy(sent)).status_code == status
    _, stored = fake_redis
    assert json.dumps(stored[f"vcon:{sent['uuid']}"]["dialog"][0]["duration"]) == stored_json


@pytest.mark.parametrize("duration", [-1, -0.5, "abc"])
def test_duration_is_still_validated(fake_redis, duration):
    sent = _sent_vcon()
    sent["dialog"][0]["duration"] = duration
    assert _post_external(sent).status_code == 422
