"""What the conserver stores validates against the core-04 JSON schema.

``schema/vcon-core-04.schema.json`` is ``vcon_json_schema.json`` from the IETF
vCon WG repository https://github.com/ietf-wg-vcon/draft-ietf-vcon-vcon-core,
tag draft-ietf-vcon-vcon-core-04, commit
99589dd0b474d95c2feed52165fc2c95b1191d3d, unmodified (sha256 pinned below).
It is the draft's Appendix B schema; Appendix B is informational and the
draft's text governs. IETF code components are available under the Revised BSD
License (IETF Trust Legal Provisions section 4.c).

Format checks. jsonschema's FormatChecker checks ``uuid`` with the standard
library. ``date-time`` and ``uri`` need the optional rfc3339-validator and
rfc3986-validator packages, which this project does not install, so without
help both would pass anything. ``date-time`` is therefore checked by
``_date_time`` below (RFC 3339 section 5.6, upper-case T and Z as JMAP section
1.4 requires for core-04's Date). ``uri`` is not checked.
"""
import hashlib
import json
import pathlib
import re
from datetime import datetime
from unittest.mock import patch

import jsonschema
import pytest

from lib.vcon_redis import VconRedis
from vcon import Vcon

SCHEMA_PATH = pathlib.Path(__file__).parent / "schema" / "vcon-core-04.schema.json"
SCHEMA_SHA256 = "b3c1ae28041dea304c978a0e9e04da18253fa58517ad3472a6adf1167c01a8d9"
SCHEMA = json.loads(SCHEMA_PATH.read_text())

_RFC3339_DATE_TIME = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})\Z")

FORMAT_CHECKER = jsonschema.FormatChecker()


@FORMAT_CHECKER.checks("date-time", raises=ValueError)
def _date_time(value):
    if not isinstance(value, str):
        return True
    if not _RFC3339_DATE_TIME.match(value):
        raise ValueError(f"not an RFC 3339 date-time: {value!r}")
    datetime.fromisoformat(value)  # rejects month 13, hour 24, ...
    return True


VALIDATOR = jsonschema.Draft7Validator(SCHEMA, format_checker=FORMAT_CHECKER)


def errors(doc):
    return sorted(f"{list(e.absolute_path)}: {e.message}" for e in VALIDATOR.iter_errors(doc))


def stored(vcon):
    """The dict VconRedis.store_vcon writes."""
    return VconRedis._enforce_spec_on_write(vcon.to_dict())


def base_vcon():
    return Vcon({
        "vcon": "0.4.0",
        "uuid": "01928e10-193e-8231-b9a2-279e0d16bc46",
        "created_at": "2026-10-11T17:27:00.273606593+00:00",
        "parties": [{"name": "caller"}, {"name": "callee"}],
        "dialog": [{"type": "text", "start": "2026-10-11T17:27:00Z",
                    "parties": [0, 1], "body": "hi", "encoding": "none",
                    "mediatype": "text/plain"}],
        "attachments": [],
        "analysis": [],
    })


# --- the instrument ---------------------------------------------------------


def test_vendored_schema_is_the_core04_appendix_b_file():
    assert hashlib.sha256(SCHEMA_PATH.read_bytes()).hexdigest() == SCHEMA_SHA256


def test_base_vcon_is_valid():
    assert errors(stored(base_vcon())) == []


@pytest.mark.parametrize("bad", [
    "2026-10-12T00:10:40.503486+00+00:00",  # what Vcon.build_new() used to write
    "2026-10-11T17:27:00",                  # no offset
    "2026-10-11t17:27:00z",                 # lower case: JMAP section 1.4
    "2026-13-11T17:27:00Z",                 # month 13
    "2026-10-11T17:27:00Z\n",
])
def test_date_time_format_is_checked(bad):
    doc = stored(base_vcon())
    doc["created_at"] = bad
    assert any("created_at" in e for e in errors(doc)), errors(doc)


def test_uuid_format_is_checked():
    doc = stored(base_vcon())
    doc["uuid"] = "not-a-uuid"
    assert errors(doc) == ["['uuid']: 'not-a-uuid' is not a 'uuid'"]


# --- what the conserver writes ----------------------------------------------


def test_tags_attachment_validates_after_store():
    vcon = base_vcon()
    vcon.add_tag("source", "sipnab")
    assert errors(stored(vcon)) == []


class _FakeRedis:
    """Just enough of plain Redis GET/SET for VconRedis.store_vcon / get_vcon_dict."""

    def __init__(self):
        self.keys = {}

    def set(self, key, payload, **kwargs):
        self.keys[key] = payload

    def get(self, key):
        return self.keys.get(key)


def test_tag_link_output_read_back_from_redis_validates():
    from links.tag import run

    redis = _FakeRedis()
    vcon = base_vcon()
    redis.set(f"vcon:{vcon.uuid}", json.dumps(stored(vcon)))
    with patch("lib.vcon_redis.redis", redis):
        assert run(vcon.uuid, "tag", {"tags": ["a:1", "b:2"]}) == vcon.uuid
        read_back = VconRedis().get_vcon_dict(vcon.uuid)
    assert errors(read_back) == []
    tags = [a for a in read_back["attachments"] if a.get("purpose") == "tags"]
    assert len(tags) == 1
    assert json.loads(tags[0]["body"]) == ["a:1", "b:2"]
    assert read_back["created_at"] == "2026-10-11T17:27:00.273606593+00:00"


def test_add_attachment_json_validates_after_store():
    vcon = base_vcon()
    vcon.add_attachment(body={"k": "v"}, type="notes")
    assert errors(stored(vcon)) == []
