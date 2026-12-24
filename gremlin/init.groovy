// Every tree read filters on _partitionKey; without these indexes each one scans the whole graph.
graph.createIndex('_partitionKey', Vertex.class)
graph.createIndex('_partitionKey', Edge.class)

def globals = [:]
globals << [g : traversal().withEmbedded(graph)]
