"""Convert one tree (partition) between the graph and a JSON-ready document."""

from gremlin_python.process.traversal import Direction, T

FORMAT_VERSION = 1
PARTITION_PROPERTY = "_partitionKey"
IMPORT_BATCH_SIZE = 500


def export_tree(g, partition_key: str) -> dict:
    vertex_maps = g.V().has(PARTITION_PROPERTY, partition_key).elementMap().toList()
    edge_maps = g.E().has(PARTITION_PROPERTY, partition_key).elementMap().toList()
    return tree_document(partition_key, vertex_maps, edge_maps)


def tree_document(partition_key: str, vertex_maps: list, edge_maps: list) -> dict:
    vertices = [
        {"id": str(m[T.id]), "label": m[T.label], "properties": _properties(m)}
        for m in vertex_maps
    ]
    edges = [
        {
            "id": str(m[T.id]),
            "label": m[T.label],
            "out": str(m[Direction.OUT][T.id]),
            "in": str(m[Direction.IN][T.id]),
            "properties": _properties(m),
        }
        for m in edge_maps
    ]
    return {
        "format": FORMAT_VERSION,
        "partitionKey": partition_key,
        "vertices": sorted(vertices, key=lambda v: v["id"]),
        "edges": sorted(edges, key=lambda e: e["id"]),
    }


def import_tree(g, document: dict) -> None:
    """Load a tree document into the graph, keeping the original element ids."""
    if document.get("format") != FORMAT_VERSION:
        raise ValueError(f"Unsupported snapshot format: {document.get('format')}")
    # merge_v/merge_e build elements from injected maps: a short traversal per batch,
    # which the server handles far faster than one long chain of addV/addE steps.
    for batch in _chunks(vertex_maps(document)):
        g.inject(batch).unfold().merge_v().iterate()
    for batch in _chunks(edge_maps(document)):
        g.inject(batch).unfold().merge_e().iterate()


def vertex_maps(document: dict) -> list:
    return [{T.id: v["id"], T.label: v["label"], **v["properties"]} for v in document["vertices"]]


def edge_maps(document: dict) -> list:
    return [
        {T.id: e["id"], T.label: e["label"], Direction.OUT: e["out"], Direction.IN: e["in"], **e["properties"]}
        for e in document["edges"]
    ]


def count_tree(g, partition_key: str) -> tuple:
    vertices = g.V().has(PARTITION_PROPERTY, partition_key).count().next()
    edges = g.E().has(PARTITION_PROPERTY, partition_key).count().next()
    return vertices, edges


def _properties(element_map: dict) -> dict:
    return {key: value for key, value in element_map.items() if isinstance(key, str)}


def _chunks(items: list):
    for start in range(0, len(items), IMPORT_BATCH_SIZE):
        yield items[start:start + IMPORT_BATCH_SIZE]
