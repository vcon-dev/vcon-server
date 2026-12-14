"""The API stores a 0.5.0 request body as sent, and a 0.4.0 one as before."""

import api

START = "2026-11-20T10:00:00+00:00"


def test_0_5_0_body_keeps_only_what_the_producer_sent():
    body = {
        "vcon": "0.5.0",
        "uuid": "01928e10-193e-8231-b9a2-279e0d16bc47",
        "created_at": START,
        "parties": [{"tel": "+15551230001"}, {"name": "Agent"}],
        "sessions": [{"start": START, "parties": [0, 1], "dialog": [0, 1]}],
        "dialog": [{"type": "recording", "start": START, "parties": [0], "url": "https://example.com/a.wav"}, {}],
        "events": [{"type": "join", "time": START, "sessions": 0, "party": 1}],
    }
    out = api.dump_inbound_vcon(api.Vcon(**body))
    assert set(out) == set(body)
    assert out["dialog"][1] == {}
    assert out["dialog"][0] == body["dialog"][0]
    assert out["parties"][1] == {"name": "Agent"}
    assert out["sessions"] == body["sessions"] and out["events"] == body["events"]


def test_0_4_0_body_keeps_the_model_defaults():
    body = {
        "vcon": "0.4.0",
        "uuid": "01928e10-193e-8231-b9a2-279e0d16bc46",
        "created_at": START,
        "parties": [{"tel": "+15551230001"}],
        "dialog": [{"type": "recording", "start": START, "parties": [0]}],
    }
    out = api.dump_inbound_vcon(api.Vcon(**body))
    assert out["redacted"] == {} and out["group"] == [] and out["appended"] is None
    assert out["dialog"][0]["alg"] is None
