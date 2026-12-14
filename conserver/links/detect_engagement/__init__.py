from lib.redaction import safe_opts
from lib.vcon_redis import VconRedis
from lib.logging_utils import init_logger
from lib.openai_client import get_openai_client
from lib.openai_request import is_retryable_error, temperature_to_send
import logging
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
    before_sleep_log,
)
from lib.metrics import record_histogram, increment_counter
import time
from lib.links.filters import is_included, randomly_execute_with_sampling
from vcon import Vcon
from pydash import get as pydash_get
import os

logger = init_logger(__name__)

AUDIT_META = {
    "third_party_service": "OpenAI",
    "policy_url": "https://openai.com/policies/data-processing-addendum",
    "data_type": "transcript_text",
    "model_key": "model",
    "transformation": "Detected agent/customer engagement from transcript",
    "safe_opts_keys": ["model"],
}

default_options = {
    "prompt": "Did both the customer and the agent speak? Respond with 'true' if yes, 'false' if not. Respond with only 'true' or 'false'.",
    "analysis_type": "engagement_analysis",
    "model": "gpt-6-luna",
    "sampling_rate": 1,
    # Sent as reasoning.effort on the Responses call. Set to None to leave it
    # out, for a model or proxy that rejects the parameter.
    "reasoning_effort": "low",
    "source": {
        "analysis_type": "transcript",
        "text_location": "body.paragraphs.transcript",
    },
    "OPENAI_API_KEY": os.getenv("OPENAI_API_KEY", ""),  # Make it optional with empty default
}


def get_analysis_for_type(vcon, index, analysis_type):
    for a in vcon.analysis:
        if a["dialog"] == index and a["type"] == analysis_type:
            return a
    return None


@retry(
    retry=retry_if_exception(is_retryable_error),
    wait=wait_exponential(multiplier=2, min=1, max=65),
    stop=stop_after_attempt(6),
    before_sleep=before_sleep_log(logger, logging.INFO),
    reraise=True,
)
def check_engagement(transcript, prompt, model, client, reasoning_effort=None, temperature=None) -> bool:
    # The new responses API expects a single string or a list of message dicts as 'input'
    input_text = f"{prompt}\n\nTranscript: {transcript}"

    request = {"model": model, "input": input_text}
    if reasoning_effort is not None:
        request["reasoning"] = {"effort": reasoning_effort}
    if temperature is not None:
        request["temperature"] = temperature
    response = client.responses.create(**request)

    # The new API returns the result in response.output_text
    answer = response.output_text.strip().lower()
    return answer == "true"


def run(
    vcon_uuid,
    link_name,
    opts=default_options,
):
    module_name = __name__.split(".")[-1]
    logger.info(f"Starting {module_name}: {link_name} plugin for: {vcon_uuid}")
    merged_opts = default_options.copy()
    merged_opts.update(opts)
    opts = merged_opts
    temperature = temperature_to_send(opts, link_name, logger)

    vcon_redis = VconRedis()
    vCon = vcon_redis.get_vcon(vcon_uuid)

    if not is_included(opts, vCon):
        logger.info(f"Skipping {link_name} vCon {vcon_uuid} due to filters")
        return vcon_uuid

    if not randomly_execute_with_sampling(opts):
        logger.info(f"Skipping {link_name} vCon {vcon_uuid} due to sampling")
        return vcon_uuid

    try:
        client = get_openai_client(opts)
    except ValueError as e:
        logger.warning(
            "No LLM credentials (OPENAI_API_KEY, LiteLLM, or Azure): %s; skipping analysis for vCon: %s", e, vcon_uuid
        )
        return vcon_uuid
    source_type = opts["source"]["analysis_type"]
    text_location = opts["source"]["text_location"]

    for index, dialog in enumerate(vCon.dialog):
        source = get_analysis_for_type(vCon, index, source_type)
        if not source:
            logger.warning("No %s found for vCon: %s", source_type, vCon.uuid)
            continue

        # Decode body so a dotted ``text_location`` like ``body.transcript``
        # can drill through a JSON-encoded body (spec-current shape).
        source_text = pydash_get(Vcon.with_decoded_body(source), text_location)
        if not source_text:
            logger.warning("No source_text found at %s for vCon: %s", text_location, vCon.uuid)
            continue

        analysis = get_analysis_for_type(vCon, index, opts["analysis_type"])
        if analysis:
            logger.info(
                "Dialog %s already has a %s in vCon: %s",
                index,
                opts["analysis_type"],
                vCon.uuid,
            )
            continue

        logger.info(
            "Analyzing engagement for dialog %s with options: %s",
            index,
            safe_opts(opts),
        )
        start = time.time()
        try:
            is_engaged = check_engagement(
                transcript=source_text,
                prompt=opts["prompt"],
                model=opts["model"],
                client=client,
                reasoning_effort=opts.get("reasoning_effort"),
                temperature=temperature,
            )

            # Always use string 'true'/'false' for tag and body
            is_engaged_str = "true" if is_engaged else "false"

            vendor_schema = {"model": opts["model"], "prompt": opts["prompt"], "is_engaged": is_engaged_str}

            vCon.add_analysis(
                type=opts["analysis_type"],
                dialog=index,
                vendor="openai",
                body=is_engaged_str,
                encoding="none",
                extra={
                    "vendor_schema": vendor_schema,
                },
            )

            vCon.add_tag(tag_name="engagement", tag_value=is_engaged_str)
            logger.info(f"Applied engagement tag: {is_engaged_str}")

            increment_counter(
                "conserver.link.openai.engagement_detected",
                value=1 if is_engaged else 0,
                attributes={"analysis_type": opts['analysis_type'], "link.name": link_name},
            )

        except Exception as e:
            import traceback

            logger.error(
                "Failed to generate engagement analysis for vCon %s: %s\nException type: %s\nTraceback:\n%s",
                vcon_uuid,
                e,
                type(e).__name__,
                traceback.format_exc(),
            )
            increment_counter(
                "conserver.link.openai.engagement_analysis_failures",
                attributes={"analysis_type": opts['analysis_type'], "link.name": link_name},
            )
            raise e

        record_histogram(
            "conserver.link.openai.engagement_analysis_time",
            time.time() - start,
            attributes={"analysis_type": opts['analysis_type'], "link.name": link_name},
        )

    vcon_redis.store_vcon(vCon)
    logger.info(f"Finished detect_engagement - {module_name}:{link_name} plugin for: {vcon_uuid}")

    return vcon_uuid
