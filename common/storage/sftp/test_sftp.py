import json
from typing import ClassVar
from unittest.mock import Mock, patch

import pytest

pytest.importorskip("paramiko")

from storage import sftp  # noqa: E402

OPTIONS = {**sftp.default_options, "url": "sftp.example.com", "path": "/uploads"}


class FakeClient:
    files: ClassVar[dict[str, bytes]] = {}

    @classmethod
    def from_transport(cls, _transport):
        return cls()

    def putfo(self, fl, remotepath, file_size=0, callback=None, confirm=True):
        self.files[remotepath] = fl.read()

    def getfo(self, remotepath, fl):
        fl.write(self.files[remotepath])

    def get(self, remotepath, localpath):
        with open(localpath, "wb") as f:
            f.write(self.files[remotepath])

    def listdir(self, path):
        return [name.removeprefix(f"{path}/") for name in self.files]

    def close(self):
        pass


@pytest.fixture(autouse=True)
def client():
    with (
        patch.object(sftp.paramiko, "Transport"),
        patch.object(sftp.paramiko, "SFTPClient", FakeClient),
        patch.object(FakeClient, "files", {}) as files,
    ):
        yield files


def save(vcon):
    with patch.object(sftp, "VconRedis") as redis:
        redis.return_value.get_vcon.return_value = Mock(dumps=lambda: json.dumps(vcon))
        sftp.save(vcon["uuid"], OPTIONS)


def test_get_returns_the_requested_vcon(client):
    first = {"uuid": "first", "subject": "Ünïcode"}
    second = {"uuid": "second"}
    save(first)
    save(second)

    assert len(client) == 2
    assert sftp.get("first", OPTIONS) == first
    assert sftp.get("second", OPTIONS) == second
    assert sftp.get("third", OPTIONS) is None


def test_get_skips_files_that_are_not_json(client):
    client["/uploads/vcon_1.json"] = json.dumps({"uuid": "first"}).encode()
    client["/uploads/vcon_2.json"] = b"partial upl"

    assert sftp.get("first", OPTIONS) == {"uuid": "first"}
