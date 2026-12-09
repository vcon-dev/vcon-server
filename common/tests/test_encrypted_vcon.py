"""Encrypted vCons (draft-ietf-vcon-vcon-core-04 sections 5.3 and 5.4).

The encrypted form is a General JWE JSON Serialization. Section 5.4: a body
with both ``ciphertext`` and ``recipients`` is the encrypted form. Section
5.3.1: ``unprotected.uuid`` identifies the vCon without the key.

The server cannot decrypt it and must not modify any member: the JWE
authentication tag covers ``protected`` and ``ciphertext``, so a rewrite
breaks decryption. Every test below therefore compares what the server
stored or returned with what the client sent.

Before this change POST /vcon/external-ingress answered 422
``{"detail":[{"type":"missing","loc":["body","vcon"],...}]}`` for the
encrypted form, because the route's body parameter was the ``Vcon`` model.
"""

import copy
import gzip
import json
import logging
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import api
import pytest
from fastapi.testclient import TestClient
from settings import CONSERVER_HEADER_NAME, VCON_SORTED_SET_NAME

INGRESS = "encrypted_ingress"
KEY = "encrypted-key"
UUID = "0158a120-0392-81a5-a0a3-98c35ae1193c"


def _encrypted_vcon(uuid=UUID):
    """Shaped like the encrypted vCons sipnab writes: exactly these six
    top-level members, one recipient with only ``encrypted_key``."""
    return {
        "ciphertext": "kZ3lW1n0Qb6Xr5mJr0zXy1o3rT2rC4b0F6vJm9L1a8Q-_x7YpH2sK3dN5e",
        "iv": "AxY8DCtDaGlsbGljb3RoZQ",
        "protected": "eyJlbmMiOiJBMjU2Q0JDLUhTNTEyIn0",
        "recipients": [
            {"encrypted_key": "UGhJT0d4bVp2QmZsZkxzb1Q3d2Z0aXJ1WmJ6Uk1fSWQ"},
        ],
        "tag": "Mz-VPPyU4RlcuYv1IwIvzw",
        "unprotected": {"cty": "application/vcon+json", "uuid": uuid},
    }


def _unsigned_vcon():
    return {
        "vcon": "0.4.0",
        "uuid": "01a12c00-e68e-8eb0-b3b9-738ce8091d76",
        "created_at": "2026-10-11T17:29:10.685747901Z",
        "parties": [{"name": "alice", "tel": "+15551234567"}],
    }


class FakeAsyncRedis:
    """Dict-backed async Redis double: documents are the JSON text the API
    SETs, as ordinary Redis document storage keeps them; ``docs`` holds them
    decoded."""

    def __init__(self):
        self.docs = {}
        self.ttls = {}
        self.zsets = {}
        self.lists = {}
        self.sets = {}
        self.expire = AsyncMock()
        self.zadd = AsyncMock(side_effect=self._zadd)
        self.sadd = AsyncMock(side_effect=self._sadd)
        self.rpush = AsyncMock(side_effect=self._rpush)
        self.keys = AsyncMock(side_effect=self._keys)

    async def set(self, key, payload, **kwargs):
        self.docs[key] = json.loads(payload)
        self.ttls[key] = kwargs.get("ex")

    async def get(self, key):
        doc = self.docs.get(key)
        return json.dumps(doc) if doc is not None else None

    async def mget(self, keys):
        return [await self.get(key) for key in keys]

    async def delete(self, *keys):
        return sum(self.docs.pop(key, None) is not None for key in keys)

    async def _zadd(self, name, mapping):
        self.zsets.setdefault(name, {}).update(mapping)

    async def _sadd(self, name, *values):
        self.sets.setdefault(name, set()).update(values)

    async def _rpush(self, name, *values):
        self.lists.setdefault(name, []).extend(values)

    async def _keys(self, pattern):
        prefix = pattern.rstrip("*")
        return [k for k in self.docs if k.startswith(prefix)]


