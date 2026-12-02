import re
from collections.abc import Mapping
from typing import get_args

from pydantic import ValidationError

from ..errors import ServiceError
from ..models import CriticalField, ExtractedBill, LineItems, MonthlyUsage
from ..engine.parsers import parse_billing_month


_PROVIDERS = {
    "lesco": "lesco", "lahoreelectricsupplycompany": "lesco",
    "ke": "ke", "kelectric": "ke", "kesc": "ke",
    "sngpl": "sngpl", "suinortherngaspipelines": "sngpl", "suinortherngaspipelineslimited": "sngpl",
}
_CATEGORIES = {
    "protected": "protected", "dompg": "protected",
    "nonprotected": "unprotected", "unprotected": "unprotected", "domnpg": "unprotected",
    "lifeline": "lifeline", "tou": "tou", "timeofuse": "tou", "a1b": "tou",
    "domestic": "domestic", "residential": "domestic", "a1a": "domestic", "a1": "domestic",
    "unsupported": "unsupported", "commercial": "unsupported", "industrial": "unsupported",
    "agricultural": "unsupported", "rlng": "unsupported", "prepaid": "unsupported", "netmetering": "unsupported",
    "a2": "unsupported", "a2a": "unsupported", "a2b": "unsupported", "b1": "unsupported", "b2": "unsupported",
}


def _key(value: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def _read_line_items(raw: Mapping) -> tuple[LineItems, bool]:
    fields = LineItems.model_fields
    nested = raw.get("line_items")
    complete = raw.get("line_items_complete") is True and (nested is None or isinstance(nested, Mapping))
    charges = {key: raw[key] for key in fields if key in raw}
    if isinstance(nested, Mapping):
        charges.update({key: nested[key] for key in fields if key in nested})
    try:
        return LineItems.model_validate(charges), complete
    except ValidationError as error:
        for issue in error.errors():
            charges.pop(issue["loc"][0], None)
        return LineItems.model_validate(charges), False


def _read_history(raw: object, billing_month: object) -> tuple[list[MonthlyUsage], bool]:
    if not isinstance(raw, list):
        return [], False
    history = []
    valid = True
    try:
        cutoff = parse_billing_month(billing_month)
    except ValueError:
        cutoff = None
    for row in raw:
        try:
            value = MonthlyUsage.model_validate(row)
        except ValidationError:
            valid = False
            continue
        if cutoff is None or value.month < cutoff:
            history.append(value)
    return sorted(history, key=lambda row: row.month)[-6:], valid


def parse_extracted_bill(raw: object) -> ExtractedBill:
    if not isinstance(raw, Mapping):
        raise ServiceError(502, "invalid_extraction", "The photo service returned an unreadable result. Try manual entry.")
    data = {key: raw[key] for key in ExtractedBill.model_fields if key in raw and key != "confidence"}
    if "payable_within_due_date" not in data:
        data["payable_within_due_date"] = raw.get("total_payable")
    data["provider"] = _PROVIDERS.get(_key(data.get("provider")))
    data["tariff_category"] = _CATEGORIES.get(_key(data.get("tariff_category")))
    data["line_items"], data["line_items_complete"] = _read_line_items(raw)
    history = raw.get("six_month_history", raw.get("history_6m"))
    data["six_month_history"], history_valid = _read_history(history, data.get("billing_month"))
    try:
        bill = ExtractedBill.model_validate(data)
    except ValidationError as error:
        for issue in error.errors():
            data.pop(issue["loc"][0], None)
        bill = ExtractedBill.model_validate(data)

    confidence = raw.get("confidence")
    confidence = confidence if isinstance(confidence, Mapping) else {}
    fields = set(get_args(CriticalField))
    fields.discard("units_consumed" if bill.provider == "sngpl" else "gas_volume_hm3")
    for field in sorted(fields):
        level = confidence.get(field)
        if field == "payable_within_due_date":
            level = confidence.get(field, confidence.get("total_payable"))
        if field == "six_month_history":
            level = confidence.get(field, confidence.get("history_6m")) if history_valid else "low"
        value = getattr(bill, field)
        if value is None or value == [] or level not in ("high", "medium"):
            level = "low"
        bill.confidence[field] = level
    return bill
