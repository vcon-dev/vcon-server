# analyze_vcon

Sends the whole vCon to an LLM and stores the JSON reply as one analysis entry.

Module: `links.analyze_vcon`

## Set the options

| Option | Type | Default | Description |
|---|---|---|---|
| `prompt` | string | `Analyze this vCon and return a JSON object with your analysis.` | Placed before the vCon JSON |
| `analysis_type` | string | `json_analysis` | The `type` of the analysis entry |
| `model` | string | `gpt-6.1-terra` | Model name |
| `sampling_rate` | float | `1` | See [filter options](index.md#set-the-shared-filter-options) |
| `reasoning_effort` | string or null | `medium` | Passed to the model call as `reasoning_effort`. Set `null` to leave it out |
| `temperature` | float | none | Sent only when `reasoning_effort` is `none` or null |
| `system_prompt` | string | `You are a helpful assistant that analyzes conversation data and returns structured JSON output.` | System message |
| `remove_body_properties` | bool | `true` | Drops each dialog's `body` from the copy sent to the model |
| `only_if` | dict | none | See [filter options](index.md#set-the-shared-filter-options) |

The link also takes the [LLM client options](index.md#set-the-llm-client-options). One of those groups is required.

A model that is not a reasoning model, and some proxies, reject `reasoning_effort` with a 400. Set `reasoning_effort: null` when you point `model` at one, such as `gpt-4.1`. GPT-6.1 Terra accepts `none`, `low`, `medium`, `high`, `xhigh` and `max`.

Current reasoning models reject `temperature` unless reasoning effort is `none`. The link sends `temperature` only when `reasoning_effort` is `none` or null. Otherwise it leaves `temperature` out of the call and logs a warning, so a configuration written for an older model keeps working.

## Follow the processing steps

1. Merge the options, load the vCon, and apply `only_if` and `sampling_rate`.
2. Stop if the vCon already has an entry of this `analysis_type`.
3. Copy the vCon and, by default, drop the dialog bodies from the copy. Parties, attachments and analysis go to the model as they are, except that the text of `system_prompt` is removed wherever it appears. An earlier `analyze_vcon` link records its `system_prompt` in `vendor_schema`.
4. Call the model in JSON mode. A rate limit (429), a 5xx response or a connection error is retried with exponential backoff, up to 6 attempts in all. Any other error, such as 400, 401, 403, 404 or 422, raises on the first attempt.
5. Check that the reply parses as JSON, then add the analysis and save.

## Read the return value

Returns the uuid, including when the vCon is skipped. A model failure or a reply that is not JSON raises, and the vCon goes to the dead letter queue. After the last retry the link raises the SDK's own error, such as `RateLimitError`, so the worker log line for the move names the real cause. A missing vCon raises `AttributeError`, unless `only_if` is set, which then skips it and returns the uuid.

## Inspect the vCon changes

One analysis entry.

| Field | Value |
|---|---|
| `type` | `analysis_type` |
| `dialog` | `0`, though the entry covers the whole vCon |
| `vendor` | `openai`, whichever client group is in use |
| `body` | The parsed JSON value |
| `encoding` | `json` |
| `vendor_schema` | `model`, `prompt` and `system_prompt` |

## Copy a configuration example

```yaml
links:
  call_review:
    module: links.analyze_vcon
    options:
      OPENAI_API_KEY: your-openai-key
      analysis_type: call_review
      prompt: Return a JSON object with keys outcome and next_step.
```

## Track the metrics

`conserver.link.openai.analysis_time`, `conserver.link.openai.analysis_failures` and `conserver.link.openai.invalid_json`. See [Metrics](../metrics.md).
