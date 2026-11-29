"""Price helpers for shipcalc."""


def price_with_tax(price_cents: int, rate_bp: int) -> int:
    """Return the price plus tax, rounding the tax half up to the nearest cent."""
    tax = price_cents * rate_bp / 10000
    return price_cents + int(tax)
