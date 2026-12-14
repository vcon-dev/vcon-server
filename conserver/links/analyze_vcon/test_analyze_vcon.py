import json
from unittest.mock import Mock, patch

import httpx
import openai
import pytest
from tenacity import wait_none

from links.analyze_vcon import (
    default_options,
    generate_analysis,
    get_analysis_for_type,
    prepare_vcon_for_analysis,
    run,
)
from vcon import Vcon


@pytest.fixture
def sample_vcon():
    vcon = Vcon.build_new()
    vcon.add_dialog({"type": "text", "body": "Customer asked for a refund."})
    return vcon


def test_prepare_vcon_for_analysis_removes_dialog_bodies(sample_vcon):
    prepared = prepare_vcon_for_analysis(sample_vcon, remove_body_properties=True)

    assert "body" not in prepared["dialog"][0]


def test_prepare_vcon_for_analysis_preserves_dialog_bodies(sample_vcon):
    prepared = prepare_vcon_for_analysis(sample_vcon, remove_body_properties=False)

    assert prepared["dialog"][0]["body"] == "Customer asked for a refund."


def test_get_analysis_for_type(sample_vcon):
    sample_vcon.add_analysis(
        type="json_analysis",
        dialog=0,
        vendor="openai",
        body={"summary": "existing"},
    )

    assert get_analysis_for_type(sample_vcon, "json_analysis") is not None
    assert get_analysis_for_type(sample_vcon, "missing") is None


@patch("links.analyze_vcon.get_openai_client")
@patch("links.analyze_vcon.is_included", return_value=True)
@patch("links.analyze_vcon.randomly_execute_with_sampling", return_value=True)
@patch("links.analyze_vcon.VconRedis")
def test_run_skips_when_analysis_already_exists(
    mock_vcon_redis,
    mock_sampling,
    mock_is_included,
    mock_get_openai_client,
    sample_vcon,
):
    sample_vcon.add_analysis(
        type="json_analysis",
        dialog=0,
        vendor="openai",
        body={"summary": "existing"},
    )
    mock_instance = mock_vcon_redis.return_value
    mock_instance.get_vcon.return_value = sample_vcon

    result = run("test-uuid", "analyze_vcon")

    assert result == "test-uuid"
    mock_get_openai_client.assert_not_called()
    mock_instance.store_vcon.assert_not_called()


@patch("links.analyze_vcon.record_histogram")
@patch("links.analyze_vcon.increment_counter")
@patch("links.analyze_vcon.get_openai_client")
@patch("links.analyze_vcon.generate_analysis", return_value="not valid json")
@patch("links.analyze_vcon.is_included", return_value=True)
@patch("links.analyze_vcon.randomly_execute_with_sampling", return_value=True)
@patch("links.analyze_vcon.VconRedis")
def test_run_raises_for_invalid_json_response(
    mock_vcon_redis,
    mock_sampling,
    mock_is_included,
    mock_generate_analysis,
    mock_get_openai_client,
    mock_increment_counter,
    mock_record_histogram,
    sample_vcon,
):
    mock_instance = mock_vcon_redis.return_value
    mock_instance.get_vcon.return_value = sample_vcon
    mock_get_openai_client.return_value = Mock()

    with pytest.raises(ValueError, match="Invalid JSON response from OpenAI"):
        run("test-uuid", "analyze_vcon")

    mock_instance.store_vcon.assert_not_called()
    mock_record_histogram.assert_not_called()
    mock_increment_counter.assert_any_call(
        "conserver.link.openai.invalid_json",
        attributes={
            "analysis_type": "json_analysis",
            "link.name": "analyze_vcon",
        },
    )
    mock_increment_counter.assert_any_call(
        "conserver.link.openai.analysis_failures",
        attributes={
            "analysis_type": "json_analysis",
            "link.name": "analyze_vcon",
        },
    )


# ---------------------------------------------------------------------------
# Retry policy and request parameters, without the network
# ---------------------------------------------------------------------------

_REQUEST = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
SYSTEM_PROMPT = default_options["system_prompt"]


def _status_error(cls, status_code):
    return cls(f"status {status_code}", response=httpx.Response(status_code, request=_REQUEST), body=None)


def _completion(content='{"outcome": "refund"}'):
    response = Mock()
    response.choices = [Mock(message=Mock(content=content))]
    return response


def _generate(client, vcon_data=None, **kwargs):
    """Call generate_analysis with its own retry policy and no sleeps."""
    no_wait = generate_analysis.retry_with(wait=wait_none())
    return no_wait(
        vcon_data=vcon_data or {"uuid": "test-uuid", "dialog": []},
        prompt="Analyze",
        system_prompt=SYSTEM_PROMPT,
        model="test-model",
        client=client,
        **kwargs,
    )


def test_default_options_name_a_live_model_and_no_temperature():
    assert default_options["model"] == "gpt-6.1-terra"
    assert default_options["reasoning_effort"] == "medium"
    assert "temperature" not in default_options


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
def test_generate_analysis_does_not_retry_client_errors(error_cls, status_code):
    client = Mock()
    client.chat.completions.create.side_effect = _status_error(error_cls, status_code)

    with pytest.raises(error_cls):
        _generate(client)

    assert client.chat.completions.create.call_count == 1


