import json
import pytest
from unittest.mock import patch, MagicMock
from links.tag_router import run
from vcon import Vcon

@pytest.fixture
def mock_vcon_redis():
    """Mock the VconRedis class"""
    with patch('links.tag_router.VconRedis') as mock:
        yield mock

@pytest.fixture
def mock_redis():
    """Mock the VconQueue used by tag_router.

    The fixture name is kept as ``mock_redis`` for historical reasons, but
    it now yields a MagicMock whose ``rpush`` attribute mirrors calls made
    to ``VconQueue().enqueue(...)``. This lets the existing assertions in
    this file continue to work unchanged while the production code uses
    the higher-level queue abstraction.
    """
    with patch('links.tag_router.VconQueue') as mock_queue_cls:
        instance = MagicMock()
        # tag_router calls queue.enqueue(target_list, vcon_uuid).
        # Mirror that onto an ``rpush`` attribute so legacy assertions
        # like ``mock_redis.rpush.assert_any_call(list, uuid)`` keep
        # working against the same underlying MagicMock.
        instance.enqueue = instance.rpush
        mock_queue_cls.return_value = instance
        yield instance

@pytest.fixture
def sample_vcon_with_tags():
    """Create a sample vCon with tag attachments"""
    return Vcon({
        "uuid": "test-uuid",
        "vcon": "0.0.1",
        "meta": {
            "arc_display_name": "Test vCon with Tags"
        },
        "parties": [],
        "dialog": [],
        "analysis": [],
        "attachments": [
            {
                "type": "tags",
                "body": [
                    "important:important",
                    "followup:followup"
                ],
                "encoding": "json"
            },
            {
                "type": "note",  # Not a tag
                "body": "This is just a note"
            }
        ],
        "redacted": {}
    })

@pytest.fixture
def sample_vcon_with_tags_plural_format():
    """Create a sample vCon with tags in plural format with body array"""
    return Vcon({
        "uuid": "test-uuid-plural-tags",
        "vcon": "0.0.1",
        "meta": {
            "arc_display_name": "Test vCon with Plural Tags Format"
        },
        "parties": [],
        "dialog": [],
        "analysis": [],
        "attachments": [
            {
                "type": "tags",
                "body": [
                    "cdr_id:17430873690a85865c466bad87e6fd8919f782d8b0",
                    "orig_callid:20250327145603024756-62ea191bd80afaf8563dd5e362a10974",
                    "duration:353",
                    "call_type:0",
                    "mapped_call_type:Outbound"
                ],
                "encoding": "json"
            },
            {
                "type": "note",  # Not a tag
                "body": "This is just a note"
            }
        ],
        "redacted": {}
    })

@pytest.fixture
def sample_vcon_with_tags_dict_body():
    """Create a sample vCon with tags that have a dictionary body"""
    return Vcon({
        "uuid": "test-uuid-dict-tags",
        "vcon": "0.0.1",
        "meta": {
            "arc_display_name": "Test vCon with Dict Tags"
        },
        "parties": [],
        "dialog": [],
        "analysis": [],
        "attachments": [
            {
                "type": "tags",
                "body": {
                    "cdr_id": "17430873690a85865c466bad87e6fd8919f782d8b0",
                    "call_type": "0",
                    "mapped_call_type": "Outbound"
                },
                "encoding": "json"
            }
        ],
        "redacted": {}
    })

@pytest.fixture
def sample_vcon_without_tags():
    """Create a sample vCon without tag attachments"""
    return Vcon({
        "uuid": "test-uuid-no-tags",
        "vcon": "0.0.1",
        "meta": {
            "arc_display_name": "Test vCon without Tags"
        },
        "parties": [],
        "dialog": [],
        "analysis": [],
        "attachments": [
            {
                "type": "note",
                "body": "This is just a note"
            }
        ],
        "redacted": {}
    })

@pytest.fixture
def sample_vcon_with_name_only_tags():
    """Create a sample vCon with tags that have name but no value"""
    return Vcon({
        "uuid": "test-uuid-name-tags",
        "vcon": "0.0.1",
        "meta": {
            "arc_display_name": "Test vCon with Name-only Tags"
        },
        "parties": [],
        "dialog": [],
        "analysis": [],
        "attachments": [
            {
                "type": "tags",
                "body": [
                    "urgent:",
                    "escalate:"
                ],
                "encoding": "json"
            }
        ],
        "redacted": {}
    })

