"""Encrypted vCons (draft-ietf-vcon-vcon-core-05 sections 6.3 and 6.4).

The encrypted form is a General JWE JSON Serialization. Section 6.4: a body
with both ``ciphertext`` and ``recipients`` is the encrypted form. Section
6.3.1: ``unprotected.uuid`` identifies the vCon without the key.

The server cannot decrypt it and must not modify any member: the JWE
authentication tag covers ``protected``, ``aad`` and ``ciphertext``, so a
rewrite breaks decryption. The tests below therefore compare what the server
stored or returned with what the client sent, as bytes where the API is the
one answering.

The encrypted vCons are made here with joserfc (a dependency of the ``vcon``
package), so they are real JWEs and the tests can decrypt what the server
gives back. The shapes joserfc cannot write, a JWE without a protected header
and one with ``enc`` in ``unprotected``, are built from the ``cryptography``
primitives.
"""

import base64
import copy
import functools
import gzip
import io
import json
import logging
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import api
import pytest
from botocore.exceptions import ClientError
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient
from joserfc import jwe
from joserfc.jwk import ECKey, RSAKey
from lib.encrypted_vcon import encrypted_vcon_errors, encrypted_vcon_uuid, is_encrypted_vcon
from settings import CONSERVER_HEADER_NAME, VCON_REDIS_EXPIRY, VCON_SORTED_SET_NAME

INGRESS = "encrypted_ingress"
KEY = "encrypted-key"
UUID = "0158a120-0392-81a5-a0a3-98c35ae1193c"

# Section 6.3: the plaintext of an encrypted vCon is a signed vCon.
PLAINTEXT = json.dumps(
    {"payload": "eyJ2Y29uIjoiMC40LjAifQ", "signatures": [{"protected": "eyJhbGciOiJSUzI1NiJ9", "signature": "c2ln"}]}
).encode()

REGISTRY = jwe.JWERegistry(
    algorithms=["RSA-OAEP", "ECDH-ES", "ECDH-ES+A256KW", "A256CBC-HS512", "A256GCM"],
    strict_check_header=False,
)


@functools.lru_cache(maxsize=None)
def _rsa_key():
    return RSAKey.generate_key(2048, private=True)


@functools.lru_cache(maxsize=None)
def _ec_key():
    return ECKey.generate_key("P-256", private=True)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _joserfc_jwe(protected, unprotected, recipients, aad=None):
    obj = jwe.GeneralJSONEncryption(protected, PLAINTEXT, unprotected, aad)
    for header, key in recipients:
        obj.add_recipient(header, key)
    return jwe.encrypt_json(obj, None, registry=REGISTRY)


def _unprotected(uuid=UUID, **extra):
    return {"cty": "application/vcon", "uuid": uuid, **extra}


def alg_and_enc_in_protected(uuid=UUID):
    """One RSA-OAEP recipient; alg and enc both in the JWE Protected Header."""
    body = _joserfc_jwe({"alg": "RSA-OAEP", "enc": "A256CBC-HS512"}, _unprotected(uuid), [({}, _rsa_key())])
    del body["recipients"][0]["header"]  # joserfc writes an empty header object; "header" is optional
    return body


def _handmade_jwe(protected, unprotected):
    """An A256GCM JWE for one RSA-OAEP recipient, from the ``cryptography`` primitives.

    RFC 7516 section 5.1 step 14: the Additional Authenticated Data is
    ASCII(BASE64URL(UTF8(JWE Protected Header))), the empty string when there
    is no protected header.
    """
    cek, iv = os.urandom(32), os.urandom(12)
    encoded = _b64(json.dumps(protected).encode()) if protected is not None else None
    sealed = AESGCM(cek).encrypt(iv, PLAINTEXT, (encoded or "").encode())
    encrypted_key = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .public_key()
        .encrypt(cek, padding.OAEP(mgf=padding.MGF1(hashes.SHA1()), algorithm=hashes.SHA1(), label=None))
    )
    body = {
        "unprotected": unprotected,
        "recipients": [{"encrypted_key": _b64(encrypted_key)}],
        "iv": _b64(iv),
        "ciphertext": _b64(sealed[:-16]),
        "tag": _b64(sealed[-16:]),
    }
    if encoded is not None:
        body["protected"] = encoded
    return body


def alg_and_enc_in_unprotected(uuid=UUID):
    """No ``protected`` member at all: alg and enc are in ``unprotected``."""
    return _handmade_jwe(None, _unprotected(uuid, alg="RSA-OAEP", enc="A256GCM"))


def alg_in_each_recipient_header(uuid=UUID):
    """Two recipients with different algorithms, alg in each ``header``, enc in protected, with ``aad``."""
    return _joserfc_jwe(
        {"enc": "A256CBC-HS512"},
        _unprotected(uuid),
        [({"alg": "RSA-OAEP"}, _rsa_key()), ({"alg": "ECDH-ES+A256KW"}, _ec_key())],
        aad=b"additional authenticated data",
    )


def enc_in_unprotected_alg_in_protected(uuid=UUID):
    return _handmade_jwe({"alg": "RSA-OAEP"}, _unprotected(uuid, enc="A256GCM"))


def direct_key_agreement(uuid=UUID):
    """ECDH-ES direct key agreement: the JWE Encrypted Key is empty, so there is no ``encrypted_key``."""
    body = _joserfc_jwe({"alg": "ECDH-ES", "enc": "A256GCM"}, _unprotected(uuid), [({}, _ec_key())])
    assert body["recipients"][0].pop("encrypted_key") == ""
    return body


def direct_key_agreement_alg_in_recipient_header(uuid=UUID):
    body = _joserfc_jwe({"enc": "A256GCM"}, _unprotected(uuid), [({"alg": "ECDH-ES"}, _ec_key())])
    assert body["recipients"][0].pop("encrypted_key") == ""
    return body


def direct_key_agreement_as_joserfc_writes_it(uuid=UUID):
    """joserfc 1.6 writes ``"encrypted_key": ""`` where RFC 7516 leaves the member out. Accepted as sent."""
    body = _joserfc_jwe({"alg": "ECDH-ES", "enc": "A256GCM"}, _unprotected(uuid), [({}, _ec_key())])
    assert body["recipients"][0]["encrypted_key"] == ""
    return body


VALID = {
    f.__name__: f
    for f in (
        alg_and_enc_in_protected,
        alg_and_enc_in_unprotected,
        alg_in_each_recipient_header,
        enc_in_unprotected_alg_in_protected,
        direct_key_agreement,
        direct_key_agreement_alg_in_recipient_header,
        direct_key_agreement_as_joserfc_writes_it,
    )
}

# How a client may write the same JSON. The server must give back these bytes, whichever it gets.
SERIALIZATIONS = {
    "compact": lambda body: json.dumps(body, separators=(",", ":")).encode(),
    "indented": lambda body: (json.dumps(body, indent=2) + "\n").encode(),
    "sorted_escaped": lambda body: json.dumps(body, sort_keys=True, ensure_ascii=True).replace("/", "\\/").encode(),
}


def _encrypted_vcon(uuid=UUID):
    return alg_and_enc_in_protected(uuid)


def _unsigned_vcon():
    return {
        "vcon": "0.4.0",
        "uuid": "01a12c00-e68e-8eb0-b3b9-738ce8091d76",
        "created_at": "2026-10-11T17:29:10.685747901Z",
        "parties": [{"name": "alice", "tel": "+15551234567"}],
    }


class FakeAsyncRedis:
    """Dict-backed async Redis double. ``text`` holds each document as the JSON
    text the API SET, as ordinary Redis keeps it; ``docs`` decodes it."""

    def __init__(self):
        self.text = {}
        self.ttls = {}
        self.zsets = {}
        self.lists = {}
        self.sets = {}
        self.expire = AsyncMock()
        self.zadd = AsyncMock(side_effect=self._zadd)
        self.sadd = AsyncMock(side_effect=self._sadd)
        self.rpush = AsyncMock(side_effect=self._rpush)
        self.keys = AsyncMock(side_effect=self._keys)

    @property
    def docs(self):
        return {key: json.loads(text) for key, text in self.text.items()}

    async def set(self, key, payload, **kwargs):
        self.text[key] = payload
        self.ttls[key] = kwargs.get("ex")

    async def get(self, key):
        return self.text.get(key)

    async def mget(self, keys):
        return [await self.get(key) for key in keys]

    async def delete(self, *keys):
        return sum(self.text.pop(key, None) is not None for key in keys)

    async def _zadd(self, name, mapping):
        self.zsets.setdefault(name, {}).update(mapping)

    async def _sadd(self, name, *values):
        self.sets.setdefault(name, set()).update(values)

    async def _rpush(self, name, *values):
        self.lists.setdefault(name, []).extend(values)

    async def _keys(self, pattern):
        prefix = pattern.rstrip("*")
        return [k for k in self.text if k.startswith(prefix)]


@pytest.fixture
def fake_redis():
    fake = FakeAsyncRedis()
    previous = getattr(api, "redis_async", None)
    api.redis_async = fake
    try:
        yield fake
    finally:
        api.redis_async = previous


