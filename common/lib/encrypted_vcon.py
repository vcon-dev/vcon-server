"""Encrypted vCons (draft-ietf-vcon-vcon-core-04 sections 5.3 and 5.4).

The encrypted form is a General JWE JSON Serialization (RFC 7516 section
7.2.1). Section 5.4: a body with both ``ciphertext`` and ``recipients`` is the
encrypted form. Section 5.3.1: ``unprotected.uuid`` identifies the vCon
without the key.

The server cannot decrypt it and must not modify any member: the JWE
authentication tag covers ``protected`` and ``ciphertext``, so a rewrite
breaks decryption. Every reader and writer of a stored vCon asks
:func:`is_encrypted_vcon` before it validates, normalizes or indexes one.
"""

import re
from typing import Any, List, Tuple
from uuid import UUID

# RFC 7516 section 2: BASE64URL(...) values, no padding.
_BASE64URL_RE = re.compile(r"^[A-Za-z0-9_-]+\Z")

# Top-level members that, when present, hold a BASE64URL string.
_REQUIRED_STRING_MEMBERS = ("ciphertext", "iv", "tag")
_OPTIONAL_STRING_MEMBERS = ("protected", "aad")

Loc = Tuple[Any, ...]


def is_encrypted_vcon(vcon_dict: Any) -> bool:
    """True when ``vcon_dict`` is the encrypted form (core-04 section 5.4)."""
    return isinstance(vcon_dict, dict) and "ciphertext" in vcon_dict and "recipients" in vcon_dict


def encrypted_vcon_uuid(vcon_dict: dict) -> str:
    """The canonical form of ``unprotected.uuid`` (core-04 section 5.3.1).

    The canonical form is the Redis/storage key, as for an unsigned vCon; the
    member itself is never rewritten.
    """
    return str(UUID(vcon_dict["unprotected"]["uuid"]))


def _base64url_error(value: Any) -> str:
    if not isinstance(value, str):
        return f"must be a BASE64URL string, got {type(value).__name__}"
    if not _BASE64URL_RE.match(value):
        return "must be a non-empty unpadded BASE64URL string (RFC 7516)"
    return ""


def encrypted_vcon_errors(vcon_dict: dict) -> List[Tuple[Loc, str]]:
    """Shape errors of an encrypted vCon as ``(loc, message)`` pairs.

    Checks only the JWE structure the server relies on: string members where
    RFC 7516 puts BASE64URL strings, a non-empty ``recipients`` array whose
    entries carry an ``encrypted_key`` string, and an ``unprotected.uuid`` in
    the hyphenated UUID form. Members the server does not know are allowed and
    kept. An empty list means the shape is valid.
    """
    errors: List[Tuple[Loc, str]] = []

    for member in _REQUIRED_STRING_MEMBERS:
        if member not in vcon_dict:
            errors.append(((member,), f"{member} is required"))
        elif problem := _base64url_error(vcon_dict[member]):
            errors.append(((member,), f"{member} {problem}"))
    for member in _OPTIONAL_STRING_MEMBERS:
        if member in vcon_dict and (problem := _base64url_error(vcon_dict[member])):
            errors.append(((member,), f"{member} {problem}"))

    recipients = vcon_dict.get("recipients")
    if not isinstance(recipients, list) or not recipients:
        errors.append((("recipients",), "recipients must be a non-empty array"))
    else:
        for i, recipient in enumerate(recipients):
            if not isinstance(recipient, dict):
                errors.append((("recipients", i), "each recipients entry must be an object"))
                continue
            if "encrypted_key" not in recipient:
                errors.append((("recipients", i, "encrypted_key"), "encrypted_key is required"))
            elif problem := _base64url_error(recipient["encrypted_key"]):
                errors.append((("recipients", i, "encrypted_key"), f"encrypted_key {problem}"))
            if "header" in recipient and not isinstance(recipient["header"], dict):
                errors.append((("recipients", i, "header"), "header must be an object"))

    unprotected = vcon_dict.get("unprotected")
    if not isinstance(unprotected, dict):
        errors.append((("unprotected",), "unprotected must be an object holding uuid"))
    else:
        uuid = unprotected.get("uuid")
        if not isinstance(uuid, str):
            errors.append((("unprotected", "uuid"), "unprotected.uuid must be a UUID string"))
        else:
            try:
                canonical = str(UUID(uuid))
            except ValueError:
                canonical = None
            if canonical != uuid.lower():
                errors.append((
                    ("unprotected", "uuid"),
                    "unprotected.uuid must be a UUID in the 8-4-4-4-12 hyphenated form",
                ))

    return errors
