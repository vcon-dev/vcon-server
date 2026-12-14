from lib.logging_utils import init_logger
from lib.vcon_redis import VconRedis
from lib.metrics import increment_counter
from lib.queue import VconQueue
from vcon import Vcon

logger = init_logger(__name__)

default_options = {
    # Dictionary mapping tags to target Redis lists. A key without a colon
    # matches the tag name; a key with a colon matches name and value.
    # e.g., {"important": "important_vcons", "escalate:yes": "escalated_vcons"}
    "tag_routes": {},
    # Whether to continue normal processing after routing
    "forward_original": True,
}


def run(vcon_uuid, link_name, opts=default_options):
    """Tag Router link that routes vCons to different Redis lists based on tags in attachments.

    Args:
        vcon_uuid: UUID of the vCon to process
        link_name: Name of this link instance
        opts: Link options containing:
            tag_routes: Dictionary mapping a tag name ("escalate") or a full
                "name:value" tag ("escalate:yes") to a target Redis list
            forward_original: Whether to continue normal processing after routing

    Returns:
        vcon_uuid if the vCon should continue normal processing, None otherwise
    """
    logger.debug(f"Starting {__name__}::run")

    # Merge options
    merged_opts = default_options.copy()
    merged_opts.update(opts)
    opts = merged_opts

    # Get the vCon
    vcon_redis = VconRedis()
    vcon = vcon_redis.get_vcon(vcon_uuid)
    if not vcon:
        logger.error(f"Could not find vCon {vcon_uuid}")
        return None

    # Check if there are any tag routes configured
    if not opts.get("tag_routes"):
        logger.warning(f"No tag routes configured for {link_name}, skipping")
        return vcon_uuid

    # Collect (name, value) pairs from every tags attachment on the vCon.
    tags = []
    for attachment in vcon.attachments:
        # Handle only plural "tags" format. Spec 0.4.0 renamed the
        # identifier from ``type`` to ``purpose`` — match either so old
        # and new writers both resolve.
        purpose = attachment.get('purpose') or attachment.get('type')
        if purpose != "tags" or 'body' not in attachment:
            continue
        # Decode through Vcon helper so a body stringified by the spec
        # normalizer (encoding=json) still presents as a list/dict here.
        body = Vcon.decoded_body(attachment)
        if isinstance(body, list):
            # Each entry is a "name:value" string. Split on the first colon
            # only, so a value may itself contain colons.
            for tag_str in body:
                if isinstance(tag_str, str) and ":" in tag_str:
                    tag_name, tag_value = tag_str.split(":", 1)
                    if tag_name:
                        tags.append((tag_name, tag_value))
        elif isinstance(body, dict):
            # Dict-shaped tags attachment — keys are the tag names. Values
            # are rendered the way Vcon.add_tag flattens a dict body.
            for tag_name, tag_value in body.items():
                if tag_name:
                    tags.append((tag_name, str(tag_value)))

    if not tags:
        logger.debug(f"No tags found in vCon {vcon_uuid}")
        return vcon_uuid if opts.get("forward_original") else None

    attrs = {"link.name": link_name}
    tag_routes = opts["tag_routes"]

    # A route key without a colon matches on the tag name, so "escalate"
    # catches every escalate tag. A key with a colon matches the full tag,
    # so "escalate:yes" catches only that value. Each target list gets the
    # vCon at most once, however many tags or keys point at it.
    queue = VconQueue()
    enqueued = []
    for tag_name, tag_value in tags:
        full_tag = f"{tag_name}:{tag_value}"
        for route_key in (tag_name, full_tag):
            if route_key not in tag_routes:
                continue
            target_list = tag_routes[route_key]
            if target_list in enqueued:
                logger.debug(f"vCon {vcon_uuid} already routed to list '{target_list}', skipping tag '{full_tag}'")
                continue
            logger.info(f"Routing vCon {vcon_uuid} to list '{target_list}' based on tag '{full_tag}'")
            # Push the vCon UUID to the target Redis list
            queue.enqueue(target_list, vcon_uuid)
            increment_counter(
                "conserver.link.tag_router.routes_matched",
                attributes={**attrs, "route": target_list},
            )
            enqueued.append(target_list)
    if enqueued:
        increment_counter("conserver.link.tag_router.routed_count", attributes=attrs)
        logger.info(f"Successfully routed vCon {vcon_uuid} based on tags")
    else:
        logger.info(f"No applicable routes found for vCon {vcon_uuid}")

    # Return based on forward_original setting
    return vcon_uuid if opts.get("forward_original") else None
