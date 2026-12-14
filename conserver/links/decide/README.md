# decide link

Reference: [`links.decide`](../../../docs/reference/links/decide.md)

Sends a vCon's transcript text and a set of typed questions to a hosted decision model (the TypeSafe API, model Jev), stores the answers and their probabilities as one analysis entry, and adds tags where an answer clears its threshold.

Transcript text leaves the server for a third party. Read [what leaves the server](../../../docs/reference/links/decide.md#check-what-leaves-the-server) before you enable it.

## Question types

| Type | Answer | Tag gate |
|---|---|---|
| `noul` | Probability of yes | `tag.threshold`, default 0.5 |
| `choice` | Chosen option, `confidence` and `probabilities` | top probability against `tag.min_probability`, default 0.5 |
| `score` | Expected level and `probabilities` | expected level against `tag.threshold`, only when `tag` is set |

## Minimal configuration

```yaml
links:
  call_triage:
    module: links.decide
    options:
      questions:
        sales_intent:
          type: noul
          instructions: Is the caller trying to buy or lease a vehicle?
          tag: {name: sales_intent, threshold: 0.5}
```

The key comes from the `api_key` option or the `TYPESAFE_API_KEY` environment variable.

## Behaviour

- One request per vCon (`scope: vcon`) or per dialog (`scope: dialog`), carrying every question.
- Skips a vCon or dialog that already has an entry of `analysis_type` from the same link name.
- Retries 429, 529, 5xx and connection errors, honouring `retry-after`, within `max_retry_wait` seconds. Raises at once on 400, 404 and 422, so the vCon goes to the dead letter queue.
- Never halts the chain. Use `links.tag_router` to branch on the tags.

## Tests

```bash
uv run pytest conserver/links/decide
```

The tests mock HTTP and Redis and make no network calls.
