import vcon_fixture
import vcon
import json
import pytest

_vcon = vcon_fixture.generate_mock_vcon()


def _shape(attachment):
    """The members this test is about; the core-04 members are tested in
    tests/core/test_vcon.py and tests/core/test_core04_schema.py."""
    return {k: attachment[k] for k in ("type", "body", "encoding")}


def test_encoding():
    print("test_vcon:", _vcon)
    test_vcon = vcon.Vcon(_vcon)

    # Spec (draft-ietf-vcon-vcon-core-04 §2.3.2): with encoding "json" body is
    # the JSON value itself. A dict/list passed in is kept as-is and the
    # encoding is forced to "json" (no stringification).
    test_vcon.add_attachment(
        type="test_encoding_dict_coerced",
        body={"key": "value"},
        encoding="json",
    )
    assert _shape(test_vcon.find_attachment_by_purpose("test_encoding_dict_coerced")) == {
        "type": "test_encoding_dict_coerced",
        "body": {"key": "value"},
        "encoding": "json",
    }

    test_vcon.add_attachment(
        type="test_encoding_list_coerced",
        body=["key", "value"],
        encoding="base64url",
    )
    assert _shape(test_vcon.find_attachment_by_purpose("test_encoding_list_coerced")) == {
        "type": "test_encoding_list_coerced",
        "body": ["key", "value"],
        "encoding": "json",
    }

    # Invalid JSON string with encoding=json still raises.
    with pytest.raises(Exception):
        test_vcon.add_attachment(
            type="test_encoding_bad_json",
            body="not-valid-json",
            encoding="json",
        )

    # Invalid base64url string with encoding=base64url still raises.
    with pytest.raises(Exception):
        test_vcon.add_attachment(
            type="test_encoding_bad_b64",
            body="not valid base64!!!",
            encoding="base64url",
        )

    test_vcon.add_attachment(
            type= "test_encoding_str",
            body= "String value",
            encoding= "none",
    )
    assert _shape(test_vcon.find_attachment_by_purpose("test_encoding_str")) == {
        "type": "test_encoding_str",
        "body": "String value",
        "encoding": "none",
    }

    test_vcon.add_attachment(
            type= "test_encoding_json",
            body= json.dumps({"key": "value"}),
            encoding= "json",
        
    )
    assert _shape(test_vcon.find_attachment_by_purpose("test_encoding_json")) == {
        "type": "test_encoding_json",
        "body": json.dumps({"key": "value"}),
        "encoding": "json",
    }
