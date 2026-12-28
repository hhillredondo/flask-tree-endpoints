# In-memory graph for the API, run as a sidecar on localhost. Durability comes
# from the API saving each changed tree to S3 (see graph_store/).
FROM tinkerpop/gremlin-server:3.7.3

COPY tinkergraph.properties conf/trees-graph.properties
COPY gremlin-server.yaml conf/trees.yaml
COPY init.groovy scripts/trees-init.groovy

# The stock entrypoint rewrites `host:` to the eth0 address, which would expose
# the server on the task's network interface. Start the server script directly.
ENTRYPOINT ["bin/gremlin-server.sh"]
CMD ["conf/trees.yaml"]
