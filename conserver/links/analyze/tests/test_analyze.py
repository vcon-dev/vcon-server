"""
Unit tests for the analyze link in the Vcon server.

These tests cover the analysis functionality, including:
- Analysis generation with customizable system prompts
- OpenAI API integration for text analysis
- Handling of missing transcripts, API errors, and sampling logic
- Ensuring correct analysis addition to vCon objects

Environment variables are loaded from .env using python-dotenv.
"""

import os
import httpx
import openai
import pytest
from unittest.mock import Mock, patch
from pydash import get as pydash_get
from tenacity import wait_none

from links.analyze import (
    generate_analysis,
    run,
    default_options,
    get_analysis_for_type,
)
from vcon import Vcon
from dotenv import load_dotenv

# Load environment variables from .env file for API keys, etc.
load_dotenv()

# Use a specific environment variable to control whether to run the real API tests
RUN_API_TESTS = os.environ.get("RUN_OPENAI_ANALYZE_TESTS", "0").lower() in ("1", "true", "yes")

# If tests should be run, make sure we have an API key
API_KEY = os.environ.get("OPENAI_API_KEY", "test_api_key_for_testing_only")


@pytest.fixture
def mock_vcon_redis():
    """Mock the VconRedis class"""
    with patch('links.analyze.VconRedis', autospec=True) as mock:
        yield mock


@pytest.fixture
def sample_vcon():
    """Create a sample vCon with transcript analysis for testing"""
    vcon = Mock(spec=Vcon)
    vcon.uuid = "test-uuid"

    # Create mock dialog
    mock_dialog = Mock()
    mock_dialog.uuid = "dialog-uuid"
    mock_dialog.type = "dialog"
    vcon.dialog = [mock_dialog]

    # Create mock analysis with transcript
    transcript_analysis = {
        "dialog": 0,
        "type": "transcript",
        "body": {
            "paragraphs": {
                "transcript": (
                    "Customer: Hi, I'm calling about my recent bill. I think there's an error. "
                    "Agent: I apologize for the issue. Let me check that for you. "
                    "Customer: I was charged twice for the same service on March 15th. "
                    "Agent: You're right, I see the duplicate charge. "
                    "I'll process a refund right away. Customer: Thank you, I appreciate that."
                )
            }
        },
    }

    vcon.analysis = [transcript_analysis]
    vcon.add_analysis = Mock()

    return vcon


@pytest.fixture
def mock_redis_with_vcon(mock_vcon_redis, sample_vcon):
    """Mock VconRedis with a sample vCon"""
    mock_instance = Mock()
    mock_instance.get_vcon.return_value = sample_vcon
    mock_instance.store_vcon = Mock()
    mock_vcon_redis.return_value = mock_instance
    return mock_instance


class TestPydashGetContract:
    """The analyze link uses pydash.get to walk dotted paths like
    ``source.text_location`` into the analysis dict. The behaviour
    contract we depend on — return None for any unreachable path,
    including non-dict intermediates — is what fixes CON-573, so it's
    worth pinning here even though pydash itself is well-tested."""

    def test_returns_none_when_midpath_is_non_dict(self):
        """Regression for CON-573: when a transcript analysis stores
        body as a plain string (instead of {paragraphs:{transcript:…}}),
        the dotted lookup must return None rather than raise TypeError.
        The previous in-house navigate_dict did `key in current` —
        which for strings is a substring check — and then
        ``current[key]`` raised on the string-indexed access."""
        # "paragraphs" appears as a substring of body, so the buggy
        # impl let the in-check pass before crashing on the indexing.
        source = {"body": "transcript with paragraphs in it"}
        assert pydash_get(source, "body.paragraphs.transcript") is None


class TestGetAnalysisForType:
    """Test the get_analysis_for_type function"""

    def test_get_analysis_for_type_found(self):
        """Test finding an analysis of the correct type"""
        vcon = Mock()
        vcon.analysis = [
            {"dialog": 0, "type": "transcript", "body": "test1"},
            {"dialog": 1, "type": "transcript", "body": "test2"},
            {"dialog": 0, "type": "summary", "body": "test3"},
        ]

        result = get_analysis_for_type(vcon, 0, "transcript")
        assert result == {"dialog": 0, "type": "transcript", "body": "test1"}

    def test_get_analysis_for_type_not_found(self):
        """Test when analysis type is not found"""
        vcon = Mock()
        vcon.analysis = [
            {"dialog": 0, "type": "transcript", "body": "test1"},
        ]

        result = get_analysis_for_type(vcon, 0, "summary")
        assert result is None