@contextmanager
def _records(logger):
    """Collect what ``logger`` emits. logging.conf sets propagate = 0 on the
    ``api`` and ``main`` loggers, so caplog, which listens on the root, sees nothing."""
    records = []
    handler = logging.Handler(level=logging.DEBUG)
    handler.emit = records.append
    logger.addHandler(handler)
    try:
        yield records
    finally:
        logger.removeHandler(handler)


def _content(body):
    return body if isinstance(body, bytes) else json.dumps(body).encode()


def _post_encrypted(body, query=""):
    with patch.object(api, "api_keys", [KEY]):
        return TestClient(api.app).post(
            f"/vcon/encrypted{query}",
            content=_content(body),
            headers={CONSERVER_HEADER_NAME: KEY, "Content-Type": "application/json"},
        )


def _post_external_encrypted(body, key=KEY):
    with patch("config.Configuration.get_ingress_auth", return_value={INGRESS: KEY}):
        return TestClient(api.app).post(
            f"/vcon/external-ingress/encrypted?ingress_list={INGRESS}",
            content=_content(body),
            headers={CONSERVER_HEADER_NAME: key, "Content-Type": "application/json"},
        )


def _post_unsigned_route(body):
    with patch.object(api, "api_keys", [KEY]):
        return TestClient(api.app).post("/vcon", json=body, headers={CONSERVER_HEADER_NAME: KEY})


def _post_unsigned_external_route(body, key=KEY):
    with patch("config.Configuration.get_ingress_auth", return_value={INGRESS: KEY}):
        return TestClient(api.app).post(
            f"/vcon/external-ingress?ingress_list={INGRESS}", json=body, headers={CONSERVER_HEADER_NAME: key}
        )


def _get(path):
    with patch.object(api, "api_keys", [KEY]):
        return TestClient(api.app).get(path, headers={CONSERVER_HEADER_NAME: KEY})


ENCRYPTED_ROUTES = {"encrypted": (_post_encrypted, 201), "external-ingress-encrypted": (_post_external_encrypted, 204)}
UNSIGNED_ROUTES = {"post_vcon": _post_unsigned_route, "external-ingress": _post_unsigned_external_route}


# --- the helper ----------------------------------------------------------------


def test_is_encrypted_vcon_needs_both_ciphertext_and_recipients():
    # Section 6.4: "The presence of both of the following parameters".
    assert is_encrypted_vcon(_encrypted_vcon())
    without_recipients = _encrypted_vcon()
    del without_recipients["recipients"]
    assert not is_encrypted_vcon(without_recipients)
    without_ciphertext = _encrypted_vcon()
    del without_ciphertext["ciphertext"]
    assert not is_encrypted_vcon(without_ciphertext)
    assert not is_encrypted_vcon(_unsigned_vcon())
    assert not is_encrypted_vcon(None)
    assert not is_encrypted_vcon(["ciphertext", "recipients"])


def test_legacy_normalizers_leave_an_encrypted_vcon_unchanged():
    # Read and write paths run normalize_legacy_fields, _enforce_spec_on_write
    # and to_legacy over every stored vCon. A top-level member that happens to
    # carry a legacy name is part of the encrypted vCon and is not renamed.
    from lib.vcon_compat import normalize_legacy_fields
    from lib.vcon_egress_compat import to_legacy
    from lib.vcon_redis import VconRedis

    sent = dict(_encrypted_vcon(), appended="x", must_support=["y"])
    for rewrite in (normalize_legacy_fields, VconRedis._enforce_spec_on_write, lambda d: to_legacy(d, "0.0.1")):
        got = copy.deepcopy(sent)
        assert rewrite(got) == sent
        assert got == sent


# --- the shape check accepts what core-05 allows -----------------------------------


@pytest.mark.parametrize("shape", sorted(VALID))
def test_valid_shapes_have_no_errors(shape):
    assert encrypted_vcon_errors(VALID[shape]()) == []


def test_the_shapes_cover_each_place_core_05_allows():
    # Guards the vectors themselves: each optional member and each header
    # location core-05 section 6.3 allows is exercised by at least one of them.
    def protected(body):
        text = body.get("protected")
        return json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))) if text else {}

    bodies = {name: make() for name, make in VALID.items()}
    assert "protected" not in bodies["alg_and_enc_in_unprotected"]
    assert {"alg", "enc"} <= protected(bodies["alg_and_enc_in_protected"]).keys()
    assert {"alg", "enc"} <= bodies["alg_and_enc_in_unprotected"]["unprotected"].keys()
    assert [r["header"]["alg"] for r in bodies["alg_in_each_recipient_header"]["recipients"]] == [
        "RSA-OAEP",
        "ECDH-ES+A256KW",
    ]
    assert bodies["enc_in_unprotected_alg_in_protected"]["unprotected"]["enc"] == "A256GCM"
    assert "enc" not in protected(bodies["enc_in_unprotected_alg_in_protected"])
    assert "aad" in bodies["alg_in_each_recipient_header"]
    assert "aad" not in bodies["alg_and_enc_in_protected"]
    assert "header" not in bodies["alg_and_enc_in_protected"]["recipients"][0]
    for name in ("direct_key_agreement", "direct_key_agreement_alg_in_recipient_header"):
        assert "encrypted_key" not in bodies[name]["recipients"][0]


@pytest.mark.parametrize("serialization", sorted(SERIALIZATIONS))
@pytest.mark.parametrize("shape", sorted(VALID))
def test_post_stores_and_returns_the_bytes_it_was_sent(fake_redis, shape, serialization):
    sent = SERIALIZATIONS[serialization](VALID[shape]())
    response = _post_encrypted(sent)
    assert response.status_code == 201, response.text
    assert response.content == sent
    assert response.headers["content-type"] == "application/json"
    assert fake_redis.text == {f"vcon:{UUID}": sent.decode()}
    read = _get(f"/vcon/{UUID}")
    assert read.status_code == 200, read.text
    assert read.content == sent


@pytest.mark.parametrize("shape", sorted(VALID))
def test_external_route_stores_the_bytes_it_was_sent(fake_redis, shape):
    sent = SERIALIZATIONS["indented"](VALID[shape]())
    response = _post_external_encrypted(sent)
    assert response.status_code == 204, response.text
    assert response.content == b""
    assert fake_redis.text == {f"vcon:{UUID}": sent.decode()}
    assert _get(f"/vcon/{UUID}").content == sent


@pytest.mark.parametrize(
    "shape",
    ["alg_and_enc_in_protected", "alg_in_each_recipient_header", "direct_key_agreement_as_joserfc_writes_it"],
)
def test_what_the_server_returns_still_decrypts(fake_redis, shape):
    # The point of storing it untouched: the recipient's key still opens it.
    assert _post_encrypted(VALID[shape]()).status_code == 201
    returned = json.loads(_get(f"/vcon/{UUID}").content)
    returned["recipients"] = [{"header": {}, **recipient} for recipient in returned["recipients"]]

    def key_for(recipient):
        return _rsa_key() if recipient.headers()["alg"] == "RSA-OAEP" else _ec_key()

    assert jwe.decrypt_json(returned, key_for, registry=REGISTRY).plaintext == PLAINTEXT


@pytest.mark.parametrize("egress_version", [None, "0.0.1"])
def test_get_vcon_ignores_the_egress_format_for_an_encrypted_vcon(fake_redis, egress_version):
    sent = SERIALIZATIONS["indented"](_encrypted_vcon())
    assert _post_encrypted(sent).status_code == 201
    with patch("settings.EGRESS_FORMAT_VERSION", egress_version):
        assert _get(f"/vcon/{UUID}").content == sent


@pytest.mark.parametrize("route", sorted(ENCRYPTED_ROUTES))
def test_members_this_server_does_not_know_are_kept(fake_redis, route):
    post, status = ENCRYPTED_ROUTES[route]
    sent = _encrypted_vcon()
    sent["x-producer"] = {"name": "pbx", "build": 7}
    sent["recipients"][0]["header"] = {"kid": "k1"}
    sent["unprotected"]["zip"] = "DEF"
    assert post(copy.deepcopy(sent)).status_code == status
    assert fake_redis.docs[f"vcon:{UUID}"] == sent


# --- unprotected.uuid: either spelling, one stored vCon ----------------------------


@pytest.mark.parametrize(
    "spelling",
    [UUID, UUID.replace("-", ""), UUID.upper(), UUID.replace("-", "").upper()],
    ids=["hyphens", "no-hyphens", "upper-hyphens", "upper-no-hyphens"],
)
@pytest.mark.parametrize("route", sorted(ENCRYPTED_ROUTES))
def test_uuid_is_accepted_with_or_without_hyphens_and_keyed_canonically(fake_redis, route, spelling):
    post, status = ENCRYPTED_ROUTES[route]
    sent = _encrypted_vcon(uuid=spelling)
    assert encrypted_vcon_uuid(sent) == UUID
    assert post(copy.deepcopy(sent)).status_code == status
    # Keyed by the lower-case hyphenated form; the member is stored as sent.
    assert fake_redis.docs == {f"vcon:{UUID}": sent}
    assert fake_redis.docs[f"vcon:{UUID}"]["unprotected"]["uuid"] == spelling
    assert list(fake_redis.zsets[VCON_SORTED_SET_NAME]) == [f"vcon:{UUID}"]
    # GET /vcon/{uuid} answers under either spelling.
    for asked in (UUID, UUID.replace("-", "")):
        assert json.loads(_get(f"/vcon/{asked}").content) == sent


