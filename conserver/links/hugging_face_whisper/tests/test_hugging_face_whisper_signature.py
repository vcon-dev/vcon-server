"""A dialog that carries a ``signature`` is only returned once the signature
verifies, whatever ``alg`` says (or fails to say)."""

import base64
import hashlib
from unittest.mock import MagicMock, patch

import pytest

from links.hugging_face_whisper import get_file_content

CONTENT = b"signed audio bytes"
SIGNATURE = base64.urlsafe_b64encode(hashlib.sha512(CONTENT).digest()).decode("utf-8")


@pytest.fixture
def download():
    response = MagicMock(status_code=200, content=CONTENT)
    with patch("links.hugging_face_whisper.requests.get", return_value=response):
        yield


def test_valid_sha512_signature_is_accepted(download):
    dialog = {"url": "https://example.com/a.flac", "alg": "SHA-512", "signature": SIGNATURE}
    assert get_file_content(dialog) == CONTENT


def test_wrong_signature_is_refused(download):
    dialog = {"url": "https://example.com/a.flac", "alg": "SHA-512", "signature": "AAAA"}
    with pytest.raises(Exception, match="signature verification failed"):
        get_file_content(dialog)


@pytest.mark.parametrize(
    "alg",
    [pytest.param(None, id="null-alg"), pytest.param("MD5", id="unsupported-alg"), pytest.param("__absent__", id="no-alg")],
)
def test_signed_dialog_without_usable_alg_is_refused_not_returned_unverified(download, alg):
    dialog = {"url": "https://example.com/a.flac", "signature": SIGNATURE}
    if alg != "__absent__":
        dialog["alg"] = alg
    with pytest.raises(Exception, match="Unsupported hash algorithm"):
        get_file_content(dialog)


def test_unsigned_dialog_is_returned_as_before(download):
    assert get_file_content({"url": "https://example.com/a.flac"}) == CONTENT