class TestGenerateAnalysis:
    """Test the generate_analysis function"""

    @patch('links.analyze.send_ai_usage_data_for_tracking')
    def test_generate_analysis_basic(self, mock_send_usage):
        """Test basic analysis generation with mocked client"""
        # Setup mock client (injected into generate_analysis)
        mock_client = Mock()
        mock_response = Mock()
        mock_response.choices = [Mock()]
        mock_response.choices[0].message.content = "This is a test analysis."
        mock_response.usage = Mock()
        mock_response.usage.prompt_tokens = 10
        mock_response.usage.completion_tokens = 20
        mock_client.chat.completions.create.return_value = mock_response

        opts = {
            "prompt": "Summarize this",
            "model": "gpt-3.5-turbo",
            "temperature": 0,
            "system_prompt": "You are a helpful assistant.",
        }

        result = generate_analysis(transcript="Test transcript", client=mock_client, vcon_uuid="test-uuid", opts=opts)

        assert result == "This is a test analysis."
        mock_client.chat.completions.create.assert_called_once()

    @patch('links.analyze.send_ai_usage_data_for_tracking')
    def test_generate_analysis_with_custom_system_prompt(self, mock_send_usage):
        """Test analysis generation with custom system prompt"""
        # Setup mock client (injected into generate_analysis)
        mock_client = Mock()
        mock_response = Mock()
        mock_response.choices = [Mock()]
        mock_response.choices[0].message.content = "Custom analysis."
        mock_response.usage = Mock()
        mock_response.usage.prompt_tokens = 10
        mock_response.usage.completion_tokens = 20
        mock_client.chat.completions.create.return_value = mock_response

        custom_system_prompt = "You are a specialized financial analyst."

        opts = {
            "prompt": "Analyze this financial data",
            "model": "gpt-3.5-turbo",
            "temperature": 0,
            "system_prompt": custom_system_prompt,
        }

        result = generate_analysis(transcript="Test transcript", client=mock_client, vcon_uuid="test-uuid", opts=opts)

        assert result == "Custom analysis."

        # Verify the system prompt was used correctly
        call_args = mock_client.chat.completions.create.call_args
        messages = call_args[1]['messages']
        assert messages[0]['role'] == 'system'
        assert messages[0]['content'] == custom_system_prompt
        assert messages[1]['role'] == 'user'
        assert 'Analyze this financial data' in messages[1]['content']

    @patch('links.analyze.send_ai_usage_data_for_tracking')
    def test_generate_analysis_with_empty_prompt(self, mock_send_usage):
        """Test analysis generation with empty prompt"""
        # Setup mock client (injected into generate_analysis)
        mock_client = Mock()
        mock_response = Mock()
        mock_response.choices = [Mock()]
        mock_response.choices[0].message.content = "Analysis with empty prompt."
        mock_response.usage = Mock()
        mock_response.usage.prompt_tokens = 10
        mock_response.usage.completion_tokens = 20
        mock_client.chat.completions.create.return_value = mock_response

        opts = {
            "prompt": "",
            "model": "gpt-3.5-turbo",
            "temperature": 0,
            "system_prompt": "You are a helpful assistant.",
        }

        result = generate_analysis(transcript="Test transcript", client=mock_client, vcon_uuid="test-uuid", opts=opts)

        assert result == "Analysis with empty prompt."

        # Verify the user message contains only the transcript
        call_args = mock_client.chat.completions.create.call_args
        messages = call_args[1]['messages']
        assert messages[1]['content'] == "\n\nTest transcript"

    @patch('links.analyze.send_ai_usage_data_for_tracking')
    def test_generate_analysis_with_default_system_prompt(self, mock_send_usage):
        """Test analysis generation uses default system prompt when not provided"""
        # Setup mock client (injected into generate_analysis)
        mock_client = Mock()
        mock_response = Mock()
        mock_response.choices = [Mock()]
        mock_response.choices[0].message.content = "Default analysis."
        mock_response.usage = Mock()
        mock_response.usage.prompt_tokens = 10
        mock_response.usage.completion_tokens = 20
        mock_client.chat.completions.create.return_value = mock_response

        opts = {
            "prompt": "Test prompt",
            "model": "gpt-3.5-turbo",
            "temperature": 0,
        }

        generate_analysis(transcript="Test transcript", client=mock_client, vcon_uuid="test-uuid", opts=opts)

        # Verify the default system prompt was used
        call_args = mock_client.chat.completions.create.call_args
        messages = call_args[1]['messages']
        assert messages[0]['content'] == "You are a helpful assistant."