def test_the_same_vcon_sent_under_two_spellings_is_stored_once(fake_redis):
    first = _encrypted_vcon(uuid=UUID)
    second = _encrypted_vcon(uuid=UUID.replace("-", ""))
    assert _post_encrypted(first).status_code == 201
    assert _post_encrypted(second).status_code == 201
    # One key, holding the later POST, as a second POST of an unsigned vCon replaces the first.
    assert fake_redis.docs == {f"vcon:{UUID}": second}
    assert list(fake_redis.zsets[VCON_SORTED_SET_NAME]) == [f"vcon:{UUID}"]


# --- what the server does and does not do with it -----------------------------------


@pytest.mark.parametrize("route", sorted(ENCRYPTED_ROUTES))
def test_sorted_set_score_is_the_receive_time(fake_redis, route):
    post, status = ENCRYPTED_ROUTES[route]
    before = int(time.time())
    assert post(_encrypted_vcon()).status_code == status
    after = int(time.time())
    score = fake_redis.zsets[VCON_SORTED_SET_NAME][f"vcon:{UUID}"]
    assert before <= score <= after


@pytest.mark.parametrize("route", sorted(ENCRYPTED_ROUTES))
def test_encrypted_vcon_gets_the_default_expiry(fake_redis, route):
    post, status = ENCRYPTED_ROUTES[route]
    assert post(_encrypted_vcon()).status_code == status
    assert fake_redis.ttls[f"vcon:{UUID}"] == VCON_REDIS_EXPIRY


@pytest.mark.parametrize("route", sorted(ENCRYPTED_ROUTES))
def test_encrypted_vcon_is_not_party_indexed(fake_redis, route):
    # A cleartext member named "parties" is still not indexed: the route never reads it.
    post, status = ENCRYPTED_ROUTES[route]
    body = dict(_encrypted_vcon(), parties=[{"tel": "+15551234567", "name": "alice"}])
    assert post(body).status_code == status
    fake_redis.sadd.assert_not_awaited()
    assert fake_redis.sets == {}


@pytest.mark.parametrize("route", sorted(ENCRYPTED_ROUTES))
def test_ingest_log_line_says_the_lawful_basis_was_not_checked(fake_redis, route):
    post, status = ENCRYPTED_ROUTES[route]
    with _records(api.logger) as records:
        assert post(_encrypted_vcon()).status_code == status
    lines = [r.getMessage() for r in records if r.levelno == logging.INFO and "encrypted vCon" in r.getMessage()]
    assert len(lines) == 1, [r.getMessage() for r in records]
    assert UUID in lines[0]
    assert "lawful basis was NOT checked" in lines[0]
    assert "sender is responsible" in lines[0]
    assert "whoever decrypts" in lines[0]


def test_no_lawful_basis_line_for_an_unsigned_vcon(fake_redis):
    with _records(api.logger) as records:
        assert _post_unsigned_route(_unsigned_vcon()).status_code == 201
    assert not [r for r in records if "lawful basis" in r.getMessage()]


def test_create_hook_gets_the_encrypted_dict_and_its_errors_are_swallowed(fake_redis):
    # api/vcon_hook.py sees what was sent, under the storage key. A hook that fails on a
    # body without parties or dialog does not fail the request.
    sent = _encrypted_vcon(uuid=UUID.upper())
    with patch.object(api.vcon_hook, "on_vcon_created", side_effect=KeyError("parties")) as hook:
        response = _post_encrypted(copy.deepcopy(sent), "?ingress_lists=a")
    assert response.status_code == 201, response.text
    hook.assert_called_once_with(UUID, sent, ["a"])
    assert fake_redis.docs[f"vcon:{UUID}"] == sent


def test_post_encrypted_enqueues_on_requested_ingress_lists(fake_redis):
    response = _post_encrypted(_encrypted_vcon(), "?ingress_lists=a&ingress_lists=b")
    assert response.status_code == 201, response.text
    assert fake_redis.lists == {"a": [UUID], "b": [UUID]}


def test_post_encrypted_without_ingress_lists_enqueues_nothing(fake_redis):
    assert _post_encrypted(_encrypted_vcon()).status_code == 201
    assert fake_redis.lists == {}


def test_external_route_enqueues_the_canonical_uuid(fake_redis):
    assert _post_external_encrypted(_encrypted_vcon(uuid=UUID.replace("-", "").upper())).status_code == 204
    assert fake_redis.lists == {INGRESS: [UUID]}


# --- auth ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["not-the-key", None])
def test_external_route_uses_the_external_ingress_auth(fake_redis, key):
    with patch("config.Configuration.get_ingress_auth", return_value={INGRESS: KEY}):
        response = TestClient(api.app).post(
            f"/vcon/external-ingress/encrypted?ingress_list={INGRESS}",
            content=_content(_encrypted_vcon()),
            headers={CONSERVER_HEADER_NAME: key} if key else {},
        )
    assert response.status_code == 403
    assert fake_redis.text == {}
    assert fake_redis.lists == {}


def test_external_route_refuses_a_list_the_key_is_not_configured_for(fake_redis):
    with patch("config.Configuration.get_ingress_auth", return_value={"another_list": KEY}):
        response = TestClient(api.app).post(
            f"/vcon/external-ingress/encrypted?ingress_list={INGRESS}",
            content=_content(_encrypted_vcon()),
            headers={CONSERVER_HEADER_NAME: KEY},
        )
    assert response.status_code == 403
    assert response.json()["detail"] == f"Ingress list '{INGRESS}' not configured"
    assert fake_redis.text == {}


def test_external_route_takes_the_main_api_key_only_if_listed(fake_redis):
    # The main API key opens POST /vcon/encrypted, not the external route.
    with patch.object(api, "api_keys", ["main-key"]):
        assert _post_external_encrypted(_encrypted_vcon(), key="main-key").status_code == 403
    assert fake_redis.text == {}


def test_external_route_checks_the_key_before_the_body(fake_redis):
    # Nothing about the body is told to a caller without a valid key.
    assert _post_external_encrypted(b"not json", key="not-the-key").status_code == 403
    assert _post_external_encrypted(b"not json").status_code == 422


def test_post_encrypted_refuses_a_wrong_key(fake_redis):
    with patch.object(api, "api_keys", [KEY]):
        response = TestClient(api.app).post(
            "/vcon/encrypted", content=_content(_encrypted_vcon()), headers={CONSERVER_HEADER_NAME: "nope"}
        )
    assert response.status_code == 403
    assert fake_redis.text == {}


# --- 422: every reason, with a message that says why ---------------------------------


def _protected(header):
    return _b64(json.dumps(header).encode())


ENC_IN_RECIPIENT_HEADER = (
    "enc must not be in a recipient header: it is the same for all recipients and goes in the "
    "protected header or in unprotected (core-05 section 6.3)"
)

