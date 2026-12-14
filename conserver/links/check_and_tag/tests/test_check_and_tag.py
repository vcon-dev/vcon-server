import json
from unittest.mock import Mock, patch

import httpx
import openai
import pytest

from pydash import get as pydash_get
from tenacity import wait_none

from links.check_and_tag import default_options, generate_tag_evaluation, get_analysis_for_type, run
from vcon import Vcon

_REQUEST = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")


def _status_error(cls, status_code):
    return cls(
        f"status {status_code}",
        response=httpx.Response(status_code, request=_REQUEST),
        body=None,
    )


def _completion(content):
    response = Mock()
    response.choices = [Mock(message=Mock(content=content))]
    return response


def _evaluate(client, **kwargs):
    """Call generate_tag_evaluation with its own retry policy and no sleeps."""
    no_wait = generate_tag_evaluation.retry_with(wait=wait_none())
    return no_wait(
        transcript="The customer asks for a refund.",
        evaluation_question="Did the customer ask for a refund?",
        model="test-model",
        client=client,
        response_format={"type": "json_object"},
        **kwargs,
    )


@pytest.fixture
def mock_vcon_redis():
    with patch("links.check_and_tag.VconRedis", autospec=True) as mock:
        yield mock


@pytest.fixture
def sample_vcon():
    vcon = Vcon.build_new()
    vcon.add_dialog({"type": "text", "body": "Customer called about a refund."})
    vcon.add_analysis(
        type="transcript",
        dialog=0,
        vendor="test",
        body="The customer is upset about a duplicate charge and asks for a refund.",
    )
    return vcon


def test_get_analysis_for_type(sample_vcon):
    analysis = get_analysis_for_type(sample_vcon, 0, "transcript")
    assert analysis is not None
    assert analysis["type"] == "transcript"
    assert get_analysis_for_type(sample_vcon, 0, "missing") is None


def test_dotted_lookup_drills_into_json_encoded_body_via_helper():
    # Spec-current shape: encoding=json, body is a stringified dict.
    # pydash.get cannot drill into a string, so the link feeds it the
    # output of Vcon.with_decoded_body first.
    source = {
        "type": "transcript",
        "body": json.dumps({"transcript": "the actual text"}),
        "encoding": "json",
    }
    assert pydash_get(Vcon.with_decoded_body(source), "body.transcript") == "the actual text"


def test_run_requires_tag_name():
    with pytest.raises(ValueError, match="tag_name is required"):
        run(
            "test-uuid",
            "check_and_tag",
            opts={"tag_value": "billing", "evaluation_question": "Is this about billing?"},
        )


@patch("links.check_and_tag.record_histogram")
@patch("links.check_and_tag.increment_counter")
@patch("links.check_and_tag.get_openai_client")
@patch("links.check_and_tag.generate_tag_evaluation")
@patch("links.check_and_tag.is_included", return_value=True)
@patch("links.check_and_tag.randomly_execute_with_sampling", return_value=True)
def test_run_applies_tag_when_evaluation_is_positive(
    mock_sampling,
    mock_is_included,
    mock_generate_tag_evaluation,
    mock_get_openai_client,
    mock_increment_counter,
    mock_record_histogram,
    mock_vcon_redis,
    sample_vcon,
):
    mock_instance = mock_vcon_redis.return_value
    mock_instance.get_vcon.return_value = sample_vcon
    mock_get_openai_client.return_value = Mock()
    mock_generate_tag_evaluation.return_value = json.dumps({"applies": True})

    result = run(
        "test-uuid",
        "check_and_tag",
        opts={
            "tag_name": "topic",
            "tag_value": "billing",
            "evaluation_question": "Is this conversation about billing?",
        },
    )

    assert result == "test-uuid"
    assert sample_vcon.get_tag("topic") == "billing"
    analysis = get_analysis_for_type(sample_vcon, 0, "tag_evaluation")
    # add_analysis JSON-encodes a dict body at the boundary (spec).
    assert Vcon.decoded_body(analysis)["applies"] is True
    mock_instance.store_vcon.assert_called_once_with(sample_vcon)
    mock_increment_counter.assert_any_call(
        "conserver.link.openai.tags_applied",
        attributes={
            "analysis_type": "tag_evaluation",
            "tag_name": "topic",
            "tag_value": "billing",
            "link.name": "check_and_tag",
        },
    )
    mock_record_histogram.assert_called_once()


