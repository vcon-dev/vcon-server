import pytest
import warnings
from vcon import Vcon
import json
import re
from datetime import datetime, timezone

"""
This covers testing the main methods of the Vcon class, including:

Building from JSON
Building a new instance
Adding and retrieving tags
Adding and finding attachments
Adding and finding analysis
Adding parties and dialogs
Serializing to JSON
Generating a UUID8 based on a domain name


"""
def test_build_from_json():
    json_string = '{"uuid": "12345", "vcon": "0.0.1", "created_at": "2023-05-02T12:00:00+00:00", "redacted": {}, "group": [], "parties": [], "dialog": [], "attachments": [], "analysis": []}'
    vcon = Vcon.build_from_json(json_string)
    assert vcon.uuid == "12345"
    assert vcon.vcon == "0.0.1"
    assert vcon.created_at == "2023-05-02T12:00:00+00:00"


def test_build_new():
    vcon = Vcon.build_new()
    assert vcon.uuid is not None
    assert vcon.vcon == "0.0.1"
    assert vcon.created_at is not None


def test_build_new_created_at_is_rfc3339():
    # core-04 section 4.1.5: created_at is a Date, an RFC 3339 date-time.
    # isoformat()[:-3] + "+00:00" assumed a naive datetime; on an aware one
    # it produced "...+00+00:00".
    created_at = Vcon.build_new().created_at
    assert re.match(
        r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{3})?\+00:00\Z", created_at), created_at
    parsed = datetime.fromisoformat(created_at)
    assert parsed.utcoffset().total_seconds() == 0
    assert abs((datetime.now(timezone.utc) - parsed).total_seconds()) < 60


@pytest.mark.parametrize("now, expected", [
    (datetime(2026, 10, 11, 17, 27, 0, 273606, tzinfo=timezone.utc), "2026-10-11T17:27:00.273+00:00"),
    # JMAP (RFC 8620) section 1.4, which core-04's Date type cites: the
    # time-secfrac MUST be omitted if zero.
    (datetime(2026, 10, 11, 17, 27, 0, 999, tzinfo=timezone.utc), "2026-10-11T17:27:00+00:00"),
])
def test_rfc3339_now_formats_milliseconds_and_omits_a_zero_fraction(now, expected):
    from vcon import rfc3339_now

    assert rfc3339_now(now) == expected


def test_tags():
    vcon = Vcon.build_new()
    assert vcon.tags is None
    
    vcon.add_tag("test_tag", "test_value")
    assert vcon.get_tag("test_tag") == "test_value"


def test_add_attachment():
    vcon = Vcon.build_new()
    vcon.add_attachment(body={"key": "value"}, type="test_type")
    attachment = vcon.find_attachment_by_purpose("test_type")
    # Per draft-ietf-vcon-vcon-core-04 §2.3.2, with encoding "json" body is
    # the JSON value itself — a dict input is kept as-is and ``encoding`` is
    # forced to ``json``, no stringification.
    assert attachment["body"] == {"key": "value"}
    assert attachment["encoding"] == "json"
    assert Vcon.decoded_body(attachment) == {"key": "value"}


def test_add_attachment_keeps_freeform_string_body_unchanged():
    vcon = Vcon.build_new()
    vcon.add_attachment(body="just text", type="note", encoding="none")
    attachment = vcon.find_attachment_by_purpose("note")
    assert {k: attachment[k] for k in ("type", "body", "encoding")} == {
        "type": "note", "body": "just text", "encoding": "none"}


def test_add_attachment_keeps_list_body_raw():
    vcon = Vcon.build_new()
    vcon.add_attachment(body=["category:1", "category:2"], type="tags")
    attachment = vcon.find_attachment_by_purpose("tags")
    assert attachment["body"] == ["category:1", "category:2"]
    assert attachment["encoding"] == "json"


def test_add_attachment_only_validates_json_for_str_body():
    # A dict/list body is never JSON-validated (it's already a Python
    # value); only a str body claiming encoding="json" is checked.
    vcon = Vcon.build_new()
    with pytest.raises(Exception):
        vcon.add_attachment(body="not-valid-json", type="bad", encoding="json")
    # A dict body never raises — it's stored as-is, no JSON validation.
    vcon.add_attachment(body={"k": "v"}, type="ok")
    assert vcon.find_attachment_by_purpose("ok")["body"] == {"k": "v"}


