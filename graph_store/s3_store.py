"""One S3 object per tree, written with ETag checks so a second writer cannot overwrite silently."""

import hashlib
import json
import os

import boto3

_TREES_DIR = "trees/"
_SUFFIX = ".json"


def snapshot_location():
    """(bucket, prefix) from the environment; bucket is None when persistence is disabled."""
    return os.getenv("GRAPH_SNAPSHOT_BUCKET") or None, os.getenv("GRAPH_SNAPSHOT_PREFIX", "")


def tree_key(prefix: str, partition_key: str) -> str:
    return f"{prefix}{_TREES_DIR}{partition_key}{_SUFFIX}"


def partition_key_from(prefix: str, key: str):
    head = f"{prefix}{_TREES_DIR}"
    if not key.startswith(head) or not key.endswith(_SUFFIX):
        return None
    return key[len(head):-len(_SUFFIX)] or None


def list_trees(client, bucket: str, prefix: str) -> dict:
    """{partition_key: etag} for every saved tree."""
    etags = {}
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=f"{prefix}{_TREES_DIR}"):
        for obj in page.get("Contents", []):
            partition_key = partition_key_from(prefix, obj["Key"])
            if partition_key:
                etags[partition_key] = obj["ETag"]
    return etags


def get_tree(client, bucket: str, prefix: str, partition_key: str) -> dict:
    response = client.get_object(Bucket=bucket, Key=tree_key(prefix, partition_key))
    return json.loads(response["Body"].read())


def encode_tree(document: dict) -> bytes:
    """Deterministic bytes, so an unchanged tree encodes identically."""
    return json.dumps(document, separators=(",", ":"), sort_keys=True).encode()


def content_etag(body: bytes) -> str:
    """The ETag S3 assigns to a single-part, SSE-S3 upload of `body`."""
    return f'"{hashlib.md5(body).hexdigest()}"'


def put_tree(client, bucket: str, prefix: str, partition_key: str, body: bytes, etag) -> str:
    """Write a tree and return its new ETag. Fails with 412 if the object changed since `etag`
    (or, for a new tree, if it already exists)."""
    condition = {"IfMatch": etag} if etag else {"IfNoneMatch": "*"}
    response = client.put_object(
        Bucket=bucket,
        Key=tree_key(prefix, partition_key),
        Body=body,
        ContentType="application/json",
        **condition,
    )
    return response["ETag"]


def delete_tree(client, bucket: str, prefix: str, partition_key: str) -> None:
    client.delete_object(Bucket=bucket, Key=tree_key(prefix, partition_key))


def create_client():
    return boto3.client("s3", region_name=os.getenv("AWS_REGION"))