@patch("links.check_and_tag.record_histogram")
@patch("links.check_and_tag.increment_counter")
@patch("links.check_and_tag.get_openai_client")
@patch("links.check_and_tag.generate_tag_evaluation")
@patch("links.check_and_tag.is_included", return_value=True)
@patch("links.check_and_tag.randomly_execute_with_sampling", return_value=True)
def test_run_records_negative_evaluation_without_applying_tag(
    mock_sampling,
    mock_is_included,
    mock_generate_tag_evaluation,
    mock_get_openai_client,
    mock_increment_counter,
    mock_record_histogram,
    mock_vcon_redis,
    sample_vcon,
):
    mock_instance = mock_vcon_redis.return_value
    mock_instance.get_vcon.return_value = sample_vcon
    mock_get_openai_client.return_value = Mock()
    mock_generate_tag_evaluation.return_value = json.dumps({"applies": False})

    result = run(
        "test-uuid",
        "check_and_tag",
        opts={
            "tag_name": "topic",
            "tag_value": "billing",
            "evaluation_question": "Is this conversation about billing?",
        },
    )

    assert result == "test-uuid"
    assert sample_vcon.get_tag("topic") is None
    analysis = get_analysis_for_type(sample_vcon, 0, "tag_evaluation")
    assert Vcon.decoded_body(analysis)["applies"] is False
    mock_instance.store_vcon.assert_called_once_with(sample_vcon)
    mock_increment_counter.assert_not_called()
    mock_record_histogram.assert_called_once()


@patch("links.check_and_tag.record_histogram")
@patch("links.check_and_tag.get_openai_client")
@patch("links.check_and_tag.generate_tag_evaluation")
@patch("links.check_and_tag.is_included", return_value=True)
@patch("links.check_and_tag.randomly_execute_with_sampling", return_value=True)
def test_run_skips_dialogs_without_source_analysis(
    mock_sampling,
    mock_is_included,
    mock_generate_tag_evaluation,
    mock_get_openai_client,
    mock_record_histogram,
    mock_vcon_redis,
):
    vcon = Vcon.build_new()
    vcon.add_dialog({"type": "text", "body": "No transcript present"})

    mock_instance = mock_vcon_redis.return_value
    mock_instance.get_vcon.return_value = vcon
    mock_get_openai_client.return_value = Mock()

    result = run(
        "test-uuid",
        "check_and_tag",
        opts={
            "tag_name": "topic",
            "tag_value": "billing",
            "evaluation_question": "Is this conversation about billing?",
        },
    )

    assert result == "test-uuid"
    mock_generate_tag_evaluation.assert_not_called()
    mock_record_histogram.assert_not_called()
    mock_instance.store_vcon.assert_called_once_with(vcon)


@pytest.mark.parametrize(
    "error_cls,status_code",
    [
        (openai.BadRequestError, 400),
        (openai.AuthenticationError, 401),
        (openai.PermissionDeniedError, 403),
        (openai.NotFoundError, 404),
        (openai.UnprocessableEntityError, 422),
    ],
)
def test_generate_tag_evaluation_does_not_retry_client_errors(error_cls, status_code):
    client = Mock()
    client.chat.completions.create.side_effect = _status_error(error_cls, status_code)

    with pytest.raises(error_cls):
        _evaluate(client)

    assert client.chat.completions.create.call_count == 1


