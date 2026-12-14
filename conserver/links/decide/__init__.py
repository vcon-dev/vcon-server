"""Ask a decision model typed questions about a conversation and tag the answers.

One request carries every configured question. The answers, with their raw
probabilities, go into one analysis entry per vCon (or per dialog with
``scope: dialog``), and a tag is added where an answer clears its threshold.

The only backend today is the hosted TypeSafe API (model Jev). The ``backend``
option leaves room for other decision-model providers later.

The link never halts the chain: every path that has a vCon returns its uuid.
Branch on the tags with ``links.tag_router`` instead.
"""

import email.utils
import json
import os
import random
import threading
import time
from datetime import datetime, timezone

import requests
from pydash import get as pydash_get

from lib.links.filters import is_included, randomly_execute_with_sampling
from lib.logging_utils import init_logger
from lib.metrics import increment_counter, record_histogram
from lib.redaction import safe_opts
from lib.vcon_redis import VconRedis
from vcon import Vcon

logger = init_logger(__name__)

AUDIT_META = {
    "third_party_service": "TypeSafe AI",
    "policy_url": "https://typesafe.ai/legal/privacy-policy",
    "data_type": "transcript_text",
    "model_key": "model",
    "transformation": "Answered typed questions about the transcript with a decision model",
    "safe_opts_keys": ["analysis_type", "model", "backend", "scope"],
}

TYPESAFE_URL = "https://api.typesafe.ai/v1/systemone"
ANALYSIS_SCHEMA = "vcon-server-decision-v1"

QUESTION_TYPES = ("noul", "choice", "score")
CHOICE_LIMITS = (1, 255)  # options per choice question, from the vendor's validation
SCORE_LIMITS = (1, 10)  # levels per score question
RETRY_STATUS = {429, 529}

default_options = {
    "backend": "typesafe",
    "model": "jev-1.14.0",
    "api_key": None,  # falls back to the TYPESAFE_API_KEY environment variable
    "api_url": TYPESAFE_URL,
    "scope": "vcon",
    "analysis_type": "decision",
    "source": {
        "analysis_type": "transcript",
        "text_location": "body.transcript",
    },
    "questions": {},
    "sampling_rate": 1,
    "timeout": 30,
    "max_attempts": 5,
    "max_retry_wait": 60,
}

_session = None
_session_lock = threading.Lock()
_warned = set()


