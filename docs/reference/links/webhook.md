# webhook

Posts the vCon as JSON to one or more URLs.

Module: `links.webhook`

## Set the options

| Option | Type | Default | Description |
|---|---|---|---|
| `webhook-urls` | list | `[]` | URLs to post to |
| `headers` | dict | `{}` | Request headers |
| `timeout` | number | `30` | Seconds to wait for each URL to connect and to send each part of its reply. Passed to `requests.post` |
| `fail_on_http_error` | bool | `true` | Raises on a reply outside 2xx. Set to `false` to log the reply and carry on |

## Follow the processing steps

1. Load the vCon. A missing vCon raises `AttributeError`.
2. Convert the payload to a legacy format if `EGRESS_FORMAT_VERSION` is set. See [Egress format compatibility](../../configuration/egress-compatibility.md). The stored vCon does not change.
3. If `webhook-urls` is empty, log a warning, count it and pass the vCon on.
4. POST the payload to each URL in order, waiting up to `timeout` seconds for each.
5. Check the reply status. A reply outside 2xx is logged and counted. With `fail_on_http_error` true, the default, the link raises `requests.HTTPError`. With it false, the link moves to the next URL.

The body is the vCon object itself, with no wrapper. There are no retries.

The status check changes earlier behaviour. Before it, the link logged a 4xx or 5xx reply and passed the vCon on, so a rejected post counted as delivered. A deployment that depends on that can set `fail_on_http_error: false`.

## Read the return value

Returns the uuid. A connection error, a timeout or, by default, a reply outside 2xx raises. The remaining URLs are not tried and the vCon goes to the dead letter queue. Reprocessing posts again to the URLs that already succeeded.

## Inspect the vCon changes

None.

## Copy a configuration example

```yaml
links:
  notify:
    module: links.webhook
    options:
      webhook-urls:
        - https://api.example.com/vcon-processed
      headers:
        Authorization: Bearer your-token
      timeout: 10
      fail_on_http_error: true
```

## Track the metrics

`conserver.link.webhook.no_urls_configured`, `conserver.link.webhook.post_failures` for connection errors and timeouts, and `conserver.link.webhook.http_errors` for replies outside 2xx. See [Metrics](../metrics.md).
