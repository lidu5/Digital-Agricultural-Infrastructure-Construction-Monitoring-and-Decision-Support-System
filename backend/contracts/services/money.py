from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal('0.01')


def money(value):
    """Round to 2 decimals, half-up. All ETB amounts go through here."""
    if not isinstance(value, Decimal):
        value = Decimal(str(value))
    return value.quantize(CENT, rounding=ROUND_HALF_UP)
