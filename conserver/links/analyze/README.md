# Analyze Link

Reference: [`links.analyze`](../../../docs/reference/links/analyze.md)

The Analyze link is a powerful plugin that performs AI-powered analysis on vCon transcripts using OpenAI's GPT models. It can generate various types of analysis, such as summaries, sentiment analysis, or any custom analysis based on the provided prompt.

## Features

- Flexible analysis types with customizable prompts
- Default model `gpt-6.1-terra` with `reasoning_effort: medium`
- Configurable sampling rate for processing
- Retries rate limits, 5xx responses and connection errors with exponential backoff
- Metrics tracking for analysis time and failures
- Support for different source types and text locations

## Configuration Options

```python
default_options = {
    "prompt": "",
    "analysis_type": "summary",
    "model": "gpt-6.1-terra",
    "sampling_rate": 1,
    "reasoning_effort": "medium",
    "system_prompt": "You are a helpful assistant.",
    "source": {
        "analysis_type": "transcript",
        "text_location": "body.paragraphs.transcript",
    },
}
```

### Options Description

- `prompt`: The instruction given to the AI model for analysis. The default is empty, so set it to the task, such as "Summarize this conversation in two sentences."
- `analysis_type`: The type of analysis to be performed (e.g., "summary", "sentiment")
- `model`: The OpenAI model to use for analysis
- `sampling_rate`: Rate at which vCons should be processed (0-1)
- `reasoning_effort`: Sent as `reasoning_effort` on the call. Set `None` to leave it out for a model or proxy that rejects it, such as `gpt-4.1`
- `temperature`: Not set by default. Sent only when `reasoning_effort` is `none` or `None`, because current reasoning models reject it otherwise. When `reasoning_effort` is set, the link leaves `temperature` out and logs a warning
- `system_prompt`: The system message
- `source`: Configuration for the input source
  - `analysis_type`: Type of source analysis to use
  - `text_location`: Path to the text content in the source analysis

## Usage

The link processes vCons by:
1. Retrieving the vCon from Redis
2. Applying configured filters and sampling
3. For each dialog in the vCon:
   - Retrieves the source text based on configuration
   - Generates analysis using OpenAI
   - Adds the analysis to the vCon
4. Stores the updated vCon back in Redis

## Error Handling

- Retries a rate limit (429), a 5xx response or a connection error with exponential backoff, up to 6 attempts in all
- Raises any other error, such as 400, 401, 403, 404 or 422, on the first attempt
- After the last attempt, raises the SDK's own error, such as `RateLimitError`
- Logs failures and tracks metrics for analysis failures

## Metrics

The link tracks the following metrics:
- `conserver.link.openai.analysis_time`: Time taken for analysis
- `conserver.link.openai.analysis_failures`: Count of analysis failures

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