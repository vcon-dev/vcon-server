"""A link or tracer entry with no options still gets a dict, and the vCon stays out of the dead letter queue.

A config entry can leave out ``options:``, or write the key with nothing after it, which YAML reads as
null. Either way the conserver used to hand ``None`` to the module. A link that merges its defaults with
``merged_opts.update(opts)`` raised ``TypeError``, a link that calls ``opts.get`` raised
``AttributeError``, and the vCon went to the dead letter queue. A tracer got ``None`` too, and when it
failed, the ``dlq_vcon_on_error`` check in the tracer error path raised ``TypeError`` itself, which sent
the vCon to the dead letter queue even though the tracer was not configured to.

Redis and the queue are mocks. The links are the real modules. The vCon fixtures are minimal and carry
no lawful_basis attachment: nothing here reads or depends on one.
"""

import logging
from unittest.mock import MagicMock, patch

import pytest
import yaml

VCON_UUID = "0192f0f0-0000-7000-8000-0000000000d1"

# The two ways a config file leaves a link's options out: no key at all, and the key with no value.
LINKS_YAML = """
links:
  tag_router_no_key:
    module: links.tag_router
  tag_router_null:
    module: links.tag_router
    options:
  jq_link_no_key:
    module: links.jq_link
  jq_link_null:
    module: links.jq_link
    options:
  webhook_no_key:
    module: links.webhook
  webhook_null:
    module: links.webhook
    options:
"""


@pytest.fixture(autouse=True)
def keep_loggers_enabled():
    """Importing main runs fileConfig, which disables loggers that already exist. Put them back so
    other test modules still see their log output."""
    manager = logging.root.manager
    before = {name: getattr(lg, "disabled", False) for name, lg in manager.loggerDict.items()}
    yield
    for name, disabled in before.items():
        manager.loggerDict[name].disabled = disabled


@pytest.fixture
def main():
    import main

    with patch.dict(main.imported_modules, clear=True):
        yield main


def _vcon():
    from vcon import Vcon

    vcon = Vcon.build_new()
    vcon.vcon_dict["uuid"] = VCON_UUID
    return vcon


def _chain(link_name):
    return {
        "name": "options_chain",
        "links": [link_name],
        "storages": [],
        "egress_lists": [],
        "ingress_lists": ["options_ingress"],
    }


def test_yaml_reads_both_forms_as_no_options():
    links = yaml.safe_load(LINKS_YAML)["links"]

    assert "options" not in links["tag_router_no_key"]
    assert "options" in links["tag_router_null"] and links["tag_router_null"]["options"] is None


@pytest.mark.parametrize("module_name", ["links.tag_router", "links.anything_else"])
@pytest.mark.parametrize("options", [None, {}])
def test_resolve_gives_an_empty_dict_when_options_are_missing(main, module_name, options):
    resolved_module, resolved_options = main._resolve_link_module_and_options(module_name, options)

    assert resolved_module == module_name
    assert resolved_options == {}


def test_resolve_gives_a_dict_for_a_legacy_transcribe_module_without_options(main):
    resolved_module, resolved_options = main._resolve_link_module_and_options("links.openai_transcribe", None)

    assert resolved_module == "links.transcribe"
    assert resolved_options == {"vendor": "openai", "vendor_options": {}}


def test_resolve_passes_options_through_unchanged(main):
    options = {"tag_routes": {"sales": "sales_list"}}

    assert main._resolve_link_module_and_options("links.tag_router", options) == ("links.tag_router", options)