MALFORMED = {
    # case: (mutation, member named in loc, text the message must contain)
    "recipients empty": (lambda b: b.update(recipients=[]), "recipients", "non-empty array"),
    "recipients not an array": (lambda b: b.update(recipients={"encrypted_key": "a"}), "recipients", "non-empty array"),
    "recipient not an object": (lambda b: b.update(recipients=["abc"]), "recipients", "must be an object"),
    "encrypted_key not a string": (
        lambda b: b["recipients"][0].update(encrypted_key=5),
        "encrypted_key",
        "BASE64URL string, got int",
    ),
    "encrypted_key not base64url": (
        lambda b: b["recipients"][0].update(encrypted_key="a+b/"),
        "encrypted_key",
        "unpadded BASE64URL",
    ),
    "encrypted_key padded": (
        lambda b: b["recipients"][0].update(encrypted_key="YWJjZA=="),
        "encrypted_key",
        "unpadded BASE64URL",
    ),
    "recipient header not an object": (lambda b: b["recipients"][0].update(header="x"), "header", "must be an object"),
    "ciphertext not a string": (lambda b: b.update(ciphertext={"a": 1}), "ciphertext", "BASE64URL string, got dict"),
    "ciphertext empty": (lambda b: b.update(ciphertext=""), "ciphertext", "non-empty"),
    "ciphertext not base64url": (lambda b: b.update(ciphertext="abc=="), "ciphertext", "unpadded BASE64URL"),
    "ciphertext with a trailing newline": (
        lambda b: b.update(ciphertext=b["ciphertext"] + "\n"),
        "ciphertext",
        "unpadded BASE64URL",
    ),
    "iv missing": (lambda b: b.pop("iv"), "iv", "iv is required"),
    "iv not a string": (lambda b: b.update(iv=None), "iv", "BASE64URL string, got NoneType"),
    "tag missing": (lambda b: b.pop("tag"), "tag", "tag is required"),
    "tag not base64url": (lambda b: b.update(tag="a b"), "tag", "unpadded BASE64URL"),
    "protected not a string": (
        lambda b: b.update(protected={"alg": "RSA-OAEP", "enc": "A256CBC-HS512"}),
        "protected",
        "BASE64URL string, got dict",
    ),
    "protected not base64url": (lambda b: b.update(protected="e30="), "protected", "unpadded BASE64URL"),
    "protected does not decode to an object": (
        lambda b: b.update(protected=_b64(b'["RSA-OAEP"]')),
        "protected",
        "encoding of a JSON object",
    ),
    "protected does not decode to JSON": (
        lambda b: b.update(protected=_b64(b"\xff\xfe")),
        "protected",
        "encoding of a JSON object",
    ),
    "aad not a string": (lambda b: b.update(aad=1), "aad", "BASE64URL string, got int"),
    "aad not base64url": (lambda b: b.update(aad="a+b"), "aad", "unpadded BASE64URL"),
    "unprotected missing": (
        lambda b: b.pop("unprotected"),
        "unprotected",
        "cannot decrypt it to find another identifier",
    ),
    "unprotected not an object": (lambda b: b.update(unprotected="x"), "unprotected", "must be an object"),
    "uuid missing": (
        lambda b: b["unprotected"].pop("uuid"),
        "uuid",
        "unprotected.uuid is required: core-05 section 6.3.1 says SHOULD, but this server keys an encrypted vCon by it",
    ),
    "uuid not a string": (lambda b: b["unprotected"].update(uuid=12), "uuid", "must be a string"),
    "uuid not a UUID": (lambda b: b["unprotected"].update(uuid="not-a-uuid"), "uuid", "32 hexadecimal digits"),
    "uuid as a URN": (lambda b: b["unprotected"].update(uuid="urn:uuid:" + UUID), "uuid", "32 hexadecimal digits"),
    "uuid in braces": (lambda b: b["unprotected"].update(uuid="{" + UUID + "}"), "uuid", "32 hexadecimal digits"),
    "uuid with misplaced hyphens": (
        lambda b: b["unprotected"].update(uuid="0158a1200392-81a5-a0a3-98c3-5ae1193c"),
        "uuid",
        "32 hexadecimal digits",
    ),
    "enc nowhere": (
        lambda b: b.update(protected=_protected({"alg": "RSA-OAEP"})),
        "enc",
        "enc is required in the protected header or in unprotected (core-05 section 6.3)",
    ),
    "enc in protected and unprotected": (
        lambda b: b["unprotected"].update(enc="A256CBC-HS512"),
        "enc",
        "must not be in both",
    ),
    # core-05 section 6.3 puts enc in the protected header or in unprotected, never in a recipient header.
    "enc only in a recipient header": (
        lambda b: (
            b.update(protected=_protected({"alg": "RSA-OAEP"})),
            b["recipients"][0].update(header={"enc": "A256CBC-HS512"}),
        ),
        "enc",
        ENC_IN_RECIPIENT_HEADER,
    ),
    "enc and alg only in the recipient header": (
        lambda b: (b.pop("protected"), b["recipients"][0].update(header={"alg": "RSA-OAEP", "enc": "A256GCM"})),
        "enc",
        ENC_IN_RECIPIENT_HEADER,
    ),
    "enc in every recipient header, same value": (
        lambda b: (
            b.update(protected=_protected({"alg": "RSA-OAEP"})),
            b.update(
                recipients=[
                    {"header": {"enc": "A256GCM"}, "encrypted_key": "YQ"},
                    {"header": {"enc": "A256GCM"}, "encrypted_key": "Yg"},
                ]
            ),
        ),
        "enc",
        ENC_IN_RECIPIENT_HEADER,
    ),
    "enc in protected and a recipient header": (
        lambda b: b["recipients"][0].update(header={"enc": "A256CBC-HS512"}),
        "enc",
        ENC_IN_RECIPIENT_HEADER,
    ),
    "enc in unprotected and a recipient header": (
        lambda b: (
            b.update(protected=_protected({"alg": "RSA-OAEP"})),
            b["unprotected"].update(enc="A256CBC-HS512"),
            b["recipients"][0].update(header={"enc": "A256CBC-HS512"}),
        ),
        "enc",
        ENC_IN_RECIPIENT_HEADER,
    ),
    "enc not a string": (
        lambda b: b.update(protected=_protected({"alg": "RSA-OAEP", "enc": 256})),
        "enc",
        "non-empty string",
    ),
    "alg nowhere": (
        lambda b: b.update(protected=_protected({"enc": "A256CBC-HS512"})),
        "alg",
        "alg is required in the protected header, in unprotected or in the header of every recipient",
    ),
    "alg in only some recipient headers": (
        lambda b: (
            b.update(protected=_protected({"enc": "A256CBC-HS512"})),
            b.update(recipients=[{"header": {"alg": "RSA-OAEP"}, "encrypted_key": "YQ"}, {"encrypted_key": "Yg"}]),
        ),
        "alg",
        "header of every recipient",
    ),
    "alg in protected and unprotected": (
        lambda b: b["unprotected"].update(alg="RSA-OAEP"),
        "alg",
        "must not be in both",
    ),
    "alg in protected and a recipient header": (
        lambda b: b["recipients"][0].update(header={"alg": "RSA-OAEP"}),
        "alg",
        "must not be in both protected and a recipient header",
    ),
    "alg empty": (
        lambda b: b.update(protected=_protected({"alg": "", "enc": "A256CBC-HS512"})),
        "alg",
        "non-empty string",
    ),
}


@pytest.mark.parametrize("case", sorted(MALFORMED))
@pytest.mark.parametrize("route", sorted(ENCRYPTED_ROUTES))
def test_malformed_encrypted_vcon_is_refused_with_422_and_the_reason(fake_redis, route, case):
    post, _ = ENCRYPTED_ROUTES[route]
    mutate, member, reason = MALFORMED[case]
    body = _encrypted_vcon()
    mutate(body)
    response = post(body)
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert isinstance(detail, list) and detail
    assert all(e["loc"][0] == "body" and e["type"] == "encrypted_vcon" for e in detail), detail
    assert all(e["msg"].startswith("encrypted vCon: ") for e in detail), detail
    matching = [e for e in detail if member in e["loc"] and reason in e["msg"]]
    assert matching, detail
    assert fake_redis.text == {}
    assert fake_redis.lists == {}
    assert fake_redis.zsets == {}


def test_every_reason_is_reported_at_once(fake_redis):
    body = _encrypted_vcon()
    del body["iv"]
    body["tag"] = 7
    del body["unprotected"]["uuid"]
    response = _post_encrypted(body)
    assert response.status_code == 422
    assert [e["loc"] for e in response.json()["detail"]] == [
        ["body", "iv"],
        ["body", "tag"],
        ["body", "unprotected", "uuid"],
    ]


NOT_ENCRYPTED = {
    # case: (body, text the message must contain)
    "unsigned vCon": (_unsigned_vcon(), "not an encrypted vCon: ciphertext and recipients missing"),
    "unsigned vCon, told where to go": (_unsigned_vcon(), "An unsigned vCon goes to the route without /encrypted"),
    "signed vCon": (
        {"payload": "eyJ2Y29uIjoiMC40LjAifQ", "signatures": [{"protected": "e30", "signature": "c2ln"}]},
        "it is a signed vCon, which this route does not take",
    ),
    "ciphertext without recipients": (
        {k: v for k, v in alg_and_enc_in_protected().items() if k != "recipients"},
        "not an encrypted vCon: recipients missing",
    ),
    "recipients without ciphertext": (
        {k: v for k, v in alg_and_enc_in_protected().items() if k != "ciphertext"},
        "not an encrypted vCon: ciphertext missing",
    ),
    "names the section": ({}, "core-05 section 6.4"),
    "JSON array": ([alg_and_enc_in_protected()], "an encrypted vCon is a JSON object"),
    "JSON string": ("ciphertext recipients", "an encrypted vCon is a JSON object"),
    "not JSON": (b"ciphertext=abc&recipients=def", "the body is not valid JSON"),
    "empty body": (b"", "the body is not valid JSON"),
    "not UTF-8": (json.dumps(alg_and_enc_in_protected()).encode("utf-16"), "the body is not valid JSON"),
    "compact JWE serialization": (b"eyJhbGciOiJSU0EtT0FFUCJ9.YQ.Yg.Yw.ZA", "the body is not valid JSON"),
    "a member twice": (
        json.dumps(alg_and_enc_in_protected()).encode().replace(b'{"protected"', b'{"tag": "YQ", "protected"', 1),
        "member 'tag' appears more than once",
    ),
    "NaN": (json.dumps(dict(alg_and_enc_in_protected(), score=float("nan"))).encode(), "NaN is not a JSON value"),
}


@pytest.mark.parametrize("case", sorted(NOT_ENCRYPTED))
@pytest.mark.parametrize("route", sorted(ENCRYPTED_ROUTES))
def test_anything_but_an_encrypted_vcon_is_refused_with_422_and_the_reason(fake_redis, route, case):
    post, _ = ENCRYPTED_ROUTES[route]
    body, reason = NOT_ENCRYPTED[case]
    response = post(body)
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert [e["loc"] for e in detail] == [["body"]], detail
    assert reason in detail[0]["msg"], detail
    assert fake_redis.text == {}
    assert fake_redis.lists == {}


