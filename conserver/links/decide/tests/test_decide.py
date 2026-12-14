"""Tests for links.decide. HTTP is mocked; nothing reaches the network."""

import logging
from unittest.mock import Mock, patch

import pytest
import requests

import links.decide as decide
from links.decide import DecideAPIError, apply_tags, call_decision_api, run, validate_questions
from vcon import Vcon

QUESTIONS = {
    "flooding": {
        "type": "noul",
        "instructions": "Is the caller reporting flooding?",
        "tag": {"name": "flooding", "value": "yes", "threshold": 0.8},
    },
    "department": {
        "type": "choice",
        "instructions": "Which department should handle this call?",
        "criteria": {"public-works": "Streets and drains", "finance": "Taxes and tickets"},
        "tag": {"name": "department", "min_probability": 0.7},
    },
    "frustration": {
        "type": "score",
        "instructions": "How frustrated is the caller?",
        "criteria": ["Calm", "Annoyed", "Frustrated"],
    },
}


def answers(noul=0.92, choice="public-works", probabilities=None, confidence=0.6, score=0.34):
    return {
        "flooding": {"type": "noul", "noul": noul},
        "department": {
            "type": "choice",
            "choice": choice,
            "confidence": confidence,
            "probabilities": probabilities or {"public-works": 0.75, "finance": 0.25},
        },
        "frustration": {
            "type": "score",
            "score": score,
            "confidence": 0.48,
            "legend": {"0": "Calm", "1": "Annoyed", "2": "Frustrated"},
            "probabilities": {"0": 0.75, "1": 0.15, "2": 0.1},
        },
    }


def response(status=200, payload=None, headers=None):
    resp = Mock()
    resp.status_code = status
    resp.headers = headers or {}
    if payload is None and status == 200:
        payload = {"model": "jev-1.14.0", "answers": answers(), "usage": {"input_tokens": 397, "output_tokens": 68}}
    resp.json.return_value = payload
    resp.text = str(payload)
    return resp


@pytest.fixture(autouse=True)
def no_env_key(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)


@pytest.fixture
def session():
    s = Mock()
    with patch("links.decide.get_session", return_value=s):
        yield s


@pytest.fixture
def sleep():
    with patch("links.decide.time.sleep") as s:
        yield s


@pytest.fixture
def metrics():
    with patch("links.decide.increment_counter") as counter, patch("links.decide.record_histogram") as histogram:
        yield counter, histogram


@pytest.fixture
def text_vcon():
    vcon = Vcon.build_new()
    vcon.add_party({"role": "customer"})
    vcon.add_party({"role": "agent"})
    vcon.add_dialog({"type": "text", "originator": 1, "parties": [1], "body": "Public works, how can I help?"})
    vcon.add_dialog({"type": "text", "originator": 0, "parties": [0], "body": "The storm drain is blocked."})
    return vcon


@pytest.fixture
def redis(text_vcon):
    with patch("links.decide.VconRedis", autospec=True) as cls:
        cls.return_value.get_vcon.return_value = text_vcon
        yield cls.return_value


def opts(**extra):
    return {"api_key": "test-key", "questions": QUESTIONS, **extra}


def decision_entries(vcon, analysis_type="decision"):
    return [a for a in vcon.analysis if a["type"] == analysis_type]


# ---------------------------------------------------------------- validation


def test_validate_strips_tag_and_keeps_noul_criteria():
    qs = {
        "q": {
            "type": "noul",
            "instructions": "Yes?",
            "criteria": {"true": "It is", "false": "It is not"},
            "tag": {"name": "q"},
        }
    }
    payload, rules = validate_questions(qs)
    assert payload == {
        "q": {"type": "noul", "instructions": "Yes?", "criteria": {"false": "It is not", "true": "It is"}}
    }
    assert rules == {"q": {"name": "q", "value": "yes", "threshold": 0.5}}


