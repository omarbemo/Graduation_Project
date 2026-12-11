"""Aggregate monthly sales figures for the finance team."""
from collections import defaultdict


def totals_by_month(rows: list[dict]) -> dict[str, float]:
    out: dict[str, float] = defaultdict(float)
    for r in rows:
        out[r["date"][:7]] += r["amount"]
    return dict(out)