@pytest.fixture
def mock_redis_with_vcon(mock_vcon_redis, mock_redis, sample_vcon_with_tags):
    """Set up mock Redis with sample vCon with tags"""
    mock_instance = MagicMock()
    mock_instance.get_vcon.return_value = sample_vcon_with_tags
    mock_vcon_redis.return_value = mock_instance
    return mock_vcon_redis, mock_redis

@pytest.fixture
def mock_redis_with_plural_tags(mock_vcon_redis, mock_redis, sample_vcon_with_tags_plural_format):
    """Set up mock Redis with sample vCon with plural tags format"""
    mock_instance = MagicMock()
    mock_instance.get_vcon.return_value = sample_vcon_with_tags_plural_format
    mock_vcon_redis.return_value = mock_instance
    return mock_vcon_redis, mock_redis

@pytest.fixture
def mock_redis_with_dict_tags(mock_vcon_redis, mock_redis, sample_vcon_with_tags_dict_body):
    """Set up mock Redis with sample vCon with dict tags"""
    mock_instance = MagicMock()
    mock_instance.get_vcon.return_value = sample_vcon_with_tags_dict_body
    mock_vcon_redis.return_value = mock_instance
    return mock_vcon_redis, mock_redis

@pytest.fixture
def mock_redis_with_no_tag_vcon(mock_vcon_redis, mock_redis, sample_vcon_without_tags):
    """Set up mock Redis with sample vCon without tags"""
    mock_instance = MagicMock()
    mock_instance.get_vcon.return_value = sample_vcon_without_tags
    mock_vcon_redis.return_value = mock_instance
    return mock_vcon_redis, mock_redis

@pytest.fixture
def mock_redis_with_name_tag_vcon(mock_vcon_redis, mock_redis, sample_vcon_with_name_only_tags):
    """Set up mock Redis with sample vCon with name-only tags"""
    mock_instance = MagicMock()
    mock_instance.get_vcon.return_value = sample_vcon_with_name_only_tags
    mock_vcon_redis.return_value = mock_instance
    return mock_vcon_redis, mock_redis

def test_tag_router_with_matching_tags(mock_redis_with_vcon):
    """Test routing vCon with matching tags"""
    _, mock_redis = mock_redis_with_vcon
    
    opts = {
        "tag_routes": {
            "important": "important_list",
            "followup": "followup_list"
        },
        "forward_original": True
    }
    
    result = run("test-uuid", "test-link", opts)
    
    # Check that it was routed to both lists
    mock_redis.rpush.assert_any_call("important_list", "test-uuid")
    mock_redis.rpush.assert_any_call("followup_list", "test-uuid")
    assert mock_redis.rpush.call_count == 2
    
    # Check that it was forwarded
    assert result == "test-uuid"

def test_tag_router_with_plural_tags_format(mock_redis_with_plural_tags):
    """Test routing vCon with tags in the plural format (body array)"""
    _, mock_redis = mock_redis_with_plural_tags
    
    opts = {
        "tag_routes": {
            "cdr_id": "cdr_list",
            "call_type": "call_type_list",
            "mapped_call_type": "mapped_call_list"
        },
        "forward_original": True
    }
    
    result = run("test-uuid-plural-tags", "test-link", opts)
    
    # Check that it was routed to the correct lists
    mock_redis.rpush.assert_any_call("cdr_list", "test-uuid-plural-tags")
    mock_redis.rpush.assert_any_call("call_type_list", "test-uuid-plural-tags")
    mock_redis.rpush.assert_any_call("mapped_call_list", "test-uuid-plural-tags")
    assert mock_redis.rpush.call_count == 3
    
    # Check that it was forwarded
    assert result == "test-uuid-plural-tags"