# --- POST /vcon and POST /vcon/external-ingress are unchanged -------------------------


@pytest.mark.parametrize("shape", sorted(VALID))
@pytest.mark.parametrize("route", sorted(UNSIGNED_ROUTES))
def test_unsigned_routes_still_refuse_an_encrypted_vcon_and_point_to_the_new_route(fake_redis, route, shape):
    response = UNSIGNED_ROUTES[route](VALID[shape]())
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert len(detail) == 1, detail
    assert detail[0]["loc"] == ["body"]
    assert "encrypted vCon" in detail[0]["msg"]
    assert "POST /vcon/encrypted" in detail[0]["msg"]
    assert "POST /vcon/external-ingress/encrypted" in detail[0]["msg"]
    assert fake_redis.text == {}
    assert fake_redis.lists == {}


def test_unsigned_routes_still_take_an_unsigned_vcon(fake_redis):
    assert _post_unsigned_route(_unsigned_vcon()).status_code == 201
    assert _post_unsigned_external_route(_unsigned_vcon()).status_code == 204
    assert fake_redis.sets  # party-indexed, as before


def test_unsigned_validation_errors_keep_their_shape(fake_redis):
    # A body that is not the encrypted form gets FastAPI's own 422 for the Vcon model, as before.
    for body in (
        {k: v for k, v in _unsigned_vcon().items() if k != "vcon"},
        {k: v for k, v in _encrypted_vcon().items() if k != "recipients"},
    ):
        response = _post_unsigned_external_route(body)
        assert response.status_code == 422
        missing = [e["loc"] for e in response.json()["detail"] if e["type"] == "missing"]
        assert ["body", "vcon"] in missing


def test_openapi_of_the_unsigned_routes_is_what_it_was():
    # fixtures/openapi_unsigned_vcon_routes.json is what GET /openapi.json answered for
    # these two operations, and for the models they refer to, before the encrypted
    # routes existed. The operations stay typed as Vcon.
    expected = json.loads((Path(__file__).parent / "fixtures" / "openapi_unsigned_vcon_routes.json").read_text())
    schema = api.app.openapi()
    assert schema["paths"]["/vcon"]["post"] == expected["paths"]["/vcon"]["post"]
    assert schema["paths"]["/vcon/external-ingress"]["post"] == expected["paths"]["/vcon/external-ingress"]["post"]
    for model in ("Vcon", "DialogEntry", "PartyEntry", "HTTPValidationError", "ValidationError"):
        assert schema["components"]["schemas"][model] == expected["components"]["schemas"][model], model
    body = schema["paths"]["/vcon"]["post"]["requestBody"]["content"]["application/json"]["schema"]
    assert body == {"$ref": "#/components/schemas/Vcon"}


def test_openapi_describes_the_encrypted_routes():
    schema = api.app.openapi()
    for path, status in (("/vcon/encrypted", "201"), ("/vcon/external-ingress/encrypted", "204")):
        operation = schema["paths"][path]["post"]
        assert status in operation["responses"]
        body = operation["requestBody"]["content"]["application/json"]["schema"]
        assert body["required"] == ["ciphertext", "iv", "tag", "recipients", "unprotected"]
        assert "encrypted_key" not in body["properties"]["recipients"]["items"].get("required", [])
        assert "lawful basis" in operation["description"]


# --- reads ---------------------------------------------------------------------


@pytest.mark.parametrize("egress_version", [None, "0.0.1"])
def test_get_vcons_batch_returns_the_encrypted_vcon_unchanged(fake_redis, egress_version):
    sent = _encrypted_vcon()
    unsigned = _unsigned_vcon()
    assert _post_encrypted(copy.deepcopy(sent)).status_code == 201
    assert _post_unsigned_route(copy.deepcopy(unsigned)).status_code == 201
    with patch("settings.EGRESS_FORMAT_VERSION", egress_version):
        response = _get(f"/vcons?vcon_uuids={UUID}&vcon_uuids={unsigned['uuid']}")
    assert response.status_code == 200, response.text
    got = response.json()
    assert got[0] == sent
    assert list(got[0]) == list(sent)
    assert got[1]["uuid"] == unsigned["uuid"]


def test_get_vcon_uuids_lists_the_encrypted_vcon(fake_redis):
    assert _post_encrypted(_encrypted_vcon()).status_code == 201
    fake_redis.zrevrangebyscore = AsyncMock(return_value=list(fake_redis.zsets[VCON_SORTED_SET_NAME]))
    response = _get("/vcon")
    assert response.status_code == 200, response.text
    assert response.json() == [UUID]


def test_index_vcons_skips_the_encrypted_vcon(fake_redis):
    assert _post_encrypted(_encrypted_vcon()).status_code == 201
    assert _post_unsigned_route(_unsigned_vcon()).status_code == 201
    fake_redis.sadd.reset_mock()
    response = _get("/index_vcons")
    assert response.status_code == 200, response.text
    # Only the unsigned vCon's one party had something to index.
    assert {c.args[0] for c in fake_redis.sadd.await_args_list} == {"tel:+15551234567", "name:alice"}


def test_get_after_redis_expiry_reloads_the_encrypted_vcon_unchanged(fake_redis):
    sent = _encrypted_vcon()
    storage = MagicMock()
    storage.get.return_value = copy.deepcopy(sent)
    with (
        patch("config.Configuration.get_storages", return_value=["file"]),
        patch.object(api, "Storage", return_value=storage),
    ):
        response = _get(f"/vcon/{UUID}")
    assert response.status_code == 200, response.text
    assert response.json() == sent
    # Cached back into Redis unchanged, and not put in the sorted set under a created_at it does not have.
    assert fake_redis.docs[f"vcon:{UUID}"] == sent
    assert fake_redis.zsets == {}


def test_reingress_after_redis_expiry_reloads_the_encrypted_vcon(fake_redis):
    sent = _encrypted_vcon()
    storage = MagicMock()
    storage.get.return_value = copy.deepcopy(sent)
    with (
        patch.object(api, "api_keys", [KEY]),
        patch("config.Configuration.get_storages", return_value=["file"]),
        patch.object(api, "Storage", return_value=storage),
    ):
        response = TestClient(api.app).post(
            f"/vcon/ingress?ingress_list={INGRESS}",
            json=[UUID],
            headers={CONSERVER_HEADER_NAME: KEY},
        )
    assert response.status_code == 204, response.text
    assert fake_redis.lists[INGRESS] == [UUID]
    assert fake_redis.docs[f"vcon:{UUID}"] == sent


# --- the conserver side: VconRedis, the chain, the storages ---------------------------


class FakeSyncRedis:
    """Dict-backed sync Redis double for lib.vcon_redis (module-level client)."""

    def __init__(self, docs=None):
        self.docs = {k: json.loads(json.dumps(v)) for k, v in (docs or {}).items()}
        self.zsets = {}
        self.expire = MagicMock()
        self.zadd = MagicMock(side_effect=lambda name, m: self.zsets.setdefault(name, {}).update(m))

    def set(self, key, payload, **kwargs):
        self.docs[key] = json.loads(payload)

    def get(self, key):
        return json.dumps(self.docs[key]) if key in self.docs else None


@pytest.fixture
def stored():
    """The encrypted vCon the sync Redis double holds under ``vcon:UUID``."""
    return alg_in_each_recipient_header()


@pytest.fixture
def sync_redis(stored):
    fake = FakeSyncRedis({f"vcon:{UUID}": stored})
    with patch("lib.vcon_redis.redis", fake):
        yield fake


def test_vcon_redis_returns_the_encrypted_dict_unchanged(sync_redis, stored):
    from lib.vcon_redis import VconRedis

    assert VconRedis().get_vcon_dict(UUID) == stored


def test_vcon_redis_get_vcon_wraps_the_encrypted_dict_unchanged(sync_redis, stored):
    # Storages read through VconRedis.get_vcon; the wrapper must not add or
    # drop a member (common/vcon.py's Vcon is a deep copy).
    from lib.vcon_redis import VconRedis

    assert VconRedis().get_vcon(UUID).to_dict() == stored
    assert sync_redis.docs[f"vcon:{UUID}"] == stored


def test_vcon_redis_storage_fallback_recaches_unchanged(stored):
    from lib.vcon_redis import VconRedis

    fake = FakeSyncRedis()
    storage = MagicMock()
    storage.get.return_value = copy.deepcopy(stored)
    with (
        patch("lib.vcon_redis.redis", fake),
        patch("lib.vcon_redis.Configuration.get_storages", return_value=["file"]),
        patch("lib.vcon_redis.Storage", return_value=storage),
    ):
        assert VconRedis().get_vcon_dict(UUID) == stored
    assert fake.docs[f"vcon:{UUID}"] == stored


def test_vcon_redis_store_keys_the_encrypted_dict_by_its_canonical_uuid():
    from lib.vcon_redis import VconRedis

    sent = _encrypted_vcon(uuid=UUID.replace("-", "").upper())
    fake = FakeSyncRedis()
    with patch("lib.vcon_redis.redis", fake):
        VconRedis().store_vcon_dict(copy.deepcopy(sent))
    assert fake.docs == {f"vcon:{UUID}": sent}