class TestDefaultOptions:
    """Test the default options configuration"""

    def test_default_options_structure(self):
        """Test that default options have the expected structure"""
        assert "prompt" in default_options
        assert "analysis_type" in default_options
        assert "model" in default_options
        assert "sampling_rate" in default_options
        assert "reasoning_effort" in default_options
        assert "temperature" not in default_options
        assert "system_prompt" in default_options
        assert "source" in default_options

    def test_default_options_values(self):
        """Test that default options have the expected default values"""
        assert default_options["prompt"] == ""
        assert default_options["analysis_type"] == "summary"
        assert default_options["model"] == "gpt-6.1-terra"
        assert default_options["sampling_rate"] == 1
        assert default_options["reasoning_effort"] == "medium"
        assert default_options["system_prompt"] == "You are a helpful assistant."
        assert default_options["source"]["analysis_type"] == "transcript"
        assert default_options["source"]["text_location"] == "body.paragraphs.transcript"


class TestRunFunction:
    """Test the main run function"""

    @patch('links.analyze.get_openai_client')
    @patch('links.analyze.generate_analysis')
    @patch('links.analyze.is_included', return_value=True)
    @patch('links.analyze.randomly_execute_with_sampling', return_value=True)
    def test_run_basic(
        self,
        mock_sampling,
        mock_is_included,
        mock_generate_analysis,
        mock_get_client,
        mock_redis_with_vcon,
        sample_vcon,
    ):
        """Test the basic run functionality with mocked analysis generation"""
        mock_get_client.return_value = Mock()
        # Set up mock to return analysis
        mock_generate_analysis.return_value = "This is a test analysis."

        # Set up the mock Redis instance to return our sample vCon
        mock_instance = mock_redis_with_vcon
        mock_instance.get_vcon.return_value = sample_vcon

        # Run with default options but add API key
        opts = {"OPENAI_API_KEY": API_KEY}

        result = run("test-uuid", "analyze", opts)

        # Check that vCon was processed and returned
        assert result == "test-uuid"

        # Verify analysis generation was called
        mock_generate_analysis.assert_called_once()

        # Verify vCon was updated and stored
        mock_redis_with_vcon.store_vcon.assert_called_once()

        # Check the vCon has an analysis
        sample_vcon.add_analysis.assert_called_once()

    @patch('links.analyze.get_openai_client')
    @patch('links.analyze.generate_analysis')
    @patch('links.analyze.is_included', return_value=True)
    @patch('links.analyze.randomly_execute_with_sampling', return_value=True)
    def test_run_with_custom_system_prompt(
        self,
        mock_sampling,
        mock_is_included,
        mock_generate_analysis,
        mock_get_client,
        mock_redis_with_vcon,
        sample_vcon,
    ):
        """Test run function with custom system prompt"""
        mock_get_client.return_value = Mock()
        # Set up mock to return analysis
        mock_generate_analysis.return_value = "Custom analysis with custom system prompt."

        # Set up the mock Redis instance to return our sample vCon
        mock_instance = mock_redis_with_vcon
        mock_instance.get_vcon.return_value = sample_vcon

        # Run with custom system prompt
        opts = {
            "OPENAI_API_KEY": API_KEY,
            "system_prompt": "You are a specialized customer service analyst.",
            "prompt": "Analyze this customer interaction.",
        }

        result = run("test-uuid", "analyze", opts)

        # Check that vCon was processed and returned
        assert result == "test-uuid"

        # Verify analysis generation was called with opts containing custom system prompt
        mock_generate_analysis.assert_called_once()
        call_args = mock_generate_analysis.call_args
        assert call_args[1]['opts']['system_prompt'] == "You are a specialized customer service analyst."
        assert call_args[1]['opts']['prompt'] == "Analyze this customer interaction."

    @patch('links.analyze.get_openai_client')
    @patch('links.analyze.is_included', return_value=False)
    def test_run_skipped_due_to_filters(self, mock_is_included, mock_get_client, mock_redis_with_vcon):
        """Test that run is skipped when filters exclude the vCon"""
        mock_get_client.return_value = Mock()
        # Set up the mock Redis instance to return a sample vCon
        sample_vcon = Mock()
        mock_redis_with_vcon.get_vcon.return_value = sample_vcon

        result = run("test-uuid", "analyze", {"OPENAI_API_KEY": API_KEY})

        # Should return the vcon_uuid without processing
        assert result == "test-uuid"

        # Should have called get_vcon but then skipped due to filters
        mock_redis_with_vcon.get_vcon.assert_called_once_with("test-uuid")

    @patch('links.analyze.get_openai_client')
    @patch('links.analyze.is_included', return_value=True)
    @patch('links.analyze.randomly_execute_with_sampling', return_value=False)
    def test_run_skipped_due_to_sampling(self, mock_sampling, mock_is_included, mock_get_client, mock_redis_with_vcon):
        """Test that run is skipped when sampling excludes the vCon"""
        mock_get_client.return_value = Mock()
        # Set up the mock Redis instance to return a sample vCon
        sample_vcon = Mock()
        mock_redis_with_vcon.get_vcon.return_value = sample_vcon

        result = run("test-uuid", "analyze", {"OPENAI_API_KEY": API_KEY})

        # Should return the vcon_uuid without processing
        assert result == "test-uuid"

        # Should have called get_vcon but then skipped due to sampling
        mock_redis_with_vcon.get_vcon.assert_called_once_with("test-uuid")

    @patch('links.analyze.get_openai_client')
    @patch('links.analyze.generate_analysis')
    @patch('links.analyze.is_included', return_value=True)
    @patch('links.analyze.randomly_execute_with_sampling', return_value=True)
    def test_run_with_azure_openai(
        self,
        mock_sampling,
        mock_is_included,
        mock_generate_analysis,
        mock_get_client,
        mock_redis_with_vcon,
        sample_vcon,
    ):
        """Test run function with Azure OpenAI credentials"""
        mock_get_client.return_value = Mock()
        # Set up mock to return analysis
        mock_generate_analysis.return_value = "Azure OpenAI analysis."

        # Set up the mock Redis instance to return our sample vCon
        mock_instance = mock_redis_with_vcon
        mock_instance.get_vcon.return_value = sample_vcon

        # Run with Azure OpenAI credentials
        opts = {
            "AZURE_OPENAI_API_KEY": "azure-key",
            "AZURE_OPENAI_ENDPOINT": "https://azure-endpoint.com",
            "AZURE_OPENAI_API_VERSION": "2023-12-01-preview",
        }

        result = run("test-uuid", "analyze", opts)

        # Check that vCon was processed and returned
        assert result == "test-uuid"
        mock_get_client.assert_called_once()

    def test_run_missing_credentials(self, mock_redis_with_vcon):
        """Test that run raises error when no credentials are provided"""
        with pytest.raises(ValueError, match="LITELLM_PROXY_URL|OPENAI_API_KEY|AZURE_OPENAI"):
            run("test-uuid", "analyze", {})

    @patch('links.analyze.get_openai_client')
    @patch('links.analyze.generate_analysis')
    @patch('links.analyze.is_included', return_value=True)
    @patch('links.analyze.randomly_execute_with_sampling', return_value=True)
    def test_run_already_has_analysis(
        self,
        mock_sampling,
        mock_is_included,
        mock_generate_analysis,
        mock_get_client,
        mock_redis_with_vcon,
        sample_vcon,
    ):
        """Test that run skips when analysis already exists"""
        mock_get_client.return_value = Mock()
        # Add existing analysis to the vCon
        existing_analysis = {"dialog": 0, "type": "summary", "body": "Existing analysis"}
        sample_vcon.analysis.append(existing_analysis)

        # Set up the mock Redis instance to return our sample vCon
        mock_instance = mock_redis_with_vcon
        mock_instance.get_vcon.return_value = sample_vcon

        result = run("test-uuid", "analyze", {"OPENAI_API_KEY": API_KEY})

        # Should return without generating new analysis
        assert result == "test-uuid"
        mock_generate_analysis.assert_not_called()

    @patch('links.analyze.get_openai_client')
    @patch('links.analyze.generate_analysis')
    @patch('links.analyze.is_included', return_value=True)
    @patch('links.analyze.randomly_execute_with_sampling', return_value=True)
    def test_run_analysis_failure(
        self,
        mock_sampling,
        mock_is_included,
        mock_generate_analysis,
        mock_get_client,
        mock_redis_with_vcon,
        sample_vcon,
    ):
        """Test that run handles analysis generation failures"""
        mock_get_client.return_value = Mock()
        # Set up mock to raise exception
        mock_generate_analysis.side_effect = Exception("API Error")

        # Set up the mock Redis instance to return our sample vCon
        mock_instance = mock_redis_with_vcon
        mock_instance.get_vcon.return_value = sample_vcon

        with pytest.raises(Exception, match="API Error"):
            run("test-uuid", "analyze", {"OPENAI_API_KEY": API_KEY})


