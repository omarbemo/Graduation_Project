"""Pulls pending orders off the queue, processes each one and writes an order record."""
import json
import logging
import os

from azure.storage.queue import QueueClient
from azure.cosmos import CosmosClient

from utils.strings import normalize_sku

log = logging.getLogger(__name__)


def get_queue() -> QueueClient:
    return QueueClient.from_connection_string(os.environ["ORDERS_QUEUE_CONN"], "orders-incoming")


def get_container():
    client = CosmosClient.from_connection_string(os.environ["ORDERS_DB_CONN"])
    return client.get_database_client("shop").get_container_client("order-records")


def process_order(message_body: str) -> dict:
    order = json.loads(message_body)
    items = [{"sku": normalize_sku(i["sku"]), "qty": i["qty"]} for i in order["items"]]
    return {"id": order["id"], "customer": order["customer"], "items": items, "status": "processed"}


def drain_orders_queue(batch_size: int = 16) -> int:
    """Process one batch of messages from the orders queue and persist an order record for each."""
    queue, container = get_queue(), get_container()
    count = 0
    for message in queue.receive_messages(max_messages=batch_size):
        record = process_order(message.content)
        container.upsert_item(record)
        queue.delete_message(message)
        count += 1
    log.info("processed %d orders", count)
    return count
