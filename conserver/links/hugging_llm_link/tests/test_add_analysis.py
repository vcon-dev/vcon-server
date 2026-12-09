"""_add_analysis_to_vcon names the dialogs its transcripts came from.

Vcon.add_analysis takes ``dialog`` as a required keyword; the link omitted it,
so every successful LLM call raised TypeError before the result was stored.
draft-ietf-vcon-vcon-core-04 section 4.5.2: dialog is "optional only if the
analysis was not derived from any of the dialog"; this analysis is derived
from the transcripts of the dialogs it names.
"""
import pytest

from links.hugging_llm_link import LLMConfig, VConLLMProcessor
from vcon import Vcon


def _processor():
    processor = object.__new__(VConLLMProcessor)  # no LLM client, no Redis
    processor.config = LLMConfig()
    return processor


def _vcon_with_transcripts(transcripts):
    """``transcripts`` maps a dialog index to that dialog's transcript text."""
    vcon = Vcon({"uuid": "u", "created_at": "2026-10-11T00:00:00Z",
                 "parties": [{"name": "a"}], "dialog": [{"type": "text"}] * 3,
                 "attachments": [], "analysis": []})
    for index, text in transcripts.items():
        vcon.add_analysis(type="transcript", dialog=index, vendor="x",
                          body={"transcript": text})
    return vcon


@pytest.mark.parametrize("transcripts, expected", [
    ({1: "t1"}, 1),                    # one dialog: an index
    ({2: "t2", 0: "t0"}, [0, 2]),      # several: a sorted list
    ({0: "t0", 2: ""}, 0),             # an empty transcript contributed nothing
])
def test_llm_analysis_names_the_transcribed_dialogs(transcripts, expected):
    vcon = _vcon_with_transcripts(transcripts)
    _processor()._add_analysis_to_vcon(vcon, {"summary": "s"})
    llm = next(a for a in vcon.analysis if a["type"] == "llm_analysis")
    assert llm["dialog"] == expected
    assert llm["vendor"] == "huggingface"
    assert llm["body"] == {"summary": "s"}


def test_transcript_text_and_dialogs_come_from_the_same_transcripts():
    vcon = _vcon_with_transcripts({2: "second", 0: "first", 1: ""})
    processor = _processor()
    assert processor._get_transcript_text(vcon) == "second\nfirst"