def test_tag_router_with_dict_body_tags(mock_redis_with_dict_tags):
    """Test routing vCon with tags that have a dictionary body"""
    _, mock_redis = mock_redis_with_dict_tags
    
    opts = {
        "tag_routes": {
            "cdr_id": "cdr_list",
            "call_type": "call_type_list",
            "mapped_call_type": "mapped_call_list"
        },
        "forward_original": True
    }
    
    result = run("test-uuid-dict-tags", "test-link", opts)
    
    # Check that it was routed to the correct lists
    mock_redis.rpush.assert_any_call("cdr_list", "test-uuid-dict-tags")
    mock_redis.rpush.assert_any_call("call_type_list", "test-uuid-dict-tags")
    mock_redis.rpush.assert_any_call("mapped_call_list", "test-uuid-dict-tags")
    assert mock_redis.rpush.call_count == 3
    
    # Check that it was forwarded
    assert result == "test-uuid-dict-tags"

def test_tag_router_with_partial_matching_tags(mock_redis_with_vcon):
    """Test routing vCon with partially matching tags"""
    _, mock_redis = mock_redis_with_vcon
    
    opts = {
        "tag_routes": {
            "important": "important_list",
            "urgent": "urgent_list"  # Not in our vCon
        },
        "forward_original": True
    }
    
    result = run("test-uuid", "test-link", opts)
    
    # Check that it was routed only to the matching list
    mock_redis.rpush.assert_called_once_with("important_list", "test-uuid")
    
    # Check that it was forwarded
    assert result == "test-uuid"

def test_tag_router_with_no_matching_tags(mock_redis_with_vcon):
    """Test routing vCon with no matching tags"""
    _, mock_redis = mock_redis_with_vcon
    
    opts = {
        "tag_routes": {
            "urgent": "urgent_list",
            "escalate": "escalate_list"
        },
        "forward_original": True
    }
    
    result = run("test-uuid", "test-link", opts)
    
    # Check that no routing occurred
    mock_redis.rpush.assert_not_called()
    
    # Check that it was still forwarded due to forward_original=True
    assert result == "test-uuid"

def test_tag_router_no_forward(mock_redis_with_vcon):
    """Test routing with forward_original=False"""
    _, mock_redis = mock_redis_with_vcon
    
    opts = {
        "tag_routes": {
            "important": "important_list"
        },
        "forward_original": False
    }
    
    result = run("test-uuid", "test-link", opts)
    
    # Check that it was routed
    mock_redis.rpush.assert_called_once_with("important_list", "test-uuid")
    
    # Check that it was not forwarded
    assert result is None

def test_tag_router_missing_vcon(mock_vcon_redis, mock_redis):
    """Test handling of missing vCon"""
    # Set up mock to return None for get_vcon
    mock_instance = MagicMock()
    mock_instance.get_vcon.return_value = None
    mock_vcon_redis.return_value = mock_instance
    
    opts = {
        "tag_routes": {
            "important": "important_list"
        }
    }
    
    result = run("test-uuid", "test-link", opts)
    
    # Check that no routing occurred
    mock_redis.rpush.assert_not_called()
    
    # Check that None was returned
    assert result is None

def test_tag_router_no_tags_in_vcon(mock_redis_with_no_tag_vcon):
    """Test routing vCon without any tag attachments"""
    _, mock_redis = mock_redis_with_no_tag_vcon
    
    opts = {
        "tag_routes": {
            "important": "important_list",
            "followup": "followup_list"
        },
        "forward_original": True
    }
    
    result = run("test-uuid-no-tags", "test-link", opts)
    
    # Check that no routing occurred
    mock_redis.rpush.assert_not_called()
    
    # Check that it was forwarded
    assert result == "test-uuid-no-tags"

def test_tag_router_no_tags_in_vcon_no_forward(mock_redis_with_no_tag_vcon):
    """Test routing vCon without tags and forward_original=False"""
    _, mock_redis = mock_redis_with_no_tag_vcon
    
    opts = {
        "tag_routes": {
            "important": "important_list"
        },
        "forward_original": False
    }
    
    result = run("test-uuid-no-tags", "test-link", opts)
    
    # Check that no routing occurred
    mock_redis.rpush.assert_not_called()
    
    # Check that it was not forwarded
    assert result is None

def test_tag_router_no_routes_configured(mock_redis_with_vcon):
    """Test behavior when no tag routes are configured"""
    _, mock_redis = mock_redis_with_vcon
    
    opts = {
        "tag_routes": {},
        "forward_original": True
    }
    
    result = run("test-uuid", "test-link", opts)
    
    # Check that no routing occurred
    mock_redis.rpush.assert_not_called()
    
    # Check that it was forwarded
    assert result == "test-uuid"

