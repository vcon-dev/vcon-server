from unittest.mock import patch

import pytest

import main


def process(tracer):
    """Run one tracer and return the logged error messages."""
    request = main.VconChainRequest({"name": "chain", "links": [], "storages": []}, "vcon-uuid", context=None)
    with patch.object(main, "config", {"tracers": {"broken": tracer}}), patch.object(main, "logger") as logger:
        request._process_tracers("in", "out", ["link"], 0)
    return [call.args[0] % call.args[1:] for call in logger.error.call_args_list]


def failing_import(*_args):
    raise RuntimeError("the real error")


@pytest.mark.parametrize("options", [{}, {"options": None}, {"options": {"dlq_vcon_on_error": False}}])
def test_tracer_error_is_logged_and_the_chain_goes_on(options):
    with patch.object(main, "import_or_install", failing_import):
        errors = process({"module": "no.such.tracer", **options})

    assert errors == ["Error in tracer broken (module: no.such.tracer) for vCon out: the real error"]


def test_tracer_error_is_raised_with_dlq_vcon_on_error():
    with patch.object(main, "import_or_install", failing_import):
        with pytest.raises(RuntimeError, match="the real error"):
            process({"module": "no.such.tracer", "options": {"dlq_vcon_on_error": True}})


def test_tracer_without_module_is_reported():
    errors = process({})

    assert errors == ["Error in tracer broken (module: None) for vCon out: Tracer broken has no module configured"]
