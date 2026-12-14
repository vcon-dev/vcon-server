"""Links read 0.5.0 content without crashing.

A core-05 vCon can hold a placeholder Dialog (``{}``, no ``type``) and an
analysis scoped by ``sessions`` with no ``dialog``. The per-dialog lookups in
these links used ``a["dialog"]`` and ``dialog["type"]``, which raised KeyError.
"""

import importlib
from unittest.mock import patch

import pytest

from lib.server_vcon import Vcon

SESSION_SUMMARY = {"type": "summary", "sessions": 0, "vendor": "x", "encoding": "none", "body": "s"}
DIALOG_SUMMARY = {"type": "summary", "dialog": 1, "vendor": "x", "encoding": "none", "body": "d"}


def _vcon():
    return Vcon(
        {
            "vcon": "0.5.0",
            "uuid": "01928e10-193e-8231-b9a2-279e0d16bc47",
            "created_at": "2026-11-20T10:00:00+00:00",
            "parties": [{"name": "Ann"}],
            "sessions": [{"parties": [0], "dialog": [1]}],
            "dialog": [{}, {"type": "text", "parties": [0], "encoding": "none", "body": "hi"}],
            "analysis": [SESSION_SUMMARY, DIALOG_SUMMARY],
            "attachments": [],
        }
    )


@pytest.mark.parametrize("module", ["analyze", "analyze_and_label", "check_and_tag", "detect_engagement"])
def test_get_analysis_for_type_skips_session_scoped_analysis(module):
    link = importlib.import_module(f"links.{module}")
    v = _vcon()
    assert link.get_analysis_for_type(v, 1, "summary") == DIALOG_SUMMARY
    assert link.get_analysis_for_type(v, 0, "summary") is None


def test_post_analysis_to_slack_get_summary_skips_session_scoped_analysis():
    link = importlib.import_module("links.post_analysis_to_slack")
    assert link.get_summary(_vcon(), 1) == DIALOG_SUMMARY


@pytest.mark.parametrize(
    "module, getter",
    [
        ("deepgram_link", "get_transcription"),
        ("openai_transcribe", "get_transcription"),
        ("groq_whisper", "get_transcription"),
        ("hugging_face_whisper", "get_transcription"),
    ],
)
def test_transcription_lookup_skips_session_scoped_analysis(module, getter):
    link = importlib.import_module(f"links.{module}")
    v = _vcon()
    v.vcon_dict["analysis"].insert(0, {"type": "transcript", "sessions": 0, "vendor": "x", "body": "t"})
    assert getattr(link, getter)(v, 1) is None


def test_deepgram_skips_a_placeholder_dialog():
    link = importlib.import_module("links.deepgram_link")
    v = _vcon()
    with patch.object(link, "VconRedis") as redis_cls, patch.object(link, "transcribe_dg") as transcribe:
        redis_cls.return_value.get_vcon.return_value = v
        link.run(v.uuid, "deepgram", {**link.default_options, "DEEPGRAM_KEY": "k"})
    transcribe.assert_not_called()  # neither the {} Dialog nor the text Dialog is a recording
