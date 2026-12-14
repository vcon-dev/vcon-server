"""The server's ``Vcon`` class, built on vcon-lib.

``import vcon`` is vcon-lib, the ``vcon`` package on PyPI. Server code builds
its vCons with :class:`Vcon` from this module, a subclass of vcon-lib's
``Vcon`` class (``vcon.vcon.Vcon``).

Importing this module also points the name ``vcon.Vcon`` at :class:`Vcon`.
Before the switch, ``common/vcon.py`` shadowed vcon-lib, so code that wrote
``from vcon import Vcon`` got the server's class: links installed from other
packages, and the links a downstream image adds. They still get it, and
neither migrate an older vCon on load nor break on the server's call shapes.
vcon-lib's own modules never use that name, so the library is unaffected.

vcon-lib's code runs on 0.5.0 (core-05) vCons. A vCon older than that (0.4.0,
0.0.1, or no ``vcon`` at all) is handled exactly as the server's own class
handled it before the switch:

- It is held as given when loaded. vcon-lib would migrate a 0.4.0 vCon to
  0.5.0, and on other versions fill in ``created_at`` and ``attachments`` and
  reorder keys, which changes ``Vcon.hash``. Only the ``migrate_core_05`` link
  migrates.
- ``add_tag``, ``add_analysis`` and ``add_attachment`` write the entries the
  server always wrote, and ``decoded_body`` reads bodies by the server's rule.
- ``build_new`` makes a new vCon in that same older shape, which the write path
  stores as 0.4.0, so new vCons stay with the customer's stored ones until the
  ``migrate_core_05`` link converts them.
- ``common/tests/test_legacy_vcons_unchanged.py`` checks the output, byte for
  byte, against what the previous class produced.

The server's call shapes also keep working on every version:
``add_analysis(extra=...)``, ``add_attachment(type=...)``, and ``add_party``
and ``add_dialog`` with plain dicts.

Drop an override once every stored vCon is 0.5.0, or once vcon-lib takes the
behaviour over.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import warnings
from datetime import datetime, timezone
from importlib.metadata import version as _dist_version
from typing import Any, Dict, List, Optional, Set, Tuple, Union

import vcon as _vcon_lib
from pydash import get as _get
from vcon import Dialog, MigrationError, MigrationResult, migrate_0_4_0_to_0_5_0
from vcon.vcon import Vcon as _LibVcon
from vcon.validation import extensions_in_use as _extensions_in_use
from vcon.validation import validate_vcon_dict

import settings
from lib.logging_utils import init_logger

__all__ = [
    "CORE_05_ONLY_KEYS",
    "SYNTAX_0_4_0",
    "SYNTAX_0_5_0",
    "MigrationError",
    "MigrationResult",
    "Vcon",
    "extensions_in_use",
    "is_core_05",
    "lib_version",
    "migrate_0_4_0_to_0_5_0",
    "validate",
]

_logger = init_logger(__name__)

# vcon-lib logs every construction and edit at INFO, which would add several
# lines per link run. ``common/logging.conf`` sets its ``vcon`` logger to
# WARNING; this covers a logging config that sets no level for it.
_lib_logger = logging.getLogger("vcon")
if _lib_logger.level == logging.NOTSET:
    _lib_logger.setLevel(logging.WARNING)

#: ``vcon`` syntax values. 0.4.0 is draft-ietf-vcon-vcon-core-04, 0.5.0 is core-05.
SYNTAX_0_4_0 = "0.4.0"
SYNTAX_0_5_0 = "0.5.0"

#: Top-level parameters that exist only in 0.5.0 (vcon-lib ``migration._V050_ONLY_KEYS``).
CORE_05_ONLY_KEYS = ("sessions", "events", "redacted_from", "amended_from", "redacted_strings")

_ENCODINGS = ("json", "none", "base64url")

#: Marks an argument the caller did not pass.
_UNSET = object()


def is_core_05(vcon_dict) -> bool:
    """True when ``vcon_dict`` is a core-05 (syntax 0.5.0) vCon.

    A declared ``vcon`` of ``0.5.0`` or ``0.4.0`` decides it. With no ``vcon``
    (optional in 0.5.0) or a legacy value such as ``0.0.1`` (an egress copy
    read back from storage), a 0.5.0-only top-level parameter marks it 0.5.0.
    """
    if not isinstance(vcon_dict, dict):
        return False
    version = vcon_dict.get("vcon")
    if version == SYNTAX_0_5_0:
        return True
    if version == SYNTAX_0_4_0:
        return False
    return any(key in vcon_dict for key in CORE_05_ONLY_KEYS)


def lib_version() -> str:
    """The installed vcon-lib version."""
    return _dist_version("vcon")


def extensions_in_use(vcon_dict: Dict[str, Any]) -> Set[str]:
    """Names of the extensions vcon-lib recognizes in ``vcon_dict``."""
    names, _unnamed = _extensions_in_use(vcon_dict)
    return set(names)


def validate(vcon_dict: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """Check ``vcon_dict`` against core-05 with vcon-lib. Returns ``(errors, warnings)``."""
    return validate_vcon_dict(vcon_dict, Dialog.MIME_TYPES)


def _check_body(body: Any, encoding: str) -> str:
    """Validate ``encoding`` against ``body`` the way the server always has.

    A dict or list body is the JSON value itself, so its encoding is ``json``
    (core-04 2.3.2, core-05). A string that claims ``json`` must parse, and a
    ``base64url`` string must decode. Returns the encoding to write.
    """
    if encoding not in _ENCODINGS:
        raise Exception("Invalid encoding")
    if isinstance(body, (dict, list)):
        return "json"
    if encoding == "json":
        try:
            json.loads(body)
        except Exception as e:
            raise Exception("Invalid JSON body: ", e)
    if encoding == "base64url":
        try:
            base64.urlsafe_b64decode(body)
        except Exception as e:
            raise Exception("Invalid base64url body: ", e)
    return encoding


class Vcon(_LibVcon):
    """vcon-lib's ``Vcon`` with the server's handling of vCons older than 0.5.0. See the module docstring."""

    def __init__(
        self,
        vcon_dict: Optional[Union[Dict[str, Any], str]] = None,
        property_handling: str = "default",
        migrate_legacy: bool = False,
        strict_migration: bool = False,
    ) -> None:
        if isinstance(vcon_dict, str):
            # Callers have passed a JSON string here in production. Coerce it
            # and log the caller so the call site can be fixed.
            _logger.error(
                "Vcon received a str (len=%d, head=%r); coercing via json.loads",
                len(vcon_dict),
                vcon_dict[:200],
                stack_info=True,
            )
            try:
                vcon_dict = json.loads(vcon_dict)
            except json.JSONDecodeError:
                vcon_dict = {}
        if vcon_dict is None:
            vcon_dict = {}
        if isinstance(vcon_dict, dict) and not migrate_legacy and not is_core_05(vcon_dict):
            # Older than 0.5.0: hold a copy exactly as given, as the server
            # always has. vcon-lib's loading would add created_at and
            # attachments and reorder keys on anything but 0.4.0.
            self.property_handling = property_handling
            self.migration_report = None
            self.vcon_dict = json.loads(json.dumps(vcon_dict))
            return
        if isinstance(vcon_dict, dict):
            # vcon-lib fills created_at and attachments on the dict it is
            # given before copying it. Hand it a copy so the caller's dict
            # stays as it was.
            vcon_dict = dict(vcon_dict)
        super().__init__(
            vcon_dict,
            property_handling=property_handling,
            migrate_legacy=migrate_legacy,
            strict_migration=strict_migration,
        )

    @classmethod
    def build_from_json(
        cls,
        json_string: str,
        property_handling: str = "default",
        migrate_legacy: bool = False,
        strict_migration: bool = False,
    ) -> "Vcon":
        return super().build_from_json(
            json_string,
            property_handling=property_handling,
            migrate_legacy=migrate_legacy,
            strict_migration=strict_migration,
        )

    @classmethod
    def build_new(cls, created_at: Optional[Union[str, datetime]] = None, property_handling: str = "default") -> "Vcon":
        """A new, empty vCon in the shape the server has always made.

        vcon-lib 1.0.6 makes a 0.5.0 vCon. This keeps the previous shape,
        ``vcon: "0.0.1"``, which the write path stores as 0.4.0, so a new vCon
        is not 0.5.0 before the customer's stored vCons are. ``created_at`` is
        now a valid timestamp; the previous class wrote the UTC offset twice.
        The uuid8's custom bits hash ``settings.VCON_UUID8_DOMAIN``.
        """
        if isinstance(created_at, datetime):
            created_at = created_at.isoformat()
        return cls(
            {
                "uuid": cls.uuid8_domain_name(settings.VCON_UUID8_DOMAIN),
                "vcon": "0.0.1",
                "created_at": created_at or datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "redacted": {},
                "group": [],
                "parties": [],
                "dialog": [],
                "attachments": [],
                "analysis": [],
            },
            property_handling=property_handling,
        )

    # -- version ---------------------------------------------------------

    @property
    def is_core_05(self) -> bool:
        """True when this vCon is core-05 (syntax 0.5.0). See :func:`is_core_05`."""
        return is_core_05(self.vcon_dict)

    @property
    def redacted(self):
        """``redacted`` on an older vCon; vcon-lib's ``redacted_from`` alias on 0.5.0."""
        if self.is_core_05:
            return super().redacted
        return self.vcon_dict.get("redacted")

    @property
    def amended(self):
        """``amended`` on an older vCon; vcon-lib's ``amended_from`` alias on 0.5.0."""
        if self.is_core_05:
            return super().amended
        return self.vcon_dict.get("amended")

    @property
    def appended(self):
        """The 0.4.0 ``appended`` parameter. Core-05 has no such parameter."""
        return self.vcon_dict.get("appended")

    @property
    def hash(self) -> str:
        """SHA-256 of the serialized vCon."""
        return hashlib.sha256(self.dumps().encode()).hexdigest()

    # -- bodies and lookups ----------------------------------------------

    @staticmethod
    def decoded_body(entry):
        """``body`` of an attachment or analysis entry as a Python value.

        A string body is parsed only when ``encoding`` is ``json``; any other
        body comes back as stored, and a ``json`` string that does not parse
        raises. This is the server's rule, which links rely on. vcon-lib 1.0.6
        also parses a string with no ``encoding`` and returns an unparseable
        one unchanged. Returns ``None`` if ``entry`` is falsy.
        """
        if not entry:
            return None
        body = entry.get("body")
        if entry.get("encoding") == "json" and isinstance(body, str):
            return json.loads(body)
        return body

    @staticmethod
    def with_decoded_body(entry):
        """Shallow copy of an attachment or analysis entry with ``body`` decoded.

        Returns ``None`` if ``entry`` is falsy. See :meth:`decoded_body`.
        """
        if not entry:
            return None
        return {**entry, "body": Vcon.decoded_body(entry)}

    def find_attachment_by_purpose(self, purpose):
        """First attachment whose ``purpose`` is ``purpose``.

        Also matches the pre-0.4.0 ``type`` key, which older producers and
        stored vCons still carry. vcon-lib matches ``purpose`` only.
        """
        return next(
            (
                a
                for a in self.vcon_dict.get("attachments") or []
                if a.get("purpose") == purpose or a.get("type") == purpose
            ),
            None,
        )

    def find_attachment_by_type(self, type):
        """Deprecated: use :meth:`find_attachment_by_purpose`."""
        warnings.warn(
            "Vcon.find_attachment_by_type is deprecated; use Vcon.find_attachment_by_purpose "
            "(spec 0.4.0 renamed the field).",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.find_attachment_by_purpose(type)

    def get_tag(self, tag_name):
        """Value of tag ``tag_name``, or ``None``.

        Splits on the first colon only, so a value that holds a colon (a time,
        a URL) comes back whole. vcon-lib 1.0.6 keeps only the text up to the
        second colon.
        """
        tags = self.decoded_body(self.find_attachment_by_purpose("tags"))
        if not isinstance(tags, list):
            return None
        tag = next((t for t in tags if isinstance(t, str) and t.startswith(f"{tag_name}:")), None)
        if not tag:
            return None
        return tag.split(":", 1)[1]

    def find_dialog(self, by: str, val: str) -> Optional[dict]:
        """First Dialog whose value at path ``by`` equals ``val``, as the stored dict.

        vcon-lib returns a ``Dialog`` object, which cannot be built from a
        0.4.0 Dialog or from one that lacks ``type``, ``start`` or ``parties``.
        """
        return next((d for d in self.dialog if d and _get(d, by) == val), None)

    # -- whole-vCon attachments --------------------------------------------

    def whole_vcon_scope(self) -> dict:
        """The scope for an attachment that describes the whole vCon, such as tags.

        - 0.5.0: every Session, as vcon-lib's ``add_tag`` does, adding an empty
          placeholder Session (core-05 4.2) when there is none.
        - Older vCons: ``dialog: 0``, the vCon-level scope in the vCon spec kit. A
          vCon with no Dialog gets no scope; the core-05 migration scopes it.
        """
        if self.is_core_05:
            had_sessions = bool(self.vcon_dict.get("sessions"))
            scope = self._resolve_attachment_scope(whole_vcon=True)
            if not had_sessions:
                _logger.warning(
                    "vCon %s has no Session; added an empty placeholder Session to scope a whole-vCon attachment",
                    self.vcon_dict.get("uuid"),
                )
            return scope
        if self.vcon_dict.get("dialog"):
            return {"dialog": 0}
        return {}

    def complete_whole_vcon_attachment(self, attachment: dict) -> dict:
        """Fill the required fields that a whole-vCon attachment lacks, in place.

        Adds ``start`` (the vCon's ``created_at``), ``party`` 0 when the vCon has
        a party, ``mediatype`` for a JSON body, and :meth:`whole_vcon_scope` when
        it has neither ``dialog`` nor ``session``. Values already set are kept.
        """
        if "start" not in attachment and self.vcon_dict.get("created_at"):
            attachment["start"] = self.vcon_dict["created_at"]
        if "party" not in attachment and self.vcon_dict.get("parties"):
            attachment["party"] = 0
        if "mediatype" not in attachment and attachment.get("encoding") == "json":
            attachment["mediatype"] = "application/json"
        if "dialog" not in attachment and "session" not in attachment:
            attachment.update(self.whole_vcon_scope())
        return attachment

    def add_tag(self, tag_name, tag_value, party: Optional[int] = None) -> None:
        """Add ``tag_name:tag_value`` to the ``tags`` attachment.

        On 0.5.0 vcon-lib writes the tag. Before that, an existing tags
        attachment is normalized: a dict body (one producer writes provenance
        there, CON-737) becomes ``name:value`` strings rather than being
        dropped, and a legacy ``type: "tags"`` entry is found. A new attachment
        on a vCon with no parties is written without ``party`` instead of with
        a party 0 that does not exist.

        On an older vCon this is the server's previous ``add_tag``: the body
        stays a JSON string, the shape existing readers expect, scoped to
        ``dialog: 0``.
        """
        if not self.is_core_05:
            self._add_tag_legacy(tag_name, tag_value)
            return
        tags_attachment = self.find_attachment_by_purpose("tags")
        if tags_attachment is not None:
            tags = self.decoded_body(tags_attachment)
            if isinstance(tags, dict):
                tags = [f"{k}:{v}" for k, v in tags.items()]
            elif tags is None:
                tags = []
            elif not isinstance(tags, list):
                tags = [tags]
            tags_attachment["body"] = tags
            tags_attachment["encoding"] = "json"
            if "purpose" not in tags_attachment:
                tags_attachment["purpose"] = tags_attachment.pop("type", "tags")
        elif not self.vcon_dict.get("parties"):
            tags_attachment = {"purpose": "tags", "body": [], "encoding": "json"}
            self.vcon_dict.setdefault("attachments", []).append(tags_attachment)
        super().add_tag(tag_name, tag_value, party=party)
        self.complete_whole_vcon_attachment(self.find_attachment_by_purpose("tags"))

    def _add_tag_legacy(self, tag_name, tag_value) -> None:
        """The server's ``add_tag`` for a vCon older than 0.5.0, unchanged."""
        tags_attachment = self.find_attachment_by_purpose("tags")
        if tags_attachment is None:
            tags_attachment = {"purpose": "tags"}
            self.vcon_dict.setdefault("attachments", []).append(tags_attachment)
        tags = self.decoded_body(tags_attachment) or []
        if isinstance(tags, dict):
            tags = [f"{k}:{v}" for k, v in tags.items()]
        elif not isinstance(tags, list):
            tags = [tags]
        tags.append(f"{tag_name}:{tag_value}")
        tags_attachment["body"] = json.dumps(tags)
        tags_attachment["encoding"] = "json"
        self.complete_whole_vcon_attachment(tags_attachment)

    # -- adders with the server's call shapes ---------------------------------

    def add_attachment(
        self,
        purpose: Optional[str] = None,
        body: Any = None,
        encoding: str = "none",
        mediatype: Optional[str] = None,
        filename: Optional[str] = None,
        url: Optional[str] = None,
        content_hash: Optional[str] = None,
        start: Optional[str] = None,
        party: Optional[int] = None,
        dialog: Optional[int] = None,
        session: Optional[Union[int, List[int]]] = None,
        *,
        type: Optional[str] = None,
    ):
        """Append an attachment. vcon-lib's signature, plus the server's ``type=`` keyword.

        A dict or list body is written with ``encoding: "json"``.

        - 0.5.0: vcon-lib writes it. With neither ``dialog`` nor ``session`` it
          is scoped to the only Session when there is exactly one. With more or
          fewer Sessions vcon-lib would raise; here it is written unscoped with
          a warning, so a link does not fail on it.
        - Older vCons: written as the server always has, with the legacy
          ``type`` key (the write path renames it to ``purpose``) and only the
          fields given.
        """
        purpose = purpose if purpose is not None else type
        if purpose is None:
            raise TypeError("add_attachment() needs purpose")
        encoding = _check_body(body, encoding)
        given = {
            "mediatype": mediatype,
            "filename": filename,
            "url": url,
            "content_hash": content_hash,
            "start": start,
            "party": party,
            "dialog": dialog,
            "session": session,
        }

        if self.is_core_05:
            sessions = self.vcon_dict.get("sessions") or []
            if dialog is not None or session is not None or len(sessions) == 1:
                return super().add_attachment(purpose, body=body, encoding=encoding, **given)
            _logger.warning(
                "Attachment %r on 0.5.0 vCon %s has no dialog or session and the vCon has %d Sessions; "
                "pass dialog= or session=",
                purpose,
                self.vcon_dict.get("uuid"),
                len(sessions),
            )
            attachment = {"purpose": purpose, "body": body, "encoding": encoding}
        else:
            attachment = {"type": purpose, "body": body, "encoding": encoding}
        attachment.update({k: v for k, v in given.items() if v is not None})
        self.vcon_dict.setdefault("attachments", []).append(attachment)
        return attachment

    def add_analysis(
        self,
        *,
        type: str,
        vendor: str,
        body: Union[Dict[str, Any], List[Any], str],
        dialog: Any = _UNSET,
        encoding: str = "none",
        extra: Optional[Dict[str, Any]] = None,
        **kwargs,
    ) -> None:
        """vcon-lib's ``add_analysis``, plus the server's ``extra`` dict.

        The keys in ``extra`` are written on the analysis entry, as before. A
        dict or list body is written with ``encoding: "json"``. On a vCon older
        than 0.5.0 the entry is the one the server always wrote, with
        ``dialog`` as passed.
        """
        encoding = _check_body(body, encoding)
        extra = {**(extra or {}), **kwargs}
        if not self.is_core_05:
            entry = {"type": type}
            if dialog is not _UNSET:
                entry["dialog"] = dialog
            entry.update({"vendor": vendor, "body": body, "encoding": encoding, **extra})
            self.vcon_dict.setdefault("analysis", []).append(entry)
            return
        super().add_analysis(
            type=type,
            vendor=vendor,
            body=body,
            dialog=None if dialog is _UNSET else dialog,
            encoding=encoding,
            **extra,
        )

    def add_party(self, party) -> None:
        """Append a party. Takes a vcon-lib ``Party`` or a plain dict."""
        if isinstance(party, dict):
            self.vcon_dict.setdefault("parties", []).append(party)
            return
        super().add_party(party)

    def add_dialog(self, dialog, session: Optional[int] = None) -> int:
        """Append a Dialog. Takes a vcon-lib ``Dialog`` or a plain dict. Returns its index."""
        if not isinstance(dialog, dict):
            return super().add_dialog(dialog, session=session)
        sessions = self.vcon_dict.get("sessions") or []
        if session is not None and not (isinstance(session, int) and 0 <= session < len(sessions)):
            raise ValueError(f"Invalid session index: {session}")
        self.vcon_dict.setdefault("dialog", []).append(dialog)
        index = len(self.vcon_dict["dialog"]) - 1
        if session is not None:
            sessions[session].setdefault("dialog", []).append(index)
        return index


# Code that writes ``from vcon import Vcon`` or ``vcon.Vcon(...)`` gets the
# server's class, as it did when common/vcon.py shadowed vcon-lib. See the
# module docstring. vcon-lib's own class stays at ``vcon.vcon.Vcon``.
_vcon_lib.Vcon = Vcon