@pytest.mark.parametrize(
    "question, message",
    [
        ({"type": "bool", "instructions": "x"}, "type must be one of"),
        ({"type": "noul"}, "needs instructions"),
        ({"type": "choice", "instructions": "x", "criteria": {}}, "1 to 255 options"),
        ({"type": "choice", "instructions": "x", "criteria": {f"o{i}": "d" for i in range(256)}}, "1 to 255"),
        ({"type": "score", "instructions": "x", "criteria": [f"L{i}" for i in range(11)]}, "1 to 10 levels"),
        ({"type": "noul", "instructions": "x", "criteria": {"yes": "a", "no": "b"}}, "exactly 'false' and 'true'"),
        ({"type": "score", "instructions": "x", "criteria": ["a", "b"], "tag": {"name": "s"}}, "needs a threshold"),
        ({"type": "noul", "instructions": "x", "tag": {"name": "n", "threshold": 1.5}}, "between 0 and 1"),
        (
            {"type": "score", "instructions": "x", "criteria": ["a", "b"], "tag": {"name": "s", "threshold": 2}},
            "between 0 and 1",
        ),
        ({"type": "noul", "instructions": "x", "tag": {"value": "v"}}, "tag needs a name"),
    ],
)
def test_validate_rejects_bad_questions(question, message):
    with pytest.raises(ValueError, match=message):
        validate_questions({"q": question})


def test_validate_rejects_empty_questions():
    with pytest.raises(ValueError, match="questions is required"):
        validate_questions({})


def test_threshold_with_more_than_two_decimals_warns_once(caplog):
    decide._warned.clear()
    qs = {"q": {"type": "noul", "instructions": "x", "tag": {"name": "n", "threshold": 0.875}}}
    with caplog.at_level(logging.WARNING):
        validate_questions(qs, "link_a")
        validate_questions(qs, "link_a")
    assert sum("more than 2 decimals" in r.getMessage() for r in caplog.records) == 1


# ---------------------------------------------------------------- run: tagging and output


def test_noul_above_threshold_tags_and_stores_analysis(session, metrics, redis, text_vcon):
    session.post.return_value = response()

    assert run("uuid-1", "triage", opts()) == "uuid-1"

    assert text_vcon.get_tag("flooding") == "yes"
    assert text_vcon.get_tag("department") == "public-works"
    assert text_vcon.get_tag("frustration") is None
    entry = decision_entries(text_vcon)[0]
    assert entry["vendor"] == "typesafe"
    assert entry["product"] == "jev-1.14.0"
    assert entry["schema"] == "vcon-server-decision-v1"
    assert entry["dialog"] == [0, 1]
    body = Vcon.decoded_body(entry)
    assert body["link_name"] == "triage"
    assert body["answers"]["department"]["confidence"] == 0.6  # vendor value kept raw
    assert body["gates"]["department"] == {"value": 0.75, "threshold": 0.7, "tag": "department:public-works"}
    assert body["tags_applied"] == ["flooding:yes", "department:public-works"]
    assert body["usage"]["input_tokens"] == 397
    assert "tag" not in entry["vendor_schema"]["questions"]["flooding"]
    redis.store_vcon.assert_called_once_with(text_vcon)

    sent = session.post.call_args
    assert sent.args[0] == "https://api.typesafe.ai/v1/systemone"
    assert sent.kwargs["headers"]["Authorization"] == "Bearer test-key"
    payload = sent.kwargs["json"]
    assert payload["model"] == "jev-1.14.0"
    assert payload["state"] == "agent: Public works, how can I help?\ncustomer: The storm drain is blocked."
    assert all("tag" not in q for q in payload["questions"].values())

    counter, histogram = metrics
    attrs = {"link.name": "triage", "backend": "typesafe", "model": "jev-1.14.0"}
    counter.assert_any_call("conserver.link.decide.input_tokens", value=397, attributes=attrs)
    counter.assert_any_call("conserver.link.decide.tags_applied", value=2, attributes=attrs)
    histogram.assert_called_once()


def test_noul_below_threshold_adds_no_tag(session, metrics, redis, text_vcon):
    session.post.return_value = response(
        payload={"model": "jev-1.14.0", "answers": answers(noul=0.79), "usage": {"input_tokens": 10}}
    )
    run("uuid-1", "triage", opts())
    assert text_vcon.get_tag("flooding") is None
    assert Vcon.decoded_body(decision_entries(text_vcon)[0])["gates"]["flooding"]["tag"] is None


def test_choice_gates_on_top_probability_not_vendor_confidence(text_vcon):
    rules = validate_questions(QUESTIONS)[1]
    # confidence 0.6 is below 0.7 but the top probability 0.75 clears it
    gates, applied = apply_tags(text_vcon, answers(confidence=0.6), rules)
    assert "department:public-works" in applied
    gates, applied = apply_tags(
        text_vcon, answers(confidence=0.95, probabilities={"public-works": 0.69, "finance": 0.31}), rules
    )
    assert not any(t.startswith("department:") for t in applied)
    assert gates["department"]["value"] == 0.69


