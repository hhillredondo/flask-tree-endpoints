import logging
import os

from gremlin_python.driver.driver_remote_connection import DriverRemoteConnection
from gremlin_python.process.anonymous_traversal import traversal

logger = logging.getLogger(__name__)


def create_gremlin_connection():
    """Connect to the Gremlin Server sidecar (plain websocket on localhost)."""
    endpoint = os.getenv("GREMLIN_ENDPOINT", "localhost")
    port = int(os.getenv("GREMLIN_PORT", "8182"))
    connection_string = f"ws://{endpoint}:{port}/gremlin"
    logger.info("Connecting to Gremlin Server at %s", connection_string)
    return traversal().withRemote(DriverRemoteConnection(connection_string))