def _storage_factory(accepting, saved, failing=()):
    def make(name):
        storage = MagicMock()
        storage.accepts_encrypted_vcon = name in accepting

        def save(vcon_id):
            if name in failing:
                raise RuntimeError(f"{name} is down")
            saved.append((name, vcon_id))

        storage.save.side_effect = save
        return storage

    return MagicMock(side_effect=make)


def _storage_counts(increment_counter):
    return [
        (call.kwargs["attributes"]["backend"], call.kwargs["attributes"]["outcome"])
        for call in increment_counter.call_args_list
        if call.args[0] == "conserver.storage.count"
    ]


@pytest.fixture
def chain_env(sync_redis):
    import main as main_module

    link_module = MagicMock()
    link_module.run.side_effect = lambda vcon_id, name, opts: vcon_id
    previous = getattr(main_module, "config", None)
    main_module.config = {"links": {"mark_observer": {"module": "fake_tag", "options": {}}}}
    try:
        with (
            patch.dict("main.imported_modules", {"fake_tag": link_module}),
            patch("main.increment_counter") as increment_counter,
            patch.object(main_module.queue, "enqueue_storage_dlq") as dead_letter,
        ):
            yield main_module, link_module, increment_counter, dead_letter
    finally:
        main_module.config = previous


CHAIN = {
    "name": "enc_chain",
    "links": ["mark_observer"],
    "egress_lists": [],
    "storages": ["file", "elasticsearch", "postgres", "mongo"],
}


def test_chain_still_forwards_an_encrypted_vcon_to_the_egress_lists(chain_env, sync_redis):
    # Whoever pops the egress list then reads an encrypted body from GET /vcon/{uuid}.
    main_module, link_module, _, _ = chain_env
    chain = dict(CHAIN, egress_lists=["downstream", "audit"], storages=[])
    with patch.object(main_module.queue, "enqueue") as enqueue, patch("main.store_context_sync"):
        main_module.VconChainRequest(chain, UUID).process()
    link_module.run.assert_not_called()
    assert [call.args for call in enqueue.call_args_list] == [("downstream", UUID), ("audit", UUID)]


@pytest.mark.parametrize("parallel", [False, True])
def test_chain_skips_links_and_runs_only_the_storages_that_accept_it(chain_env, sync_redis, stored, parallel):
    main_module, link_module, increment_counter, dead_letter = chain_env
    saved = []
    with (
        patch("main.Storage", _storage_factory({"file", "postgres"}, saved)),
        patch("main.is_parallel_storage_enabled", return_value=parallel),
        _records(main_module.logger) as records,
    ):
        main_module.VconChainRequest(CHAIN, UUID).process()

    link_module.run.assert_not_called()
    assert sorted(saved) == [("file", UUID), ("postgres", UUID)]
    # Counted as skipped, never as an error, and nothing on a storage dead letter queue.
    assert sorted(_storage_counts(increment_counter)) == [
        ("elasticsearch", "skipped"),
        ("file", "success"),
        ("mongo", "skipped"),
        ("postgres", "success"),
    ]
    dead_letter.assert_not_called()

    info = [r.getMessage() for r in records if r.levelno == logging.INFO]
    assert [m for m in info if m.startswith("Skipping links mark_observer")]
    for skipped in ("elasticsearch", "mongo"):
        assert [m for m in info if m.startswith(f"Skipping storage {skipped} for vCon {UUID}: it is encrypted")], info
    assert not [r for r in records if r.levelno >= logging.WARNING], [r.getMessage() for r in records]
    assert sync_redis.docs[f"vcon:{UUID}"] == stored


def test_a_failing_storage_that_accepts_encrypted_vcons_is_still_dead_lettered(chain_env, sync_redis):
    # Skipping is for storages that cannot take an encrypted vCon, not for failures.
    main_module, _, increment_counter, dead_letter = chain_env
    saved = []
    chain = dict(CHAIN, links=[], storages=["file", "elasticsearch"])
    with (
        patch("main.Storage", _storage_factory({"file"}, saved, failing={"file"})),
        patch("main.is_parallel_storage_enabled", return_value=False),
    ):
        main_module.VconChainRequest(chain, UUID).process()
    assert saved == []
    assert _storage_counts(increment_counter) == [("file", "error"), ("elasticsearch", "skipped")]
    assert [call.args[:2] for call in dead_letter.call_args_list] == [("file", UUID)]


def test_chain_still_runs_links_and_every_storage_for_an_unsigned_vcon(chain_env, sync_redis):
    main_module, link_module, increment_counter, dead_letter = chain_env
    unsigned = _unsigned_vcon()
    sync_redis.docs[f"vcon:{unsigned['uuid']}"] = unsigned
    saved = []
    with (
        patch("main.Storage", _storage_factory({"file", "postgres"}, saved)),
        patch("main.is_parallel_storage_enabled", return_value=False),
    ):
        main_module.VconChainRequest(CHAIN, unsigned["uuid"]).process()
    link_module.run.assert_called_once()
    assert [name for name, _ in saved] == ["file", "elasticsearch", "postgres", "mongo"]
    assert {outcome for _, outcome in _storage_counts(increment_counter)} == {"success"}
    dead_letter.assert_not_called()


def test_encryption_is_read_once_per_chain_run(chain_env):
    main_module, _, _, _ = chain_env
    saved = []
    with (
        patch("main.Storage", _storage_factory({"file", "postgres"}, saved)),
        patch("main.is_parallel_storage_enabled", return_value=False),
        patch("main.VconRedis") as redis_cls,
    ):
        redis_cls.return_value.get_vcon_dict.return_value = _encrypted_vcon()
        main_module.VconChainRequest(CHAIN, UUID).process()
    redis_cls.return_value.get_vcon_dict.assert_called_once_with(UUID)


# --- which storages opt in -------------------------------------------------------------


def test_storage_module_must_opt_in_to_encrypted_vcons():
    import types

    from storage.base import Storage

    storage = Storage.__new__(Storage)
    storage.module = types.SimpleNamespace()
    assert storage.accepts_encrypted_vcon is False
    storage.module = types.SimpleNamespace(ACCEPTS_ENCRYPTED_VCON=True)
    assert storage.accepts_encrypted_vcon is True


def test_the_storages_that_declare_they_accept_encrypted_vcons():
    import importlib

    root = Path(__file__).parents[1] / "storage"
    declared = set()
    for path in sorted(root.glob("*/__init__.py")):
        try:
            module = importlib.import_module(f"storage.{path.parent.name}")
        except ImportError:
            continue  # its client package is not installed, so it cannot run here at all
        if getattr(module, "ACCEPTS_ENCRYPTED_VCON", False) is True:
            declared.add(path.parent.name)
    assert declared == {"file", "postgres", "redis_storage", "s3", "webhook"}


# --- each storage that opts in stores it opaquely ----------------------------------------


def _file_opts(tmp_path, **extra):
    opts = {
        "path": str(tmp_path),
        "organize_by_date": True,
        "compression": False,
        "max_file_size": 10485760,
        "file_permissions": 0o644,
        "dir_permissions": 0o755,
    }
    opts.update(extra)
    return opts


@pytest.mark.parametrize("compression", [False, True])
def test_file_storage_saves_and_gets_the_encrypted_vcon_unchanged(sync_redis, stored, tmp_path, compression):
    from storage import file as file_storage

    opts = _file_opts(tmp_path, compression=compression)
    file_storage.save(UUID, opts)
    # No created_at to date it by: stored flat under the base path.
    ext = "json.gz" if compression else "json"
    written = Path(tmp_path) / f"{UUID}.{ext}"
    assert written.exists(), list(Path(tmp_path).rglob("*"))
    opener = gzip.open if compression else open
    with opener(written, "rt", encoding="utf-8") as f:
        assert json.load(f) == stored
    assert file_storage.get(UUID, opts) == stored


def test_file_storage_enforces_max_file_size_for_encrypted(sync_redis, stored, tmp_path):
    from storage import file as file_storage

    size = len(json.dumps(stored).encode("utf-8"))
    with pytest.raises(ValueError, match="exceeds max file size"):
        file_storage.save(UUID, _file_opts(tmp_path, max_file_size=size - 1))
    assert list(Path(tmp_path).rglob("*.json")) == []
    file_storage.save(UUID, _file_opts(tmp_path, max_file_size=size))
    assert file_storage.get(UUID, _file_opts(tmp_path)) == stored


def test_file_storage_keeps_one_file_when_the_encrypted_vcon_is_saved_again(sync_redis, tmp_path):
    from storage import file as file_storage

    opts = _file_opts(tmp_path)
    file_storage.save(UUID, opts)
    later = alg_and_enc_in_unprotected()
    sync_redis.docs[f"vcon:{UUID}"] = later
    file_storage.save(UUID, opts)
    assert [p.name for p in Path(tmp_path).rglob("*") if p.is_file()] == [f"{UUID}.json"]
    assert file_storage.get(UUID, opts) == later
    assert file_storage.delete(UUID, opts) is True
    assert [p for p in Path(tmp_path).rglob("*") if p.is_file()] == []


