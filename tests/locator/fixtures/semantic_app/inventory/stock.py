"""Warehouse stock levels and reorder thresholds."""

REORDER_LEVEL = 25


def adjust_stock(levels: dict[str, int], sku: str, delta: int) -> int:
    levels[sku] = levels.get(sku, 0) + delta
    return levels[sku]


def needs_reorder(levels: dict[str, int], sku: str) -> bool:
    return levels.get(sku, 0) < REORDER_LEVEL
