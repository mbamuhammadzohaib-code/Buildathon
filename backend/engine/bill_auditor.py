from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from ..models import CriticalField, ExtractedBill
from .money import round_pkr
from .slab_calculator import Projection, previous_usage, usage_amount


class Finding(BaseModel):
    code: str
    message: str
    message_ur: str
    severity: Literal["review", "info"] = "review"
    expected: Decimal | None = None
    observed: Decimal | None = None


class AuditReport(BaseModel):
    findings: list[Finding]
    confirmation_fields: list[CriticalField]
    line_items_sum: Decimal | None
    line_items_checked: bool


def _meter_findings(bill: ExtractedBill, actual: Decimal | None, usage_ok: bool) -> list[Finding]:
    findings = []
    previous, current = bill.meter_reading_prev, bill.meter_reading_curr
    if bill.tariff_category == "tou" or bill.peak_units is not None or bill.off_peak_units is not None:
        return findings
    if actual is not None and current is not None and actual < current:
        findings.append(Finding(
            code="meter_overread", message="The reading you provided is lower than the bill's current reading.",
            message_ur="آپ کی بتائی گئی میٹر ریڈنگ بل کی موجودہ ریڈنگ سے کم ہے۔",
            expected=actual, observed=current,
        ))
    if previous is None or current is None:
        return findings
    span = current - previous
    if bill.meter_rollover is not None and max(current, previous) >= bill.meter_rollover:
        findings.append(Finding(
            code="invalid_meter_rollover", message="A reading exceeds the meter's rollover range.",
            message_ur="میٹر کی ریڈنگ درج کردہ زیادہ سے زیادہ حد سے باہر ہے۔",
        ))
        return findings
    if span < 0 and bill.meter_rollover is None:
        findings.append(Finding(
            code="meter_reading_decreased", message="The meter reading went down. Check for a reset or rollover.",
            message_ur="میٹر ریڈنگ کم ہوئی ہے۔ دیکھیں کہ میٹر بدلا ہے یا صفر سے دوبارہ شروع ہوا ہے۔",
            expected=previous, observed=current,
        ))
        return findings
    if span < 0:
        span += bill.meter_rollover
    if bill.provider == "sngpl":
        if bill.gas_pressure_factor is None:
            return findings
        expected = span * bill.gas_pressure_factor / 100
        tolerance = Decimal("0.002")
    else:
        expected = span * (bill.meter_multiplier or 1)
        tolerance = Decimal(0)
    units = usage_amount(bill)
    if usage_ok and units is not None and abs(expected - units) > tolerance:
        findings.append(Finding(
            code="meter_units_mismatch", message="The meter readings do not match the billed consumption.",
            message_ur="میٹر کی ریڈنگ سے نکلا استعمال بل میں درج استعمال سے مختلف ہے۔",
            expected=expected, observed=units,
        ))
    return findings


def verify_bill_sanity(
    bill: ExtractedBill, actual_meter_reading: Decimal | None = None,
    confirmed_fields: set[CriticalField] | None = None,
) -> AuditReport:
    confirmed = confirmed_fields or set()
    low = {field for field, confidence in bill.confidence.items() if confidence == "low" and field not in confirmed}
    usage_field = "gas_volume_hm3" if bill.provider == "sngpl" else "units_consumed"
    required = {field for field in ("provider", "billing_month", "tariff_category") if getattr(bill, field) is None}
    if usage_amount(bill) is None:
        required.add(usage_field)
    if bill.peak_units is not None and bill.off_peak_units is not None and bill.units_consumed is None:
        low.discard("units_consumed")

    findings = []
    if "provider" not in low and bill.provider is not None:
        findings.extend(_meter_findings(bill, actual_meter_reading, usage_field not in low))
    if (bill.peak_units is not None and bill.off_peak_units is not None and bill.units_consumed is not None
            and usage_field not in low and bill.peak_units + bill.off_peak_units != bill.units_consumed):
        findings.append(Finding(
            code="tou_total_mismatch", message="Peak and off-peak units do not add up to the printed total.",
            message_ur="پیک اور آف پیک یونٹوں کا مجموعہ بل میں درج کل یونٹوں سے مختلف ہے۔",
            expected=bill.peak_units + bill.off_peak_units, observed=bill.units_consumed,
        ))
    if bill.provider in ("lesco", "ke") and bill.billing_month and bill.units_consumed is not None and not (
        low & {"provider", "billing_month", "six_month_history", "units_consumed"}
    ):
        usage_history = previous_usage(bill)
        if len(usage_history) == 6:
            average = sum(usage_history) / 6
            if bill.units_consumed >= average * Decimal("1.5") and bill.units_consumed - average >= 30:
                findings.append(Finding(
                    code="usage_spike", message="This month is at least 50% and 30 kWh above the prior six-month average.",
                    message_ur="اس ماہ کا استعمال پچھلے چھ ماہ کے اوسط سے کم از کم 50 فیصد اور 30 یونٹ زیادہ ہے۔",
                    severity="info", expected=round_pkr(average), observed=bill.units_consumed,
                ))

    charges = [value for value in bill.line_items.model_dump().values() if value is not None]
    line_items_sum = round_pkr(sum(charges, Decimal(0))) if charges else None
    line_items_checked = bool(
        charges and bill.line_items_complete and bill.payable_within_due_date is not None
        and "payable_within_due_date" not in low and "provider" not in low and bill.provider is not None
    )
    tolerance = Decimal(5 if bill.provider == "sngpl" else 1)
    if line_items_checked and abs(line_items_sum - bill.payable_within_due_date) > tolerance:
        findings.append(Finding(
            code="line_items_mismatch", message="The complete line items do not match the amount payable by the due date.",
            message_ur="تمام درج شدہ مدات کا مجموعہ مقررہ تاریخ تک واجب الادا رقم سے مختلف ہے۔",
            expected=line_items_sum, observed=bill.payable_within_due_date,
        ))
    if len({row.month for row in bill.six_month_history}) != len(bill.six_month_history):
        findings.append(Finding(
            code="duplicate_history_month", message="Check the repeated month in the usage history.",
            message_ur="استعمال کے ریکارڈ میں ایک ہی ماہ دو بار درج ہے۔",
            severity="info",
        ))
        required.add("six_month_history")
    return AuditReport(findings=findings, confirmation_fields=sorted(required | low), line_items_sum=line_items_sum,
                       line_items_checked=line_items_checked)


def add_tariff_findings(bill: ExtractedBill, audit: AuditReport, projection: Projection) -> None:
    current = projection.current
    expected = current.energy_cost
    printed = bill.line_items.energy_cost
    if printed is not None and abs(printed - expected) > max(Decimal(2), expected / 100):
        audit.findings.append(Finding(
            code="energy_charge_mismatch", message="The printed energy charge differs from the published base-rate estimate.",
            message_ur="بل میں توانائی کی قیمت شائع شدہ بنیادی نرخ کے حساب سے مختلف ہے۔",
            expected=expected, observed=printed,
        ))
    if bill.provider != "sngpl" and bill.tariff_category != "domestic" and current.category != bill.tariff_category:
        audit.findings.append(Finding(
            code="electricity_category_mismatch", message="The printed tariff category differs from the category indicated by usage.",
            message_ur="بل میں درج ٹیرف کیٹیگری استعمال کے حساب سے مختلف ہے۔",
        ))