def test_score_is_stored_but_not_tagged_by_default(text_vcon):
    gates, applied = apply_tags(text_vcon, answers(score=1.9), validate_questions(QUESTIONS)[1])
    assert gates["frustration"] == {"value": 1.9, "threshold": None, "tag": None}
    assert not any(t.startswith("frustration") for t in applied)


def test_score_tag_is_opt_in_on_expected_score(text_vcon):
    qs = dict(QUESTIONS)
    qs["frustration"] = {**QUESTIONS["frustration"], "tag": {"name": "frustrated", "threshold": 1.1}}
    rules = validate_questions(qs)[1]
    _, applied = apply_tags(text_vcon, answers(score=1.05), rules)
    assert "frustrated:yes" not in applied
    _, applied = apply_tags(text_vcon, answers(score=1.1), rules)
    assert "frustrated:yes" in applied


def test_transcript_analysis_is_preferred_over_dialog_body(session, metrics):
    vcon = Vcon.build_new()
    vcon.add_dialog({"type": "recording", "url": "https://example.com/a.wav"})
    vcon.add_analysis(type="transcript", dialog=0, vendor="test", body={"transcript": "Agent: Hello.\nCaller: Hi."})
    session.post.return_value = response()
    with patch("links.decide.VconRedis", autospec=True) as cls:
        cls.return_value.get_vcon.return_value = vcon
        run("uuid-2", "triage", opts())
    assert session.post.call_args.kwargs["json"]["state"] == "Agent: Hello.\nCaller: Hi."
    assert decision_entries(vcon)[0]["dialog"] == [0]


def test_scope_dialog_sends_one_request_per_dialog(session, metrics, redis, text_vcon):
    session.post.return_value = response()
    run("uuid-1", "triage", opts(scope="dialog"))
    assert session.post.call_count == 2
    assert [e["dialog"] for e in decision_entries(text_vcon)] == [0, 1]

    session.post.reset_mock()
    run("uuid-1", "triage", opts(scope="dialog"))
    session.post.assert_not_called()


# ---------------------------------------------------------------- run: skips and errors in config


def test_skips_when_same_link_already_wrote_the_analysis(session, metrics, redis, text_vcon):
    text_vcon.add_analysis(type="decision", dialog=[0, 1], vendor="typesafe", body={"link_name": "triage"})
    assert run("uuid-1", "triage", opts()) == "uuid-1"
    session.post.assert_not_called()
    redis.store_vcon.assert_not_called()


def test_another_link_name_does_not_cause_a_skip(session, metrics, redis, text_vcon):
    text_vcon.add_analysis(type="decision", dialog=[0, 1], vendor="typesafe", body={"link_name": "other"})
    session.post.return_value = response()
    run("uuid-1", "triage", opts())
    assert session.post.call_count == 1
    assert len(decision_entries(text_vcon)) == 2


def test_missing_vcon_returns_none(session, metrics):
    with patch("links.decide.VconRedis", autospec=True) as cls:
        cls.return_value.get_vcon.return_value = None
        assert run("gone", "triage", opts()) is None
    session.post.assert_not_called()


def test_opts_none_raises_before_touching_redis(session):
    with patch("links.decide.VconRedis", autospec=True) as cls:
        with pytest.raises(ValueError, match="questions is required"):
            run("uuid-1", "triage", None)
        cls.assert_not_called()


def test_api_key_falls_back_to_environment(session, metrics, redis, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "env-key")
    session.post.return_value = response()
    run("uuid-1", "triage", {"questions": QUESTIONS})
    assert session.post.call_args.kwargs["headers"]["Authorization"] == "Bearer env-key"


def test_missing_api_key_raises(session, redis):
    with pytest.raises(ValueError, match="TYPESAFE_API_KEY"):
        run("uuid-1", "triage", {"questions": QUESTIONS})


def test_unknown_backend_raises():
    with pytest.raises(ValueError, match="unknown backend"):
        run("uuid-1", "triage", opts(backend="other"))


@pytest.mark.parametrize("target", ["links.decide.is_included", "links.decide.randomly_execute_with_sampling"])
def test_filters_and_sampling_pass_the_vcon_on(session, metrics, redis, target):
    with patch(target, return_value=False):
        assert run("uuid-1", "triage", opts()) == "uuid-1"
    session.post.assert_not_called()


def test_no_text_passes_the_vcon_on(session, metrics):
    vcon = Vcon.build_new()
    vcon.add_dialog({"type": "recording", "url": "https://example.com/a.wav"})
    with patch("links.decide.VconRedis", autospec=True) as cls:
        cls.return_value.get_vcon.return_value = vcon
        assert run("uuid-3", "triage", opts()) == "uuid-3"
    session.post.assert_not_called()


