"""Saving trees to S3 after writes, and refusing to serve once a save has failed."""

from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError
from flask import jsonify

from graph_store import persistence, s3_store
from graph_store.restore import restore
from tests.conftest import FAKE_PARTITION_KEY

TREE = {"format": 1, "partitionKey": FAKE_PARTITION_KEY, "vertices": [{"id": "m1"}], "edges": []}
CHANGED_TREE = {**TREE, "vertices": [{"id": "m1"}, {"id": "m2"}]}
EMPTY_TREE = {**TREE, "vertices": []}


@pytest.fixture()
def s3(app):
    """Enable persistence against a mocked S3 client; restore the disabled state afterwards."""
    client = MagicMock(name="s3")
    client.put_object.return_value = {"ETag": '"v1"'}
    saved = dict(persistence._state)
    persistence._state.update(client=client, bucket="snapshots", prefix="dev/", etags={}, poisoned=False)
    yield client
    persistence._state.clear()
    persistence._state.update(saved)


def _update(client, headers, status=200):
    def fake_handler(g, data):
        return jsonify({"id": "m1"}), status

    with patch("app.update_member_query", side_effect=fake_handler):
        return client.put("/member", headers=headers, json={"id": "m1", "name": "New"})


@pytest.fixture()
def editor(mock_auth, mock_partition, mock_role_editor, mock_editor_lock_held):
    yield


class TestSaving:
    def test_write_saves_tree_before_responding(self, client, s3, editor, partition_headers):
        with patch.object(persistence, "export_tree", side_effect=[TREE, CHANGED_TREE]):
            first = _update(client, partition_headers)
            second = _update(client, partition_headers)

        assert first.status_code == second.status_code == 200
        create, update = s3.put_object.call_args_list
        assert create.kwargs["Key"] == f"dev/trees/{FAKE_PARTITION_KEY}.json"
        assert create.kwargs["IfNoneMatch"] == "*"
        assert update.kwargs["IfMatch"] == '"v1"'

    def test_reads_are_not_saved(self, client, s3, editor, partition_headers):
        def fake_get(g, data):
            return jsonify({"id": "m1"}), 200

        with patch("app.get_member_query", side_effect=fake_get), patch.object(persistence, "export_tree") as export:
            client.get("/member?id=m1", headers=partition_headers)

        export.assert_not_called()
        s3.put_object.assert_not_called()

    def test_unchanged_tree_is_not_uploaded_again(self, client, s3, editor, partition_headers):
        persistence._state["etags"][FAKE_PARTITION_KEY] = s3_store.content_etag(s3_store.encode_tree(TREE))
        with patch.object(persistence, "export_tree", return_value=TREE):
            resp = _update(client, partition_headers)

        assert resp.status_code == 200
        s3.put_object.assert_not_called()

    def test_failed_request_that_changed_the_graph_is_still_saved(self, client, s3, editor, partition_headers):
        with patch.object(persistence, "export_tree", return_value=TREE):
            resp = _update(client, partition_headers, status=500)

        assert resp.status_code == 500
        s3.put_object.assert_called_once()

    def test_emptied_tree_is_deleted(self, client, s3, editor, partition_headers):
        persistence._state["etags"][FAKE_PARTITION_KEY] = '"v1"'
        with patch.object(persistence, "export_tree", return_value=EMPTY_TREE):
            resp = _update(client, partition_headers)

        assert resp.status_code == 200
        s3.delete_object.assert_called_once_with(Bucket="snapshots", Key=f"dev/trees/{FAKE_PARTITION_KEY}.json")
        assert FAKE_PARTITION_KEY not in persistence._state["etags"]

    def test_trees_marked_dirty_outside_the_request_partition_are_saved(self, client, s3, mock_auth, auth_headers):
        other = "user-x_tree-x"

        def fake_delete_account(g):
            persistence.mark_dirty(other)
            return jsonify({"message": "Account deleted"}), 200

        with patch("app.delete_account", side_effect=fake_delete_account), \
             patch.object(persistence, "export_tree", return_value={**TREE, "partitionKey": other}) as export:
            resp = client.delete("/account", headers=auth_headers)

        assert resp.status_code == 200
        assert export.call_args.args[1] == other
        assert s3.put_object.call_args.kwargs["Key"] == f"dev/trees/{other}.json"


class TestFailedSave:
    def test_conflict_poisons_the_process(self, client, s3, editor, partition_headers):
        s3.put_object.side_effect = ClientError(
            {"Error": {"Code": "PreconditionFailed"}, "ResponseMetadata": {"HTTPStatusCode": 412}}, "PutObject"
        )
        with patch.object(persistence, "export_tree", return_value=TREE):
            resp = _update(client, partition_headers)

        assert resp.status_code == 503
        assert client.get("/").status_code == 503
        assert client.get("/members", headers=partition_headers).status_code == 503


class TestRestore:
    def test_refuses_a_graph_that_already_has_data(self):
        graph = MagicMock()
        graph.V.return_value.limit.return_value.hasNext.return_value = True
        with pytest.raises(RuntimeError):
            restore(graph, MagicMock(), "snapshots", "dev/")

    def test_incomplete_tree_fails_the_restore(self):
        graph = MagicMock()
        graph.V.return_value.limit.return_value.hasNext.return_value = False
        with patch("graph_store.restore.s3_store.list_trees", return_value={FAKE_PARTITION_KEY: '"v1"'}), \
             patch("graph_store.restore.s3_store.get_tree", return_value=TREE), \
             patch("graph_store.restore.import_tree"), \
             patch("graph_store.restore.count_tree", return_value=(0, 0)):
            with pytest.raises(RuntimeError, match="expected"):
                restore(graph, MagicMock(), "snapshots", "dev/")
