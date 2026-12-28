"""Save the trees a write request touched to S3 before the response goes out.

Saving happens whatever the outcome of the request, because a handler can change
the graph and still fail; unchanged trees are not re-uploaded. If a save fails, the
graph holds changes S3 does not, so the process stops serving (503 on every route,
health check included) until ECS replaces the task and the graph is restored from
S3. Assumes a single worker process: the ETag map below is per process.
"""

import logging
from functools import wraps

from flask import g as request_ctx
from flask import jsonify, make_response, request

from partition.middleware import get_current_partition

from . import s3_store
from .snapshot import export_tree

logger = logging.getLogger(__name__)

_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

_state = {"graph": None, "client": None, "bucket": None, "prefix": "", "etags": {}, "poisoned": False}


def init_app(app, graph) -> None:
    bucket, prefix = s3_store.snapshot_location()
    _state.update(graph=graph, bucket=bucket, prefix=prefix, etags={}, poisoned=False, client=None)
    if bucket:
        _state["client"] = s3_store.create_client()
        _state["etags"] = s3_store.list_trees(_state["client"], bucket, prefix)
        logger.info("Graph persistence enabled: %d trees in s3://%s/%s", len(_state["etags"]), bucket, prefix)
    else:
        logger.warning("GRAPH_SNAPSHOT_BUCKET is not set: graph changes will not be saved")
    app.before_request(_refuse_when_poisoned)


def mark_dirty(partition_key: str) -> None:
    """Save this tree after the request, for writes outside the request's own partition."""
    if not hasattr(request_ctx, "dirty_partitions"):
        request_ctx.dirty_partitions = set()
    request_ctx.dirty_partitions.add(partition_key)


def persists_graph(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not _state["bucket"] or request.method not in _WRITE_METHODS:
            return view(*args, **kwargs)
        try:
            response = view(*args, **kwargs)
        except Exception:
            _save_touched_trees()
            raise
        if not _save_touched_trees():
            return _unavailable()
        return response

    return wrapper


def _save_touched_trees() -> bool:
    try:
        for partition_key in _partitions_to_save():
            _save(partition_key)
        return True
    except Exception:
        _state["poisoned"] = True
        logger.exception("Saving the graph to S3 failed; refusing requests until the task is replaced")
        return False


def _partitions_to_save() -> set:
    partitions = set(getattr(request_ctx, "dirty_partitions", set()))
    current = get_current_partition()
    if current:
        partitions.add(current)
    return partitions


def _save(partition_key: str) -> None:
    client, bucket, prefix, etags = _state["client"], _state["bucket"], _state["prefix"], _state["etags"]
    document = export_tree(_state["graph"], partition_key)
    if document["vertices"]:
        body = s3_store.encode_tree(document)
        etag = etags.get(partition_key)
        if etag != s3_store.content_etag(body):
            etags[partition_key] = s3_store.put_tree(client, bucket, prefix, partition_key, body, etag)
    elif partition_key in etags:
        s3_store.delete_tree(client, bucket, prefix, partition_key)
        del etags[partition_key]


def _refuse_when_poisoned():
    if _state["poisoned"]:
        return _unavailable()
    return None


def _unavailable():
    return make_response(jsonify({"error": "Service temporarily unavailable"}), 503)
