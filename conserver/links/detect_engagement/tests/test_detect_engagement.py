"""
Unit tests for the detect_engagement link in the Vcon server.

These tests cover the engagement detection logic, including:
- Analysis extraction and navigation
- OpenAI API integration for engagement detection
- Handling of missing transcripts, API errors, and sampling logic
- Ensuring correct tagging and analysis addition

Environment variables are loaded from .env using python-dotenv.
"""

import os
import httpx
import pytest
from unittest.mock import Mock, patch
import json
from tenacity import wait_none
from links.detect_engagement import (
    check_engagement,
    get_analysis_for_type,
    run,
    default_options,
)
import openai
from openai import OpenAI
from dotenv import load_dotenv

# Load environment variables from .env file for API keys, etc.
load_dotenv()

# ----------------------
# Test Data Definitions
# ----------------------

# A sample transcript with both agent and customer speaking (should be considered engaged)
MOCK_TRANSCRIPT = """
Agent: Hello, how can I help you today?
Customer: Hi, I'm having trouble with my account.
Agent: I'd be happy to help. Could you tell me more about the issue?
Customer: Yes, I can't log in to my account.
"""

# A transcript with only the agent speaking (should be considered not engaged)
MOCK_ONE_SIDED_TRANSCRIPT = """
Agent: Hello, how can I help you today?
Agent: Is anyone there?
Agent: I'll wait a moment for your response.
"""


@pytest.fixture
def mock_vcon():
    """
    Returns a mock Vcon object with minimal attributes and methods for testing.
    """
    vcon = Mock()
    vcon.uuid = "test-uuid"
    # Create a mock dialog with necessary attributes
    mock_dialog = Mock()
    mock_dialog.uuid = "dialog-uuid"
    mock_dialog.type = "dialog"
    vcon.dialog = [mock_dialog]
    vcon.analysis = []
    vcon.add_analysis = Mock()
    vcon.add_tag = Mock()
    return vcon


@pytest.fixture
def mock_redis(mock_vcon):
    """
    Patches VconRedis to return the mock Vcon object for testing.
    """
    with patch("links.detect_engagement.VconRedis") as mock:
        redis = Mock()
        redis.get_vcon.return_value = mock_vcon
        mock.return_value = redis
        yield redis


def test_get_analysis_for_type():
    """
    Test that get_analysis_for_type returns the correct analysis dict for a given type and dialog index.
    """
    analysis = {"dialog": 0, "type": "test_type", "body": "test"}
    vcon = Mock()
    vcon.analysis = [analysis]

    result = get_analysis_for_type(vcon, 0, "test_type")
    assert result == analysis

    # Should return None if type does not exist
    result = get_analysis_for_type(vcon, 0, "nonexistent")
    assert result is None


def skip_if_no_openai_key():
    """
    Skip the test if OPENAI_API_KEY is not set in the environment.
    """
    if not os.getenv("OPENAI_API_KEY"):
        pytest.skip("OPENAI_API_KEY not set in environment, skipping test.")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_check_engagement_engaged():
    """
    Test that check_engagement returns True for a transcript with both agent and customer speaking.
    """
    skip_if_no_openai_key()
    client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
    result = check_engagement(
        transcript=MOCK_TRANSCRIPT,
        prompt=default_options["prompt"],
        model=default_options["model"],
        client=client,
        reasoning_effort=default_options["reasoning_effort"],
    )
    assert result is True


@pytest.mark.integration
@pytest.mark.asyncio
async def test_check_engagement_not_engaged():
    """
    Test that check_engagement returns False for a transcript with only the agent speaking.
    """
    skip_if_no_openai_key()
    client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
    result = check_engagement(
        transcript=MOCK_ONE_SIDED_TRANSCRIPT,
        prompt=default_options["prompt"],
        model=default_options["model"],
        client=client,
        reasoning_effort=default_options["reasoning_effort"],
    )
    assert result is False


@patch("links.detect_engagement.get_openai_client")
def test_run_skips_if_no_transcript(mock_get_client, mock_redis, mock_vcon):
    """
    Test that run does nothing if there is no transcript analysis present.
    Should not add analysis or tag.
    """
    mock_get_client.return_value = Mock()
    mock_redis.get_vcon.return_value = mock_vcon
    mock_vcon.analysis = []
    result = run("test-uuid", "test-link", {"OPENAI_API_KEY": os.getenv("OPENAI_API_KEY", "test-key")})
    assert result == "test-uuid"
    mock_vcon.add_analysis.assert_not_called()
    mock_vcon.add_tag.assert_not_called()