class FakeVconsTable:
    """Stands in for the peewee model. ``insert(...).on_conflict(update=...).execute()``
    does what ``INSERT ... ON CONFLICT (id) DO UPDATE SET <update>`` does to a table."""

    id = "id"

    def __init__(self):
        self.rows = {}

    def insert(self, **row):
        def execute(update):
            if row["id"] in self.rows:
                self.rows[row["id"]].update(update)
            else:
                self.rows[row["id"]] = dict(row)

        statement = MagicMock()
        statement.on_conflict.side_effect = lambda conflict_target, update: MagicMock(execute=lambda: execute(update))
        return statement


def _postgres_save(table, clock):
    from lib.vcon_redis import VconRedis
    from storage import postgres as pg_storage

    # tests/storage/test_egress_compat_integration.py imports this module while
    # lib.vcon_redis is a MagicMock, which leaves a mock VconRedis behind in it.
    with (
        patch.object(pg_storage, "VconRedis", VconRedis),
        patch.object(pg_storage, "get_db_connection", return_value=MagicMock()),
        patch.object(pg_storage, "create_vcons_model", return_value=table),
        patch.object(pg_storage, "datetime", MagicMock(now=MagicMock(return_value=clock))),
    ):
        pg_storage.save(UUID, {"table_name": "vcons_observed"})


def test_postgres_keeps_the_first_created_at_when_the_encrypted_vcon_is_saved_again(sync_redis, stored):
    # A second chain or a storage DLQ replay saves the same vCon again, later.
    first, second = datetime(2026, 12, 14, 9, 0, 0), datetime(2026, 12, 16, 17, 30, 0)
    table = FakeVconsTable()
    _postgres_save(table, first)
    assert table.rows[UUID]["created_at"] == first
    later = alg_and_enc_in_unprotected()
    sync_redis.docs[f"vcon:{UUID}"] = later
    _postgres_save(table, second)
    assert list(table.rows) == [UUID]
    row = table.rows[UUID]
    assert row["created_at"] == first
    assert row["updated_at"] == second
    assert row["vcon_json"] == later
    assert row["vcon"] == "encrypted"


def test_postgres_still_takes_created_at_from_an_unsigned_vcon_on_every_save(sync_redis):
    # The unsigned path is as it was: the whole row, created_at included, is the update set.
    unsigned = dict(_unsigned_vcon(), uuid=UUID)
    sync_redis.docs[f"vcon:{UUID}"] = unsigned
    table = FakeVconsTable()
    _postgres_save(table, datetime(2026, 12, 14, 9, 0, 0))
    sync_redis.docs[f"vcon:{UUID}"] = dict(unsigned, created_at="2026-10-12T08:00:00Z")
    _postgres_save(table, datetime(2026, 12, 16, 17, 30, 0))
    assert table.rows[UUID]["created_at"] == "2026-10-12T08:00:00Z"


def test_postgres_upsert_statement_has_no_created_at_in_its_update_for_an_encrypted_vcon(sync_redis):
    # The statement peewee builds for PostgreSQL from what save() passes it.
    from lib.vcon_redis import VconRedis
    from playhouse.postgres_ext import PostgresqlExtDatabase
    from storage import postgres as pg_storage

    def update_columns(doc):
        sync_redis.docs[f"vcon:{UUID}"] = doc
        db = PostgresqlExtDatabase("unused")
        statements = []
        no_rows = MagicMock(fetchone=MagicMock(return_value=None))
        with (
            patch.object(pg_storage, "VconRedis", VconRedis),
            patch.object(pg_storage, "get_db_connection", return_value=db),
            patch.object(db, "create_tables"),
            patch.object(db, "execute_sql", side_effect=lambda sql, *_, **__: statements.append(sql) or no_rows),
        ):
            pg_storage.save(UUID, {"table_name": "vcons_observed"})
        (statement,) = statements
        assert 'ON CONFLICT ("id") DO UPDATE SET' in statement
        update = statement.split("DO UPDATE SET")[1].split("RETURNING")[0]
        return {assignment.split("=")[0].strip() for assignment in update.split(",")}

    everything = {'"id"', '"uuid"', '"vcon"', '"created_at"', '"updated_at"', '"subject"', '"vcon_json"'}
    assert update_columns(_encrypted_vcon()) == everything - {'"created_at"'}
    assert update_columns(dict(_unsigned_vcon(), uuid=UUID)) == everything


@pytest.mark.parametrize("egress_version", [None, "0.0.1"])
def test_postgres_storage_stores_the_encrypted_json_unchanged(sync_redis, stored, egress_version):
    from lib.vcon_redis import VconRedis
    from storage import postgres as pg_storage

    model = MagicMock()
    # tests/storage/test_egress_compat_integration.py imports this module while
    # lib.vcon_redis is a MagicMock, which leaves a mock VconRedis behind in it.
    with (
        patch.object(pg_storage, "VconRedis", VconRedis),
        patch.object(pg_storage, "get_db_connection", return_value=MagicMock()),
        patch.object(pg_storage, "create_vcons_model", return_value=model),
        patch("settings.EGRESS_FORMAT_VERSION", egress_version),
    ):
        pg_storage.save(UUID, {"table_name": "vcons_observed"})
    model.insert.assert_called_once()
    row = model.insert.call_args.kwargs
    assert row["vcon_json"] == stored
    assert str(row["id"]) == UUID and str(row["uuid"]) == UUID
    assert row["vcon"] == "encrypted"
    assert isinstance(row["created_at"], datetime)
    assert row["subject"] is None
    # Upsert: a duplicate replaces the row, as for an unsigned vCon.
    model.insert.return_value.on_conflict.assert_called_once()
    assert model.insert.return_value.on_conflict.call_args.kwargs["update"]["vcon_json"] == stored


class FakeS3:
    """Dict-backed S3 client double. A missing key raises what botocore raises:
    ``NoSuchKey``, or ``AccessDenied``, which is what Amazon S3 answers when the
    credentials may not list the bucket."""

    def __init__(self, missing_code="NoSuchKey"):
        self.objects = {}
        self.missing_code = missing_code

    def put_object(self, Bucket, Key, Body):
        self.objects[Key] = Body.encode() if isinstance(Body, str) else Body

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": self.missing_code, "Message": "missing"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key])}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def list_objects_v2(self, Bucket, Prefix):
        return {"Contents": [{"Key": key} for key in sorted(self.objects) if key.startswith(Prefix)]}


class FailingPuts:
    """Passes every call to the client, except a ``put_object`` to a key in ``keys``, which fails."""

    def __init__(self, client, keys):
        self._client = client
        self._keys = keys

    def put_object(self, **kwargs):
        if kwargs["Key"] in self._keys:
            raise ClientError({"Error": {"Code": "InternalError", "Message": "try again"}}, "PutObject")
        return self._client.put_object(**kwargs)

    def __getattr__(self, name):
        return getattr(self._client, name)


DAY_1 = datetime(2026, 12, 14, 23, 50, tzinfo=timezone.utc)
DAY_2 = datetime(2026, 12, 15, 0, 10, tzinfo=timezone.utc)


class S3Store:
    """One prefix of a bucket, as the S3 tests see it: the dict-backed double or a real service.

    ``inspector`` is the client the tests look at the bucket with. ``opts`` are
    the adapter's options. ``adapter_client`` is the client the adapter gets;
    None lets the adapter build its own boto3 client from ``opts``.
    """

    def __init__(self, inspector, opts, adapter_client=None):
        self.inspector = inspector
        self.opts = opts
        self.adapter_client = adapter_client
        self.failing_puts = set()
        self.pointer = f"{opts['s3_path']}/lookup/{UUID}.txt"

    def object_key(self, date_path):
        return f"{self.opts['s3_path']}/{date_path}/{UUID}.vcon"

    def listing(self):
        """Every object under the prefix, by key, read back from the bucket."""
        bucket = self.opts["aws_bucket"]
        found = self.inspector.list_objects_v2(Bucket=bucket, Prefix=self.opts["s3_path"] + "/").get("Contents", [])
        held = {o["Key"]: self.inspector.get_object(Bucket=bucket, Key=o["Key"])["Body"].read() for o in found}
        logging.getLogger(__name__).info(
            "bucket %s holds %s",
            bucket,
            {key: body.decode() if key == self.pointer else f"{len(body)} bytes" for key, body in held.items()},
        )
        return held

    def remove(self, key):
        self.inspector.delete_object(Bucket=self.opts["aws_bucket"], Key=key)

    @contextmanager
    def adapter(self, day=DAY_1):
        """storage.s3, pointed at this store, with ``day`` as the time it reads."""
        from lib.vcon_redis import VconRedis
        from storage import s3 as s3_storage

        create = s3_storage._create_s3_client
        clock = MagicMock(now=MagicMock(return_value=day), fromisoformat=datetime.fromisoformat)
        # tests/storage/test_s3.py imports the module while lib.vcon_redis is a
        # MagicMock, which leaves a mock VconRedis behind in it.
        with (
            patch.object(s3_storage, "VconRedis", VconRedis),
            patch.object(
                s3_storage,
                "_create_s3_client",
                side_effect=lambda opts: FailingPuts(self.adapter_client or create(opts), self.failing_puts),
            ),
            patch.object(s3_storage, "datetime", clock),
        ):
            yield s3_storage

    def save(self, day):
        with self.adapter(day) as s3_storage:
            s3_storage.save(UUID, self.opts)


