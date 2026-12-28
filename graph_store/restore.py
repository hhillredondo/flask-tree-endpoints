"""Load every saved tree into an empty graph. Run once per task, before the API starts:

    python -m graph_store.restore
"""

import logging
import sys
import time

from gremlin_connection import create_gremlin_connection

from . import s3_store
from .snapshot import count_tree, import_tree

logger = logging.getLogger("graph_store.restore")


def restore(g, client, bucket: str, prefix: str) -> tuple:
    """Return (trees, vertices, edges) loaded. Raises if the graph is not empty or a tree loads incompletely."""
    if g.V().limit(1).hasNext():
        raise RuntimeError("Refusing to restore into a graph that already has data")

    trees = vertices = edges = 0
    for partition_key in s3_store.list_trees(client, bucket, prefix):
        document = s3_store.get_tree(client, bucket, prefix, partition_key)
        import_tree(g, document)
        expected = (len(document["vertices"]), len(document["edges"]))
        loaded = count_tree(g, partition_key)
        if loaded != expected:
            raise RuntimeError(f"Tree {partition_key}: loaded {loaded} (vertices, edges), expected {expected}")
        trees, vertices, edges = trees + 1, vertices + expected[0], edges + expected[1]
    return trees, vertices, edges


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    bucket, prefix = s3_store.snapshot_location()
    if not bucket:
        logger.error("GRAPH_SNAPSHOT_BUCKET is not set")
        return 1
    started = time.monotonic()
    trees, vertices, edges = restore(create_gremlin_connection(), s3_store.create_client(), bucket, prefix)
    logger.info(
        "Restored %d trees (%d vertices, %d edges) from s3://%s/%s in %.1fs",
        trees, vertices, edges, bucket, prefix, time.monotonic() - started,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