class DecideAPIError(Exception):
    """The decision API returned an error, or retries ran out."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def get_session():
    """Return one ``requests.Session`` per process so connections are reused."""
    global _session
    with _session_lock:
        if _session is None:
            _session = requests.Session()
        return _session


def _warn_once(key, message, *args):
    if key not in _warned:
        _warned.add(key)
        logger.warning(message, *args)


def _check_threshold(link_name, qname, field, value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"decide: question {qname!r} tag {field} must be a number")
    if not low <= value <= high:
        raise ValueError(f"decide: question {qname!r} tag {field} must be between {low} and {high}")
    if round(value, 2) != value:
        _warn_once(
            (link_name, qname, field),
            "decide %s: question %r tag %s %s has more than 2 decimals; the API rounds probabilities to 2",
            link_name,
            qname,
            field,
            value,
        )
    return float(value)


def _tag_value(tag):
    # YAML reads a bare yes or no as a boolean; keep the word the author meant.
    value = tag.get("value", "yes")
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def validate_questions(questions, link_name="decide"):
    """Check the question config before any request is sent.

    Returns the questions as sent to the API and the tag rules, keyed by name.
    Raises ``ValueError`` on a config the API would reject or the link cannot use.
    """
    if not isinstance(questions, dict) or not questions:
        raise ValueError("decide: questions is required and must be a non-empty mapping")
    payload, rules = {}, {}
    for qname, q in questions.items():
        if not isinstance(qname, str) or not qname:
            raise ValueError("decide: question names must be non-empty strings")
        if not isinstance(q, dict):
            raise ValueError(f"decide: question {qname!r} must be a mapping")
        kind = q.get("type")
        if kind not in QUESTION_TYPES:
            raise ValueError(f"decide: question {qname!r} type must be one of {', '.join(QUESTION_TYPES)}")
        instructions = q.get("instructions")
        if not isinstance(instructions, str) or not instructions.strip():
            raise ValueError(f"decide: question {qname!r} needs instructions")
        sent = {"type": kind, "instructions": instructions}
        criteria = q.get("criteria")

        if kind == "choice":
            low, high = CHOICE_LIMITS
            if not isinstance(criteria, dict) or not low <= len(criteria) <= high:
                raise ValueError(f"decide: choice question {qname!r} needs criteria mapping {low} to {high} options")
            for key, text in criteria.items():
                if not isinstance(key, str) or not key or not isinstance(text, str) or not text.strip():
                    raise ValueError(f"decide: choice question {qname!r} options need names and descriptions")
            sent["criteria"] = dict(criteria)
        elif kind == "score":
            low, high = SCORE_LIMITS
            if not isinstance(criteria, list) or not low <= len(criteria) <= high:
                raise ValueError(f"decide: score question {qname!r} needs a criteria list of {low} to {high} levels")
            if not all(isinstance(text, str) and text.strip() for text in criteria):
                raise ValueError(f"decide: score question {qname!r} levels must be non-empty strings")
            sent["criteria"] = list(criteria)
        elif criteria is not None:
            if not isinstance(criteria, dict) or set(criteria) != {"false", "true"}:
                raise ValueError(f"decide: noul question {qname!r} criteria must map exactly 'false' and 'true'")
            if not all(isinstance(text, str) and text.strip() for text in criteria.values()):
                raise ValueError(f"decide: noul question {qname!r} criteria descriptions must be non-empty")
            sent["criteria"] = {"false": criteria["false"], "true": criteria["true"]}

        tag = q.get("tag")
        if tag is not None:
            if not isinstance(tag, dict) or not isinstance(tag.get("name"), str) or not tag["name"]:
                raise ValueError(f"decide: question {qname!r} tag needs a name")
            rule = {"name": tag["name"]}
            if kind == "noul":
                rule["value"] = _tag_value(tag)
                rule["threshold"] = _check_threshold(link_name, qname, "threshold", tag.get("threshold", 0.5), 0, 1)
            elif kind == "choice":
                rule["min_probability"] = _check_threshold(
                    link_name, qname, "min_probability", tag.get("min_probability", 0.5), 0, 1
                )
            else:
                if "threshold" not in tag:
                    raise ValueError(f"decide: score question {qname!r} tag needs a threshold on the expected score")
                rule["value"] = _tag_value(tag)
                rule["threshold"] = _check_threshold(
                    link_name, qname, "threshold", tag["threshold"], 0, len(criteria) - 1
                )
            rules[qname] = rule
        payload[qname] = sent
    return payload, rules


def _speaker(vcon, dialog):
    index = dialog.get("originator")
    if index is None:
        parties = dialog.get("parties")
        index = parties if isinstance(parties, int) else (parties[0] if isinstance(parties, list) and parties else None)
    if isinstance(index, int) and 0 <= index < len(vcon.parties):
        role = vcon.parties[index].get("role")
        return str(role) if role else f"Party {index}"
    return "Speaker"


def dialog_text(vcon, index, source_type, text_location):
    """Text for one dialog: its transcript analysis, or the body of a text dialog."""
    for entry in vcon.analysis:
        if entry.get("dialog") == index and entry.get("type") == source_type:
            value = pydash_get(Vcon.with_decoded_body(entry), text_location)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if value:
                logger.warning(
                    "decide: %s on dialog %s is not text; sending its JSON. Point text_location at a string",
                    text_location,
                    index,
                )
                return json.dumps(value)
    dialog = vcon.dialog[index]
    body = dialog.get("body")
    if (
        dialog.get("type") == "text"
        and dialog.get("encoding", "none") == "none"
        and isinstance(body, str)
        and body.strip()
    ):
        return f"{_speaker(vcon, dialog)}: {body.strip()}"
    return None


def _existing(vcon, analysis_type, link_name, dialog=None):
    for entry in vcon.analysis:
        if entry.get("type") != analysis_type:
            continue
        if dialog is not None and entry.get("dialog") != dialog:
            continue
        body = Vcon.decoded_body(entry)
        if isinstance(body, dict) and body.get("link_name") == link_name:
            return True
    return False


def _retry_after(resp):
    value = resp.headers.get("retry-after")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def _log_client_error(resp, link_name):
    try:
        payload = resp.json()
    except ValueError:
        payload = resp.text[:500]
    detail = payload.get("detail") if isinstance(payload, dict) else payload
    if resp.status_code == 422 and isinstance(detail, list):
        for item in detail:
            if isinstance(item, dict):
                logger.error("decide %s: HTTP 422 at %s: %s", link_name, item.get("loc"), item.get("msg"))
        return
    if isinstance(detail, dict):
        logger.error(
            "decide %s: HTTP %s %s: %s", link_name, resp.status_code, detail.get("error_type"), detail.get("message")
        )
    else:
        logger.error("decide %s: HTTP %s: %s", link_name, resp.status_code, detail)


def call_decision_api(url, api_key, body, *, timeout, max_attempts, max_retry_wait, link_name="decide"):
    """POST one request, retrying 429, 529, 5xx and connection errors.

    Honours ``retry-after``. Stops when the next wait would take the total past
    ``max_retry_wait`` or after ``max_attempts`` tries, and raises. A 4xx other
    than 429 raises at once.
    """
    session = get_session()
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    waited = 0.0
    for attempt in range(1, max_attempts + 1):
        try:
            resp = session.post(url, headers=headers, json=body, timeout=timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            reason = f"{type(exc).__name__}"
            delay = None
            status = None
        else:
            if resp.status_code == 200:
                try:
                    payload = resp.json()
                except ValueError as exc:
                    raise DecideAPIError("decide: the API returned a response that is not JSON", 200) from exc
                if not isinstance(payload, dict):
                    raise DecideAPIError("decide: the API returned JSON that is not an object", 200)
                return payload
            status = resp.status_code
            if status not in RETRY_STATUS and status < 500:
                _log_client_error(resp, link_name)
                raise DecideAPIError(f"decide: HTTP {status} from the decision API", status)
            reason = f"HTTP {status}"
            delay = _retry_after(resp)
        if attempt == max_attempts:
            raise DecideAPIError(f"decide: {reason} after {attempt} attempts", status)
        if delay is None:
            delay = min(30.0, 2.0 ** (attempt - 1)) + random.uniform(0, 0.25)
        if waited + delay > max_retry_wait:
            raise DecideAPIError(
                f"decide: {reason}; next wait of {delay:.1f}s would pass max_retry_wait {max_retry_wait}s", status
            )
        logger.warning("decide %s: %s on attempt %s, retrying in %.1fs", link_name, reason, attempt, delay)
        time.sleep(delay)
        waited += delay
    raise DecideAPIError("decide: no attempts made")  # max_attempts < 1


def apply_tags(vcon, answers, rules):
    """Add tags for answers that clear their rule. Returns the gates and the tags added."""
    gates, applied = {}, []
    for qname, answer in answers.items():
        if not isinstance(answer, dict):
            continue
        kind = answer.get("type")
        rule = rules.get(qname)
        if kind == "noul":
            value = answer.get("noul")
        elif kind == "choice":
            probabilities = answer.get("probabilities") or {}
            value = max(probabilities.values()) if probabilities else None
        else:
            value = answer.get("score")
        gate = {"value": value, "threshold": None, "tag": None}
        if rule and isinstance(value, (int, float)):
            if kind == "choice":
                gate["threshold"] = rule["min_probability"]
                choice = answer.get("choice")
                if choice is not None and value >= rule["min_probability"]:
                    gate["tag"] = f"{rule['name']}:{choice}"
            else:
                gate["threshold"] = rule["threshold"]
                if value >= rule["threshold"]:
                    gate["tag"] = f"{rule['name']}:{rule['value']}"
            if gate["tag"]:
                name, tag_value = gate["tag"].split(":", 1)
                vcon.add_tag(tag_name=name, tag_value=tag_value)
                applied.append(gate["tag"])
        gates[qname] = gate
    return gates, applied


def run(vcon_uuid, link_name, opts=default_options):
    module_name = __name__.split(".")[-1]
    logger.info("Starting %s: %s for %s", module_name, link_name, vcon_uuid)
    merged = default_options.copy()
    merged.update(opts or {})
    merged["source"] = {**default_options["source"], **((opts or {}).get("source") or {})}
    opts = merged

    backend = opts["backend"]
    if backend != "typesafe":
        raise ValueError(f"decide: unknown backend {backend!r}; supported: typesafe")
    if opts["scope"] not in ("vcon", "dialog"):
        raise ValueError("decide: scope must be vcon or dialog")
    questions, rules = validate_questions(opts.get("questions"), link_name)
    api_key = opts.get("api_key") or os.getenv("TYPESAFE_API_KEY")
    if not api_key:
        raise ValueError("decide: set the api_key option or the TYPESAFE_API_KEY environment variable")

    vcon_redis = VconRedis()
    vcon = vcon_redis.get_vcon(vcon_uuid)
    if not vcon:
        logger.error("decide %s: no vCon found for %s", link_name, vcon_uuid)
        return None
    if not is_included(opts, vcon):
        logger.info("decide %s: skipping %s due to filters", link_name, vcon_uuid)
        return vcon_uuid
    if not randomly_execute_with_sampling(opts):
        logger.info("decide %s: skipping %s due to sampling", link_name, vcon_uuid)
        return vcon_uuid

    source_type = opts["source"]["analysis_type"]
    text_location = opts["source"]["text_location"]
    texts = [(i, dialog_text(vcon, i, source_type, text_location)) for i in range(len(vcon.dialog))]
    texts = [(i, t) for i, t in texts if t]
    if opts["scope"] == "vcon":
        if _existing(vcon, opts["analysis_type"], link_name):
            logger.info("decide %s: %s already has a %s analysis", link_name, vcon_uuid, opts["analysis_type"])
            return vcon_uuid
        units = [([i for i, _ in texts], "\n".join(t for _, t in texts))] if texts else []
    else:
        units = [(i, t) for i, t in texts if not _existing(vcon, opts["analysis_type"], link_name, i)]
    if not texts:
        logger.warning("decide %s: no text found for %s", link_name, vcon_uuid)
        return vcon_uuid
    if not units:
        logger.info(
            "decide %s: every dialog of %s already has a %s analysis", link_name, vcon_uuid, opts["analysis_type"]
        )
        return vcon_uuid

    attributes = {"link.name": link_name, "backend": backend, "model": opts["model"]}
    logger.info("decide %s: %s request(s) with options %s", link_name, len(units), safe_opts(opts))
    changed = False
    for dialog_ref, state in units:
        start = time.time()
        try:
            response = call_decision_api(
                opts["api_url"],
                api_key,
                {"model": opts["model"], "state": state, "questions": questions},
                timeout=opts["timeout"],
                max_attempts=int(opts["max_attempts"]),
                max_retry_wait=float(opts["max_retry_wait"]),
                link_name=link_name,
            )
        except Exception:
            increment_counter("conserver.link.decide.failures", attributes=attributes)
            raise
        record_histogram("conserver.link.decide.time", time.time() - start, attributes=attributes)

        answers = response.get("answers") or {}
        missing = sorted(set(questions) - set(answers))
        if missing:
            logger.warning("decide %s: no answer for %s in %s", link_name, ", ".join(missing), vcon_uuid)
        product = response.get("model") or opts["model"]
        usage = response.get("usage") or {}
        gates, applied = apply_tags(vcon, answers, rules)
        vcon.add_analysis(
            type=opts["analysis_type"],
            dialog=dialog_ref,
            vendor=backend,
            body={
                "link_name": link_name,
                "model": product,
                "answers": answers,
                "gates": gates,
                "tags_applied": applied,
                "usage": usage,
            },
            encoding="json",
            extra={
                "product": product,
                "schema": ANALYSIS_SCHEMA,
                "vendor_schema": {"model": opts["model"], "questions": questions},
            },
        )
        changed = True
        tokens = usage.get("input_tokens")
        if isinstance(tokens, int) and tokens > 0:
            increment_counter("conserver.link.decide.input_tokens", value=tokens, attributes=attributes)
        if applied:
            increment_counter("conserver.link.decide.tags_applied", value=len(applied), attributes=attributes)
            logger.info("decide %s: tagged %s with %s", link_name, vcon_uuid, ", ".join(applied))

    if changed:
        vcon_redis.store_vcon(vcon)
    logger.info("Finished %s: %s for %s", module_name, link_name, vcon_uuid)
    return vcon_uuid
