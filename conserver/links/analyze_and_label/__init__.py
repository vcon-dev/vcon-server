from lib.redaction import safe_opts
from lib.vcon_redis import VconRedis
from lib.logging_utils import init_logger
from lib.openai_client import get_openai_client
from lib.openai_request import is_retryable_error, temperature_to_send
import logging
import json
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
from pydash import get as pydash_get
from vcon import Vcon

logger = init_logger(__name__)

AUDIT_META = {
    "third_party_service": "OpenAI",
    "policy_url": "https://openai.com/policies/data-processing-addendum",
    "data_type": "transcript_text",
    "model_key": "model",
    "transformation": "Added AI labels to transcript",
    "safe_opts_keys": ["analysis_type", "model"],
}

default_options = {
    "prompt": "Analyze this transcript and provide a list of relevant labels for categorization. Return your response as a JSON object with a single key 'labels' containing an array of strings.",
    "analysis_type": "labeled_analysis",
    "model": "gpt-6.1-terra",
    "sampling_rate": 1,
    "source": {
        "analysis_type": "transcript",
        "text_location": "body.paragraphs.transcript",
    },
    "response_format": {"type": "json_object"},
    # Sent as reasoning_effort on the Chat Completions call. Set to None to
    # leave it out, for a model or proxy that rejects the parameter.
    "reasoning_effort": "medium",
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
def generate_analysis_with_labels(
    transcript, prompt, model, client, response_format, reasoning_effort=None, temperature=None
) -> str:
    messages = [
        {"role": "system", "content": "You are a helpful assistant that analyzes text and provides relevant labels."},
        {"role": "user", "content": prompt + "\n\n" + transcript},
    ]

    request = {"model": model, "messages": messages, "response_format": response_format}
    if reasoning_effort is not None:
        request["reasoning_effort"] = reasoning_effort
    if temperature is not None:
        request["temperature"] = temperature
    response = client.chat.completions.create(**request)

    return response.choices[0].message.content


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
        # body (spec-current shape after vcon-server#182).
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

        logger.info(
            "Analysing dialog %s with options: %s",
            index,
            safe_opts(opts),
        )
        start = time.time()
        try:
            # Get the structured analysis with labels
            analysis_json_str = generate_analysis_with_labels(
                transcript=source_text,
                prompt=opts["prompt"],
                model=opts["model"],
                client=client,
                response_format=opts.get("response_format", {"type": "json_object"}),
                reasoning_effort=opts.get("reasoning_effort"),
                temperature=temperature,
            )

            # Parse the response to get labels
            try:
                analysis_data = json.loads(analysis_json_str)
                labels = analysis_data.get("labels", [])

                # Add the structured analysis to the vCon
                vendor_schema = {}
                vendor_schema["model"] = opts["model"]
                vendor_schema["prompt"] = opts["prompt"]
                vCon.add_analysis(
                    type=opts["analysis_type"],
                    dialog=index,
                    vendor="openai",
                    body=analysis_json_str,
                    encoding="json",
                    extra={
                        "vendor_schema": vendor_schema,
                    },
                )

                # Apply each label as a tag
                for label in labels:
                    vCon.add_tag(tag_name=label, tag_value=label)
                    logger.info(f"Applied label as tag: {label}")

                increment_counter(
                    "conserver.link.openai.labels_added",
                    value=len(labels),
                    attributes={"analysis_type": opts['analysis_type'], "link.name": link_name},
                )

            except json.JSONDecodeError as e:
                logger.error(f"Failed to parse JSON response for vCon {vcon_uuid}: {e}")
                increment_counter(
                    "conserver.link.openai.json_parse_failures",
                    attributes={"analysis_type": opts['analysis_type'], "link.name": link_name},
                )
                # Add the raw text anyway as the analysis
                vCon.add_analysis(
                    type=opts["analysis_type"],
                    dialog=index,
                    vendor="openai",
                    body=analysis_json_str,
                    encoding="none",
                    extra={
                        "vendor_schema": {"model": opts["model"], "prompt": opts["prompt"], "parse_error": str(e)},
                    },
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

    vcon_redis.store_vcon(vCon)
    logger.info(f"Finished analyze_and_label - {module_name}:{link_name} plugin for: {vcon_uuid}")

    return vcon_uuid
