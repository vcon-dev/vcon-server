"""Migrate a vCon from syntax 0.4.0 (core-04) to 0.5.0 (draft-ietf-vcon-vcon-core-05).

The migration itself is vcon-lib's ``migrate_0_4_0_to_0_5_0`` (Appendix A.1 of
core-05). This link prepares the stored vCon for it, runs it, finishes the
attachments the server owns, and stores the result:

1. A vCon that is already 0.5.0 is not migrated again. The write path still
   brings its ``extensions`` up to date.
2. Anything else is first brought to canonical 0.4.0 the way every write is
   (legacy field names renamed, ``vcon`` set to ``0.4.0``), and the null
   fields the API model adds are dropped.
3. After the migration, the ``tags`` attachment the server writes gets the
   whole-vCon scope (every Session), ``party``, ``start`` and ``mediatype``,
   as vcon-lib's ``add_tag`` would write it. No other attachment is changed:
   a ``lawful_basis`` attachment keeps the scope its producer gave it.
4. ``extensions`` lists every extension in use (the migration's T14 plus the
   write path).

The stored result is validated against core-05. One INFO line gives the report
summary and the number of validation errors left; each fallback, unresolved
report entry and remaining validation error gets a WARNING. The link does not
keep the 0.4.0 original. A chain that needs a backup puts a storage step for
the 0.4.0 copy ahead of this link.
"""

import copy

import vcon
from lib import vcon_lib
from lib.logging_utils import init_logger
from lib.metrics import increment_counter
from lib.vcon_compat import drop_null_fields
from lib.vcon_redis import VconRedis

logger = init_logger(__name__)

AUDIT_META = {
    "third_party_service": "internal",
    "policy_url": None,
    "data_type": "vcon_metadata",
    "transformation": "Migrated the vCon from syntax 0.4.0 to 0.5.0 (core-05)",
    "safe_opts_keys": ["strict", "on_error"],
}

default_options = {
    # Raise instead of using a documented fallback when a field the draft
    # requires has no source in the 0.4.0 vCon. The error then follows on_error.
    "strict": False,
    # When the migration raises (encrypted input, strict failure, malformed
    # vCon): "continue" passes the vCon on unchanged, still 0.4.0; "halt"
    # stops the chain; "raise" sends the vCon to the dead letter queue.
    "on_error": "continue",
}

ON_ERROR_CHOICES = ("continue", "halt", "raise")


def _count(outcome):
    increment_counter("conserver.link.migrate_core_05.count", attributes={"outcome": outcome})


def _complete_tags(vcon_dict):
    """Give the server's tags attachment the core-05 fields. Returns the changed dict."""
    v = vcon.Vcon(vcon_dict)
    tags = v.find_attachment_by_purpose("tags")
    if tags is None:
        return vcon_dict
    body = vcon.Vcon.decoded_body(tags)
    if isinstance(body, (list, dict)):
        # core-05: a JSON body is the value itself, under encoding "json". A
        # legacy list under encoding "none" is fixed here too, so mediatype
        # below is set for it.
        tags["body"] = body
        tags["encoding"] = "json"
    v.complete_whole_vcon_attachment(tags)
    return v.vcon_dict


def _log_report(vcon_uuid, report, errors):
    """Log the migration report and the validation errors left after this link's own fixes.

    The report's ``post`` entries are the migration's validation of its own
    output, before the tags attachment is completed, so they are replaced by
    ``errors`` from a validation of the stored result.
    """
    logger.info(
        "migrate_core_05: vCon %s migrated to 0.5.0 (%s; %d validation error(s) after completion)",
        vcon_uuid,
        report.summary(),
        len(errors),
    )
    for entry in report.fallbacks + [e for e in report.unresolved if e.step != "post"]:
        logger.warning("migrate_core_05: vCon %s %s %s: %s", vcon_uuid, entry.kind, entry.step, entry.message)
    for error in errors:
        logger.warning("migrate_core_05: vCon %s does not validate: %s", vcon_uuid, error)
    if report.removed_dialogs:
        logger.info(
            "migrate_core_05: vCon %s replaced Dialog(s) %s with empty placeholders",
            vcon_uuid,
            sorted(report.removed_dialogs),
        )
    if report.resign_required:
        logger.warning("migrate_core_05: vCon %s was signed; the migrated copy is unsigned", vcon_uuid)


def run(vcon_uuid, link_name, opts=default_options):
    opts = {**default_options, **(opts or {})}
    on_error = opts.get("on_error", "continue")
    if on_error not in ON_ERROR_CHOICES:
        raise ValueError(f"migrate_core_05: on_error must be one of {ON_ERROR_CHOICES}, got {on_error!r}")

    vcon_redis = VconRedis()
    vcon_dict = vcon_redis.get_vcon_dict(vcon_uuid)
    if vcon_dict is None:
        logger.warning("migrate_core_05: vCon %s not found, halting chain", vcon_uuid)
        return None

    if vcon.is_core_05(vcon_dict):
        logger.debug("migrate_core_05: vCon %s is already 0.5.0", vcon_uuid)
        vcon_redis.store_vcon_dict(vcon_dict)  # refreshes extensions
        _count("already_0_5_0")
        return vcon_uuid

    source = drop_null_fields(VconRedis._enforce_spec_on_write(copy.deepcopy(vcon_dict)))
    try:
        result = vcon_lib.migrate_0_4_0_to_0_5_0(source, strict=bool(opts.get("strict")))
    except vcon_lib.VconLibUnavailable:
        raise  # a broken install, not a bad vCon: fail loudly whatever on_error says
    except Exception as e:
        _count("error")
        expected = isinstance(e, vcon_lib.migration_error())
        logger.error("migrate_core_05: vCon %s was not migrated: %s", vcon_uuid, e, exc_info=not expected)
        if on_error == "raise":
            raise
        if on_error == "halt":
            return None
        return vcon_uuid

    migrated = _complete_tags(result.vcon)
    vcon_redis.store_vcon_dict(migrated)  # also brings extensions up to date
    errors, _warnings = vcon_lib.validate(migrated)
    _log_report(vcon_uuid, result.report, errors)
    _count("migrated")
    return vcon_uuid