@pytest.mark.integration
@pytest.mark.skipif(not RUN_API_TESTS, reason="Skipping API tests. Set RUN_OPENAI_ANALYZE_TESTS=1 to run")
class TestRealAPIIntegration:
    """Test with real OpenAI API (optional)"""

    def test_generate_analysis_real_api(self):
        """Test the generate_analysis function with the real OpenAI API"""
        # Skip if no API key is provided
        if not os.environ.get("OPENAI_API_KEY"):
            pytest.skip("No OpenAI API key provided via OPENAI_API_KEY environment variable")

        from openai import OpenAI

        # Sample transcript
        transcript = (
            "Customer: Hi, I'm calling about my recent bill. I think there's an error. "
            "Agent: I apologize for the issue. Let me check that for you. "
            "Customer: I was charged twice for the same service on March 15th. "
            "Agent: You're right, I see the duplicate charge. I'll process a refund right away. "
            "Customer: Thank you, I appreciate that."
        )

        # Create real client
        client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])

        # Prepare opts
        opts = {
            "prompt": "Summarize this customer service interaction in one sentence.",
            "model": default_options["model"],
            "reasoning_effort": default_options["reasoning_effort"],
            "system_prompt": "You are a helpful assistant.",
        }

        # Call the function
        result = generate_analysis(transcript=transcript, client=client, vcon_uuid="test-uuid", opts=opts)

        # Check that we get a valid response
        assert isinstance(result, str)
        assert len(result) > 0

    def test_generate_analysis_real_api_custom_system_prompt(self):
        """Test the generate_analysis function with custom system prompt using real API"""
        # Skip if no API key is provided
        if not os.environ.get("OPENAI_API_KEY"):
            pytest.skip("No OpenAI API key provided via OPENAI_API_KEY environment variable")

        from openai import OpenAI

        # Sample transcript
        transcript = "The customer called about a billing issue and was very upset."

        # Create real client
        client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])

        # Prepare opts with custom system prompt
        opts = {
            "prompt": "Analyze the customer's emotional state.",
            "model": default_options["model"],
            "reasoning_effort": default_options["reasoning_effort"],
            "system_prompt": "You are a customer service expert specializing in emotional analysis.",
        }

        # Call the function with custom system prompt
        result = generate_analysis(transcript=transcript, client=client, vcon_uuid="test-uuid", opts=opts)

        # Check that we get a valid response
        assert isinstance(result, str)
        assert len(result) > 0


