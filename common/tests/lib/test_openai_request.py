import logging

import httpx
import openai
import pytest
import requests

from lib.openai_request import is_retryable_error, temperature_to_send

_REQUEST = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")


def _status_error(cls, status_code):
    return cls(
        f"status {status_code}",
        response=httpx.Response(status_code, request=_REQUEST),
        body=None,
    )


@pytest.mark.parametrize(
    "error",
    [
        _status_error(openai.RateLimitError, 429),
        _status_error(openai.InternalServerError, 500),
        _status_error(openai.InternalServerError, 503),
        _status_error(openai.APIStatusError, 502),
        openai.APIConnectionError(request=_REQUEST),
        openai.APITimeoutError(request=_REQUEST),
    ],
)
def test_is_retryable_error_accepts_rate_limits_server_and_connection_errors(error):
    assert is_retryable_error(error) is True


@pytest.mark.parametrize(
    "error",
    [
        _status_error(openai.BadRequestError, 400),
        _status_error(openai.AuthenticationError, 401),
        _status_error(openai.PermissionDeniedError, 403),
        _status_error(openai.NotFoundError, 404),
        _status_error(openai.ConflictError, 409),
        _status_error(openai.UnprocessableEntityError, 422),
        ValueError("not an API error"),
        requests.ConnectionError("usage endpoint unreachable"),
    ],
)
def test_is_retryable_error_rejects_client_errors_and_other_exceptions(error):
    assert is_retryable_error(error) is False


def test_temperature_to_send_returns_none_when_unset():
    assert temperature_to_send({"reasoning_effort": "low"}, "link", logging.getLogger("t")) is None


@pytest.mark.parametrize("reasoning_effort", [None, "none"])
def test_temperature_to_send_keeps_temperature_when_reasoning_is_off(reasoning_effort):
    opts = {"temperature": 0.2, "reasoning_effort": reasoning_effort}

    assert temperature_to_send(opts, "link", logging.getLogger("t")) == 0.2


def test_temperature_to_send_keeps_zero_temperature_when_reasoning_is_off():
    assert temperature_to_send({"temperature": 0}, "link", logging.getLogger("t")) == 0


def test_temperature_to_send_drops_temperature_and_warns_when_reasoning_is_on(caplog):
    opts = {"temperature": 0.2, "reasoning_effort": "medium"}

    with caplog.at_level(logging.WARNING, logger="t"):
        assert temperature_to_send(opts, "summarize", logging.getLogger("t")) is None

    assert "summarize leaves out temperature=0.2 because reasoning_effort is medium" in caplog.text
