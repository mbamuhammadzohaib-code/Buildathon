from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal, get_args

from pydantic import BaseModel

from .agent.extraction import parse_extracted_bill
from .engine.ics_builder import PAKISTAN
from .models import CriticalField, DemoId, ExtractedBill, Provider


class DemoPreset(BaseModel):
    id: DemoId
    provider: Provider
    label: str
    prompt: str
    action: Literal["split", "reminder", "dispute"]
    extra_units_delta: Decimal = Decimal(0)


DEMO_PRESETS = {
    "normal": DemoPreset(
        id="normal", provider="sngpl", label="Split a gas bill",
        prompt="Split this month’s gas bill equally between Ali, Noor, and Sara.", action="split",
    ),
    "cliff": DemoPreset(
        id="cliff", provider="lesco", label="Check the 200-unit cliff",
        prompt="What will 15 extra units cost? Remind me before the sample bill is due.",
        action="reminder", extra_units_delta=Decimal(15),
    ),
    "meter-mismatch": DemoPreset(
        id="meter-mismatch", provider="ke", label="Dispute a meter reading",
        prompt="My meter reads 5,158 but the bill says 5,185. Draft a billing complaint.", action="dispute",
    ),
}

_BILLS = {
    "normal": {
        "consumer_ref": "DEMO00003",
        "meter_reading_prev": "1,175.03", "meter_reading_curr": "1,231.03",
        "gas_volume_hm3": "0.571", "gas_gcv": "1,050", "gas_mmbtu": "2.128", "gas_pressure_factor": "1.0197",
        "line_items": {"energy_cost": "545.24", "fixed_charges": "600", "meter_rent": "40", "gst": "213.34"},
        "payable_within_due_date": "Rs. 1,400", "payable_after_due_date": "Rs. 1,500",
    },
    "cliff": {
        "consumer_ref": "DEMO00002", "units_consumed": "194", "sanctioned_load_kw": 2,
        "meter_reading_prev": "6,340", "meter_reading_curr": "6,534",
        "line_items": {"energy_cost": "2,276.94", "fixed_charges": "600", "gst": "517.85", "electricity_duty": "34.15"},
        "payable_within_due_date": "Rs. 3,429", "payable_after_due_date": "Rs. 3,579",
    },
    "meter-mismatch": {
        "consumer_ref": "DEMO00001", "units_consumed": "185", "sanctioned_load_kw": 2,
        "meter_reading_prev": "5,000", "meter_reading_curr": "5,185",
        "line_items": {"energy_cost": "2,159.85", "fixed_charges": "600", "gst": "496.77", "electricity_duty": "32.40"},
        "payable_within_due_date": "Rs. 3,289", "payable_after_due_date": "Rs. 3,439",
    },
}


def demo_bill(demo_id: DemoId, *, today: date | None = None) -> tuple[ExtractedBill, Decimal | None]:
    today = today or datetime.now(PAKISTAN).date()
    month_start = max(today.replace(day=1), date(2026, 4, 1))
    billing = month_start - timedelta(days=1)
    provider = DEMO_PRESETS[demo_id].provider
    if provider == "sngpl":
        past_units = ("0.518", "0.465", "0.411", "0.298", "0.365", "0.491")
    else:
        past_units = (175, 187, 169, 156, 166, 159)
    history = []
    prior = billing.replace(day=1)
    for historic_units in past_units:
        prior = (prior - timedelta(days=1)).replace(day=1)
        history.append({"month": prior, "units": historic_units})
    bill = parse_extracted_bill({
        **_BILLS[demo_id], "provider": provider, "billing_month": billing,
        "due_date": (today + timedelta(days=7)).strftime("%d-%b-%Y"), "tariff_category": "protected",
        "six_month_history": list(reversed(history)), "line_items_complete": True,
        "confidence": dict.fromkeys(get_args(CriticalField), "high"),
    })
    actual = Decimal(5158) if demo_id == "meter-mismatch" else None
    return bill, actual
