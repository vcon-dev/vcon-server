# Webhook Link

Reference: [`links.webhook`](../../../docs/reference/links/webhook.md)

The Webhook link is a specialized plugin that sends vCon objects to configured webhook URLs. It provides a flexible way to integrate vCon processing with external systems by forwarding vCon data to specified endpoints.

## Features

- Send vCon objects to multiple webhook URLs
- Configurable request headers, such as an Authorization header
- Request timeout per URL
- Response status check that sends failed posts to the dead letter queue
- JSON payload formatting
- Integrates with vCon processing chains

## Configuration Options

```python
default_options = {
    "webhook-urls": ["https://example.com/webhook"],  # List of webhook URLs to send vCons to
    "headers": {                                      # Request headers sent with every post
        "Authorization": "Bearer your-auth-token",
        "x-conserver-api-token": "your-api-token",
    },
    "timeout": 30,                                    # Seconds to wait for each URL
    "fail_on_http_error": True,                       # Raise on a reply outside 2xx
}
```

### Options Description

- `webhook-urls`: A list of URLs where vCon data will be sent. The link posts to each URL in order.
- `headers`: A dictionary of request headers sent with every post.
- `timeout`: Seconds to wait for each URL to connect and to send each part of its reply. Default 30. It is passed to `requests.post`, so a slow or hung endpoint no longer holds the worker thread indefinitely.
- `fail_on_http_error`: Default `true`. A reply outside 2xx raises, so the vCon goes to the dead letter queue. Set it to `false` to log the reply and carry on, as the link did before this option existed.

## Usage

The link processes vCons by:
1. Retrieving the vCon from Redis
2. Converting the vCon to a JSON dictionary
3. Sending POST requests to each configured webhook URL, with the configured timeout
4. Checking the status of each reply
5. Continuing normal processing by returning the vCon UUID

## Request Format

The webhook requests include:
- HTTP Method: POST
- Content-Type: application/json
- Headers: the configured `headers`
- Body: JSON representation of the vCon object

## Error Handling

- A connection error or a timeout raises. The remaining URLs are not tried and the vCon goes to the dead letter queue. `conserver.link.webhook.post_failures` counts these.
- A reply outside 2xx is logged and counted in `conserver.link.webhook.http_errors`. With `fail_on_http_error` true, the default, it raises `requests.HTTPError` and the vCon goes to the dead letter queue. With it false, the link moves on to the next URL.
- Reprocessing from the dead letter queue posts again to every URL, including those that already succeeded.

### Behaviour change

Before `fail_on_http_error` existed, a 4xx or 5xx reply was only logged and the vCon carried on down the chain, so a rejected post counted as delivered. The default now raises. A deployment that relies on the old behaviour should set `fail_on_http_error: false`.

## Dependencies

- Redis for vCon storage
- Requests library for HTTP communication
- Custom utilities:
  - vcon_redis
  - logging_utils

## Requirements

- Redis connection must be configured
- Appropriate permissions for vCon access and storage
- Webhook URLs must be accessible
- Valid authentication credentials for webhook endpoints

## Common Use Cases

- Integrating vCon processing with external systems
- Building event-driven workflows
- Creating notification systems
- Implementing data synchronization
- Setting up monitoring and analytics pipelines 