@pytest.fixture
def fake_redis():
    fake = FakeAsyncRedis()
    previous = getattr(api, "redis_async", None)
    api.redis_async = fake
    try:
        yield fake
    finally:
        api.redis_async = previous


def _post_external(body, key=KEY):
    with patch("config.Configuration.get_ingress_auth", return_value={INGRESS: KEY}):
        return TestClient(api.app).post(
            f"/vcon/external-ingress?ingress_list={INGRESS}",
            json=body,
            headers={CONSERVER_HEADER_NAME: key},
        )


def _post_internal(body):
    with patch.object(api, "api_keys", [KEY]):
        return TestClient(api.app).post(
            "/vcon", json=body, headers={CONSERVER_HEADER_NAME: KEY}
        )


def _get(path):
    with patch.object(api, "api_keys", [KEY]):
        return TestClient(api.app).get(path, headers={CONSERVER_HEADER_NAME: KEY})


POSTERS = {"external-ingress": (_post_external, 204), "post_vcon": (_post_internal, 201)}


# --- the helper ----------------------------------------------------------------


def test_is_encrypted_vcon_needs_both_ciphertext_and_recipients():
    from lib.encrypted_vcon import is_encrypted_vcon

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
    for rewrite in (normalize_legacy_fields, VconRedis._enforce_spec_on_write,
                    lambda d: to_legacy(d, "0.0.1")):
        got = copy.deepcopy(sent)
        assert rewrite(got) == sent
        assert got == sent


# --- POST: accepted and stored exactly as sent ------------------------------------


@pytest.mark.parametrize("route", sorted(POSTERS))
def test_encrypted_vcon_is_stored_exactly_as_sent(fake_redis, route):
    post, status = POSTERS[route]
    sent = _encrypted_vcon()
    response = post(copy.deepcopy(sent))
    assert response.status_code == status, response.text
    stored = fake_redis.docs[f"vcon:{UUID}"]
    assert stored == sent
    assert list(stored) == list(sent)
    assert fake_redis.docs.keys() == {f"vcon:{UUID}"}


def test_post_vcon_answers_the_encrypted_vcon_unchanged(fake_redis):
    sent = _encrypted_vcon()
    response = _post_internal(copy.deepcopy(sent))
    assert response.status_code == 201, response.text
    assert response.json() == sent


@pytest.mark.parametrize("route", sorted(POSTERS))
def test_extra_jwe_members_are_kept(fake_redis, route):
    # A member this server does not know (here the JWE "aad" and a recipient
    # header) is part of what the client sent; it is stored, not dropped.
    post, status = POSTERS[route]
    sent = _encrypted_vcon()
    sent["aad"] = "c29tZS1hYWQ"
    sent["recipients"][0]["header"] = {"alg": "RSA-OAEP-256", "kid": "k1"}
    assert post(copy.deepcopy(sent)).status_code == status
    assert fake_redis.docs[f"vcon:{UUID}"] == sent


@pytest.mark.parametrize("route", sorted(POSTERS))
def test_sorted_set_score_is_the_receive_time(fake_redis, route):
    post, status = POSTERS[route]
    before = int(time.time())
    assert post(_encrypted_vcon()).status_code == status
    after = int(time.time())
    score = fake_redis.zsets[VCON_SORTED_SET_NAME][f"vcon:{UUID}"]
    assert before <= score <= after


@pytest.mark.parametrize("route", sorted(POSTERS))
def test_encrypted_vcon_gets_the_default_expiry(fake_redis, route):
    from settings import VCON_REDIS_EXPIRY

    post, status = POSTERS[route]
    assert post(_encrypted_vcon()).status_code == status
    assert fake_redis.ttls[f"vcon:{UUID}"] == VCON_REDIS_EXPIRY


@pytest.mark.parametrize("route", sorted(POSTERS))
def test_encrypted_vcon_is_not_party_indexed(fake_redis, route):
    post, status = POSTERS[route]
    assert post(_encrypted_vcon()).status_code == status
    fake_redis.sadd.assert_not_awaited()


