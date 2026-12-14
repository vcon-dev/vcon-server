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
)  # for exponential backoff
from lib.metrics import record_histogram, increment_counter
import time
import json
import copy
from lib.links.filters import is_included, randomly_execute_with_sampling

logger = init_logger(__name__)

AUDIT_META = {
    "third_party_service": "OpenAI",
    "policy_url": "https://openai.com/policies/data-processing-addendum",
    "data_type": "vcon_json",
    "model_key": "model",
    "transformation": "Analyzed full vCon with AI",
    "safe_opts_keys": ["analysis_type", "model"],
}

default_options = {
    "prompt": "Analyze this vCon and return a JSON object with your analysis.",
    "analysis_type": "json_analysis",
    "model": "gpt-6.1-terra",
    "sampling_rate": 1,
    # Sent as reasoning_effort on the Chat Completions call. Set to None to
    # leave it out, for a model or proxy that rejects the parameter.
    "reasoning_effort": "medium",
    "system_prompt": "You are a helpful assistant that analyzes conversation data and returns structured JSON output.",
    "remove_body_properties": True,
}


def get_analysis_for_type(vcon, analysis_type):
    for a in vcon.analysis:
        if a["type"] == analysis_type:
            return a
    return None


@retry(
    retry=retry_if_exception(is_retryable_error),
    wait=wait_exponential(multiplier=2, min=1, max=65),
    stop=stop_after_attempt(6),
    before_sleep=before_sleep_log(logger, logging.INFO),
    reraise=True,
)
def generate_analysis(vcon_data, prompt, system_prompt, model, client, reasoning_effort=None, temperature=None) -> str:
    # Convert vcon_data to a JSON string
    vcon_data_json = json.dumps(vcon_data)

    # Remove the system prompt's text from the vCon JSON, for example where an
    # earlier link recorded it in vendor_schema, so the model sees it only once.
    if system_prompt and system_prompt in vcon_data_json:
        vcon_data_json = vcon_data_json.replace(system_prompt, "")
        logger.info("Removed the system_prompt text from the vCon data sent to the model")

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": prompt + "\n\n" + vcon_data_json},
    ]

    request = {"model": model, "messages": messages, "response_format": {"type": "json_object"}}
    if reasoning_effort is not None:
        request["reasoning_effort"] = reasoning_effort
    if temperature is not None:
        request["temperature"] = temperature
    response = client.chat.completions.create(**request)
    return response.choices[0].message.content


def is_valid_json(json_string):
    try:
        json.loads(json_string)
        return True
    except json.JSONDecodeError:
        return False


def prepare_vcon_for_analysis(vcon, remove_body_properties=True):
    """Create a copy of vCon with optional removal of body properties to save space"""
    vcon_copy = copy.deepcopy(vcon.to_dict())

    if remove_body_properties:
        if 'dialog' in vcon_copy:
            for dialog in vcon_copy['dialog']:
                if 'body' in dialog:
                    dialog.pop('body', None)

    return vcon_copy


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

    # Check if analysis already exists
    analysis = get_analysis_for_type(vCon, opts["analysis_type"])
    if analysis:
        logger.info(
            "vCon %s already has a %s analysis",
            vCon.uuid,
            opts["analysis_type"],
        )
        return vcon_uuid

    client = get_openai_client(opts)

    # Prepare vCon data for analysis (removing body properties if specified)
    vcon_data = prepare_vcon_for_analysis(vCon, opts["remove_body_properties"])

    logger.info(
        "Analyzing entire vCon with options: %s",
        safe_opts(opts),
    )

    start = time.time()
    try:
        analysis_result = generate_analysis(
            vcon_data=vcon_data,
            prompt=opts["prompt"],
            system_prompt=opts["system_prompt"],
            model=opts["model"],
            client=client,
            reasoning_effort=opts.get("reasoning_effort"),
            temperature=temperature,
        )

        # Validate JSON response
        if not is_valid_json(analysis_result):
            logger.error(
                "Invalid JSON response from OpenAI for vCon %s",
                vcon_uuid,
            )
            increment_counter(
                "conserver.link.openai.invalid_json",
                attributes={"analysis_type": opts['analysis_type'], "link.name": link_name},
            )
            raise ValueError("Invalid JSON response from OpenAI")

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
    vendor_schema["system_prompt"] = opts["system_prompt"]

    # Add analysis to vCon with no dialog index (applies to entire vCon)
    vCon.add_analysis(
        type=opts["analysis_type"],
        vendor="openai",
        body=json.loads(analysis_result),  # Pass the raw JSON string instead of parsing it
        dialog=0,  # Use dialog=0 to indicate it applies to the first/main dialog
        extra={
            "vendor_schema": vendor_schema,
        },
    )

    vcon_redis.store_vcon(vCon)
    logger.info(f"Finished analyze - {module_name}:{link_name} plugin for: {vcon_uuid}")

    return vcon_uuid
