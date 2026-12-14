from lib.redaction import safe_opts
from lib.vcon_redis import VconRedis
from lib.logging_utils import init_logger
from lib.openai_client import get_openai_client, get_vendor_from_opts
from lib.openai_request import is_retryable_error, temperature_to_send
import logging
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
    before_sleep_log,
)  # for exponential backoff
from lib.metrics import record_histogram, increment_counter
import time
from lib.links.filters import is_included, randomly_execute_with_sampling
from lib.ai_usage import send_ai_usage_data_for_tracking
from pydash import get as pydash_get
from vcon import Vcon

logger = init_logger(__name__)

AUDIT_META = {
    "third_party_service": "OpenAI",
    "policy_url": "https://openai.com/policies/data-processing-addendum",
    "data_type": "transcript_text",
    "model_key": "model",
    "transformation": "Added AI analysis to transcript",
    "safe_opts_keys": ["analysis_type", "model"],
}

default_options = {
    "prompt": "",
    "analysis_type": "summary",
    "model": "gpt-6.1-terra",
    "sampling_rate": 1,
    # Sent as reasoning_effort on the Chat Completions call. Set to None to
    # leave it out, for a model or proxy that rejects the parameter.
    "reasoning_effort": "medium",
    "system_prompt": "You are a helpful assistant.",
    "source": {
        "analysis_type": "transcript",
        "text_location": "body.paragraphs.transcript",
    },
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
def generate_analysis(transcript, client, vcon_uuid, opts) -> str:
    # Extract parameters from opts. reasoning_effort and temperature are sent
    # only when set; run() clears a temperature the model would reject.
    prompt = opts.get("prompt", "")
    model = opts["model"]
    reasoning_effort = opts.get("reasoning_effort")
    temperature = opts.get("temperature")
    system_prompt = opts.get("system_prompt", "You are a helpful assistant.")
    send_ai_usage_data_to_url = opts.get("send_ai_usage_data_to_url", "")
    ai_usage_api_token = opts.get("ai_usage_api_token", "")

    # logger.info(f"TRANSCRIPT: {transcript}")
    # logger.info(f"PROMPT: {prompt}")
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": prompt + "\n\n" + transcript},
    ]
    # logger.info(f"messages: {messages}")
    # logger.info(f"MODEL: {model}")

    request = {"model": model, "messages": messages}
    if reasoning_effort is not None:
        request["reasoning_effort"] = reasoning_effort
    if temperature is not None:
        request["temperature"] = temperature
    sentiment_result = client.chat.completions.create(**request)
    send_ai_usage_data_for_tracking(
        vcon_uuid=vcon_uuid,
        input_units=sentiment_result.usage.prompt_tokens,
        output_units=sentiment_result.usage.completion_tokens,
        unit_type="tokens",
        type="VCON_PROCESSING",
        send_ai_usage_data_to_url=send_ai_usage_data_to_url,
        ai_usage_api_token=ai_usage_api_token,
        model=model,
        sub_type="ANALYZE",
    )
    return sentiment_result.choices[0].message.content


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
    opts["temperature"] = temperature_to_send(opts, link_name, logger)

    vcon_redis = VconRedis()
    vCon = vcon_redis.get_vcon(vcon_uuid)

    if not is_included(opts, vCon):
        logger.info(f"Skipping {link_name} vCon {vcon_uuid} due to filters")
        return vcon_uuid

    if not randomly_execute_with_sampling(opts):
        logger.info(f"Skipping {link_name} vCon {vcon_uuid} due to sampling")
        return vcon_uuid

    client = get_openai_client(opts)

    source_type = pydash_get(opts, "source.analysis_type")
    text_location = pydash_get(opts, "source.text_location")

    for index, dialog in enumerate(vCon.dialog):
        source = get_analysis_for_type(vCon, index, source_type)
        if not source:
            logger.warning("No %s found for vCon: %s", source_type, vCon.uuid)
            continue
        # Decode body so a dotted ``text_location`` like
        # ``body.paragraphs.transcript`` can drill through a JSON-encoded
        # body (spec-current shape after vcon-server#182). pydash.get also
        # returns None instead of raising on any non-dict mid-path, so an
        # unexpected source shape skip-warns rather than crashing the
        # chain (see CON-573).
        source_text = pydash_get(Vcon.with_decoded_body(source), text_location)
        if not source_text:
            logger.warning("No source_text found at %s for vCon: %s", text_location, vCon.uuid)
            continue
        analysis = get_analysis_for_type(vCon, index, opts["analysis_type"])

        # See if it already has the analysis
        if analysis:
            logger.info(
                "Dialog %s already has a %s in vCon: %s",
                index,
                opts["analysis_type"],
                vCon.uuid,
            )
            continue

        # Filter out sensitive keys from logging
        filtered_opts = safe_opts(opts)
        logger.info(
            "Analysing dialog %s with options: %s",
            index,
            filtered_opts,
        )
        start = time.time()
        try:
            analysis = generate_analysis(
                transcript=source_text,
                client=client,
                vcon_uuid=vcon_uuid,
                opts=opts,
            )
        except Exception as e:
            logger.error(
                "Failed to generate analysis for vCon %s: %s",
                vcon_uuid,
                e,
            )
            increment_counter(
                "conserver.link.openai.analysis_failures",
                attributes={"analysis_type": opts['analysis_type'], "link.name": link_name},
            )
            raise e

        record_histogram(
            "conserver.link.openai.analysis_time",
            time.time() - start,
            attributes={"analysis_type": opts['analysis_type'], "link.name": link_name},
        )

        vendor_schema = {}
        vendor_schema["model"] = opts["model"]
        vendor_schema["prompt"] = opts["prompt"]
        vCon.add_analysis(
            type=opts["analysis_type"],
            dialog=index,
            vendor=get_vendor_from_opts(opts),
            body=analysis,
            encoding="none",
            extra={
                "vendor_schema": vendor_schema,
            },
        )
    vcon_redis.store_vcon(vCon)
    logger.info(f"Finished analyze - {module_name}:{link_name} plugin for: {vcon_uuid}")

    return vcon_uuid