def test_external_ingress_enqueues_the_uuid(fake_redis):
    assert _post_external(_encrypted_vcon()).status_code == 204
    assert fake_redis.lists[INGRESS] == [UUID]


def test_post_vcon_enqueues_on_requested_ingress_lists(fake_redis):
    with patch.object(api, "api_keys", [KEY]):
        response = TestClient(api.app).post(
            "/vcon?ingress_lists=a&ingress_lists=b",
            json=_encrypted_vcon(),
            headers={CONSERVER_HEADER_NAME: KEY},
        )
    assert response.status_code == 201, response.text
    assert fake_redis.lists == {"a": [UUID], "b": [UUID]}


def test_external_ingress_still_refuses_a_wrong_key(fake_redis):
    response = _post_external(_encrypted_vcon(), key="not-the-key")
    assert response.status_code == 403
    assert fake_redis.docs == {}
    assert fake_redis.lists == {}


def test_post_vcon_still_refuses_a_wrong_key(fake_redis):
    with patch.object(api, "api_keys", [KEY]):
        response = TestClient(api.app).post(
            "/vcon", json=_encrypted_vcon(), headers={CONSERVER_HEADER_NAME: "nope"}
        )
    assert response.status_code == 403
    assert fake_redis.docs == {}


@pytest.mark.parametrize("route", sorted(POSTERS))
def test_upper_case_uuid_is_keyed_canonically_and_stored_unchanged(fake_redis, route):
    # GET /vcon/{uuid} looks up the canonical lower-case form, so the key is
    # canonical; the member itself is part of the encrypted vCon and is kept.
    post, status = POSTERS[route]
    sent = _encrypted_vcon(uuid=UUID.upper())
    assert post(copy.deepcopy(sent)).status_code == status
    assert fake_redis.docs[f"vcon:{UUID}"] == sent


# --- duplicates: the same as for an unsigned vCon ----------------------------------


@pytest.mark.parametrize("route", sorted(POSTERS))
@pytest.mark.parametrize("kind", ["unsigned", "encrypted"])
def test_duplicate_post_replaces_the_stored_vcon(fake_redis, route, kind):
    # The server's behavior for an unsigned vCon on both routes: a second POST
    # of the same uuid succeeds with the same status, replaces the stored
    # document, and enqueues the uuid again. The encrypted form does the same.
    post, status = POSTERS[route]
    if kind == "unsigned":
        first, uuid = _unsigned_vcon(), _unsigned_vcon()["uuid"]
        second = dict(first, subject="second")
    else:
        first, uuid = _encrypted_vcon(), UUID
        second = dict(first, ciphertext="c2Vjb25k")
    assert post(copy.deepcopy(first)).status_code == status
    assert post(copy.deepcopy(second)).status_code == status
    stored = fake_redis.docs[f"vcon:{uuid}"]
    if kind == "unsigned":
        assert stored["subject"] == "second"
    else:
        assert stored == second
    if route == "external-ingress":
        assert fake_redis.lists[INGRESS] == [uuid, uuid]


# --- malformed encrypted bodies are refused --------------------------------------


def _malformed(mutate):
    body = _encrypted_vcon()
    mutate(body)
    return body