@patch("links.detect_engagement.get_openai_client")
def test_run_processes_transcript(mock_get_client, mock_redis, mock_vcon):
    """
    Test that run processes a valid transcript and adds analysis and tag if engagement is detected.
    """
    skip_if_no_openai_key()
    mock_client = Mock()
    mock_client.responses.create.return_value = Mock(output_text="true")
    mock_get_client.return_value = mock_client
    transcript_analysis = {"dialog": 0, "type": "transcript", "body": {"paragraphs": {"transcript": MOCK_TRANSCRIPT}}}
    mock_vcon.analysis = [transcript_analysis]
    result = run("test-uuid", "test-link", {"OPENAI_API_KEY": os.getenv("OPENAI_API_KEY")})
    assert result == "test-uuid"
    mock_vcon.add_analysis.assert_called_once()
    mock_vcon.add_tag.assert_called_once_with(tag_name="engagement", tag_value="true")


@patch("links.detect_engagement.get_openai_client")
def test_run_handles_api_error(mock_get_client, mock_redis, mock_vcon):
    """
    Test that run handles OpenAI API errors gracefully and does not add analysis or tag.
    """
    skip_if_no_openai_key()
    mock_client = Mock()
    mock_client.responses.create.side_effect = Exception("API Error")
    mock_get_client.return_value = mock_client
    transcript_analysis = {"dialog": 0, "type": "transcript", "body": {"paragraphs": {"transcript": MOCK_TRANSCRIPT}}}
    mock_vcon.analysis = [transcript_analysis]
    with pytest.raises(Exception):
        run("test-uuid", "test-link", {"OPENAI_API_KEY": "invalid-key"})
    mock_vcon.add_analysis.assert_not_called()
    mock_vcon.add_tag.assert_not_called()


@patch("links.detect_engagement.get_openai_client")
def test_run_respects_sampling_rate(mock_get_client, mock_redis, mock_vcon):
    """
    Test that run respects the sampling rate and skips processing if randomly_execute_with_sampling returns False.
    """
    skip_if_no_openai_key()
    mock_get_client.return_value = Mock()
    transcript_analysis = {"dialog": 0, "type": "transcript", "body": {"paragraphs": {"transcript": MOCK_TRANSCRIPT}}}
    mock_vcon.analysis = [transcript_analysis]
    # Patch randomly_execute_with_sampling to always return False (simulate skipping)
    with patch("links.detect_engagement.randomly_execute_with_sampling", return_value=False):
        result = run("test-uuid", "test-link", {"OPENAI_API_KEY": os.getenv("OPENAI_API_KEY"), "sampling_rate": 0})
    assert result == "test-uuid"
    mock_vcon.add_analysis.assert_not_called()


@patch("links.detect_engagement.get_openai_client")
def test_run_skips_existing_analysis(mock_get_client, mock_redis, mock_vcon):
    """
    Test that run skips processing if engagement_analysis already exists for the dialog.
    """
    skip_if_no_openai_key()
    mock_get_client.return_value = Mock()
    transcript_analysis = {"dialog": 0, "type": "transcript", "body": {"paragraphs": {"transcript": MOCK_TRANSCRIPT}}}
    existing_analysis = {"dialog": 0, "type": "engagement_analysis", "body": "true"}
    mock_vcon.analysis = [transcript_analysis, existing_analysis]
    result = run("test-uuid", "test-link", {"OPENAI_API_KEY": os.getenv("OPENAI_API_KEY")})
    assert result == "test-uuid"
    mock_vcon.add_analysis.assert_not_called()
    mock_vcon.add_tag.assert_not_called()


# ---------------------------------------------------------------------------
# Retry policy and request parameters, without the network
# ---------------------------------------------------------------------------

_REQUEST = httpx.Request("POST", "https://api.openai.com/v1/responses")


def _status_error(cls, status_code):
    return cls(f"status {status_code}", response=httpx.Response(status_code, request=_REQUEST), body=None)


def _check(client, **kwargs):
    """Call check_engagement with its own retry policy and no sleeps."""
    no_wait = check_engagement.retry_with(wait=wait_none())
    return no_wait(
        transcript=MOCK_TRANSCRIPT,
        prompt=default_options["prompt"],
        model="test-model",
        client=client,
        **kwargs,
    )