def test_generate_analysis_retries_rate_limit_then_succeeds():
    client = Mock()
    client.chat.completions.create.side_effect = [
        _status_error(openai.RateLimitError, 429),
        _status_error(openai.RateLimitError, 429),
        _completion(),
    ]

    assert _generate(client) == '{"outcome": "refund"}'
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
def test_generate_analysis_retries_server_and_connection_errors(error):
    client = Mock()
    client.chat.completions.create.side_effect = [error, _completion()]

    assert _generate(client) == '{"outcome": "refund"}'
    assert client.chat.completions.create.call_count == 2


def test_generate_analysis_reraises_rate_limit_after_last_attempt():
    client = Mock()
    client.chat.completions.create.side_effect = _status_error(openai.RateLimitError, 429)

    with pytest.raises(openai.RateLimitError):
        _generate(client)

    assert client.chat.completions.create.call_count == 6


def test_generate_analysis_sends_reasoning_effort_and_json_mode():
    client = Mock()
    client.chat.completions.create.return_value = _completion()

    _generate(client, reasoning_effort="medium")

    kwargs = client.chat.completions.create.call_args.kwargs
    assert kwargs["reasoning_effort"] == "medium"
    assert kwargs["response_format"] == {"type": "json_object"}
    assert "temperature" not in kwargs


def test_generate_analysis_sends_temperature_without_reasoning_effort():
    client = Mock()
    client.chat.completions.create.return_value = _completion()

    _generate(client, reasoning_effort=None, temperature=0)

    kwargs = client.chat.completions.create.call_args.kwargs
    assert "reasoning_effort" not in kwargs
    assert kwargs["temperature"] == 0


def test_generate_analysis_strips_system_prompt_text_from_the_vcon():
    # An earlier analyze_vcon link records its system_prompt in vendor_schema.
    # This used to raise NameError on an undefined vcon_uuid.
    client = Mock()
    client.chat.completions.create.return_value = _completion()
    vcon_data = {
        "uuid": "test-uuid",
        "analysis": [{"type": "call_review", "vendor_schema": {"system_prompt": SYSTEM_PROMPT}}],
    }

    _generate(client, vcon_data=vcon_data)

    assert client.chat.completions.create.call_count == 1
    user_message = client.chat.completions.create.call_args.kwargs["messages"][1]["content"]
    assert SYSTEM_PROMPT not in user_message
    assert "call_review" in user_message


@patch("links.analyze_vcon.logger")
@patch("links.analyze_vcon.record_histogram")
@patch("links.analyze_vcon.get_openai_client")
@patch("links.analyze_vcon.is_included", return_value=True)
@patch("links.analyze_vcon.randomly_execute_with_sampling", return_value=True)
@patch("links.analyze_vcon.VconRedis")
def test_run_sends_default_model_and_drops_old_temperature(
    mock_vcon_redis,
    mock_sampling,
    mock_is_included,
    mock_get_openai_client,
    mock_record_histogram,
    mock_logger,
    sample_vcon,
):
    mock_instance = mock_vcon_redis.return_value
    mock_instance.get_vcon.return_value = sample_vcon
    client = Mock()
    client.chat.completions.create.return_value = _completion()
    mock_get_openai_client.return_value = client

    run("test-uuid", "analyze_vcon", {"temperature": 0})

    kwargs = client.chat.completions.create.call_args.kwargs
    assert kwargs["model"] == "gpt-6.1-terra"
    assert kwargs["reasoning_effort"] == "medium"
    assert "temperature" not in kwargs
    assert "leaves out temperature" in mock_logger.warning.call_args.args[0]
    mock_instance.store_vcon.assert_called_once_with(sample_vcon)


@patch("links.analyze_vcon.increment_counter")
@patch("links.analyze_vcon.get_openai_client")
@patch("links.analyze_vcon.is_included", return_value=True)
@patch("links.analyze_vcon.randomly_execute_with_sampling", return_value=True)
@patch("links.analyze_vcon.VconRedis")
def test_run_raises_model_not_found_once_so_vcon_reaches_dead_letter_queue(
    mock_vcon_redis,
    mock_sampling,
    mock_is_included,
    mock_get_openai_client,
    mock_increment_counter,
    sample_vcon,
):
    mock_instance = mock_vcon_redis.return_value
    mock_instance.get_vcon.return_value = sample_vcon
    client = Mock()
    client.chat.completions.create.side_effect = _status_error(openai.NotFoundError, 404)
    mock_get_openai_client.return_value = client

    with pytest.raises(openai.NotFoundError):
        run("test-uuid", "analyze_vcon")

    assert client.chat.completions.create.call_count == 1
    mock_instance.store_vcon.assert_not_called()
    mock_increment_counter.assert_called_once_with(
        "conserver.link.openai.analysis_failures",
        attributes={"analysis_type": "json_analysis", "link.name": "analyze_vcon"},
    )
