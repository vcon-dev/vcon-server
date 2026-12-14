from lib.logging_utils import init_logger
from lib.queue import VconQueue

logger = init_logger(__name__)

AUDIT_META = {
    "third_party_service": "internal",
    "policy_url": None,
    "data_type": "vcon_metadata",
    "transformation": "Scheduled vCon for expiry from cache",
    "transformation_opts_key": "seconds",
    "safe_opts_keys": ["seconds"],
}

default_options = {"seconds": 60 * 60 * 24}


def run(vcon_uuid, link_name, opts=default_options):
    logger.debug("Starting expire_vcon::run")
    opts = {**default_options, **opts}
    VconQueue().set_vcon_ttl(vcon_uuid, opts["seconds"])
    logger.info(f"expire_vcon plugin: set expire for {vcon_uuid}")
    return vcon_uuid
