import io
import os
import paramiko
import json
from typing import Optional

from lib.logging_utils import init_logger
from datetime import datetime
from lib.vcon_redis import VconRedis

logger = init_logger(__name__)


default_options = {
    "name": "sftp",
    "url": "sftp://localhost",
    "port": 22,
    "username": "username",
    "password": "password",
    "path": ".",
    "add_timestamp_to_filename": True,
    "filename": "vcon",
    "extension": "json",
}


def save(
    vcon_uuid,
    opts=default_options,
):
    logger.info("Saving vCon to sftp storage")
    transport = paramiko.Transport((opts["url"], opts["port"]))
    transport.connect(username=opts["username"], password=opts["password"])

    sftp = paramiko.SFTPClient.from_transport(transport)
    # Upload the vCon to the SFTP site
    try:
        vcon_redis = VconRedis()
        vcon = vcon_redis.get_vcon(vcon_uuid)
        filename = opts["filename"]
        if opts["add_timestamp_to_filename"]:
            filename += f"_{datetime.now().isoformat()}"
        filename += f".{opts['extension']}"
        sftp.putfo(io.BytesIO(vcon.dumps().encode("utf-8")), os.path.join(opts["path"], filename))
        logger.info(f"sftp storage plugin: uploaded vCon: {vcon_uuid} to {opts['url']}")
    except Exception as e:
        logger.error(
            f"sftp storage plugin: failed to upload vCon: {vcon_uuid}, error: {e} "
        )
        raise e
    finally:
        sftp.close()
        transport.close()

def get(vcon_uuid: str, opts=default_options) -> Optional[dict]:
    """Get a vCon from SFTP storage by UUID."""
    try:
        transport = paramiko.Transport((opts["url"], opts["port"]))
        transport.connect(username=opts["username"], password=opts["password"])
        sftp = paramiko.SFTPClient.from_transport(transport)

        try:
            # List files in the directory
            files = sftp.listdir(opts["path"])
            
            # Filter files matching our pattern
            base_name = opts["filename"]
            ext = opts["extension"]
            matching_files = [f for f in files if f.startswith(base_name) and f.endswith(f".{ext}")]
            
            # The file name doesn't contain the UUID, so look into the files,
            # most recent first
            for file_name in sorted(matching_files, reverse=True):
                content = io.BytesIO()
                sftp.getfo(os.path.join(opts["path"], file_name), content)
                try:
                    vcon = json.loads(content.getvalue())
                except ValueError:
                    logger.warning(f"sftp storage plugin: {file_name} is not a JSON file, skipping it")
                    continue
                if isinstance(vcon, dict) and vcon.get("uuid") == str(vcon_uuid):
                    return vcon

            return None

        finally:
            sftp.close()
            transport.close()
            
    except Exception as e:
        logger.error(f"sftp storage plugin: failed to get vCon: {vcon_uuid}, error: {e}")
        return None