MALFORMED = {
    "recipients empty": (lambda b: b.update(recipients=[]), "recipients"),
    "recipients not an array": (lambda b: b.update(recipients={"encrypted_key": "a"}), "recipients"),
    "recipient not an object": (lambda b: b.update(recipients=["abc"]), "recipients"),
    "encrypted_key missing": (lambda b: b["recipients"][0].pop("encrypted_key"), "encrypted_key"),
    "encrypted_key not a string": (lambda b: b["recipients"][0].update(encrypted_key=5), "encrypted_key"),
    "encrypted_key not base64url": (lambda b: b["recipients"][0].update(encrypted_key="a+b/"), "encrypted_key"),
    "recipient header not an object": (lambda b: b["recipients"][0].update(header="x"), "header"),
    "ciphertext not a string": (lambda b: b.update(ciphertext={"a": 1}), "ciphertext"),
    "ciphertext empty": (lambda b: b.update(ciphertext=""), "ciphertext"),
    "ciphertext not base64url": (lambda b: b.update(ciphertext="abc=="), "ciphertext"),
    "iv missing": (lambda b: b.pop("iv"), "iv"),
    "iv not a string": (lambda b: b.update(iv=None), "iv"),
    "tag missing": (lambda b: b.pop("tag"), "tag"),
    "tag not a string": (lambda b: b.update(tag=7), "tag"),
    "protected not a string": (lambda b: b.update(protected={"enc": "A256CBC-HS512"}), "protected"),
    "aad not a string": (lambda b: b.update(aad=1), "aad"),
    "unprotected missing": (lambda b: b.pop("unprotected"), "unprotected"),
    "unprotected not an object": (lambda b: b.update(unprotected="x"), "unprotected"),
    "uuid missing": (lambda b: b["unprotected"].pop("uuid"), "uuid"),
    "uuid not a string": (lambda b: b["unprotected"].update(uuid=12), "uuid"),
    "uuid not a UUID": (lambda b: b["unprotected"].update(uuid="not-a-uuid"), "uuid"),
    "uuid not in hyphenated form": (
        lambda b: b["unprotected"].update(uuid="urn:uuid:" + UUID), "uuid"),
}


@pytest.mark.parametrize("case", sorted(MALFORMED))
@pytest.mark.parametrize("route", sorted(POSTERS))
def test_malformed_encrypted_vcon_is_refused_with_422(fake_redis, route, case):
    post, _ = POSTERS[route]
    mutate, member = MALFORMED[case]
    response = post(_malformed(mutate))
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert isinstance(detail, list) and detail
    # The message names the offending member and says it is the encrypted form.
    assert any(member in e["loc"] for e in detail), detail
    assert all("encrypted vCon" in e["msg"] for e in detail), detail
    # Never the unsigned-form error a client would get before this change.
    assert ["body", "vcon"] not in [e["loc"] for e in detail]
    assert fake_redis.docs == {}
    assert fake_redis.lists == {}


def test_a_body_with_ciphertext_but_no_recipients_is_still_an_unsigned_vcon(fake_redis):
    # Section 5.4 needs both members; with only one the body is validated as
    # an unsigned vCon, exactly as before.
    body = _encrypted_vcon()
    del body["recipients"]
    response = _post_external(body)
    assert response.status_code == 422
    locs = [e["loc"] for e in response.json()["detail"]]
    assert ["body", "vcon"] in locs


def test_unsigned_validation_errors_keep_their_shape(fake_redis):
    # FastAPI's own 422 for the Vcon model: loc starts with "body".
    body = _unsigned_vcon()
    del body["vcon"]
    response = _post_external(body)
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "vcon"]
    assert response.json()["detail"][0]["type"] == "missing"


def test_external_ingress_validates_the_body_before_the_key(fake_redis):
    # Unchanged order: a malformed body with a wrong key is a 422, as it was
    # when FastAPI validated the Vcon body parameter before the handler ran.
    response = _post_external(_malformed(lambda b: b.update(recipients=[])), key="nope")
    assert response.status_code == 422


# --- reads ---------------------------------------------------------------------


@pytest.mark.parametrize("egress_version", [None, "0.0.1"])
def test_get_vcon_returns_the_encrypted_vcon_unchanged(fake_redis, egress_version):
    sent = _encrypted_vcon()
    assert _post_external(copy.deepcopy(sent)).status_code == 204
    with patch("settings.EGRESS_FORMAT_VERSION", egress_version):
        response = _get(f"/vcon/{UUID}")
    assert response.status_code == 200, response.text
    assert response.json() == sent