def test_tag_router_with_name_only_tags(mock_redis_with_name_tag_vcon):
    """Test routing vCon with tags that have only name field"""
    _, mock_redis = mock_redis_with_name_tag_vcon
    
    opts = {
        "tag_routes": {
            "urgent": "urgent_list",
            "escalate": "escalate_list"
        },
        "forward_original": True
    }
    
    result = run("test-uuid-name-tags", "test-link", opts)
    
    # Check that it was routed to both lists
    mock_redis.rpush.assert_any_call("urgent_list", "test-uuid-name-tags")
    mock_redis.rpush.assert_any_call("escalate_list", "test-uuid-name-tags")
    assert mock_redis.rpush.call_count == 2
    
    # Check that it was forwarded
    assert result == "test-uuid-name-tags"

def test_tag_router_with_default_options(mock_redis_with_vcon):
    """Test link with default options"""
    _, mock_redis = mock_redis_with_vcon

    result = run("test-uuid", "test-link")

    # Check that no routing occurred (default tag_routes is empty)
    mock_redis.rpush.assert_not_called()

    # Check that it was forwarded (default forward_original is True)
    assert result == "test-uuid"


# ---------------------------------------------------------------------------
# Regression: VconRedis._enforce_spec_on_write rewrites attachment bodies to
# encoding="json" + a JSON-encoded string (per draft-ietf-vcon-vcon-core-02).
# tag_router used to fall through both isinstance branches and silently route
# nothing on the reload-and-process path. It now must extract tag names by
# decoding via Vcon.decoded_body.
# ---------------------------------------------------------------------------

@pytest.fixture
def sample_vcon_with_stringified_list_body():
    """vCon whose tags attachment looks like one reloaded from Redis post-normalize."""
    return Vcon({
        "uuid": "test-uuid-stringified",
        "vcon": "0.0.1",
        "parties": [],
        "dialog": [],
        "analysis": [],
        "attachments": [
            {
                "type": "tags",
                "body": json.dumps(["important:important", "followup:followup"]),
                "encoding": "json",
            }
        ],
        "redacted": {},
    })


@pytest.fixture
def sample_vcon_with_stringified_dict_body():
    return Vcon({
        "uuid": "test-uuid-stringified-dict",
        "vcon": "0.0.1",
        "parties": [],
        "dialog": [],
        "analysis": [],
        "attachments": [
            {
                "type": "tags",
                "body": json.dumps({"cdr_id": "abc", "call_type": "0"}),
                "encoding": "json",
            }
        ],
        "redacted": {},
    })


def test_tag_router_with_json_stringified_list_body(
    mock_vcon_redis, mock_redis, sample_vcon_with_stringified_list_body
):
    mock_instance = MagicMock()
    mock_instance.get_vcon.return_value = sample_vcon_with_stringified_list_body
    mock_vcon_redis.return_value = mock_instance

    opts = {"tag_routes": {"important": "important_list", "followup": "followup_list"}}

    result = run("test-uuid-stringified", "test-link", opts)

    mock_redis.rpush.assert_any_call("important_list", "test-uuid-stringified")
    mock_redis.rpush.assert_any_call("followup_list", "test-uuid-stringified")
    assert mock_redis.rpush.call_count == 2
    assert result == "test-uuid-stringified"


def test_tag_router_with_json_stringified_dict_body(
    mock_vcon_redis, mock_redis, sample_vcon_with_stringified_dict_body
):
    mock_instance = MagicMock()
    mock_instance.get_vcon.return_value = sample_vcon_with_stringified_dict_body
    mock_vcon_redis.return_value = mock_instance

    opts = {"tag_routes": {"cdr_id": "cdr_list", "call_type": "call_type_list"}}

    result = run("test-uuid-stringified-dict", "test-link", opts)

    mock_redis.rpush.assert_any_call("cdr_list", "test-uuid-stringified-dict")
    mock_redis.rpush.assert_any_call("call_type_list", "test-uuid-stringified-dict")
    assert mock_redis.rpush.call_count == 2
    assert result == "test-uuid-stringified-dict"


