from lib.vcon_redis import VconRedis
from lib.logging_utils import init_logger
from lib.metrics import increment_counter
from lib.vcon_egress_compat import to_configured_legacy
import requests

logger = init_logger(__name__)

# Example configuration:
# default_options = {
#     "webhook-urls": ["https://your-webhook-endpoint.com"],
#     "headers": {
#         "Authorization": "Bearer YourToken",
#         "x-conserver-api-token": "your-api-token",
#     },
#     "timeout": 30,
#     "fail_on_http_error": True,
# }
# To emit a legacy vCon format instead of the current spec, set the
# deployment-wide EGRESS_FORMAT_VERSION environment variable (see settings).

default_options = {
    "webhook-urls": [],
    "headers": {},
    # Seconds to wait for each endpoint, passed to requests.post.
    "timeout": 30,
    # Raise on a non-2xx reply so the vCon goes to the dead letter queue.
    # False logs the reply and moves on, as the link did before.
    "fail_on_http_error": True,
}


def run(
    vcon_uuid,
    link_name,
    opts=default_options,
):
    logger.debug("Starting webhook::run")

    vcon_redis = VconRedis()
    vCon = vcon_redis.get_vcon(vcon_uuid)

    # The webhook needs a stringified JSON version.
    json_dict = vCon.to_dict()

    # If EGRESS_FORMAT_VERSION is set, downgrade the egress payload to that
    # legacy format for downstream consumers built against an older schema. The
    # canonical vCon in Redis is untouched.
    json_dict = to_configured_legacy(json_dict)

    # Build headers from configuration
    headers = opts.get("headers", {})
    timeout = opts.get("timeout", default_options["timeout"])
    fail_on_http_error = opts.get("fail_on_http_error", default_options["fail_on_http_error"])

    # Validate webhook URLs are configured
    webhook_urls = opts.get("webhook-urls", [])
    attrs = {"link.name": link_name}
    if not webhook_urls:
        logger.warning(f"webhook plugin: no webhook-urls configured for vcon {vcon_uuid}, skipping")
        increment_counter("conserver.link.webhook.no_urls_configured", attributes=attrs)
        return vcon_uuid

    # Post this to each webhook url
    for url in webhook_urls:
        logger.info(f"webhook plugin: posting vcon {vcon_uuid} to webhook url: {url}")
        try:
            # A timeout raises requests.Timeout, which takes the same path as a
            # connection error: count, log, raise, dead letter queue.
            resp = requests.post(url, json=json_dict, headers=headers, timeout=timeout)
        except Exception as e:
            increment_counter("conserver.link.webhook.post_failures", attributes=attrs)
            logger.error(f"webhook plugin: failed to post vcon {vcon_uuid} to {url}: {e}")
            raise

        logger.info(f"webhook plugin response for {vcon_uuid}: {resp.status_code} {resp.text}")
        if 200 <= resp.status_code < 300:
            continue

        increment_counter("conserver.link.webhook.http_errors", attributes=attrs)
        if fail_on_http_error:
            logger.error(f"webhook plugin: {url} answered vcon {vcon_uuid} with HTTP {resp.status_code}")
            raise requests.HTTPError(
                f"webhook {url} returned HTTP {resp.status_code} for vcon {vcon_uuid}",
                response=resp,
            )
        logger.warning(
            f"webhook plugin: {url} answered vcon {vcon_uuid} with HTTP {resp.status_code}; "
            "continuing because fail_on_http_error is false"
        )

    # Return the vcon_uuid down the chain.
    # If you want the vCon processing to stop (if you are filtering them, for instance)
    # send None
    return vcon_uuid