def _transcript_analysis():
    return {"dialog": 0, "type": "transcript", "body": {"paragraphs": {"transcript": MOCK_TRANSCRIPT}}}


def test_default_options_name_a_live_model_and_no_temperature():
    assert default_options["model"] == "gpt-6-luna"
    assert default_options["reasoning_effort"] == "low"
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
def test_check_engagement_does_not_retry_client_errors(error_cls, status_code):
    client = Mock()
    client.responses.create.side_effect = _status_error(error_cls, status_code)

    with pytest.raises(error_cls):
        _check(client)

    assert client.responses.create.call_count == 1


def test_check_engagement_retries_rate_limit_then_succeeds():
    client = Mock()
    client.responses.create.side_effect = [
        _status_error(openai.RateLimitError, 429),
        _status_error(openai.RateLimitError, 429),
        Mock(output_text="true"),
    ]

    assert _check(client) is True
    assert client.responses.create.call_count == 3


@pytest.mark.parametrize(
    "error",
    [
        _status_error(openai.InternalServerError, 500),
        _status_error(openai.InternalServerError, 503),
        openai.APIConnectionError(request=_REQUEST),
        openai.APITimeoutError(request=_REQUEST),
    ],
)
def test_check_engagement_retries_server_and_connection_errors(error):
    client = Mock()
    client.responses.create.side_effect = [error, Mock(output_text="false")]

    assert _check(client) is False
    assert client.responses.create.call_count == 2


def test_check_engagement_reraises_rate_limit_after_last_attempt():
    client = Mock()
    client.responses.create.side_effect = _status_error(openai.RateLimitError, 429)

    with pytest.raises(openai.RateLimitError):
        _check(client)

    assert client.responses.create.call_count == 6


def test_check_engagement_sends_reasoning_effort_and_no_temperature():
    client = Mock()
    client.responses.create.return_value = Mock(output_text="true")

    _check(client, reasoning_effort="low")

    kwargs = client.responses.create.call_args.kwargs
    assert kwargs["reasoning"] == {"effort": "low"}
    assert "temperature" not in kwargs


def test_check_engagement_sends_temperature_without_reasoning():
    client = Mock()
    client.responses.create.return_value = Mock(output_text="true")

    _check(client, reasoning_effort=None, temperature=0.2)

    kwargs = client.responses.create.call_args.kwargs
    assert "reasoning" not in kwargs
    assert kwargs["temperature"] == 0.2


@patch("links.detect_engagement.logger")
@patch("links.detect_engagement.get_openai_client")
def test_run_sends_default_model_and_drops_old_temperature(mock_get_client, mock_logger, mock_redis, mock_vcon):
    client = Mock()
    client.responses.create.return_value = Mock(output_text="true")
    mock_get_client.return_value = client
    mock_vcon.analysis = [_transcript_analysis()]

    run("test-uuid", "test-link", {"OPENAI_API_KEY": "test-key", "temperature": 0.2})

    kwargs = client.responses.create.call_args.kwargs
    assert kwargs["model"] == "gpt-6-luna"
    assert kwargs["reasoning"] == {"effort": "low"}
    assert "temperature" not in kwargs
    assert "leaves out temperature" in mock_logger.warning.call_args.args[0]
    mock_vcon.add_tag.assert_called_once_with(tag_name="engagement", tag_value="true")


@patch("links.detect_engagement.increment_counter")
@patch("links.detect_engagement.get_openai_client")
def test_run_raises_model_not_found_once_so_vcon_reaches_dead_letter_queue(
    mock_get_client, mock_increment_counter, mock_redis, mock_vcon
):
    client = Mock()
    client.responses.create.side_effect = _status_error(openai.NotFoundError, 404)
    mock_get_client.return_value = client
    mock_vcon.analysis = [_transcript_analysis()]

    with pytest.raises(openai.NotFoundError):
        run("test-uuid", "test-link", {"OPENAI_API_KEY": "test-key"})

    assert client.responses.create.call_count == 1
    mock_redis.store_vcon.assert_not_called()
    mock_increment_counter.assert_called_once_with(
        "conserver.link.openai.engagement_analysis_failures",
        attributes={"analysis_type": "engagement_analysis", "link.name": "test-link"},
    )