def test_tag_router_matches_spec_current_purpose_key(mock_vcon_redis, mock_redis):
    # Vcon.add_tag now writes ``purpose: tags`` per spec 0.4.0. tag_router
    # must recognize that shape, not just the legacy ``type: tags`` one.
    vcon = Vcon({
        "uuid": "test-uuid-purpose",
        "vcon": "0.0.1",
        "parties": [],
        "dialog": [],
        "analysis": [],
        "attachments": [
            {
                "purpose": "tags",
                "body": json.dumps(["important:important"]),
                "encoding": "json",
            }
        ],
        "redacted": {},
    })
    mock_instance = MagicMock()
    mock_instance.get_vcon.return_value = vcon
    mock_vcon_redis.return_value = mock_instance

    result = run(
        "test-uuid-purpose",
        "test-link",
        {"tag_routes": {"important": "important_list"}},
    )

    mock_redis.rpush.assert_called_once_with("important_list", "test-uuid-purpose")
    assert result == "test-uuid-purpose"


# ---------------------------------------------------------------------------
# Routing on tag value. A tag_routes key without a colon matches the tag name;
# a key with a colon matches the full "name:value" tag. Each target list gets
# the vCon at most once.
# ---------------------------------------------------------------------------


def _tagged_vcon(uuid, body, key="purpose"):
    return Vcon(
        {
            "uuid": uuid,
            "vcon": "0.4.0",
            "parties": [],
            "dialog": [],
            "analysis": [],
            "attachments": [
                {key: "tags", "body": json.dumps(body), "encoding": "json"},
            ],
            "redacted": {},
        }
    )


def _run_with(mock_vcon_redis, vcon, tag_routes, forward_original=True):
    mock_instance = MagicMock()
    mock_instance.get_vcon.return_value = vcon
    mock_vcon_redis.return_value = mock_instance
    return run(
        vcon.uuid,
        "test-link",
        {"tag_routes": tag_routes, "forward_original": forward_original},
    )


@pytest.mark.parametrize("value", ["yes", "no"])
def test_name_only_key_routes_every_value(mock_vcon_redis, mock_redis, value):
    vcon = _tagged_vcon("uuid-name-only", [f"escalate:{value}"])

    result = _run_with(mock_vcon_redis, vcon, {"escalate": "escalate_list"})

    mock_redis.rpush.assert_called_once_with("escalate_list", "uuid-name-only")
    assert result == "uuid-name-only"


def test_name_value_key_routes_matching_value(mock_vcon_redis, mock_redis):
    vcon = _tagged_vcon("uuid-yes", ["escalate:yes"])

    _run_with(mock_vcon_redis, vcon, {"escalate:yes": "escalated_list"})

    mock_redis.rpush.assert_called_once_with("escalated_list", "uuid-yes")


def test_name_value_key_ignores_other_value(mock_vcon_redis, mock_redis):
    vcon = _tagged_vcon("uuid-no", ["escalate:no"])

    result = _run_with(mock_vcon_redis, vcon, {"escalate:yes": "escalated_list"})

    mock_redis.rpush.assert_not_called()
    assert result == "uuid-no"


def test_name_value_keys_split_by_value(mock_vcon_redis, mock_redis):
    routes = {"escalate:yes": "escalated_list", "escalate:no": "routine_list"}

    _run_with(mock_vcon_redis, _tagged_vcon("uuid-yes", ["escalate:yes"]), routes)
    _run_with(mock_vcon_redis, _tagged_vcon("uuid-no", ["escalate:no"]), routes)

    assert mock_redis.rpush.call_args_list == [
        (("escalated_list", "uuid-yes"),),
        (("routine_list", "uuid-no"),),
    ]


def test_name_value_key_does_not_match_name_only(mock_vcon_redis, mock_redis):
    # "escalate:" is a name with an empty value; "escalate:yes" must not match it.
    vcon = _tagged_vcon("uuid-empty", ["escalate:"])

    _run_with(mock_vcon_redis, vcon, {"escalate:yes": "escalated_list"})

    mock_redis.rpush.assert_not_called()


def test_value_containing_colons(mock_vcon_redis, mock_redis):
    vcon = _tagged_vcon("uuid-colons", ["callback:sip:agent@example.test:5060"])

    _run_with(
        mock_vcon_redis,
        vcon,
        {
            "callback:sip:agent@example.test:5060": "callback_list",
            "callback:sip": "wrong_list",
        },
    )

    mock_redis.rpush.assert_called_once_with("callback_list", "uuid-colons")