# ---------------------------------------------------------------------------
# Retry policy and request parameters, without the network
# ---------------------------------------------------------------------------

_REQUEST = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")


def _status_error(cls, status_code):
    return cls(f"status {status_code}", response=httpx.Response(status_code, request=_REQUEST), body=None)


def _completion(content="A summary."):
    response = Mock()
    response.choices = [Mock(message=Mock(content=content))]
    response.usage = Mock(prompt_tokens=10, completion_tokens=5)
    return response


@pytest.fixture
def no_usage_tracking():
    with patch("links.analyze.send_ai_usage_data_for_tracking") as mock:
        yield mock


def _generate(client, **opts):
    """Call generate_analysis with its own retry policy and no sleeps."""
    no_wait = generate_analysis.retry_with(wait=wait_none())
    return no_wait(
        transcript="Customer: I was charged twice.",
        client=client,
        vcon_uuid="test-uuid",
        opts={"prompt": "Summarize", "model": "test-model", **opts},
    )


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
def test_generate_analysis_does_not_retry_client_errors(no_usage_tracking, error_cls, status_code):
    client = Mock()
    client.chat.completions.create.side_effect = _status_error(error_cls, status_code)

    with pytest.raises(error_cls):
        _generate(client)

    assert client.chat.completions.create.call_count == 1


