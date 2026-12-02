import re
from datetime import date
from decimal import Decimal


_DIGITS = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬−", "01234567890123456789.,-", "\u200e\u200f\u061c"
)
_AMOUNT = re.compile(
    r"[+-]?(?:(?:\d+|\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})+,\d{3})(?:\.\d+)?|\.\d+)",
    re.ASCII,
)
_CURRENCY = r"(?:\b(?:PKR|Rs)\.?|روپے)"
_BLANK = {"", "-", "–", "—", "n/a", "null"}
_MONTHS = {
    name: number
    for number, names in enumerate((
        "jan january جنوری", "feb february فروری", "mar march مارچ", "apr april اپریل",
        "may مئی", "jun june جون", "jul july جولائی", "aug august اگست",
        "sep sept september ستمبر", "oct october اکتوبر", "nov november نومبر",
        "dec december دسمبر",
    ), 1)
    for name in names.split()
}


def parse_decimal(value: object, *, currency: bool = False) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError("Enter a number.")
    if not isinstance(value, str):
        result = Decimal(str(value))
        if not result.is_finite():
            raise ValueError("Enter a finite number.")
        return result
    value = value.translate(_DIGITS).strip()
    if value.casefold() in _BLANK:
        return None
    negative = value.startswith("(") and value.endswith(")")
    if negative:
        value = value[1:-1].strip()
    if currency:
        value = re.sub(rf"^{_CURRENCY}\s*|\s*{_CURRENCY}$", "", value, flags=re.I).strip()
        value = re.sub(r"\s*/-$", "", value)
    if len(value) > 40 or not _AMOUNT.fullmatch(value) or (negative and value[0] in "+-"):
        raise ValueError("Enter a number with valid digit grouping.")
    result = Decimal(value.replace(",", ""))
    return -result if negative else result


def _parse_parts(value: object) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value.isoformat().split("-")
    if not isinstance(value, str):
        raise ValueError("Enter a calendar date.")
    value = value.translate(_DIGITS).strip().casefold()
    if value in _BLANK:
        return None
    return re.split(r"[-/.\s]+", value) if len(value) <= 40 else []


def _month(value: str) -> int:
    return int(value) if value.isascii() and value.isdigit() else _MONTHS[value]


def _year(value: str) -> int:
    if not value.isascii() or not value.isdigit() or len(value) not in (2, 4):
        raise ValueError("Use a two- or four-digit year.")
    return int(value) if len(value) == 4 else 2000 + int(value)


def parse_date(value: object) -> date | None:
    parts = _parse_parts(value)
    if parts is None:
        return None
    try:
        first, month, last = parts
        year, day = (first, last) if len(first) == 4 else (last, first)
        return date(_year(year), _month(month), int(day))
    except (ValueError, KeyError) as exc:
        raise ValueError("Use YYYY-MM-DD or a Pakistani day-first date such as 05-Dec-2026.") from exc


def parse_billing_month(value: object) -> str | None:
    parts = _parse_parts(value)
    if parts is None:
        return None
    try:
        if len(parts) == 3:
            month = parse_date(value)
        else:
            first, last = parts
            year, label = (first, last) if len(first) == 4 and first.isdigit() else (last, first)
            month = date(_year(year), _month(label), 1)
        return month.isoformat()[:7]
    except (ValueError, KeyError) as exc:
        raise ValueError("Use YYYY-MM or a month and year such as Dec-2026.") from exc


def parse_consumer_ref(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Send the consumer reference as text to preserve leading zeros.")
    value = value.translate(_DIGITS).strip()
    if value.casefold() in _BLANK:
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 -]{0,39}", value):
        raise ValueError("Enter the printed consumer reference using letters and digits.")
    return re.sub(r"[ -]+", "", value).upper()
