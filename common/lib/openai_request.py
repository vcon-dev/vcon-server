"""Request rules shared by the links that call an OpenAI-compatible model.

Two rules live here so the links apply them the same way:

- Which errors are worth another attempt.
- When ``temperature`` may be sent alongside ``reasoning_effort``.
"""

from openai import APIConnectionError, APIStatusError, RateLimitError

# Reasoning effort values that turn reasoning off. Current reasoning models
# accept temperature only when reasoning is off.
REASONING_OFF = (None, "none")


def is_retryable_error(exc):
    """Retry rate limits, 5xx responses and connection errors, nothing else.

    A 400, 401, 403, 404 or 422 fails the same way on every attempt, so
    retrying it only delays the vCon on its way to the dead letter queue.
    APITimeoutError is a subclass of APIConnectionError.
    """
    if isinstance(exc, (RateLimitError, APIConnectionError)):
        return True
    if isinstance(exc, APIStatusError):
        return exc.status_code >= 500
    return False


def temperature_to_send(opts, link_name, logger):
    """Return the temperature to send, or None to leave it out.

    OpenAI's current reasoning models reject ``temperature`` unless reasoning
    effort is ``none``. A configuration written for an older model often still
    sets ``temperature``, so the link drops it with a warning rather than
    sending a request that fails with a 400. With ``reasoning_effort`` set to
    ``none`` or null, the configured temperature is sent unchanged.
    """
    temperature = opts.get("temperature")
    if temperature is None:
        return None
    reasoning_effort = opts.get("reasoning_effort")
    if reasoning_effort in REASONING_OFF:
        return temperature
    logger.warning(
        "%s leaves out temperature=%s because reasoning_effort is %s. "
        "Set reasoning_effort to none or null to send a temperature.",
        link_name,
        temperature,
        reasoning_effort,
    )
    return None
