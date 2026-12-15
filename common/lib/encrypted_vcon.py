"""Encrypted vCons (draft-ietf-vcon-vcon-core-05 sections 6.3 and 6.4).

The encrypted form is a General JWE JSON Serialization (RFC 7516 section
7.2.1). Section 6.4: a body with both ``ciphertext`` and ``recipients`` is the
encrypted form. Section 6.3.1: ``unprotected.uuid`` identifies the vCon
without the key.

The server cannot decrypt it and must not modify any member: the JWE
authentication tag covers ``protected``, ``aad`` and ``ciphertext``, so a
rewrite breaks decryption. Every reader and writer of a stored vCon asks
:func:`is_encrypted_vcon` before it validates, normalizes or indexes one.
"""

import base64
import binascii
import json
import re
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

# RFC 7515 section 2: BASE64URL(...) values carry no padding.
_BASE64URL_RE = re.compile(r"^[A-Za-z0-9_-]+\Z")

# The hyphenated 8-4-4-4-12 form, or the same 32 hex digits without hyphens.
_UUID_RE = re.compile(r"^(?:[0-9A-Fa-f]{32}|[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12})\Z")

# Top-level members that hold a BASE64URL string (core-05 section 6.3).
_REQUIRED_STRING_MEMBERS = ("ciphertext", "iv", "tag")
_OPTIONAL_STRING_MEMBERS = ("protected", "aad")

Loc = Tuple[Any, ...]
Error = Tuple[Loc, str]


class EncryptedVconError(ValueError):
    """A body is not an acceptable encrypted vCon. ``errors`` holds ``(loc, message)`` pairs."""

    def __init__(self, errors: List[Error]) -> None:
        super().__init__("; ".join(message for _, message in errors))
        self.errors = errors


def is_encrypted_vcon(vcon_dict: Any) -> bool:
    """True when ``vcon_dict`` is the encrypted form (core-05 section 6.4)."""
    return isinstance(vcon_dict, dict) and "ciphertext" in vcon_dict and "recipients" in vcon_dict


def encrypted_vcon_uuid(vcon_dict: dict) -> str:
    """The storage key form of ``unprotected.uuid`` (core-05 section 6.3.1).

    ``unprotected.uuid`` is accepted with or without hyphens and in either
    case. The Redis and storage key is always the lower-case 8-4-4-4-12 form,
    the same form an unsigned vCon is keyed by, so one vCon sent under two
    spellings is one stored vCon. The member itself is never rewritten.
    """
    return str(UUID(vcon_dict["unprotected"]["uuid"]))


def _base64url_error(value: Any) -> str:
    if not isinstance(value, str):
        return f"must be a BASE64URL string, got {type(value).__name__}"
    if not _BASE64URL_RE.match(value):
        return "must be a non-empty unpadded BASE64URL string (RFC 7515 section 2)"
    return ""


def _protected_header(vcon_dict: dict, errors: List[Error]) -> Dict[str, Any]:
    """The decoded JWE Protected Header, or ``{}`` when absent or already reported as malformed."""
    protected = vcon_dict.get("protected")
    if not isinstance(protected, str) or not _BASE64URL_RE.match(protected):
        return {}
    try:
        header = json.loads(base64.urlsafe_b64decode(protected + "=" * (-len(protected) % 4)))
    except (binascii.Error, ValueError):
        header = None
    if not isinstance(header, dict):
        errors.append((("protected",), "protected must be the BASE64URL encoding of a JSON object"))
        return {}
    return header