def test_generate_tag_evaluation_retries_rate_limit_then_succeeds():
    client = Mock()
    client.chat.completions.create.side_effect = [
        _status_error(openai.RateLimitError, 429),
        _status_error(openai.RateLimitError, 429),
        _completion(json.dumps({"applies": True})),
    ]

    assert _evaluate(client) == json.dumps({"applies": True})
    assert client.chat.completions.create.call_count == 3


@pytest.mark.parametrize(
    "error",
    [
        _status_error(openai.InternalServerError, 500),
        _status_error(openai.InternalServerError, 503),
        openai.APIConnectionError(request=_REQUEST),
        openai.APITimeoutError(request=_REQUEST),
    ],
)
def test_generate_tag_evaluation_retries_server_and_connection_errors(error):
    client = Mock()
    client.chat.completions.create.side_effect = [error, _completion(json.dumps({"applies": False}))]

    assert _evaluate(client) == json.dumps({"applies": False})
    assert client.chat.completions.create.call_count == 2


def test_generate_tag_evaluation_reraises_rate_limit_after_last_attempt():
    client = Mock()
    client.chat.completions.create.side_effect = _status_error(openai.RateLimitError, 429)

    with pytest.raises(openai.RateLimitError):
        _evaluate(client)

    assert client.chat.completions.create.call_count == 6


def test_generate_tag_evaluation_sends_reasoning_effort_when_set():
    client = Mock()
    client.chat.completions.create.return_value = _completion(json.dumps({"applies": True}))

    _evaluate(client, reasoning_effort="low")

    kwargs = client.chat.completions.create.call_args.kwargs
    assert kwargs["reasoning_effort"] == "low"
    assert kwargs["model"] == "test-model"
    assert kwargs["response_format"] == {"type": "json_object"}
    assert "verbosity" not in kwargs


def test_generate_tag_evaluation_omits_reasoning_effort_when_none():
    client = Mock()
    client.chat.completions.create.return_value = _completion(json.dumps({"applies": True}))

    _evaluate(client, reasoning_effort=None)

    assert "reasoning_effort" not in client.chat.completions.create.call_args.kwargs


def test_default_options_name_a_live_model_and_no_dead_keys():
    assert default_options["model"] == "gpt-6-luna"
    assert default_options["reasoning_effort"] == "low"
    assert "verbosity" not in default_options
    assert "minimal_reasoning" not in default_options


@patch("links.check_and_tag.record_histogram")
@patch("links.check_and_tag.increment_counter")
@patch("links.check_and_tag.get_openai_client")
@patch("links.check_and_tag.is_included", return_value=True)
@patch("links.check_and_tag.randomly_execute_with_sampling", return_value=True)
def test_run_raises_model_not_found_once_so_vcon_reaches_dead_letter_queue(
    mock_sampling,
    mock_is_included,
    mock_get_openai_client,
    mock_increment_counter,
    mock_record_histogram,
    mock_vcon_redis,
    sample_vcon,
):
    mock_instance = mock_vcon_redis.return_value
    mock_instance.get_vcon.return_value = sample_vcon
    client = Mock()
    client.chat.completions.create.side_effect = _status_error(openai.NotFoundError, 404)
    mock_get_openai_client.return_value = client

    with pytest.raises(openai.NotFoundError):
        run(
            "test-uuid",
            "check_and_tag",
            opts={
                "tag_name": "topic",
                "tag_value": "billing",
                "evaluation_question": "Is this conversation about billing?",
            },
        )

    assert client.chat.completions.create.call_count == 1
    assert client.chat.completions.create.call_args.kwargs["model"] == "gpt-6-luna"
    assert client.chat.completions.create.call_args.kwargs["reasoning_effort"] == "low"
    mock_instance.store_vcon.assert_not_called()
    mock_increment_counter.assert_called_once_with(
        "conserver.link.openai.evaluation_failures",
        attributes={
            "analysis_type": "tag_evaluation",
            "tag_name": "topic",
            "tag_value": "billing",
            "link.name": "check_and_tag",
        },
    )