@pytest.mark.parametrize("egress_version", [None, "0.0.1"])
def test_get_vcons_batch_returns_the_encrypted_vcon_unchanged(fake_redis, egress_version):
    sent = _encrypted_vcon()
    unsigned = _unsigned_vcon()
    assert _post_external(copy.deepcopy(sent)).status_code == 204
    assert _post_external(copy.deepcopy(unsigned)).status_code == 204
    with patch("settings.EGRESS_FORMAT_VERSION", egress_version):
        response = _get(f"/vcons?vcon_uuids={UUID}&vcon_uuids={unsigned['uuid']}")
    assert response.status_code == 200, response.text
    got = response.json()
    assert got[0] == sent
    assert got[1]["uuid"] == unsigned["uuid"]


def test_get_vcon_uuids_lists_the_encrypted_vcon(fake_redis):
    assert _post_external(_encrypted_vcon()).status_code == 204
    fake_redis.zrevrangebyscore = AsyncMock(
        return_value=list(fake_redis.zsets[VCON_SORTED_SET_NAME]))
    response = _get("/vcon")
    assert response.status_code == 200, response.text
    assert response.json() == [UUID]


def test_index_vcons_skips_the_encrypted_vcon(fake_redis):
    assert _post_external(_encrypted_vcon()).status_code == 204
    assert _post_external(_unsigned_vcon()).status_code == 204
    fake_redis.sadd.reset_mock()
    response = _get("/index_vcons")
    assert response.status_code == 200, response.text
    # Only the unsigned vCon's one party had something to index.
    assert {c.args[0] for c in fake_redis.sadd.await_args_list} == {
        "tel:+15551234567", "name:alice"}


def test_get_after_redis_expiry_reloads_the_encrypted_vcon_unchanged(fake_redis):
    sent = _encrypted_vcon()
    storage = MagicMock()
    storage.get.return_value = copy.deepcopy(sent)
    with patch("config.Configuration.get_storages", return_value=["file"]), \
         patch.object(api, "Storage", return_value=storage):
        response = _get(f"/vcon/{UUID}")
    assert response.status_code == 200, response.text
    assert response.json() == sent
    # Cached back into Redis unchanged.
    assert fake_redis.docs[f"vcon:{UUID}"] == sent


def test_reingress_after_redis_expiry_reloads_the_encrypted_vcon(fake_redis):
    sent = _encrypted_vcon()
    storage = MagicMock()
    storage.get.return_value = copy.deepcopy(sent)
    with patch.object(api, "api_keys", [KEY]), \
         patch("config.Configuration.get_storages", return_value=["file"]), \
         patch.object(api, "Storage", return_value=storage):
        response = TestClient(api.app).post(
            f"/vcon/ingress?ingress_list={INGRESS}",
            json=[UUID],
            headers={CONSERVER_HEADER_NAME: KEY},
        )
    assert response.status_code == 204, response.text
    assert fake_redis.lists[INGRESS] == [UUID]
    assert fake_redis.docs[f"vcon:{UUID}"] == sent


# --- the conserver side: VconRedis, the chain, the deployed storages ---------------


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
def sync_redis():
    fake = FakeSyncRedis({f"vcon:{UUID}": _encrypted_vcon()})
    with patch("lib.vcon_redis.redis", fake):
        yield fake


def test_vcon_redis_returns_the_encrypted_dict_unchanged(sync_redis):
    from lib.vcon_redis import VconRedis

    assert VconRedis().get_vcon_dict(UUID) == _encrypted_vcon()


def test_vcon_redis_get_vcon_wraps_the_encrypted_dict_unchanged(sync_redis):
    # Storages read through VconRedis.get_vcon; the wrapper must not add or
    # drop a member (common/vcon.py's Vcon is a deep copy).
    from lib.vcon_redis import VconRedis

    assert VconRedis().get_vcon(UUID).to_dict() == _encrypted_vcon()
    assert sync_redis.docs[f"vcon:{UUID}"] == _encrypted_vcon()