def _header_parameter_errors(
    protected: Dict[str, Any], unprotected: Dict[str, Any], recipients: List[Any]
) -> List[Error]:
    """``alg`` and ``enc`` placement (core-05 section 6.3).

    ``enc`` is the same for all recipients and is in the JWE Protected Header
    or in ``unprotected``, never in a recipient ``header``. ``alg`` is in one
    of those two or in the ``header`` of every recipient. Neither is in more
    than one location.
    """
    errors: List[Error] = []
    headers = [r.get("header") if isinstance(r, dict) else None for r in recipients]
    headers = [h if isinstance(h, dict) else {} for h in headers]

    shared = (("protected", protected), ("unprotected", unprotected))
    for parameter in ("enc", "alg"):
        found = [name for name, header in shared if parameter in header]
        in_recipients = [i for i, header in enumerate(headers) if parameter in header]

        for name, header in shared:
            if parameter in header and not (isinstance(header[parameter], str) and header[parameter]):
                errors.append(((name, parameter), f"{parameter} in {name} must be a non-empty string"))
        for i in in_recipients:
            if not (isinstance(headers[i][parameter], str) and headers[i][parameter]):
                errors.append(
                    (
                        ("recipients", i, "header", parameter),
                        f"{parameter} in a recipient header must be a non-empty string",
                    )
                )

        if len(found) > 1:
            errors.append(
                (
                    (parameter,),
                    f"{parameter} must not be in both the protected header and unprotected "
                    "(core-05 section 6.3, RFC 7516 section 7.2.1)",
                )
            )
        if parameter == "enc":
            if in_recipients:
                errors.append(
                    (
                        ("recipients", in_recipients[0], "header", "enc"),
                        "enc must not be in a recipient header: it is the same for all recipients and goes "
                        "in the protected header or in unprotected (core-05 section 6.3)",
                    )
                )
            elif not found:
                errors.append(
                    (
                        ("enc",),
                        "enc is required in the protected header or in unprotected (core-05 section 6.3)",
                    )
                )
        elif found and in_recipients:
            errors.append(
                (
                    ("recipients", in_recipients[0], "header", "alg"),
                    f"alg must not be in both {found[0]} and a recipient header "
                    "(core-05 section 6.3, RFC 7516 section 7.2.1)",
                )
            )
        elif not found and len(in_recipients) < len(headers):
            missing = next(i for i in range(len(headers)) if i not in in_recipients)
            errors.append(
                (
                    ("recipients", missing, "header", "alg") if in_recipients else ("alg",),
                    "alg is required in the protected header, in unprotected or in the header of "
                    "every recipient (core-05 section 6.3)",
                )
            )
    return errors


