"""Small string helpers."""


def normalize_sku(sku: str) -> str:
    return sku.strip().upper().replace(" ", "-")


def slugify(text: str) -> str:
    return "-".join(text.lower().split())