def test_add_analysis():
    vcon = Vcon.build_new()
    vcon.add_analysis(type="test_type", dialog=[1, 2], vendor="test_vendor", body={"key": "value"})
    analysis = vcon.find_analysis_by_type("test_type")
    assert analysis["body"] == {"key": "value"}
    assert analysis["encoding"] == "json"
    assert analysis["dialog"] == [1, 2]
    assert analysis["vendor"] == "test_vendor"
    assert Vcon.decoded_body(analysis) == {"key": "value"}


def test_add_analysis_keeps_list_body_raw():
    vcon = Vcon.build_new()
    vcon.add_analysis(type="scitt_receipt", dialog=0, vendor="scittles", body=[{"entry_id": "abc"}])
    analysis = vcon.find_analysis_by_type("scitt_receipt")
    assert analysis["body"] == [{"entry_id": "abc"}]
    assert analysis["encoding"] == "json"


def test_add_party():
    vcon = Vcon.build_new()
    vcon.add_party({"id": "party1"})
    assert vcon.find_party_index("id", "party1") == 0


def test_add_dialog():
    vcon = Vcon.build_new()
    vcon.add_dialog({"id": "dialog1"})
    assert vcon.find_dialog("id", "dialog1") == {"id": "dialog1"}


def test_to_json():
    vcon = Vcon.build_new()
    json_string = vcon.to_json()
    assert json.loads(json_string) == vcon.to_dict()


def test_uuid8_domain_name():
    uuid8 = Vcon.uuid8_domain_name("test.com")
    assert uuid8[14] == "8"  # check version is 8


def test_get_tag():
    vcon = Vcon.build_new()
    vcon.add_tag("test_tag", "test_value")
    assert vcon.get_tag("test_tag") == "test_value"
    assert vcon.get_tag("nonexistent_tag") is None


def test_find_attachment_by_type():
    # Deprecated alias — still works for callers written against pre-0.4.0
    # vCon shape, finding attachments stored with the legacy `type` key.
    vcon = Vcon.build_new()
    vcon.add_attachment(body={"key": "value"}, type="test_type")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        found = vcon.find_attachment_by_type("test_type")
        assert {k: found[k] for k in ("type", "body", "encoding")} == {
            "type": "test_type",
            "body": {"key": "value"},
            "encoding": "json",
        }
        assert vcon.find_attachment_by_type("nonexistent_type") is None


def test_find_attachment_by_type_emits_deprecation_warning():
    vcon = Vcon.build_new()
    vcon.add_attachment(body={"k": "v"}, type="x")
    with pytest.warns(DeprecationWarning, match="find_attachment_by_purpose"):
        vcon.find_attachment_by_type("x")


@pytest.fixture
def vcon_logger_propagates():
    # ``common/logging.conf`` sets ``[logger_vcon] propagate = 0`` so log
    # records go straight to the project's JSON stdout handler and bypass
    # the root logger that ``caplog`` attaches to. Force propagation for
    # the duration of the test so ``caplog.records`` actually sees the
    # records, then restore the original setting.
    import logging
    logger = logging.getLogger("vcon")
    saved_propagate = logger.propagate
    saved_disabled = logger.disabled
    logger.propagate = True
    logger.disabled = False
    try:
        yield logger
    finally:
        logger.propagate = saved_propagate
        logger.disabled = saved_disabled


def test_init_coerces_json_string_arg_and_logs_caller(caplog, vcon_logger_propagates):
    # Production logs show callers occasionally pass a JSON-encoded string
    # instead of a dict. Pre-fix, json.loads(json.dumps(str)) silently
    # round-trips and leaves vcon_dict as a str — every downstream method
    # then crashes with TypeError: string indices must be integers.
    # Post-fix, __init__ must coerce the string back to a dict and emit
    # an ERROR log with a caller stack so the originating call site is
    # findable.
    payload = '{"uuid": "abc", "vcon": "0.0.1", "attachments": [{"purpose": "tags", "body": "[]", "encoding": "json"}], "parties": [], "dialog": [], "analysis": [], "group": [], "redacted": {}}'
    with caplog.at_level("ERROR", logger="vcon"):
        v = Vcon(payload)
    assert isinstance(v.vcon_dict, dict)
    assert v.vcon_dict["uuid"] == "abc"
    # add_tag would otherwise raise TypeError here pre-fix
    v.add_tag("k", "v")
    assert any("received a str" in rec.message for rec in caplog.records)
    assert any(rec.stack_info for rec in caplog.records if "received a str" in rec.message)