S3_TEST_ENV = ("S3_TEST_ENDPOINT_URL", "S3_TEST_BUCKET", "S3_TEST_ACCESS_KEY_ID", "S3_TEST_SECRET_ACCESS_KEY")
S3_TEST_OBJECTS_ONLY_ENV = ("S3_TEST_OBJECTS_ONLY_ACCESS_KEY_ID", "S3_TEST_OBJECTS_ONLY_SECRET_ACCESS_KEY")


def _fake_s3_store(missing_code):
    client = FakeS3(missing_code)
    return S3Store(client, {"aws_bucket": "bkt", "s3_path": "archive"}, adapter_client=client)


@pytest.fixture(
    params=[
        "fake",
        "fake-denied-when-missing",
        pytest.param("live", marks=pytest.mark.integration),
        pytest.param("live-objects-only", marks=pytest.mark.integration),
    ]
)
def s3_store(request):
    """The dict-backed double, always; a real S3 or S3-compatible service when one is named.

    ``live`` needs S3_TEST_ENDPOINT_URL, S3_TEST_BUCKET (an existing, disposable
    bucket), S3_TEST_ACCESS_KEY_ID and S3_TEST_SECRET_ACCESS_KEY, a key that may
    list the bucket. ``live-objects-only`` also needs
    S3_TEST_OBJECTS_ONLY_ACCESS_KEY_ID and S3_TEST_OBJECTS_ONLY_SECRET_ACCESS_KEY,
    a key allowed s3:GetObject, s3:PutObject and s3:DeleteObject on the bucket
    and not s3:ListBucket; the adapter then runs with that key. S3_TEST_REGION is
    optional. Each test works under its own prefix and removes what it wrote.
    """
    if request.param.startswith("fake"):
        yield _fake_s3_store("AccessDenied" if request.param == "fake-denied-when-missing" else "NoSuchKey")
        return

    names = S3_TEST_ENV + (S3_TEST_OBJECTS_ONLY_ENV if request.param == "live-objects-only" else ())
    env = {name: os.getenv(name) for name in names}
    if not all(env.values()):
        pytest.skip("Requires an explicit disposable S3 endpoint, bucket and keys: " + ", ".join(names))
    import boto3

    region = os.getenv("S3_TEST_REGION", "us-east-1")
    inspector = boto3.client(
        "s3",
        endpoint_url=env["S3_TEST_ENDPOINT_URL"],
        aws_access_key_id=env["S3_TEST_ACCESS_KEY_ID"],
        aws_secret_access_key=env["S3_TEST_SECRET_ACCESS_KEY"],
        region_name=region,
    )
    key_id, secret = (env[name] for name in names[-2:])
    store = S3Store(
        inspector,
        {
            "aws_bucket": env["S3_TEST_BUCKET"],
            "s3_path": f"encrypted-vcon-tests/{os.urandom(8).hex()}",
            "endpoint_url": env["S3_TEST_ENDPOINT_URL"],
            "aws_access_key_id": key_id,
            "aws_secret_access_key": secret,
            "aws_region": region,
        },
    )
    try:
        yield store
    finally:
        for key in store.listing():
            store.remove(key)


def test_s3_storage_stores_the_encrypted_vcon_unchanged_under_the_day_it_is_first_stored(sync_redis, stored, s3_store):
    with patch("settings.EGRESS_FORMAT_VERSION", "0.0.1"):
        s3_store.save(DAY_1)
    held = s3_store.listing()
    assert held.keys() == {s3_store.object_key("2026/12/14"), s3_store.pointer}
    assert json.loads(held[s3_store.object_key("2026/12/14")]) == stored
    assert held[s3_store.pointer] == b"2026/12/14"
    with s3_store.adapter() as s3_storage:
        assert s3_storage.get(UUID, s3_store.opts) == stored


def test_s3_keeps_one_object_when_the_encrypted_vcon_is_saved_again_on_another_day(sync_redis, s3_store):
    s3_store.save(DAY_1)
    assert s3_store.listing().keys() == {s3_store.object_key("2026/12/14"), s3_store.pointer}
    later = alg_and_enc_in_unprotected()
    sync_redis.docs[f"vcon:{UUID}"] = later
    s3_store.save(DAY_2)
    # One object, where the first save put it, holding the later save. The pointer has not moved.
    held = s3_store.listing()
    assert held.keys() == {s3_store.object_key("2026/12/14"), s3_store.pointer}
    assert held[s3_store.pointer] == b"2026/12/14"
    assert json.loads(held[s3_store.object_key("2026/12/14")]) == later
    with s3_store.adapter(DAY_2) as s3_storage:
        assert s3_storage.get(UUID, s3_store.opts) == later
        assert s3_storage.delete(UUID, s3_store.opts) is True
    assert s3_store.listing() == {}


def test_s3_writes_the_object_back_where_its_pointer_says_when_the_object_is_gone(sync_redis, stored, s3_store):
    # The pointer is what get and delete follow, so it decides the key even when
    # its object was removed (a lifecycle rule, an operator). Nothing is written under day 2.
    s3_store.save(DAY_1)
    s3_store.remove(s3_store.object_key("2026/12/14"))
    assert s3_store.listing().keys() == {s3_store.pointer}
    s3_store.save(DAY_2)
    held = s3_store.listing()
    assert held.keys() == {s3_store.object_key("2026/12/14"), s3_store.pointer}
    assert held[s3_store.pointer] == b"2026/12/14"
    with s3_store.adapter(DAY_2) as s3_storage:
        assert s3_storage.get(UUID, s3_store.opts) == stored


def test_s3_replay_on_another_day_after_a_failed_object_write_uses_the_first_day(sync_redis, stored, s3_store):
    # The pointer is written before the object. A failed object write goes to the
    # storage DLQ; its replay finds the pointer and does not start a second date.
    s3_store.failing_puts.add(s3_store.object_key("2026/12/14"))
    with pytest.raises(ClientError):
        s3_store.save(DAY_1)
    assert s3_store.listing().keys() == {s3_store.pointer}
    s3_store.failing_puts.clear()
    s3_store.save(DAY_2)
    held = s3_store.listing()
    assert held.keys() == {s3_store.object_key("2026/12/14"), s3_store.pointer}
    assert json.loads(held[s3_store.object_key("2026/12/14")]) == stored


def test_s3_files_an_unsigned_vcon_by_its_created_at_on_every_save(sync_redis, s3_store):
    # Unchanged: the date is the vCon's own, whatever day it is saved on, and the pointer is rewritten.
    unsigned = dict(_unsigned_vcon(), uuid=UUID)
    sync_redis.docs[f"vcon:{UUID}"] = unsigned
    s3_store.save(DAY_1)
    assert s3_store.listing().keys() == {s3_store.object_key("2026/10/11"), s3_store.pointer}
    sync_redis.docs[f"vcon:{UUID}"] = dict(unsigned, subject="saved again")
    s3_store.save(DAY_2)
    held = s3_store.listing()
    assert held.keys() == {s3_store.object_key("2026/10/11"), s3_store.pointer}
    assert held[s3_store.pointer] == b"2026/10/11"
    assert json.loads(held[s3_store.object_key("2026/10/11")])["subject"] == "saved again"
    with s3_store.adapter(DAY_2) as s3_storage:
        assert s3_storage.get(UUID, s3_store.opts)["subject"] == "saved again"
        assert s3_storage.delete(UUID, s3_store.opts) is True
    assert s3_store.listing() == {}


def test_s3_raises_when_the_pointer_cannot_be_read_for_another_reason(sync_redis):
    # Not "no pointer": writing under today's date here could start a second object.
    store = _fake_s3_store("SlowDown")
    with pytest.raises(ClientError):
        store.save(DAY_1)
    assert store.listing() == {}


def test_webhook_posts_the_encrypted_vcon_without_adding_a_vcon_member(sync_redis, stored):
    from lib.vcon_redis import VconRedis
    from storage import webhook as webhook_storage

    session = MagicMock()
    session.post.return_value = MagicMock(status_code=200, text="ok")
    with (
        patch.object(webhook_storage, "VconRedis", VconRedis),
        patch.object(webhook_storage, "_get_session", return_value=session),
    ):
        webhook_storage.save(UUID, {"webhook-urls": ["https://example.invalid/hook"], "headers": {}})
    assert session.post.call_args.kwargs["json"] == stored


def test_redis_storage_stores_the_encrypted_vcon_unchanged(sync_redis, stored):
    from lib.vcon_redis import VconRedis
    from storage import redis_storage

    client = MagicMock()
    with patch.object(redis_storage, "VconRedis", VconRedis), patch.object(redis_storage, "redis", client):
        redis_storage.save(UUID, {"prefix": "archive", "expires": 60})
    key, payload = client.set.call_args.args
    assert key == f"archive:{UUID}"
    assert json.loads(payload) == stored
