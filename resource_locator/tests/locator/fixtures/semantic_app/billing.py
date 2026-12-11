"""Invoice and tax calculations for completed orders."""

TAX_RATE = 0.2


def invoice_total(line_items: list[dict]) -> float:
    subtotal = sum(i["unit_price"] * i["qty"] for i in line_items)
    return round(subtotal * (1 + TAX_RATE), 2)


def format_invoice_number(order_id: str) -> str:
    return f"INV-{order_id.upper()}"