def test_init_bails_to_empty_dict_for_non_json_string(caplog, vcon_logger_propagates):
    # If the bad input is not even valid JSON, fall through to an empty
    # vcon_dict rather than leaving a poisoned string. Caller stack must
    # still be logged so the broken caller is findable.
    with caplog.at_level("ERROR", logger="vcon"):
        v = Vcon("not even json")
    assert v.vcon_dict == {}
    assert any("received a str" in rec.message for rec in caplog.records)


def test_find_attachment_by_purpose_matches_purpose_key():
    # IETF vCon spec 0.4.0 renamed `type` → `purpose` on attachments. The
    # canonical lookup must find attachments authored by spec-current writers.
    vcon = Vcon.build_new()
    vcon.vcon_dict["attachments"].append(
        {"purpose": "spec_current", "body": {"k": "v"}, "encoding": "none"}
    )
    found = vcon.find_attachment_by_purpose("spec_current")
    assert found is not None
    assert found.get("purpose") == "spec_current"


def test_find_attachment_by_purpose_matches_legacy_type_key():
    # Back-compat: an attachment stored under the old `type` key must still be
    # discoverable via the new canonical lookup name. Mirrors how the Redis
    # storage layer tolerates both shapes.
    vcon = Vcon.build_new()
    vcon.add_attachment(body={"k": "v"}, type="legacy")
    assert vcon.find_attachment_by_purpose("legacy") is not None


def test_find_attachment_by_purpose_tolerates_missing_keys():
    # Some attachments in the wild are missing both `type` and `purpose`
    # (e.g. encoding-only payloads from older link versions). Lookup must not
    # raise KeyError — previously it did `a["type"]` and crashed the chain.
    vcon = Vcon.build_new()
    vcon.vcon_dict["attachments"].append({"body": "no key", "encoding": "none"})
    vcon.add_attachment(body={"k": "v"}, type="findable")
    assert vcon.find_attachment_by_purpose("findable") is not None
    assert vcon.find_attachment_by_purpose("nonexistent") is None


def test_find_analysis_by_type():
    vcon = Vcon.build_new()
    vcon.add_analysis(type="test_type", dialog=[1, 2], vendor="test_vendor", body={"key": "value"})
    assert vcon.find_analysis_by_type("test_type") == {
        "type": "test_type",
        "dialog": [1, 2],
        "vendor": "test_vendor",
        "body": {"key": "value"},
        "encoding": "json",
    }
    assert vcon.find_analysis_by_type("nonexistent_type") is None


def test_find_party_index():
    vcon = Vcon.build_new()
    vcon.add_party({"id": "party1"})
    assert vcon.find_party_index("id", "party1") == 0
    assert vcon.find_party_index("id", "nonexistent_party") is None


def test_find_dialog():
    vcon = Vcon.build_new()
    vcon.add_dialog({"id": "dialog1"})
    assert vcon.find_dialog("id", "dialog1") == {"id": "dialog1"}
    assert vcon.find_dialog("id", "nonexistent_dialog") is None


def test_properties():
    json_string = '{"uuid": "12345", "vcon": "0.0.1", "created_at": "2023-05-02T12:00:00+00:00", "redacted": {"key": "value"}, "group": [1, 2], "parties": [{"id": "party1"}], "dialog": [{"id": "dialog1"}], "attachments": [{"type": "test_type", "encoding":"none", "body": {"key": "value"}}], "analysis": [{"type": "test_type", "dialog": [1, 2], "vendor": "test_vendor", "body": {"key": "value"}}]}'
    vcon = Vcon.build_from_json(json_string)
    assert vcon.uuid == "12345"
    assert vcon.vcon == "0.0.1"
    assert vcon.created_at == "2023-05-02T12:00:00+00:00"
    assert vcon.redacted == {"key": "value"}
    assert vcon.group == [1, 2]
    assert vcon.parties == [{"id": "party1"}]
    assert vcon.dialog == [{"id": "dialog1"}]
    assert vcon.attachments == [{"type": "test_type", "encoding":"none", "body": {"key": "value"}}]
    assert vcon.analysis == [{"type": "test_type", "dialog": [1, 2], "vendor": "test_vendor", "body": {"key": "value"}}]


