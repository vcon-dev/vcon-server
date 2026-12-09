"""Elasticsearch storage indexes a vCon whose first dialog has no ``start``."""

from unittest.mock import MagicMock, patch

from storage import elasticsearch as es_storage
from vcon import Vcon


def test_save_indexes_dialog_without_start_member():
    """core-04 does not require ``start`` on every dialog (inline text, for
    one); indexing must carry started_at as null rather than raise KeyError."""
    vcon = Vcon.build_new()
    vcon.add_dialog({"type": "text", "body": "hello"})
    es = MagicMock()
    opts = {**es_storage.default_options, "url": "http://es.invalid", "username": "u", "password": "p"}
    # The module's ``elasticsearch`` name is the client package, or, when that
    # package is not installed, this storage package itself (it shares the
    # name): replace it whole rather than patch an attribute that may not exist.
    client_package = MagicMock(Elasticsearch=MagicMock(return_value=es))
    with patch.object(es_storage, "elasticsearch", client_package), \
            patch.object(es_storage, "VconRedis") as redis_cls:
        redis_cls.return_value.get_vcon.return_value = vcon
        es_storage.save(vcon.uuid, opts)

    dialog_calls = [c for c in es.index.call_args_list if c.kwargs["index"] == "vcon_dialog"]
    assert len(dialog_calls) == 1
    document = dialog_calls[0].kwargs["document"]
    assert document["started_at"] is None
    assert document["vcon_id"] == vcon.uuid
