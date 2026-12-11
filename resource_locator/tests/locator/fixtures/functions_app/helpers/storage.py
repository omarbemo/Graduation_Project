import os

from azure.storage.blob import BlobServiceClient

CONTAINER_NAME = "uploads"


def get_container_client():
    """Return a client for the uploads container."""
    service = BlobServiceClient.from_connection_string(os.environ["STORAGE_CONNECTION"])
    return service.get_container_client(CONTAINER_NAME)


def save_blob(name: str, data: bytes) -> str:
    """Upload data as a blob and return its name."""
    get_container_client().upload_blob(name, data, overwrite=True)
    return name