def test_generate_analysis_retries_rate_limit_then_succeeds(no_usage_tracking):
    client = Mock()
    client.chat.completions.create.side_effect = [
        _status_error(openai.RateLimitError, 429),
        _status_error(openai.RateLimitError, 429),
        _completion(),
    ]

    assert _generate(client) == "A summary."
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
def test_generate_analysis_retries_server_and_connection_errors(no_usage_tracking, error):
    client = Mock()
    client.chat.completions.create.side_effect = [error, _completion()]

    assert _generate(client) == "A summary."
    assert client.chat.completions.create.call_count == 2


def test_generate_analysis_reraises_rate_limit_after_last_attempt(no_usage_tracking):
    client = Mock()
    client.chat.completions.create.side_effect = _status_error(openai.RateLimitError, 429)

    with pytest.raises(openai.RateLimitError):
        _generate(client)

    assert client.chat.completions.create.call_count == 6


def test_generate_analysis_sends_reasoning_effort_and_no_temperature(no_usage_tracking):
    client = Mock()
    client.chat.completions.create.return_value = _completion()

    _generate(client, reasoning_effort="medium")

    kwargs = client.chat.completions.create.call_args.kwargs
    assert kwargs["reasoning_effort"] == "medium"
    assert "temperature" not in kwargs


def test_generate_analysis_sends_temperature_without_reasoning_effort(no_usage_tracking):
    client = Mock()
    client.chat.completions.create.return_value = _completion()

    _generate(client, reasoning_effort=None, temperature=0)

    kwargs = client.chat.completions.create.call_args.kwargs
    assert "reasoning_effort" not in kwargs
    assert kwargs["temperature"] == 0


@patch("links.analyze.logger")
@patch("links.analyze.get_openai_client")
@patch("links.analyze.is_included", return_value=True)
@patch("links.analyze.randomly_execute_with_sampling", return_value=True)
def test_run_sends_default_model_and_drops_old_temperature(
    mock_sampling, mock_is_included, mock_get_client, mock_logger, no_usage_tracking, mock_redis_with_vcon
):
    client = Mock()
    client.chat.completions.create.return_value = _completion()
    mock_get_client.return_value = client

    run("test-uuid", "analyze", {"OPENAI_API_KEY": API_KEY, "temperature": 0})

    kwargs = client.chat.completions.create.call_args.kwargs
    assert kwargs["model"] == "gpt-6.1-terra"
    assert kwargs["reasoning_effort"] == "medium"
    assert "temperature" not in kwargs
    assert "leaves out temperature" in mock_logger.warning.call_args.args[0]


@patch("links.analyze.get_openai_client")
@patch("links.analyze.is_included", return_value=True)
@patch("links.analyze.randomly_execute_with_sampling", return_value=True)
def test_run_sends_temperature_when_reasoning_effort_is_null(
    mock_sampling, mock_is_included, mock_get_client, no_usage_tracking, mock_redis_with_vcon
):
    client = Mock()
    client.chat.completions.create.return_value = _completion()
    mock_get_client.return_value = client

    run(
        "test-uuid",
        "analyze",
        {"OPENAI_API_KEY": API_KEY, "model": "gpt-4.1", "reasoning_effort": None, "temperature": 0.2},
    )

    kwargs = client.chat.completions.create.call_args.kwargs
    assert kwargs["model"] == "gpt-4.1"
    assert "reasoning_effort" not in kwargs
    assert kwargs["temperature"] == 0.2


@patch("links.analyze.increment_counter")
@patch("links.analyze.get_openai_client")
@patch("links.analyze.is_included", return_value=True)
@patch("links.analyze.randomly_execute_with_sampling", return_value=True)
def test_run_raises_model_not_found_once_so_vcon_reaches_dead_letter_queue(
    mock_sampling, mock_is_included, mock_get_client, mock_increment_counter, no_usage_tracking, mock_redis_with_vcon
):
    client = Mock()
    client.chat.completions.create.side_effect = _status_error(openai.NotFoundError, 404)
    mock_get_client.return_value = client

    with pytest.raises(openai.NotFoundError):
        run("test-uuid", "analyze", {"OPENAI_API_KEY": API_KEY})

    assert client.chat.completions.create.call_count == 1
    mock_redis_with_vcon.store_vcon.assert_not_called()
    mock_increment_counter.assert_called_once_with(
        "conserver.link.openai.analysis_failures",
        attributes={"analysis_type": "summary", "link.name": "analyze"},
    )