def test_vcon_redis_storage_fallback_recaches_unchanged():
    from lib.vcon_redis import VconRedis

    fake = FakeSyncRedis()
    storage = MagicMock()
    storage.get.return_value = _encrypted_vcon()
    with patch("lib.vcon_redis.redis", fake), \
         patch("lib.vcon_redis.Configuration.get_storages", return_value=["file"]), \
         patch("lib.vcon_redis.Storage", return_value=storage):
        assert VconRedis().get_vcon_dict(UUID) == _encrypted_vcon()
    assert fake.docs[f"vcon:{UUID}"] == _encrypted_vcon()


def _chain(links):
    return {"name": "enc_chain", "links": links, "storages": ["file", "postgres"],
            "egress_lists": []}


@pytest.fixture
def chain_env(sync_redis):
    import main as main_module

    link_module = MagicMock()
    link_module.run.side_effect = lambda vcon_id, name, opts: vcon_id
    saved = []
    storage_cls = MagicMock(side_effect=lambda name: MagicMock(
        save=MagicMock(side_effect=lambda vcon_id: saved.append((name, vcon_id)))))
    previous = getattr(main_module, "config", None)
    main_module.config = {"links": {"mark_observer": {"module": "fake_tag", "options": {}}}}
    try:
        with patch.dict("main.imported_modules", {"fake_tag": link_module}), \
             patch("main.Storage", storage_cls), \
             patch("main.is_parallel_storage_enabled", return_value=False):
            yield main_module, link_module, saved
    finally:
        main_module.config = previous


def test_chain_skips_links_but_runs_storages_for_an_encrypted_vcon(chain_env, sync_redis, caplog):
    main_module, link_module, saved = chain_env
    # logging.conf sets propagate = 0 on "main"; caplog listens on the root.
    with patch.object(main_module.logger, "propagate", True), \
         caplog.at_level(logging.INFO, logger="main"):
        main_module.VconChainRequest(_chain(["mark_observer"]), UUID).process()
    link_module.run.assert_not_called()
    assert saved == [("file", UUID), ("postgres", UUID)]
    skip_logs = [r for r in caplog.records
                 if r.levelno == logging.INFO and "encrypted" in r.getMessage()]
    assert skip_logs, [r.getMessage() for r in caplog.records]
    assert "mark_observer" in skip_logs[0].getMessage()
    assert sync_redis.docs[f"vcon:{UUID}"] == _encrypted_vcon()


def test_chain_still_runs_links_for_an_unsigned_vcon(chain_env, sync_redis):
    main_module, link_module, saved = chain_env
    unsigned = _unsigned_vcon()
    sync_redis.docs[f"vcon:{unsigned['uuid']}"] = unsigned
    main_module.VconChainRequest(_chain(["mark_observer"]), unsigned["uuid"]).process()
    link_module.run.assert_called_once()
    assert saved == [("file", unsigned["uuid"]), ("postgres", unsigned["uuid"])]


# --- file storage -------------------------------------------------------------------


def _file_opts(tmp_path, **extra):
    opts = {"path": str(tmp_path), "organize_by_date": True, "compression": False,
            "max_file_size": 10485760, "file_permissions": 0o644, "dir_permissions": 0o755}
    opts.update(extra)
    return opts


@pytest.mark.parametrize("compression", [False, True])
def test_file_storage_saves_and_gets_the_encrypted_vcon_unchanged(sync_redis, tmp_path, compression):
    from storage import file as file_storage

    opts = _file_opts(tmp_path, compression=compression)
    file_storage.save(UUID, opts)
    # No created_at to date it by: stored flat under the base path.
    ext = "json.gz" if compression else "json"
    written = Path(tmp_path) / f"{UUID}.{ext}"
    assert written.exists(), list(Path(tmp_path).rglob("*"))
    opener = gzip.open if compression else open
    with opener(written, "rt", encoding="utf-8") as f:
        assert json.load(f) == _encrypted_vcon()
    assert file_storage.get(UUID, opts) == _encrypted_vcon()