@pytest.mark.parametrize(
    "link_name",
    [
        "tag_router_no_key",
        "tag_router_null",
        "jq_link_no_key",
        "jq_link_null",
        "webhook_no_key",
        "webhook_null",
    ],
)
def test_link_without_options_runs_and_the_vcon_is_not_dead_lettered(main, link_name):
    config = yaml.safe_load(LINKS_YAML)
    link_module = config["links"][link_name]["module"]
    link_redis = MagicMock()
    link_redis.return_value.get_vcon.return_value = _vcon()
    queue = MagicMock()

    with (
        patch.object(main, "config", config),
        patch(f"{link_module}.VconRedis", link_redis),
        patch("main.VconRedis", MagicMock()),
        patch("main.r", MagicMock()),
        patch("main.queue", queue),
        patch("main.retrieve_context", return_value=None),
        patch("main.Storage", MagicMock()),
    ):
        main._handle_vcon("Worker-1", "options_ingress", VCON_UUID, _chain(link_name))

    queue.enqueue_dlq.assert_not_called()
    link_redis.return_value.get_vcon.assert_called_once_with(VCON_UUID)


@pytest.mark.parametrize("entry", [{"module": "options_recorder"}, {"module": "options_recorder", "options": None}])
def test_link_module_and_after_link_hook_get_an_empty_dict(main, entry):
    recorder = MagicMock()
    recorder.run.return_value = VCON_UUID
    config = {"links": {"recorder": entry}}
    after_link = MagicMock()

    with (
        patch.object(main, "config", config),
        patch.dict(main.imported_modules, {"options_recorder": recorder}),
        patch("main.VconRedis", MagicMock()),
        patch.object(main.after_link_hook, "after_link", after_link),
    ):
        request = main.VconChainRequest(_chain("recorder"), VCON_UUID)
        assert request._process_link(["recorder"], 0) == VCON_UUID

    recorder.run.assert_called_once_with(VCON_UUID, "recorder", {})
    assert after_link.call_args.args[3] == {}
    assert after_link.call_args.args[4] == {}


@pytest.fixture
def tracer_modules(tmp_path, monkeypatch):
    """Two tracer modules on the path. One records the options it gets, one raises."""
    (tmp_path / "options_test_tracer_recording.py").write_text(
        "default_options = {'endpoint': 'http://tracer.example', 'dlq_vcon_on_error': False}\n"
        "received = []\n"
        "def run(in_vcon_uuid, out_vcon_uuid, tracer_name, links, link_index, opts=default_options):\n"
        "    received.append(opts)\n"
    )
    (tmp_path / "options_test_tracer_raising.py").write_text(
        "def run(in_vcon_uuid, out_vcon_uuid, tracer_name, links, link_index, opts=None):\n"
        "    raise RuntimeError('tracer endpoint unreachable')\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    yield
    import sys

    for name in ("options_test_tracer_recording", "options_test_tracer_raising"):
        sys.modules.pop(name, None)


@pytest.mark.parametrize("options_entry", [{}, {"options": None}], ids=["no_key", "null"])
def test_tracer_without_options_gets_its_module_defaults(main, tracer_modules, options_entry):
    config = {"tracers": {"recording": {"module": "options_test_tracer_recording", **options_entry}}}
    request = main.VconChainRequest(_chain("a_link"), VCON_UUID)

    with patch.object(main, "config", config):
        request._process_tracers(VCON_UUID, VCON_UUID, ["a_link"], 0)

    import options_test_tracer_recording as recording

    assert recording.received == [recording.default_options]


@pytest.mark.parametrize("options_entry", [{}, {"options": None}], ids=["no_key", "null"])
def test_failing_tracer_without_options_does_not_raise(main, tracer_modules, options_entry):
    config = {"tracers": {"raising": {"module": "options_test_tracer_raising", **options_entry}}}
    request = main.VconChainRequest(_chain("a_link"), VCON_UUID)

    with patch.object(main, "config", config):
        request._process_tracers(VCON_UUID, VCON_UUID, ["a_link"], 0)


def test_failing_tracer_still_raises_when_options_ask_for_the_dlq(main, tracer_modules):
    config = {"tracers": {"raising": {"module": "options_test_tracer_raising", "options": {"dlq_vcon_on_error": True}}}}
    request = main.VconChainRequest(_chain("a_link"), VCON_UUID)

    with patch.object(main, "config", config), pytest.raises(RuntimeError, match="tracer endpoint unreachable"):
        request._process_tracers(VCON_UUID, VCON_UUID, ["a_link"], 0)
