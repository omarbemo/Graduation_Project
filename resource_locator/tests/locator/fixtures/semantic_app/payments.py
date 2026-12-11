"""Payment capture and refunds for issued invoices."""


def capture_payment(invoice_id: str, amount: float, card_token: str) -> dict:
    if amount <= 0:
        raise ValueError("amount must be positive")
    return {"invoice": invoice_id, "amount": amount, "card": card_token[-4:], "state": "captured"}


def refund_payment(payment: dict, amount: float) -> dict:
    return {**payment, "refunded": amount, "state": "refunded"}