def test_to_dict():
    vcon = Vcon.build_new()
    vcon_dict = vcon.to_dict()
    assert isinstance(vcon_dict, dict)
    assert vcon_dict == json.loads(vcon.to_json())


def test_dumps():
    vcon = Vcon.build_new()
    json_string = vcon.dumps()
    assert isinstance(json_string, str)
    assert json_string == vcon.to_json()


def test_error_handling():
    with pytest.raises(json.JSONDecodeError):
        Vcon.build_from_json("invalid_json")


# ---------------------------------------------------------------------------
# Body decoding regression coverage. Per draft-ietf-vcon-vcon-core-04 §2.3.2,
# an ``encoding: "json"`` body is the JSON value itself (dict/list); the
# Redis store path (VconRedis._enforce_spec_on_write) only fixes a mismatched
# encoding, never stringifies. Some rows may still carry the legacy -02
# stringified shape (a str body under encoding "json"). Read-side callers
# must round-trip through Vcon.decoded_body so they see the same Python value
# regardless of which shape is on disk.
# ---------------------------------------------------------------------------


def test_decoded_body_parses_json_encoded_string():
    entry = {"body": json.dumps({"k": "v"}), "encoding": "json"}
    assert Vcon.decoded_body(entry) == {"k": "v"}


def test_decoded_body_returns_freeform_string_for_encoding_none():
    # encoding=none means body is a freeform string, no parsing.
    entry = {"body": "NEEDS REVIEW: trailing context", "encoding": "none"}
    assert Vcon.decoded_body(entry) == "NEEDS REVIEW: trailing context"


def test_decoded_body_passes_through_legacy_dict_body():
    # Legacy writers placed dict/list directly under body with encoding=none.
    # The helper returns it as-is so callers don't have to special-case.
    entry = {"body": {"k": "v"}, "encoding": "none"}
    assert Vcon.decoded_body(entry) == {"k": "v"}


def test_decoded_body_handles_none_entry():
    assert Vcon.decoded_body(None) is None
    assert Vcon.decoded_body({}) is None


def test_with_decoded_body_returns_shallow_copy_with_parsed_body():
    entry = {
        "type": "transcript",
        "dialog": 0,
        "body": json.dumps({"transcript": "hello"}),
        "encoding": "json",
    }
    decoded = Vcon.with_decoded_body(entry)

    assert decoded == {
        "type": "transcript",
        "dialog": 0,
        "body": {"transcript": "hello"},
        "encoding": "json",
    }
    # Source entry untouched — important for callers that don't want to
    # mutate the underlying vCon.
    assert entry["body"] == json.dumps({"transcript": "hello"})


def test_with_decoded_body_returns_none_for_empty_input():
    assert Vcon.with_decoded_body(None) is None
    assert Vcon.with_decoded_body({}) is None


def test_add_tag_writes_spec_correct_shape():
    # Per draft-ietf-vcon-vcon-core-02 §2.3.2 body is always a String. The
    # tags purpose carries a JSON-encoded list of "name:value" strings.
    vcon = Vcon.build_new()
    vcon.add_tag("first", "1")
    vcon.add_tag("second", "2")

    tags_attachment = vcon.find_attachment_by_purpose("tags")
    assert tags_attachment["encoding"] == "json"
    assert isinstance(tags_attachment["body"], str)
    assert json.loads(tags_attachment["body"]) == ["first:1", "second:2"]
    assert vcon.get_tag("first") == "1"
    assert vcon.get_tag("second") == "2"


def test_add_tag_appends_to_legacy_unstringified_body():
    # A tags attachment in the legacy shape (encoding=none, body is a Python
    # list) must still be appendable — add_tag decodes, appends, and rewrites
    # in the spec-correct shape.
    vcon = Vcon.build_new()
    vcon.vcon_dict["attachments"].append(
        {"type": "tags", "body": ["legacy:1"], "encoding": "none"}
    )

    vcon.add_tag("new", "2")

    tags_attachment = vcon.find_attachment_by_purpose("tags")
    assert tags_attachment["encoding"] == "json"
    assert json.loads(tags_attachment["body"]) == ["legacy:1", "new:2"]


