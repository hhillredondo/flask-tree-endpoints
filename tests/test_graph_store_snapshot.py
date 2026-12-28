"""Tree snapshot format and S3 key handling."""

from unittest.mock import MagicMock

import pytest
from gremlin_python.process.traversal import Direction, T

from graph_store import s3_store
from graph_store.snapshot import FORMAT_VERSION, edge_maps, import_tree, tree_document, vertex_maps

PK = "user-1_tree-1"


def test_tree_document_keeps_ids_labels_and_properties_sorted_by_id():
    vertices = [
        {T.id: "v2", T.label: "_Member", "name": "Bob", "_partitionKey": PK},
        {T.id: "v1", T.label: "_Member", "name": "Ann", "_partitionKey": PK},
    ]
    edges = [{
        T.id: "e1", T.label: "spouse", "married": "1990-01-01T00:00:00Z", "_partitionKey": PK,
        Direction.OUT: {T.id: "v1", T.label: "_Member"}, Direction.IN: {T.id: "v2", T.label: "_Member"},
    }]

    document = tree_document(PK, vertices, edges)

    assert document["format"] == FORMAT_VERSION
    assert document["partitionKey"] == PK
    assert [v["id"] for v in document["vertices"]] == ["v1", "v2"]
    assert document["vertices"][0] == {
        "id": "v1", "label": "_Member", "properties": {"name": "Ann", "_partitionKey": PK},
    }
    assert document["edges"] == [{
        "id": "e1", "label": "spouse", "out": "v1", "in": "v2",
        "properties": {"married": "1990-01-01T00:00:00Z", "_partitionKey": PK},
    }]


def test_import_maps_round_trip_the_document():
    vertices = [{T.id: "v1", T.label: "_Member", "name": "Ann", "_partitionKey": PK},
                {T.id: "v2", T.label: "_Member", "name": "Bob", "_partitionKey": PK}]
    edges = [{T.id: "e1", T.label: "parent", "_partitionKey": PK,
              Direction.OUT: {T.id: "v1", T.label: "_Member"}, Direction.IN: {T.id: "v2", T.label: "_Member"}}]
    document = tree_document(PK, vertices, edges)

    assert vertex_maps(document) == vertices
    assert edge_maps(document) == [{T.id: "e1", T.label: "parent", "_partitionKey": PK,
                                    Direction.OUT: "v1", Direction.IN: "v2"}]


def test_import_rejects_unknown_format():
    with pytest.raises(ValueError):
        import_tree(MagicMock(), {"format": 99, "vertices": [], "edges": []})


def test_tree_key_round_trip():
    key = s3_store.tree_key("prod/", PK)
    assert key == f"prod/trees/{PK}.json"
    assert s3_store.partition_key_from("prod/", key) == PK
    assert s3_store.partition_key_from("prod/", "dev/trees/x.json") is None
    assert s3_store.partition_key_from("prod/", "prod/trees/x.txt") is None


def test_list_trees_maps_partition_keys_to_etags():
    client = MagicMock()
    client.get_paginator.return_value.paginate.return_value = [
        {"Contents": [{"Key": f"dev/trees/{PK}.json", "ETag": '"a"'}, {"Key": "dev/trees/other", "ETag": '"b"'}]},
        {},
    ]
    assert s3_store.list_trees(client, "bucket", "dev/") == {PK: '"a"'}


def test_put_tree_creates_only_when_absent_and_updates_only_when_unchanged():
    client = MagicMock()
    client.put_object.return_value = {"ETag": '"new"'}

    assert s3_store.put_tree(client, "bucket", "dev/", PK, b"{}", None) == '"new"'
    assert client.put_object.call_args.kwargs["IfNoneMatch"] == "*"

    s3_store.put_tree(client, "bucket", "dev/", PK, b"{}", '"old"')
    assert client.put_object.call_args.kwargs["IfMatch"] == '"old"'
    assert "IfNoneMatch" not in client.put_object.call_args.kwargs


def test_encoding_is_deterministic():
    a = {"partitionKey": PK, "vertices": [{"id": "v1", "properties": {"b": 1, "a": 2}}], "edges": []}
    b = {"edges": [], "vertices": [{"properties": {"a": 2, "b": 1}, "id": "v1"}], "partitionKey": PK}
    assert s3_store.encode_tree(a) == s3_store.encode_tree(b)
    assert s3_store.content_etag(b"{}") == '"99914b932bd37a50b983c5e7c90ae93b"'
