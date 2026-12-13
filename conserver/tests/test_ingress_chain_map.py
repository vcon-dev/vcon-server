"""Tests for get_ingress_chain_map(): disabled chains and shared ingress lists."""
from unittest.mock import patch

import pytest

import main


@pytest.fixture(autouse=True)
def _reset_reported():
    main._reported_shared_ingress_lists.clear()
    yield
    main._reported_shared_ingress_lists.clear()


def _chain_map(chains):
    with patch.object(main, "config", {"chains": chains}):
        return main.get_ingress_chain_map()


@pytest.mark.parametrize("enabled", [0, False])
def test_disabled_chain_is_left_out(enabled):
    chain_map = _chain_map({
        "off": {"links": [], "ingress_lists": ["off_list"], "enabled": enabled},
        "on": {"links": [], "ingress_lists": ["on_list"], "enabled": 1},
    })

    assert list(chain_map) == ["on_list"]


def test_chain_without_enabled_runs():
    chain_map = _chain_map({"default": {"links": [], "ingress_lists": ["default_list"]}})

    assert chain_map["default_list"]["name"] == "default"


def test_shared_ingress_list_is_logged_once():
    chains = {
        "first": {"links": [], "ingress_lists": ["shared"]},
        "second": {"links": [], "ingress_lists": ["shared"]},
    }

    with patch.object(main.logger, "error") as error:
        first = _chain_map(chains)
        second = _chain_map(chains)

    assert first["shared"]["name"] == second["shared"]["name"] == "second"
    error.assert_called_once()
    assert error.call_args.args[1:4] == ("shared", "first", "second")


def test_disabled_chain_does_not_take_a_shared_list():
    with patch.object(main.logger, "error") as error:
        chain_map = _chain_map({
            "on": {"links": [], "ingress_lists": ["shared"]},
            "off": {"links": [], "ingress_lists": ["shared"], "enabled": 0},
        })

    assert chain_map["shared"]["name"] == "on"
    error.assert_not_called()
