# Analyze vCon Link

Reference: [`links.analyze_vcon`](../../../docs/reference/links/analyze-vcon.md)

The Analyze vCon link is a specialized plugin that performs AI-powered analysis on entire vCon objects using OpenAI's GPT models. Unlike the standard analyze link that processes individual dialogs, this link analyzes the complete vCon structure and returns structured JSON output.

## Features

- Whole vCon analysis with structured JSON output
- Default model `gpt-6.1-terra` with `reasoning_effort: medium`
- Configurable system prompts for analysis context
- Optional body property removal to optimize token usage
- Retries rate limits, 5xx responses and connection errors with exponential backoff
- JSON response validation
- Metrics tracking for analysis time and failures

## Configuration Options

```python
default_options = {
    "prompt": "Analyze this vCon and return a JSON object with your analysis.",
    "analysis_type": "json_analysis",
    "model": "gpt-6.1-terra",
    "sampling_rate": 1,
    "reasoning_effort": "medium",
    "system_prompt": "You are a helpful assistant that analyzes conversation data and returns structured JSON output.",
    "remove_body_properties": True,
}
```

### Options Description

- `prompt`: The instruction given to the AI model for analysis
- `analysis_type`: The type of analysis to be performed (e.g., "json_analysis")
- `model`: The OpenAI model to use for analysis
- `sampling_rate`: Rate at which vCons should be processed (0-1)
- `reasoning_effort`: Sent as `reasoning_effort` on the call. Set `None` to leave it out for a model or proxy that rejects it, such as `gpt-4.1`
- `temperature`: Not set by default. Sent only when `reasoning_effort` is `none` or `None`, because current reasoning models reject it otherwise. When `reasoning_effort` is set, the link leaves `temperature` out and logs a warning
- `system_prompt`: Context-setting prompt for the AI model. Its text is removed from the vCon data sent to the model, where an earlier link recorded it in `vendor_schema`
- `remove_body_properties`: Whether to remove body properties from dialogs to optimize token usage

## Usage

The link processes vCons by:
1. Retrieving the vCon from Redis
2. Applying configured filters and sampling
3. Preparing the vCon data for analysis (optionally removing body properties)
4. Generating analysis using OpenAI with JSON response format
5. Validating the JSON response
6. Adding the analysis to the vCon
7. Storing the updated vCon back in Redis

## Error Handling

- Retries a rate limit (429), a 5xx response or a connection error with exponential backoff, up to 6 attempts in all
- Raises any other error, such as 400, 401, 403, 404 or 422, on the first attempt
- After the last attempt, raises the SDK's own error, such as `RateLimitError`
- JSON response validation
- Logs failures and tracks metrics for analysis failures

## Metrics

The link tracks the following metrics:
- `conserver.link.openai.analysis_time`: Time taken for analysis
- `conserver.link.openai.analysis_failures`: Count of analysis failures
- `conserver.link.openai.invalid_json`: Count of invalid JSON responses

## Dependencies

- OpenAI Python client
- Tenacity for retry logic
- Redis for vCon storage
- Custom utilities:
  - vcon_redis
  - logging_utils
  - metrics
  - filters

## Requirements

- OpenAI API key must be provided in the options
- Redis connection must be configured
- Appropriate permissions for vCon access and storage 