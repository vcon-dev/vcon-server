import json
import os

from fastapi.testclient import TestClient
from vcon_fixture import generate_mock_vcon
import pytest
from unittest.mock import AsyncMock, patch
import api
from datetime import datetime
from settings import CONSERVER_API_TOKEN, CONSERVER_HEADER_NAME

# Set default values for testing if not set
CONSERVER_API_TOKEN = CONSERVER_API_TOKEN or "default_token"
CONSERVER_HEADER_NAME = CONSERVER_HEADER_NAME or "X-API-Token"

since_str = datetime.now().isoformat()


@pytest.fixture(autouse=True)
def disable_storage_fallbacks():
    # These tests exercise the API's Redis-backed lifecycle. Disabling external
    # storage backends keeps them fast and avoids unrelated network noise.
    with patch.object(api.Configuration, "get_storages", return_value={}):
        yield


def post_vcon(vcon):
    # Use the TestClient to make requests to the app.
    with TestClient(app=api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
        response = client.post("/vcon", json=vcon)
        assert response.status_code == 201
        print("response: {}".format(response))
        return response


@pytest.mark.anyio
def test_api_vcon_lifecycle():
    # Write a dozen vcons
    test_vcon = generate_mock_vcon()
    post_vcon(test_vcon)

    # Read the vcon back using the test client
    with TestClient(api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
        response = client.get("/vcon/{}".format(test_vcon["uuid"]))
        assert response.status_code == 200
        print("response: {}".format(response))

    # Delete the vcon using the test client
    with TestClient(api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
        response = client.delete("/vcon/{}".format(test_vcon["uuid"]))
        assert response.status_code == 204
        print("response: {}".format(response))

    # Read the vcon back
    with TestClient(api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
        response = client.get("/vcon/{}".format(test_vcon["uuid"]))
        assert response.status_code == 404
        print("response: {}".format(response))


@pytest.mark.anyio
def test_get_vcons():
    vcon_uuids = []
    # Write a dozen vcons and read them back
    for i in range(12):
        test_vcon = generate_mock_vcon()
        post_vcon(test_vcon)
        vcon_uuids.append(test_vcon["uuid"])

    # Read the vcons back using the test client, deleting them as we go
    with TestClient(api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
        # Get the list of vCons from the server
        response = client.get(f"/vcon?since={since_str}")
        assert response.status_code == 200
        print("response: {}".format(response))

        # Take the list of vCons, check to see if they are in the list
        # of vCons we created, and delete them
        vcon_list = response.json()
        for vcon_id in vcon_list:
            assert vcon_id in vcon_uuids
            response = client.delete("/vcon/{}".format(vcon_id))
            assert response.status_code == 204
            print(f"API response for {vcon_id}: {response}")


@pytest.mark.anyio
def test_create_vcon_with_extra_attribute():
    # Write a dozen vcons and read them back

    test_vcon = generate_mock_vcon()
    test_vcon["meta"] = {"foo": "bar"}
    post_vcon(test_vcon)

    # Read the vcon back using the test client
    with TestClient(api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
        response = client.get("/vcon/{}".format(test_vcon["uuid"]))
        assert response.status_code == 200
        assert response.json()["meta"] == {"foo": "bar"}


@pytest.mark.anyio
def test_post_and_get_vcon_round_trips_raw_json_bodies():
    """CON-1111: draft-ietf-vcon-vcon-core-04 §2.3.2 — with encoding "json"
    the body is the JSON value itself (object/array), not a stringified
    copy. A dict lawful_basis attachment body and a list tags attachment
    body must round-trip through POST /vcon + GET /vcon/{uuid} as a dict
    and a list, not JSON strings.
    """
    test_vcon = generate_mock_vcon()
    test_vcon["attachments"] = [
        {
            "purpose": "lawful_basis",
            "body": {
                "lawful_basis": "consent",
                "purpose_grants": [{"purpose": "analysis", "granted": True}],
            },
            "encoding": "json",
        },
        {
            "purpose": "tags",
            "body": ["source:test", "direction:out"],
            "encoding": "json",
        },
    ]
    post_vcon(test_vcon)

    with TestClient(api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
        response = client.get("/vcon/{}".format(test_vcon["uuid"]))
        assert response.status_code == 200
        body = response.json()

    lawful_basis = next(a for a in body["attachments"] if a["purpose"] == "lawful_basis")
    tags = next(a for a in body["attachments"] if a["purpose"] == "tags")

    assert isinstance(lawful_basis["body"], dict)
    assert lawful_basis["body"]["lawful_basis"] == "consent"
    assert lawful_basis["encoding"] == "json"

    assert isinstance(tags["body"], list)
    assert tags["body"] == ["source:test", "direction:out"]
    assert tags["encoding"] == "json"


_INVALID_FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "invalid_fixtures")


@pytest.mark.parametrize("filename", [
    "bad_party_ref.json",
    "bad_duration.json",
    "bad_url.json",
    "bad_mimetype.json",
])
def test_invalid_vcon_rejected(filename):
    """Malformed vCons must be rejected with 422, not silently accepted."""
    with open(os.path.join(_INVALID_FIXTURES_DIR, filename)) as f:
        broken_vcon = json.load(f)
    with TestClient(app=api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
        response = client.post("/vcon", json=broken_vcon)
    assert response.status_code == 422, (
        f"{filename} was unexpectedly accepted: status={response.status_code}, body={response.json()}"
    )


@pytest.mark.anyio
def test_post_vcon_with_ingress_list():
    # Generate a mock vCon
    test_vcon = generate_mock_vcon()

    # Define an ingress list name
    ingress_list_name = "test_ingress_list"

    # Post the vCon with the ingress list
    with TestClient(api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
        response = client.post("/vcon", json=test_vcon, params={"ingress_lists": [ingress_list_name]})
        assert response.status_code == 201
        print("response: {}".format(response))

    # Verify the vCon ID is in the ingress list
    with TestClient(api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
        response = client.get(f"/vcon/egress?egress_list={ingress_list_name}&limit=1")
        assert response.status_code == 200
        vcon_ids = response.json()
        assert test_vcon["uuid"] in vcon_ids
        print("Ingress list contains vCon ID: {}".format(test_vcon["uuid"]))


@pytest.mark.anyio
def test_post_vcon_with_ingress_list_increments_enqueue_counter():
    """The API must count every vCon it pushes onto an ingress list — the
    chain-stall alert uses this counter as its arrivals signal (CON-618)."""
    test_vcon = generate_mock_vcon()
    ingress_list_name = "test_ingress_list_counter"

    with patch("api.increment_counter") as mock_counter:
        with TestClient(api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
            response = client.post(
                "/vcon", json=test_vcon, params={"ingress_lists": [ingress_list_name]}
            )
            assert response.status_code == 201

    mock_counter.assert_called_once_with(
        "conserver.api.count_vcons_enqueued",
        attributes={"ingress_list": ingress_list_name, "source": "new"},
    )


@pytest.mark.anyio
def test_post_vcon_without_ingress_list_skips_enqueue_counter():
    test_vcon = generate_mock_vcon()

    with patch("api.increment_counter") as mock_counter:
        with TestClient(api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
            response = client.post("/vcon", json=test_vcon)
            assert response.status_code == 201

    mock_counter.assert_not_called()


@pytest.mark.anyio
def test_vcon_ingress_bulk_increments_enqueue_counter():
    """POST /vcon/ingress counts every UUID it pushes (source=reingress)."""
    test_vcon = generate_mock_vcon()
    post_vcon(test_vcon)
    ingress_list_name = "test_ingress_bulk_counter"

    with patch("api.increment_counter") as mock_counter:
        with TestClient(api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
            response = client.post(
                "/vcon/ingress",
                json=[test_vcon["uuid"]],
                params={"ingress_list": ingress_list_name},
            )
            assert response.status_code == 204

    mock_counter.assert_called_once_with(
        "conserver.api.count_vcons_enqueued",
        value=1,
        attributes={"ingress_list": ingress_list_name, "source": "reingress"},
    )


@pytest.mark.anyio
def test_external_ingress_increments_enqueue_counter():
    """POST /vcon/external-ingress counts the submitted vCon (source=external)."""
    test_vcon = generate_mock_vcon()
    ingress_list_name = "partner_list"

    with patch.object(
        api.Configuration, "get_ingress_auth", return_value={ingress_list_name: "partner-key"}
    ), patch("api.increment_counter") as mock_counter:
        with TestClient(api.app, headers={CONSERVER_HEADER_NAME: "partner-key"}) as client:
            response = client.post(
                "/vcon/external-ingress",
                json=test_vcon,
                params={"ingress_list": ingress_list_name},
            )
            assert response.status_code == 204

    mock_counter.assert_called_once_with(
        "conserver.api.count_vcons_enqueued",
        attributes={"ingress_list": ingress_list_name, "source": "external"},
    )


@pytest.mark.anyio
def test_dlq_reprocess_increments_enqueue_counter_with_moved_count():
    """POST /dlq/reprocess counts how many items it moved back (source=dlq_reprocess)."""
    ingress_list_name = "test_dlq_counter"

    with patch.object(
        api.queue, "dequeue_dlq_async", new=AsyncMock(side_effect=["uuid-1", "uuid-2", None])
    ), patch.object(api.queue, "enqueue_async", new=AsyncMock()), patch(
        "api.increment_counter"
    ) as mock_counter:
        with TestClient(api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
            response = client.post("/dlq/reprocess", params={"ingress_list": ingress_list_name})
            assert response.status_code == 200
            assert response.json() == 2

    mock_counter.assert_called_once_with(
        "conserver.api.count_vcons_enqueued",
        value=2,
        attributes={"ingress_list": ingress_list_name, "source": "dlq_reprocess"},
    )


@pytest.mark.anyio
def test_dlq_reprocess_empty_dlq_skips_enqueue_counter():
    """An empty DLQ moves nothing and must not emit a zero-count increment."""
    with patch.object(
        api.queue, "dequeue_dlq_async", new=AsyncMock(return_value=None)
    ), patch("api.increment_counter") as mock_counter:
        with TestClient(api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
            response = client.post("/dlq/reprocess", params={"ingress_list": "empty_dlq"})
            assert response.status_code == 200
            assert response.json() == 0

    mock_counter.assert_not_called()


@pytest.mark.anyio
def test_encrypted_vcon_lifecycle():
    # draft-ietf-vcon-vcon-core-05 section 6.3, through real Redis: POST /vcon/encrypted
    # and GET /vcon/{uuid} answer with the bytes that were sent, GET /vcons with the same
    # members, and GET /vcon lists it under the time it was received.
    import uuid as uuid_lib

    vcon_uuid = str(uuid_lib.uuid4())
    encrypted = {
        "protected": "eyJhbGciOiJSU0EtT0FFUCIsImVuYyI6IkEyNTZDQkMtSFM1MTIifQ",
        "unprotected": {"cty": "application/vcon", "uuid": vcon_uuid.replace("-", "").upper()},
        "recipients": [{"encrypted_key": "UGhJT0d4bVp2QmZsZkxzb1Q3d2Z0aXJ1WmJ6Uk1fSWQ"}],
        "iv": "AxY8DCtDaGlsbGljb3RoZQ",
        "ciphertext": "kZ3lW1n0Qb6Xr5mJr0zXy1o3rT2rC4b0F6vJm9L1a8Q-_x7YpH2sK3dN5e",
        "tag": "Mz-VPPyU4RlcuYv1IwIvzw",
    }
    sent = (json.dumps(encrypted, indent=4) + "\n").encode()
    since = datetime.now().isoformat()
    with TestClient(api.app, headers={CONSERVER_HEADER_NAME: CONSERVER_API_TOKEN}) as client:
        response = client.post("/vcon/encrypted", content=sent, headers={"Content-Type": "application/json"})
        assert response.status_code == 201, response.text
        assert response.content == sent
        try:
            response = client.get(f"/vcon/{vcon_uuid}")
            assert response.status_code == 200
            assert response.content == sent
            response = client.get(f"/vcons?vcon_uuids={vcon_uuid}")
            assert response.status_code == 200
            assert response.json() == [encrypted]
            response = client.get(f"/vcon?since={since}")
            assert response.status_code == 200
            assert vcon_uuid in response.json()
            # The unsigned route still refuses it, and says where it goes.
            response = client.post("/vcon", json=encrypted)
            assert response.status_code == 422
            assert "POST /vcon/encrypted" in response.json()["detail"][0]["msg"]
        finally:
            assert client.delete(f"/vcon/{vcon_uuid}").status_code == 204