def test_file_storage_enforces_max_file_size_for_encrypted(sync_redis, tmp_path):
    from storage import file as file_storage

    size = len(json.dumps(_encrypted_vcon()).encode("utf-8"))
    with pytest.raises(ValueError, match="exceeds max file size"):
        file_storage.save(UUID, _file_opts(tmp_path, max_file_size=size - 1))
    assert list(Path(tmp_path).rglob("*.json")) == []
    file_storage.save(UUID, _file_opts(tmp_path, max_file_size=size))
    assert file_storage.get(UUID, _file_opts(tmp_path)) == _encrypted_vcon()


# --- postgres storage -----------------------------------------------------------------


@pytest.mark.parametrize("egress_version", [None, "0.0.1"])
def test_postgres_storage_stores_the_encrypted_json_unchanged(sync_redis, egress_version):
    from datetime import datetime

    from lib.vcon_redis import VconRedis
    from storage import postgres as pg_storage

    model = MagicMock()
    # tests/storage/test_egress_compat_integration.py imports this module while
    # lib.vcon_redis is a MagicMock, which leaves a mock VconRedis behind in it.
    with patch.object(pg_storage, "VconRedis", VconRedis), \
         patch.object(pg_storage, "get_db_connection", return_value=MagicMock()), \
         patch.object(pg_storage, "create_vcons_model", return_value=model), \
         patch("settings.EGRESS_FORMAT_VERSION", egress_version):
        pg_storage.save(UUID, {"table_name": "vcons_observed"})
    model.insert.assert_called_once()
    row = model.insert.call_args.kwargs
    assert row["vcon_json"] == _encrypted_vcon()
    assert str(row["id"]) == UUID and str(row["uuid"]) == UUID
    assert isinstance(row["created_at"], datetime)
    assert row["subject"] is None
    # Upsert: a duplicate replaces the row, as for an unsigned vCon.
    model.insert.return_value.on_conflict.assert_called_once()
    assert model.insert.return_value.on_conflict.call_args.kwargs["update"]["vcon_json"] == _encrypted_vcon()


# --- JWE shape: trailing newline ----------------------------------------------------


@pytest.mark.parametrize("member", ["ciphertext", "iv", "tag", "protected"])
def test_base64url_members_reject_a_trailing_newline(member):
    from lib.encrypted_vcon import encrypted_vcon_errors

    body = _encrypted_vcon()
    body[member] = body[member] + "\n"
    assert [loc for loc, _ in encrypted_vcon_errors(body)] == [(member,)]


def test_encrypted_key_rejects_a_trailing_newline():
    from lib.encrypted_vcon import encrypted_vcon_errors

    body = _encrypted_vcon()
    body["recipients"][0]["encrypted_key"] += "\n"
    assert [loc for loc, _ in encrypted_vcon_errors(body)] == [("recipients", 0, "encrypted_key")]


# --- storages that cannot read an encrypted vCon are skipped, not dead-lettered -----


def _storage_factory(accepting, saved):
    def make(name):
        storage = MagicMock()
        storage.accepts_encrypted_vcon = name in accepting
        storage.save.side_effect = lambda vcon_id: saved.append((name, vcon_id))
        return storage
    return MagicMock(side_effect=make)


def test_chain_skips_storages_that_do_not_accept_an_encrypted_vcon(sync_redis):
    import main as main_module

    saved = []
    chain = {"name": "enc_chain", "links": [], "egress_lists": [],
             "storages": ["file", "elasticsearch", "postgres", "mongo"]}
    with patch("main.Storage", _storage_factory({"file", "postgres"}, saved)), \
         patch("main.is_parallel_storage_enabled", return_value=False), \
         patch.object(main_module.VconChainRequest, "_dead_letter_storage") as dead_letter:
        main_module.VconChainRequest(chain, UUID).process()
    assert saved == [("file", UUID), ("postgres", UUID)]
    dead_letter.assert_not_called()