def test_add_tag_appends_to_already_stringified_body():
    # Reproduces the reported crash path: a tags attachment carrying the
    # spec-correct shape (encoding=json + stringified list) must be
    # appendable without the previous AttributeError.
    vcon = Vcon.build_new()
    vcon.vcon_dict["attachments"].append(
        {"type": "tags", "body": json.dumps(["first:1"]), "encoding": "json"}
    )

    vcon.add_tag("second", "2")

    assert vcon.get_tag("first") == "1"
    assert vcon.get_tag("second") == "2"


def test_get_tag_reads_through_json_encoded_body():
    vcon = Vcon.build_new()
    vcon.vcon_dict["attachments"].append(
        {"type": "tags", "body": json.dumps(["alpha:a", "beta:b"]), "encoding": "json"}
    )
    assert vcon.get_tag("alpha") == "a"
    assert vcon.get_tag("beta") == "b"
    assert vcon.get_tag("missing") is None


def test_get_tag_preserves_colons_in_value():
    # split(":", 1) — values containing ':' must not be truncated.
    vcon = Vcon.build_new()
    vcon.add_tag("url", "https://example.com/path")
    assert vcon.get_tag("url") == "https://example.com/path"


# --- tags attachment carries the core-04 Attachment members -----------------
# draft-ietf-vcon-vcon-core-04 §4.4 requires start, party and dialog on every
# Attachment Object; §4.4.5 requires mediatype on an inline (body) attachment.

_RFC3339_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?\+00:00$")


def _vcon_with(parties, dialog):
    v = Vcon.build_new()
    v.vcon_dict["parties"] = parties
    v.vcon_dict["dialog"] = dialog
    return v


