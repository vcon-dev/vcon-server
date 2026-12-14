from unittest.mock import MagicMock, call, patch

import pytest
import requests

from links.webhook import run


def _mock_vcon(payload=None):
    vcon = MagicMock()
    vcon.to_dict.return_value = payload or {"uuid": "test-uuid", "dialog": []}
    return vcon


@patch("links.webhook.increment_counter")
@patch("links.webhook.VconRedis")
def test_run_skips_when_no_webhook_urls(mock_vcon_redis, mock_increment_counter):
    mock_vcon_redis.return_value.get_vcon.return_value = _mock_vcon()

    result = run("test-uuid", "webhook", opts={})

    assert result == "test-uuid"
    mock_increment_counter.assert_called_once_with(
        "conserver.link.webhook.no_urls_configured",
        attributes={"link.name": "webhook"},
    )


@patch("links.webhook.requests.post")
@patch("links.webhook.VconRedis")
def test_run_posts_to_each_configured_webhook(mock_vcon_redis, mock_post):
    payload = {"uuid": "test-uuid", "dialog": [{"type": "text", "body": "hello"}]}
    mock_vcon_redis.return_value.get_vcon.return_value = _mock_vcon(payload)
    mock_post.return_value = MagicMock(status_code=200, text="ok")

    result = run(
        "test-uuid",
        "webhook",
        opts={
            "webhook-urls": ["https://example.test/a", "https://example.test/b"],
            "headers": {"Authorization": "Bearer token"},
        },
    )

    assert result == "test-uuid"
    assert mock_post.call_args_list == [
        call(
            "https://example.test/a",
            json=payload,
            headers={"Authorization": "Bearer token"},
            timeout=30,
        ),
        call(
            "https://example.test/b",
            json=payload,
            headers={"Authorization": "Bearer token"},
            timeout=30,
        ),
    ]


@patch("links.webhook.requests.post")
@patch("links.webhook.increment_counter")
@patch("links.webhook.VconRedis")
def test_run_raises_and_counts_post_failures(mock_vcon_redis, mock_increment_counter, mock_post):
    mock_vcon_redis.return_value.get_vcon.return_value = _mock_vcon()
    mock_post.side_effect = Exception("webhook failed")

    with pytest.raises(Exception, match="webhook failed"):
        run(
            "test-uuid",
            "webhook",
            opts={"webhook-urls": ["https://example.test/a"]},
        )

    mock_increment_counter.assert_called_once_with(
        "conserver.link.webhook.post_failures",
        attributes={"link.name": "webhook"},
    )


@patch("links.webhook.requests.post")
@patch("links.webhook.VconRedis")
def test_run_passes_configured_timeout(mock_vcon_redis, mock_post):
    mock_vcon_redis.return_value.get_vcon.return_value = _mock_vcon()
    mock_post.return_value = MagicMock(status_code=204, text="")

    result = run(
        "test-uuid",
        "webhook",
        opts={"webhook-urls": ["https://example.test/a"], "timeout": 5},
    )

    assert result == "test-uuid"
    assert mock_post.call_args.kwargs["timeout"] == 5


@patch("links.webhook.requests.post")
@patch("links.webhook.increment_counter")
@patch("links.webhook.VconRedis")
def test_run_raises_on_timeout_and_skips_remaining_urls(mock_vcon_redis, mock_increment_counter, mock_post):
    mock_vcon_redis.return_value.get_vcon.return_value = _mock_vcon()
    mock_post.side_effect = requests.Timeout("read timed out")

    with pytest.raises(requests.Timeout):
        run(
            "test-uuid",
            "webhook",
            opts={"webhook-urls": ["https://example.test/a", "https://example.test/b"]},
        )

    assert mock_post.call_count == 1
    mock_increment_counter.assert_called_once_with(
        "conserver.link.webhook.post_failures",
        attributes={"link.name": "webhook"},
    )


@pytest.mark.parametrize("status_code", [302, 400, 404, 500, 503])
@patch("links.webhook.requests.post")
@patch("links.webhook.increment_counter")
@patch("links.webhook.VconRedis")
def test_run_raises_on_non_2xx_response_by_default(mock_vcon_redis, mock_increment_counter, mock_post, status_code):
    mock_vcon_redis.return_value.get_vcon.return_value = _mock_vcon()
    response = MagicMock(status_code=status_code, text="nope")
    mock_post.return_value = response

    with pytest.raises(requests.HTTPError) as excinfo:
        run(
            "test-uuid",
            "webhook",
            opts={"webhook-urls": ["https://example.test/a", "https://example.test/b"]},
        )

    assert excinfo.value.response is response
    # The first failure stops the loop, as a connection error does.
    assert mock_post.call_count == 1
    mock_increment_counter.assert_called_once_with(
        "conserver.link.webhook.http_errors",
        attributes={"link.name": "webhook"},
    )


@patch("links.webhook.requests.post")
@patch("links.webhook.increment_counter")
@patch("links.webhook.VconRedis")
def test_run_continues_on_non_2xx_when_fail_on_http_error_false(mock_vcon_redis, mock_increment_counter, mock_post):
    mock_vcon_redis.return_value.get_vcon.return_value = _mock_vcon()
    mock_post.side_effect = [
        MagicMock(status_code=500, text="bad gateway"),
        MagicMock(status_code=200, text="ok"),
    ]

    result = run(
        "test-uuid",
        "webhook",
        opts={
            "webhook-urls": ["https://example.test/a", "https://example.test/b"],
            "fail_on_http_error": False,
        },
    )

    assert result == "test-uuid"
    assert [c.args[0] for c in mock_post.call_args_list] == [
        "https://example.test/a",
        "https://example.test/b",
    ]
    mock_increment_counter.assert_called_once_with(
        "conserver.link.webhook.http_errors",
        attributes={"link.name": "webhook"},
    )


@pytest.mark.parametrize("status_code", [200, 201, 202, 204, 299])
@patch("links.webhook.requests.post")
@patch("links.webhook.increment_counter")
@patch("links.webhook.VconRedis")
def test_run_accepts_any_2xx_response(mock_vcon_redis, mock_increment_counter, mock_post, status_code):
    mock_vcon_redis.return_value.get_vcon.return_value = _mock_vcon()
    mock_post.return_value = MagicMock(status_code=status_code, text="")

    result = run(
        "test-uuid",
        "webhook",
        opts={"webhook-urls": ["https://example.test/a"]},
    )

    assert result == "test-uuid"
    mock_increment_counter.assert_not_called()
