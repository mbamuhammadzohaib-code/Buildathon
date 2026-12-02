from decimal import Decimal, ROUND_HALF_UP


def round_pkr(amount: Decimal) -> Decimal:
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
