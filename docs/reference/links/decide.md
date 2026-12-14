# decide

Sends a conversation's text and a set of typed questions to a hosted decision model, stores the answers with their probabilities as one analysis entry, and adds a tag where an answer clears its threshold.

Module: `links.decide`

The only backend today is the TypeSafe API with the Jev model. One request answers every question, so a link with five questions makes one call per vCon, not five. The `backend` option leaves room for other decision-model providers later.

## Check what leaves the server

This link sends conversation text to a third party. Each request carries the transcript text, or the text of text dialogs, to the TypeSafe API at `https://api.typesafe.ai/v1/systemone`, together with your questions. The link adds no party names, phone numbers, attachments or other vCon fields of its own, but the transcript carries whatever was said in the call, names included. For text dialogs, party roles are sent as speaker labels.

Read the vendor's [privacy policy](https://typesafe.ai/legal/privacy-policy) and your agreement with the vendor for retention and processing terms before you enable the link.

The link neither checks nor creates a `lawful_basis` attachment and does not gate on consent. See [lawful basis](../../concepts/lawful-basis.md).

## Set the options

| Option | Type | Default | Description |
|---|---|---|---|
| `questions` | dict | required | Question name to question. See [write the questions](#write-the-questions) |
| `backend` | string | `typesafe` | The only accepted value today |
| `model` | string | `jev-1.14.0` | Model id. Pin a version: `jev-latest` moves, and thresholds tuned on one version can shift on the next |
| `api_key` | string | none | API key. Falls back to the `TYPESAFE_API_KEY` environment variable |
| `api_url` | string | `https://api.typesafe.ai/v1/systemone` | Endpoint |
| `scope` | string | `vcon` | `vcon` sends one request per vCon. `dialog` sends one request per dialog |
| `analysis_type` | string | `decision` | The `type` of the analysis entry |
| `source.analysis_type` | string | `transcript` | Analysis entry to read on each dialog |
| `source.text_location` | string | `body.transcript` | Path to the text. See [transcript text](index.md#point-analysis-at-the-transcript-text) |
| `timeout` | number | `30` | Seconds per HTTP request |
| `max_attempts` | int | `5` | Tries per request, counting the first |
| `max_retry_wait` | number | `60` | Most seconds to spend waiting between retries for one request |
| `sampling_rate` | float | `1` | See [filter options](index.md#set-the-shared-filter-options) |
| `only_if` | dict | none | See [filter options](index.md#set-the-shared-filter-options) |

## Write the questions

Each entry under `questions` has a name you choose, which is also the key of its answer.

| Field | Applies to | Description |
|---|---|---|
| `type` | all | `noul` (yes or no), `choice` (one of a set) or `score` (an ordered level) |
| `instructions` | all | The question, in plain language |
| `criteria` | `choice` | Option name to description, 1 to 255 options |
| `criteria` | `score` | Ordered list of 1 to 10 level descriptions, lowest first |
| `criteria` | `noul` | Optional. Exactly `false` and `true`, each mapped to a description |
| `tag` | all | Optional. When to add a tag, as below |

The link checks these rules before it sends anything and raises `ValueError` on a question the API would reject.

How each type's answer turns into a tag:

| Type | Gate | `tag` fields | Tag added |
|---|---|---|---|
| `noul` | `noul`, the probability of yes | `name`, `value` (default `yes`; a bare YAML `yes` or `no` is read as that word), `threshold` (default `0.5`) | `name:value` when the probability is at or above `threshold` |
| `choice` | the highest value in `probabilities` | `name`, `min_probability` (default `0.5`) | `name:<chosen option>` when the top probability is at or above `min_probability` |
| `score` | `score`, the expected level counted from 0 | `name`, `value` (default `yes`), `threshold` (required) | `name:value` when the expected level is at or above `threshold`. Off unless `tag` is set |

The choice gate uses the top probability, not the vendor's `confidence` field, which can sit well below it. The API rounds probabilities to 2 decimals, so the link warns once when a threshold has more.

## Pick the thresholds

In an evaluation on 200 synthetic calls, Jev's yes and no probabilities were almost all near 0 or 1, so the exact threshold mattered little. Start at `0.5` for yes or no questions and `0.7` for `min_probability`, then tune on your own data. The raw probabilities stay in the analysis entry, so you can re-tune later without calling the model again.

On a score question, the most likely level under-called the top level in that evaluation. Tag on the expected `score` instead, which is what the `score` gate reads.

## Follow the processing steps

1. Merge the options with the defaults and check `backend`, `scope`, the questions and the API key. Any problem raises `ValueError`.
2. Load the vCon and apply `only_if` and `sampling_rate`.
3. Build the text for each dialog. The link reads the `source.analysis_type` entry for the dialog at `source.text_location`. When there is none and the dialog is a `text` dialog, it uses the body as one line, `<role>: <body>`, with the role of the originating party, or `Party <n>` when the party has no role. A value at `text_location` that is not a string is sent as JSON, with a warning.
4. With `scope: vcon`, join every dialog's text with newlines into one request, unless the vCon already has an entry of this `analysis_type` written by this link name. With `scope: dialog`, send one request per dialog that has text and no such entry.
5. Send the request with the questions, leaving out each `tag` block. Retry as below.
6. Add one analysis entry per request and the tags that clear their gates.
7. Save the vCon if anything was added.

Several `decide` links in one chain can share an `analysis_type`, because the skip in step 4 matches the link name too.

### Retries

The link reuses one HTTP session per worker process. It retries HTTP 429, 529 and other 5xx responses and connection errors and timeouts. It waits for `retry-after` when the response has one, in seconds or as a date, and otherwise backs off 1, 2, 4 and so on seconds, up to 30. It stops when the next wait would take the total past `max_retry_wait`, or after `max_attempts` tries, and raises.

HTTP 400, 404 and 422 are not retried. For a 422 the link logs each field location (`loc`) and message (`msg`) from the response, which names the question at fault.

## Read the return value

| Case | Returns |
|---|---|
| vCon missing | `None` |
| Skipped by `only_if` or `sampling_rate` | The uuid |
| No text found, or already decided | The uuid |
| Answered | The uuid |
| Config problem | Raises `ValueError` |
| API error, or retries run out | Raises `DecideAPIError`, and the vCon goes to the [dead letter queue](../../operations/dead-letter-queue.md) |

The link never halts the chain on an answer. To send some vCons down another path, follow it with [`tag_router`](tag-router.md). See [route calls with a decision model](../../configuration/chains-and-pipelines.md#route-calls-with-a-decision-model).

## Inspect the vCon changes

One analysis entry per request.

| Field | Value |
|---|---|
| `type` | `analysis_type` |
| `dialog` | With `scope: vcon`, the list of dialog indexes whose text was sent. With `scope: dialog`, the dialog index |
| `vendor` | `typesafe` |
| `product` | The model id the API returned, such as `jev-1.14.0` |
| `schema` | `vcon-server-decision-v1` |
| `encoding` | `json` |
| `body` | Object, as below |
| `vendor_schema` | `model` as requested and `questions` as sent |

| Body field | Value |
|---|---|
| `link_name` | The link name, used for the skip |
| `model` | Same as `product` |
| `answers` | The API's answers, unchanged, including the vendor's `confidence` |
| `gates` | Per question, the gate `value`, the `threshold` (or `null` without a `tag`) and the `tag` added (or `null`) |
| `tags_applied` | Tags added, as `name:value` |
| `usage` | The API's `usage`, such as `input_tokens` |

Tags are stored as for [tag](tag.md#inspect-the-vcon-changes). In [`tag_router`](tag-router.md), a `tag_routes` key without a colon, such as `department`, routes a choice tag whatever the chosen option. A key with a colon, such as `department:service`, routes only that option.

## Copy a configuration example

```yaml
links:
  call_triage:
    module: links.decide
    options:
      # api_key: your-typesafe-key   # or set TYPESAFE_API_KEY
      model: jev-1.14.0
      source:
        analysis_type: transcript
        text_location: body.transcript
      questions:
        sales_intent:
          type: noul
          instructions: Is the caller trying to buy or lease a vehicle?
          tag: {name: sales_intent, threshold: 0.5}
        department:
          type: choice
          instructions: Which department should handle this call?
          criteria:
            sales: Buying or leasing a vehicle
            service: Repairs, maintenance or recalls
            parts: Ordering parts
          tag: {name: department, min_probability: 0.7}
        frustration:
          type: score
          instructions: How frustrated is the caller?
          criteria: [Calm, Mildly annoyed, Frustrated, Angry]
```

## Track the metrics

`conserver.link.decide.time`, `conserver.link.decide.failures`, `conserver.link.decide.tags_applied` and `conserver.link.decide.input_tokens`, with `link.name`, `backend` and `model` attributes. See [Metrics](../metrics.md).