def encrypted_vcon_errors(vcon_dict: Any) -> List[Error]:
    """Shape errors of an encrypted vCon as ``(loc, message)`` pairs.

    Checks the JWE structure of core-05 section 6.3, never the cryptography:

    - ``ciphertext``, ``iv`` and ``tag`` are BASE64URL strings; ``protected``
      and ``aad`` are optional and BASE64URL strings when present.
    - ``recipients`` is a non-empty array of objects. ``encrypted_key`` is
      optional (section 6.3.2: present when the JWE Encrypted Key is not
      empty, so it is absent with direct key agreement) and a BASE64URL
      string when present; the empty string some JOSE libraries write for an
      empty key is accepted too. ``header`` is optional and an object when
      present.
    - ``enc`` is in the protected header or in ``unprotected``. ``alg`` is in
      one of those or in the ``header`` of every recipient. Neither is in
      more than one location.
    - ``unprotected.uuid`` is a UUID, with or without hyphens. The draft says
      SHOULD; this server requires it because it has nothing else to key the
      vCon by.

    Members the server does not know are allowed and kept. An empty list means
    the shape is valid.
    """
    if not isinstance(vcon_dict, dict):
        return [((), "an encrypted vCon is a JSON object (core-05 section 6.3)")]
    if not is_encrypted_vcon(vcon_dict):
        if "payload" in vcon_dict and "signatures" in vcon_dict:
            form = "This body has payload and signatures, so it is a signed vCon, which this route does not take."
        else:
            form = "An unsigned vCon goes to the route without /encrypted."
        missing = " and ".join(m for m in ("ciphertext", "recipients") if m not in vcon_dict)
        return [
            (
                (),
                f"not an encrypted vCon: {missing} missing. An encrypted vCon has both ciphertext and "
                f"recipients (core-05 section 6.4). {form}",
            )
        ]

    errors: List[Error] = []

    for member in _REQUIRED_STRING_MEMBERS:
        if member not in vcon_dict:
            errors.append(((member,), f"{member} is required (core-05 section 6.3)"))
        elif problem := _base64url_error(vcon_dict[member]):
            errors.append(((member,), f"{member} {problem}"))
    for member in _OPTIONAL_STRING_MEMBERS:
        if member in vcon_dict and (problem := _base64url_error(vcon_dict[member])):
            errors.append(((member,), f"{member} {problem}"))

    recipients = vcon_dict["recipients"]
    if not isinstance(recipients, list) or not recipients:
        errors.append((("recipients",), "recipients must be a non-empty array"))
        recipients = []
    for i, recipient in enumerate(recipients):
        if not isinstance(recipient, dict):
            errors.append((("recipients", i), "each recipients entry must be an object"))
            continue
        # RFC 7516 leaves the member out when the JWE Encrypted Key is empty. Some JOSE
        # libraries write "" instead; that is kept as sent rather than refused.
        encrypted_key = recipient.get("encrypted_key", "")
        if encrypted_key != "" and (problem := _base64url_error(encrypted_key)):
            errors.append(
                (
                    ("recipients", i, "encrypted_key"),
                    f"encrypted_key {problem}; leave it out when the JWE Encrypted Key is empty (core-05 section 6.3.2)",
                )
            )
        if "header" in recipient and not isinstance(recipient["header"], dict):
            errors.append((("recipients", i, "header"), "header must be an object"))

    unprotected: Optional[Any] = vcon_dict.get("unprotected")
    if not isinstance(unprotected, dict):
        why = "must be an object" if "unprotected" in vcon_dict else "is required"
        errors.append(
            (
                ("unprotected",),
                f"unprotected {why}: this server keys an encrypted vCon by unprotected.uuid and cannot "
                "decrypt it to find another identifier",
            )
        )
        unprotected = {}
    else:
        uuid = unprotected.get("uuid")
        if not isinstance(uuid, str):
            why = "must be a string" if "uuid" in unprotected else "is required"
            errors.append(
                (
                    ("unprotected", "uuid"),
                    f"unprotected.uuid {why}: core-05 section 6.3.1 says SHOULD, but this server keys an "
                    "encrypted vCon by it and cannot decrypt the vCon to find another identifier",
                )
            )
        elif not _UUID_RE.match(uuid):
            errors.append(
                (
                    ("unprotected", "uuid"),
                    "unprotected.uuid must be a UUID: 32 hexadecimal digits, with or without the " "8-4-4-4-12 hyphens",
                )
            )

    errors.extend(_header_parameter_errors(_protected_header(vcon_dict, errors), unprotected, recipients))
    return errors


def _unique_members(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    members: Dict[str, Any] = {}
    for name, value in pairs:
        if name in members:
            raise ValueError(f"member {name!r} appears more than once in one object")
        members[name] = value
    return members


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} is not a JSON value")


def load_encrypted_vcon(raw: bytes) -> Tuple[str, str, dict]:
    """Parse and shape-check a request body as an encrypted vCon.

    The server stores the text it was sent, so the text has to mean the same
    to every JSON parser that reads it later: it must be UTF-8, must not
    repeat a member name within an object, and must not use ``NaN`` or
    ``Infinity``.

    Returns:
        ``(storage_uuid, text, parsed)``: the storage key form of
        ``unprotected.uuid`` (see :func:`encrypted_vcon_uuid`), the body
        decoded as UTF-8 and otherwise unchanged, and the parsed object.

    Raises:
        EncryptedVconError: with every reason the body was refused.
    """
    try:
        text = raw.decode("utf-8")
        parsed = json.loads(text, object_pairs_hook=_unique_members, parse_constant=_no_constant)
    except ValueError as e:
        raise EncryptedVconError([((), f"the body is not valid JSON: {e}")]) from e
    errors = encrypted_vcon_errors(parsed)
    if errors:
        raise EncryptedVconError(errors)
    return encrypted_vcon_uuid(parsed), text, parsed
