"""End-to-end against the real Gremlin Server sidecar image: the API's routes, saving to
(fake) S3, and restoring after the sidecar restarts.

Needs Docker and the sidecar image:
    docker build -t flask-tree-gremlin:local gremlin
    GREMLIN_IT=1 pytest tests/integration
"""

import hashlib
import importlib
import os
import socket
import subprocess
import time
import uuid
from contextlib import ExitStack
from unittest.mock import MagicMock, patch
from urllib.parse import quote

import pytest
from botocore.exceptions import ClientError
from flask import g as request_ctx

pytestmark = pytest.mark.skipif(os.getenv("GREMLIN_IT") != "1", reason="set GREMLIN_IT=1 to run against the sidecar")

IMAGE = os.getenv("GREMLIN_IT_IMAGE", "flask-tree-gremlin:local")
CONTAINER = "trees-gremlin-it"
PORT = 8182
USER_ID = str(uuid.uuid4())
TREE_ID = str(uuid.uuid4())
PK = f"{USER_ID}_{TREE_ID}"
HEADERS = {"Authorization": "Bearer it", "X-Partition-Key": PK}


class FakeS3:
    """In-memory stand-in for the S3 calls graph_store makes, with the same ETag preconditions."""

    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, IfMatch=None, IfNoneMatch=None, **_):
        current = self.objects.get(Key)
        if (IfNoneMatch == "*" and current) or (IfMatch and (not current or current[1] != IfMatch)):
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        etag = f'"{hashlib.md5(Body).hexdigest()}"'
        self.objects[Key] = (Body, etag)
        return {"ETag": etag}

    def get_object(self, Bucket, Key):
        body = self.objects[Key][0]
        return {"Body": MagicMock(read=lambda: body)}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def get_paginator(self, _):
        objects = self.objects
        return MagicMock(paginate=lambda Bucket, Prefix: [
            {"Contents": [{"Key": k, "ETag": v[1]} for k, v in objects.items() if k.startswith(Prefix)]}
        ])


def _start_sidecar():
    subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)
    subprocess.run(["docker", "run", "-d", "--name", CONTAINER, "--network", "host", IMAGE], check=True, capture_output=True)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", PORT)) == 0:
                return
        time.sleep(0.5)
    raise RuntimeError("Gremlin Server sidecar did not start")


def _load_app(fake_s3):
    """Import the real app (real Gremlin connection) with persistence pointed at fake_s3."""
    with patch.dict(os.environ, {"GREMLIN_ENDPOINT": "127.0.0.1", "GREMLIN_PORT": str(PORT),
                                 "GRAPH_SNAPSHOT_BUCKET": "it-bucket", "GRAPH_SNAPSHOT_PREFIX": "it/",
                                 "S3_MEDIA_BUCKET": ""}), \
         patch("graph_store.s3_store.create_client", return_value=fake_s3):
        import app as app_module
        return importlib.reload(app_module)


def _authenticate():
    request_ctx.current_user = {"user_id": USER_ID, "email": "it@example.com", "username": "it"}
    return True, request_ctx.current_user


@pytest.fixture()
def api():
    """(test client, app module, fake S3) with auth, roles, editor lock and ACL stubbed out."""
    fake_s3 = FakeS3()
    _start_sidecar()
    lock = {"treeId": TREE_ID, "lockOwner": USER_ID, "expiresAt": int(time.time()) + 300}
    acl = MagicMock(list_roles_for_user=MagicMock(return_value=[]), list_roles=MagicMock(return_value=[]))
    with ExitStack() as stack:
        for target, kwargs in [
            ("auth.middleware.authenticate_request", {"side_effect": _authenticate}),
            ("roles.middleware.get_user_role", {"return_value": "owner"}),
            ("editor_lock.middleware.get_editor_lock", {"return_value": lock}),
            ("composed.trees.create_tree.acl_store", {"new": acl}),
            ("composed.trees.delete_tree.acl_store", {"new": acl}),
            ("composed.trees.create_tree.is_limit_exempt", {"return_value": True}),
        ]:
            stack.enter_context(patch(target, **kwargs))
        app_module = _load_app(fake_s3)
        yield app_module.app.test_client(), app_module, fake_s3
    subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)


def _person(name, gender, year, **extra):
    return {"name": name, "surname": "Test", "gender": gender, "description": "d", "born": f"{year}-01-01T00:00:00Z",
            "died": None, "pic": "https://example.com/a.png", "photos": "https://example.com/p", **extra}


def _ok(resp):
    assert resp.status_code in (200, 201), resp.get_data(as_text=True)
    return resp.get_json()


def _build_family(client):
    """Root + spouse + two children + root's father. Returns {name: id}."""
    root = _ok(client.post("/trees", headers=HEADERS, json={"tree_id": TREE_ID, **_person("Root", "male", 1970)}))
    root_id = root["member"]["id"]
    _ok(client.post("/spouse", headers=HEADERS, json={"spouse_id": root_id, "married": "1995-01-01T00:00:00Z",
                                                      "divorced": None, **_person("Wife", "female", 1971)}))
    _ok(client.post("/child", headers=HEADERS, json={"parent_id": root_id, **_person("KidA", "male", 1998)}))
    _ok(client.post("/child", headers=HEADERS, json={"parent_id": root_id, **_person("KidB", "female", 2001)}))
    _ok(client.post("/parent", headers=HEADERS, json={"child_id": root_id, **_person("Dad", "male", 1940)}))
    return {m["name"]: m["id"] for m in _ok(client.get("/members", headers=HEADERS))}


def _relations(client, member_id):
    return _ok(client.get(f"/memberDirectRelations?id={quote(member_id)}", headers=HEADERS))


def test_routes_work_and_every_write_is_saved(api):
    client, _, fake_s3 = api
    ids = _build_family(client)
    assert sorted(ids) == ["Dad", "KidA", "KidB", "Root", "Wife"]

    kid = _relations(client, ids["KidA"])
    assert len(kid["parents"]) == 2
    assert [(s["name"], s["siblingType"]) for s in kid["siblings"]] == [("KidB", "full")]

    _ok(client.put("/member", headers=HEADERS, json={"id": ids["Root"], "member_id": ids["Root"], "name": "Renamed"}))
    assert _ok(client.get(f"/member?id={quote(ids['Root'])}", headers=HEADERS))["name"] == "Renamed"

    refused = client.delete("/member", headers=HEADERS, json={"member_id": ids["Root"]})
    assert refused.status_code >= 400 and "disconnect" in refused.get_data(as_text=True)
    _ok(client.delete("/member", headers=HEADERS, json={"member_id": ids["KidB"]}))

    saved = fake_s3.objects[f"it/trees/{PK}.json"][0].decode()
    assert "Renamed" in saved and "KidB" not in saved

    _ok(client.delete("/trees", headers=HEADERS))
    assert _ok(client.get("/members", headers=HEADERS)) == []
    assert fake_s3.objects == {}


def test_tree_survives_sidecar_restart(api):
    from graph_store.restore import restore

    client, app_module, fake_s3 = api
    ids = _build_family(client)
    before = _relations(client, ids["Root"])

    _start_sidecar()
    trees, vertices, edges = restore(app_module.create_gremlin_connection(), fake_s3, "it-bucket", "it/")
    assert (trees, vertices) == (1, 5) and edges > 0

    client = _load_app(fake_s3).app.test_client()
    assert {m["name"]: m["id"] for m in _ok(client.get("/members", headers=HEADERS))} == ids
    assert _relations(client, ids["Root"]) == before