# ---------------------------------------------------------------- retries


@pytest.mark.parametrize(
    "first",
    [
        response(429, {"detail": "slow down"}, {"retry-after": "3"}),
        response(529, {"detail": "overloaded"}),
        response(503, {"detail": "unavailable"}),
        requests.ConnectionError("reset"),
        requests.Timeout("slow"),
    ],
)
def test_retryable_failure_then_success(session, sleep, metrics, redis, text_vcon, first):
    session.post.side_effect = [first, response()]
    assert run("uuid-1", "triage", opts()) == "uuid-1"
    assert session.post.call_count == 2
    sleep.assert_called_once()
    if isinstance(first, Mock) and first.status_code == 429:
        sleep.assert_called_once_with(3.0)
    assert text_vcon.get_tag("flooding") == "yes"


@pytest.mark.parametrize("status", [400, 404, 422])
def test_client_errors_are_not_retried(session, sleep, metrics, redis, status):
    detail = (
        [{"type": "too_long", "loc": ["body", "questions", "s", "score", "criteria"], "msg": "at most 10 items"}]
        if status == 422
        else {"error_type": "api_usage_error", "message": "Unknown model"}
    )
    session.post.return_value = response(status, {"detail": detail})
    with pytest.raises(DecideAPIError) as err:
        run("uuid-1", "triage", opts())
    assert err.value.status == status
    assert session.post.call_count == 1
    sleep.assert_not_called()
    redis.store_vcon.assert_not_called()
    metrics[0].assert_any_call(
        "conserver.link.decide.failures",
        attributes={"link.name": "triage", "backend": "typesafe", "model": "jev-1.14.0"},
    )


def test_422_logs_field_location_and_message(session, caplog):
    detail = [{"type": "too_long", "loc": ["body", "questions", "s", "score", "criteria"], "msg": "at most 10 items"}]
    session.post.return_value = response(422, {"detail": detail})
    with caplog.at_level(logging.ERROR), pytest.raises(DecideAPIError):
        call_decision_api("u", "k", {}, timeout=1, max_attempts=3, max_retry_wait=10)
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "'questions', 's', 'score', 'criteria'" in text and "at most 10 items" in text


def test_retries_run_out_and_reraise(session, sleep, metrics, redis):
    session.post.return_value = response(503, {"detail": "down"})
    with pytest.raises(DecideAPIError, match="after 3 attempts"):
        run("uuid-1", "triage", opts(max_attempts=3))
    assert session.post.call_count == 3
    assert sleep.call_count == 2
    redis.store_vcon.assert_not_called()


def test_retry_after_beyond_total_wait_cap_raises_without_waiting(session, sleep):
    session.post.return_value = response(429, {"detail": "slow down"}, {"retry-after": "120"})
    with pytest.raises(DecideAPIError, match="max_retry_wait"):
        call_decision_api("u", "k", {}, timeout=1, max_attempts=5, max_retry_wait=60)
    assert session.post.call_count == 1
    sleep.assert_not_called()


def test_retry_after_http_date_is_honoured(session, sleep):
    session.post.side_effect = [
        response(429, {"detail": "slow"}, {"retry-after": "Wed, 21 Oct 2015 07:28:00 GMT"}),
        response(),
    ]
    call_decision_api("u", "k", {}, timeout=1, max_attempts=3, max_retry_wait=10)
    sleep.assert_called_once_with(0.0)  # a date in the past means retry now


def test_session_is_reused():
    decide._session = None
    try:
        assert decide.get_session() is decide.get_session()
    finally:
        decide._session = None


def test_yaml_boolean_tag_value_becomes_a_word():
    import yaml

    qs = yaml.safe_load("q: {type: noul, instructions: x, tag: {name: n, value: yes}}")
    assert validate_questions(qs)[1]["q"]["value"] == "yes"


def test_error_body_that_is_not_an_object_is_still_logged(session, caplog):
    session.post.return_value = response(400, ["unexpected"])
    with caplog.at_level(logging.ERROR), pytest.raises(DecideAPIError):
        call_decision_api("u", "k", {}, timeout=1, max_attempts=3, max_retry_wait=10)
    assert "unexpected" in " ".join(r.getMessage() for r in caplog.records)


def test_success_body_that_is_not_an_object_raises(session):
    session.post.return_value = response(200, ["not", "an", "object"])
    with pytest.raises(DecideAPIError, match="not an object"):
        call_decision_api("u", "k", {}, timeout=1, max_attempts=3, max_retry_wait=10)