def test_chain_saves_an_unsigned_vcon_to_every_storage(sync_redis):
    import main as main_module

    unsigned = _unsigned_vcon()
    sync_redis.docs[f"vcon:{unsigned['uuid']}"] = unsigned
    saved = []
    chain = {"name": "enc_chain", "links": [], "egress_lists": [],
             "storages": ["file", "elasticsearch", "postgres", "mongo"]}
    with patch("main.Storage", _storage_factory({"file", "postgres"}, saved)), \
         patch("main.is_parallel_storage_enabled", return_value=False):
        main_module.VconChainRequest(chain, unsigned["uuid"]).process()
    assert [name for name, _ in saved] == ["file", "elasticsearch", "postgres", "mongo"]


def test_encryption_is_read_once_per_chain_run(sync_redis):
    import main as main_module

    saved = []
    chain = {"name": "enc_chain", "links": ["mark_observer"], "egress_lists": [],
             "storages": ["file", "elasticsearch", "postgres"]}
    with patch("main.Storage", _storage_factory({"file", "postgres"}, saved)), \
         patch("main.is_parallel_storage_enabled", return_value=False), \
         patch("main.VconRedis") as redis_cls:
        redis_cls.return_value.get_vcon_dict.return_value = _encrypted_vcon()
        main_module.VconChainRequest(chain, UUID).process()
    redis_cls.return_value.get_vcon_dict.assert_called_once_with(UUID)


def test_storage_module_must_opt_in_to_encrypted_vcons():
    import types

    from storage.base import Storage

    storage = Storage.__new__(Storage)
    storage.module = types.SimpleNamespace()
    assert storage.accepts_encrypted_vcon is False
    storage.module = types.SimpleNamespace(ACCEPTS_ENCRYPTED_VCON=True)
    assert storage.accepts_encrypted_vcon is True


# --- storages that opt in ------------------------------------------------------------


def test_s3_storage_stores_the_encrypted_vcon_unchanged_dated_by_storage_day(sync_redis):
    from datetime import datetime, timezone

    from lib.vcon_redis import VconRedis
    from storage import s3 as s3_storage

    client = MagicMock()
    # See the postgres test: the module may hold a mock VconRedis.
    with patch.object(s3_storage, "VconRedis", VconRedis), \
         patch.object(s3_storage, "_create_s3_client", return_value=client), \
         patch("settings.EGRESS_FORMAT_VERSION", "0.0.1"):
        s3_storage.save(UUID, {"aws_bucket": "bkt", "s3_path": None})
    day = datetime.now(timezone.utc).strftime("%Y/%m/%d")
    puts = {c.kwargs["Key"]: c.kwargs["Body"] for c in client.put_object.call_args_list}
    body_keys = [k for k in puts if day in k]
    assert len(body_keys) == 1, list(puts)
    assert json.loads(puts[body_keys[0]]) == _encrypted_vcon()
    lookup = [v for k, v in puts.items() if k not in body_keys]
    assert lookup == [day.encode()]


def test_webhook_posts_the_encrypted_vcon_without_adding_a_vcon_member(sync_redis):
    from storage import webhook as webhook_storage

    session = MagicMock()
    session.post.return_value = MagicMock(status_code=200, text="ok")
    with patch.object(webhook_storage, "_get_session", return_value=session):
        webhook_storage.save(UUID, {"webhook-urls": ["https://example.invalid/hook"], "headers": {}})
    assert session.post.call_args.kwargs["json"] == _encrypted_vcon()


def test_redis_storage_stores_the_encrypted_vcon_unchanged(sync_redis):
    from storage import redis_storage

    client = MagicMock()
    with patch.object(redis_storage, "redis", client):
        redis_storage.save(UUID, {"prefix": "archive", "expires": 60})
    key, payload = client.set.call_args.args
    assert key == f"archive:{UUID}"
    assert json.loads(payload) == _encrypted_vcon()