def test_legacy_type_key_routes_on_value(mock_vcon_redis, mock_redis):
    vcon = _tagged_vcon("uuid-legacy", ["escalate:yes"], key="type")

    _run_with(mock_vcon_redis, vcon, {"escalate:yes": "escalated_list"})

    mock_redis.rpush.assert_called_once_with("escalated_list", "uuid-legacy")


@pytest.mark.parametrize(
    "routes, expected",
    [
        ({"escalate": "escalate_list"}, ["escalate_list"]),
        ({"escalate:yes": "escalated_list"}, ["escalated_list"]),
        ({"escalate:no": "routine_list"}, []),
        ({"priority:1": "priority_list"}, ["priority_list"]),
    ],
)
def test_dict_body_matches_name_and_value(
    mock_vcon_redis, mock_redis, routes, expected
):
    vcon = _tagged_vcon("uuid-dict", {"escalate": "yes", "priority": 1})

    _run_with(mock_vcon_redis, vcon, routes)

    assert [c.args[0] for c in mock_redis.rpush.call_args_list] == expected


def test_dict_body_not_stringified(mock_vcon_redis, mock_redis):
    vcon = Vcon(
        {
            "uuid": "uuid-dict-raw",
            "vcon": "0.4.0",
            "parties": [],
            "dialog": [],
            "analysis": [],
            "attachments": [{"purpose": "tags", "body": {"escalate": "yes"}}],
            "redacted": {},
        }
    )

    _run_with(mock_vcon_redis, vcon, {"escalate:yes": "escalated_list"})

    mock_redis.rpush.assert_called_once_with("escalated_list", "uuid-dict-raw")


@patch("links.tag_router.increment_counter")
def test_same_target_from_several_tags_enqueued_once(
    mock_counter, mock_vcon_redis, mock_redis
):
    vcon = _tagged_vcon("uuid-dupe", ["department:sales", "department:support"])

    _run_with(mock_vcon_redis, vcon, {"department": "department_list"})

    mock_redis.rpush.assert_called_once_with("department_list", "uuid-dupe")
    matched = [
        c
        for c in mock_counter.call_args_list
        if c.args[0] == "conserver.link.tag_router.routes_matched"
    ]
    assert len(matched) == 1


def test_name_and_name_value_keys_to_same_target_enqueued_once(
    mock_vcon_redis, mock_redis
):
    vcon = _tagged_vcon("uuid-both", ["escalate:yes"])

    _run_with(
        mock_vcon_redis,
        vcon,
        {"escalate": "escalate_list", "escalate:yes": "escalate_list"},
    )

    mock_redis.rpush.assert_called_once_with("escalate_list", "uuid-both")


def test_different_tags_to_same_target_enqueued_once(mock_vcon_redis, mock_redis):
    vcon = _tagged_vcon("uuid-shared", ["urgent:true", "escalate:yes"])

    _run_with(
        mock_vcon_redis,
        vcon,
        {"urgent": "priority_list", "escalate:yes": "priority_list"},
    )

    mock_redis.rpush.assert_called_once_with("priority_list", "uuid-shared")


def test_duplicate_across_attachments_enqueued_once(mock_vcon_redis, mock_redis):
    vcon = Vcon(
        {
            "uuid": "uuid-two-attachments",
            "vcon": "0.4.0",
            "parties": [],
            "dialog": [],
            "analysis": [],
            "attachments": [
                {
                    "purpose": "tags",
                    "body": json.dumps(["escalate:yes"]),
                    "encoding": "json",
                },
                {"type": "tags", "body": {"escalate": "yes"}},
            ],
            "redacted": {},
        }
    )

    _run_with(mock_vcon_redis, vcon, {"escalate:yes": "escalated_list"})

    mock_redis.rpush.assert_called_once_with("escalated_list", "uuid-two-attachments")


def test_name_and_name_value_keys_to_different_targets(mock_vcon_redis, mock_redis):
    vcon = _tagged_vcon("uuid-split", ["escalate:yes"])

    result = _run_with(
        mock_vcon_redis,
        vcon,
        {"escalate": "all_escalations", "escalate:yes": "escalated_list"},
        forward_original=False,
    )

    assert [c.args[0] for c in mock_redis.rpush.call_args_list] == [
        "all_escalations",
        "escalated_list",
    ]
    assert result is None