def test_add_tag_new_attachment_has_core04_members():
    v = _vcon_with([{"name": "a"}, {"name": "b"}], [{"type": "text"}])
    before = datetime.now(timezone.utc)
    v.add_tag("source", "sipnab")
    after = datetime.now(timezone.utc)

    att = v.find_attachment_by_purpose("tags")
    assert att["mediatype"] == "application/json"
    assert att["encoding"] == "json"
    assert att["party"] == 0
    assert att["dialog"] == 0
    assert _RFC3339_UTC.match(att["start"]), att["start"]
    # start is written to the millisecond (rfc3339_now).
    before = before.replace(microsecond=before.microsecond // 1000 * 1000)
    assert before <= datetime.fromisoformat(att["start"]) <= after


def test_add_tag_second_call_keeps_the_first_start():
    v = _vcon_with([{"name": "a"}], [{"type": "text"}])
    v.add_tag("first", "1")
    start = v.find_attachment_by_purpose("tags")["start"]
    v.add_tag("second", "2")
    assert v.find_attachment_by_purpose("tags")["start"] == start


def test_add_tag_omits_party_and_dialog_indexes_that_would_dangle():
    # No parties / no dialog: there is no index to point at, so the member
    # is left out rather than pointing at an entry that does not exist.
    v = _vcon_with([], [])
    v.add_tag("source", "sipnab")
    att = v.find_attachment_by_purpose("tags")
    assert "party" not in att
    assert "dialog" not in att
    assert att["mediatype"] == "application/json"
    assert "start" in att


def test_add_tag_without_attachments_member_creates_it():
    v = Vcon({"uuid": "u", "vcon": "0.4.0", "created_at": "2026-10-11T00:00:00Z",
              "parties": [{"name": "a"}]})
    v.add_tag("source", "sipnab")
    att = v.find_attachment_by_purpose("tags")
    assert att["party"] == 0
    assert "dialog" not in att


def test_add_tag_existing_attachment_values_unchanged_missing_keys_added():
    v = _vcon_with([{"name": "a"}, {"name": "b"}, {"name": "c"}], [{"type": "text"}])
    v.vcon_dict["attachments"].append(
        {"purpose": "tags", "party": 2, "start": "2026-01-01T00:00:00Z",
         "body": json.dumps(["old:1"]), "encoding": "json"}
    )
    v.add_tag("new", "2")
    att = v.find_attachment_by_purpose("tags")
    assert att["party"] == 2
    assert att["start"] == "2026-01-01T00:00:00Z"
    assert att["dialog"] == 0
    assert att["mediatype"] == "application/json"
    assert json.loads(att["body"]) == ["old:1", "new:2"]


# --- start of a tags attachment: new = now, backfilled = created_at ---------
# core-04 section 4.4.2: start is "the date and time that the Attachment Object
# was sent/exchanged". For a new tags attachment that is now. For an existing
# one without start the time is unknown; the vCon's created_at does not depend
# on when a link happens to touch the attachment.

_CREATED_AT = "2026-10-11T17:27:00.273606593+00:00"


def _vcon_created_at(created_at, *, parties=({"name": "a"},), dialog=({"type": "text"},)):
    d = {"uuid": "u", "vcon": "0.4.0", "parties": list(parties),
         "dialog": list(dialog), "attachments": []}
    if created_at is not None:
        d["created_at"] = created_at
    return Vcon(d)


def _with_untimed_tags(vcon):
    vcon.vcon_dict["attachments"].append(
        {"purpose": "tags", "body": json.dumps(["old:1"]), "encoding": "json"})
    return vcon


def test_add_tag_backfills_start_from_created_at_not_from_now():
    v = _with_untimed_tags(_vcon_created_at(_CREATED_AT))
    v.add_tag("new", "2")
    assert v.find_attachment_by_purpose("tags")["start"] == _CREATED_AT


def test_add_tag_backfill_upper_cases_a_lower_case_created_at():
    # RFC 3339 section 5.6 allows t/z; core-04's Date (JMAP section 1.4)
    # requires upper case.
    v = _with_untimed_tags(_vcon_created_at("2026-10-11t17:27:00.5z"))
    v.add_tag("new", "2")
    assert v.find_attachment_by_purpose("tags")["start"] == "2026-10-11T17:27:00.5Z"


@pytest.mark.parametrize("created_at", [
    "2026-10-11T00:00:00",                  # no offset: not RFC 3339
    "2026-10-12T00:10:40.503486+00+00:00",  # what build_new() used to write
    "2026-13-11T00:00:00Z",                 # month 13
    "2026-10-11T00:00:00Z\n",
    1791739620,                             # not a string
    None,                                   # member missing
])
def test_add_tag_backfill_falls_back_to_now_when_created_at_is_unusable(created_at):
    v = _with_untimed_tags(_vcon_created_at(created_at))
    before = datetime.now(timezone.utc)
    v.add_tag("k", "v")
    after = datetime.now(timezone.utc)
    start = v.find_attachment_by_purpose("tags")["start"]
    assert _RFC3339_UTC.match(start), start
    assert before.replace(microsecond=0) <= datetime.fromisoformat(start) <= after


def test_add_tag_new_attachment_start_is_now_not_created_at():
    v = _vcon_created_at(_CREATED_AT)
    before = datetime.now(timezone.utc)
    v.add_tag("k", "v")
    after = datetime.now(timezone.utc)
    start = v.find_attachment_by_purpose("tags")["start"]
    assert start != _CREATED_AT
    assert before.replace(microsecond=0) <= datetime.fromisoformat(start) <= after


@pytest.mark.parametrize("member, filled", [
    ("start", _CREATED_AT),       # an existing attachment: created_at
    ("party", 0),
    ("dialog", 0),
    ("mediatype", "application/json"),
])
def test_add_tag_fills_a_member_present_as_null(member, filled):
    # core-04 types these members (Date, UnsignedInt, Mediatype); null is none
    # of them. Since 62ba6b4 the API keeps a client's explicit null, so
    # {"purpose": "tags", "party": null} can reach add_tag.
    v = _vcon_created_at(_CREATED_AT)
    v.vcon_dict["attachments"].append(
        {"purpose": "tags", "body": json.dumps([]), "encoding": "json", member: None})
    v.add_tag("k", "v")
    assert v.find_attachment_by_purpose("tags")[member] == filled


def test_add_tag_keeps_falsy_non_null_values():
    # Only null counts as absent; 0 and "" are values and are never changed.
    v = _vcon_created_at(_CREATED_AT, parties=({"name": "a"}, {"name": "b"}))
    v.vcon_dict["attachments"].append(
        {"purpose": "tags", "body": json.dumps([]), "encoding": "json",
         "start": "", "mediatype": "", "party": 0, "dialog": 0})
    v.add_tag("k", "v")
    att = v.find_attachment_by_purpose("tags")
    assert (att["start"], att["mediatype"], att["party"], att["dialog"]) == ("", "", 0, 0)


# --- add_attachment gets the same core-04 members ---------------------------


def test_add_attachment_has_core04_members():
    v = _vcon_created_at(_CREATED_AT)
    before = datetime.now(timezone.utc).replace(microsecond=0)
    v.add_attachment(body={"k": "v"}, type="notes")
    after = datetime.now(timezone.utc)
    att = v.attachments[0]
    assert att["mediatype"] == "application/json"
    assert att["party"] == 0 and att["dialog"] == 0
    assert _RFC3339_UTC.match(att["start"]), att["start"]
    assert before <= datetime.fromisoformat(att["start"]) <= after


def test_add_attachment_leaves_mediatype_out_when_it_is_unknown():
    # For encoding none/base64url the media type of the body is not known.
    v = _vcon_created_at(_CREATED_AT)
    v.add_attachment(body="just text", type="note", encoding="none")
    att = v.attachments[0]
    assert "mediatype" not in att
    assert att["party"] == 0 and att["dialog"] == 0 and "start" in att


def test_add_attachment_omits_party_and_dialog_indexes_that_would_dangle():
    v = _vcon_created_at(_CREATED_AT, parties=(), dialog=())
    v.add_attachment(body={"k": "v"}, type="notes")
    att = v.attachments[0]
    assert "party" not in att and "dialog" not in att


# --- other shapes of an existing tags attachment ----------------------------


def test_add_tag_fills_party_and_dialog_once_the_arrays_have_entries():
    v = _vcon_created_at(_CREATED_AT, parties=(), dialog=())
    v.add_tag("first", "1")
    att = v.find_attachment_by_purpose("tags")
    assert "party" not in att and "dialog" not in att
    v.vcon_dict["parties"].append({"name": "a"})
    v.vcon_dict["dialog"].append({"type": "text"})
    v.add_tag("second", "2")
    assert att["party"] == 0 and att["dialog"] == 0
    assert json.loads(att["body"]) == ["first:1", "second:2"]


def test_add_tag_completes_a_legacy_type_tags_attachment():
    v = _vcon_created_at(_CREATED_AT)
    v.vcon_dict["attachments"].append(
        {"type": "tags", "body": json.dumps(["a:1"]), "encoding": "json"})
    v.add_tag("b", "2")
    att = v.vcon_dict["attachments"][0]
    assert len(v.vcon_dict["attachments"]) == 1
    assert (att["start"], att["party"], att["dialog"], att["mediatype"]) == (
        _CREATED_AT, 0, 0, "application/json")
    assert json.loads(att["body"]) == ["a:1", "b:2"]


def test_add_tag_completes_a_dict_bodied_tags_attachment():
    # CON-737: a producer wrote purpose="tags" with a dict body.
    v = _vcon_created_at(_CREATED_AT)
    v.vcon_dict["attachments"].append(
        {"purpose": "tags", "body": {"source": "siprec"}, "encoding": "none"})
    v.add_tag("b", "2")
    att = v.find_attachment_by_purpose("tags")
    assert (att["start"], att["party"], att["dialog"], att["mediatype"]) == (
        _CREATED_AT, 0, 0, "application/json")
    assert att["encoding"] == "json"
    assert json.loads(att["body"]) == ["source:siprec", "b:2"]


@pytest.mark.parametrize("value, expected", [
    ("2026-10-11T17:27:00.273606593+00:00", "2026-10-11T17:27:00.273606593+00:00"),
    ("2026-10-11t17:27:00z", "2026-10-11T17:27:00Z"),
    ("2026-10-11T17:27:00-00:00", "2026-10-11T17:27:00-00:00"),
    ("2026-10-11T17:27:00Z\n", None),                    # $ would match this
    ("２０２６-10-11T17:27:00Z", None),                   # \d would match these
    ("2026-10-11T17:27:00", None),
    ("2026-10-11T24:00:00Z", None),
    ("2026-10-11", None),
    (1791739620, None),
])
def test_rfc3339_date(value, expected):
    from vcon import rfc3339_date

    assert rfc3339_date(value) == expected
