from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import ValidationError

from backend.agent.extraction import parse_extracted_bill
from backend.engine.bill_auditor import verify_bill_sanity
from backend.engine.slab_calculator import audit_and_project_slabs
from backend.engine.splitter import calculate_household_split
from backend.errors import ServiceError
from backend.models import ExtractedBill, SplitRequest


@pytest.mark.parametrize("provider", ["lesco", "ke"])
@pytest.mark.parametrize(("units", "price", "safe"), [(199, "2341.99", 1), (200, "2355.00", 0), (201, "6653.10", None)])
def test_protected_boundary(provider, units, price, safe):
    bill = ExtractedBill(provider=provider, billing_month="Nov-2026", tariff_category="protected",
                         units_consumed=units, sanctioned_load_kw=2)
    result = audit_and_project_slabs(bill, Decimal(2))
    assert result.current.energy_cost == Decimal(price)
    assert result.safe_units == safe
    assert result.crosses_protected_cliff is (units <= 200)
    assert result.projected.category == "unprotected"


def test_protection_recovers_after_six_completed_months():
    bill = ExtractedBill(provider="lesco", billing_month="2026-11", tariff_category="unprotected", units_consumed=175,
                         six_month_history=[{"month": f"2026-{month:02}", "units": 210 if month == 5 else 199}
                                            for month in range(5, 11)])
    result = audit_and_project_slabs(bill)
    assert result.current.category == "unprotected"
    assert result.baseline.category == "protected"
    assert result.safe_units == 25


def test_tou_forecast_keeps_observed_peak_share():
    bill = ExtractedBill(provider="ke", billing_month="2026-11", tariff_category="tou", peak_units=40, off_peak_units=100,
                         sanctioned_load_kw=6, max_demand_kw=4)
    result = audit_and_project_slabs(bill, Decimal(14))
    assert result.current.energy_cost == Decimal("5327.00")
    assert result.current.fixed_charges == Decimal("2700.00")
    assert result.energy_cost_delta == Decimal("532.70")
    assert result.safe_units is None


def test_midmonth_tariff_update_requires_a_date():
    bill = ExtractedBill(provider="lesco", billing_month="Feb-2026", tariff_category="protected", units_consumed=200)
    with pytest.raises(ServiceError, match="tariff date"):
        audit_and_project_slabs(bill)
    bill.tariff_date = ExtractedBill(tariff_date="13-Feb-2026").tariff_date
    assert audit_and_project_slabs(bill).tariff.effective_date.isoformat() == "2026-02-12"


def test_gas_minimum_and_monthly_band():
    bill = ExtractedBill(provider="sngpl", billing_month="2026-11", tariff_category="protected",
                         gas_volume_hm3="0.156", gas_gcv=1050)
    quote = audit_and_project_slabs(bill, Decimal("0.75"))
    assert quote.usage_unit == "Hm3"
    assert quote.current.energy_cost == Decimal("186.34")
    assert quote.current.fixed_charges == 600
    assert quote.current.meter_rent == 40
    assert quote.projected.category == "unprotected"
    assert quote.projected.fixed_charges == 1500
    assert not quote.crosses_protected_cliff


def test_gas_single_preceding_slab_and_fixed_charge_boundary():
    bill = ExtractedBill(provider="sngpl", billing_month="2026-11", tariff_category="unprotected",
                         gas_volume_hm3="1.5", gas_mmbtu="4.5")
    quote = audit_and_project_slabs(bill, Decimal("0.000001"))
    assert quote.current.energy_cost == Decimal("5925.00")
    assert quote.current.fixed_charges == 1500
    assert quote.projected.fixed_charges == 3000


def test_audit_keeps_partial_bill_and_handles_rollover_and_credits():
    bill = ExtractedBill(provider="lesco", billing_month="Nov-2026", tariff_category="protected",
                         units_consumed=15, meter_reading_prev=9990, meter_reading_curr=5, meter_rollover=10000,
                         line_items={"energy_cost": "500", "fpa": "(Rs. 25.00)"}, payable_within_due_date="475.00",
                         line_items_complete=True)
    audit = verify_bill_sanity(bill)
    assert audit.line_items_checked and audit.line_items_sum == Decimal("475.00")
    assert not audit.findings
    bill.meter_reading_curr = None
    bill.line_items_complete = False
    bill.payable_within_due_date = Decimal(1000)
    assert not verify_bill_sanity(bill).findings


def test_extraction_normalizes_fields_and_preserves_missing_values():
    bill = parse_extracted_bill({
        "provider": "K-Electric", "tariff_category": "Non-Protected", "consumer_ref": "۰۰۱-۲۳",
        "billing_month": "نومبر ۲۰۲۶", "due_date": "۰۹-دسمبر-۲۰۲۶", "units_consumed": "۲۰۱",
        "payable_within_due_date": "Rs. ۱٬۲۳٬۴۵۶٫۷۰/-", "line_items": {"energy_cost": "unclear", "gst": "12.50"},
        "line_items_complete": True, "confidence": {"provider": "high", "units_consumed": "high", "due_date": "medium"},
    })
    assert bill.consumer_ref == "00123"
    assert bill.billing_month == "2026-11"
    assert bill.due_date.isoformat() == "2026-12-09"
    assert bill.payable_within_due_date == Decimal("123456.70")
    assert bill.line_items.gst == Decimal("12.50")
    assert bill.line_items.energy_cost is None
    assert not bill.line_items_complete
    assert bill.confidence["tariff_category"] == "low"
    assert "due_date" not in verify_bill_sanity(bill).confirmation_fields


@pytest.mark.parametrize("raw", [True, "12,34", float("nan")])
def test_useful_invalid_amount_errors(raw):
    with pytest.raises(ValidationError):
        SplitRequest(total_amount=raw, members=[{"name": "Ali"}])


def test_weighted_split_allocates_all_paisa_and_keeps_text_in_url():
    request = SplitRequest(total_amount="100", mode="sub_meter", members=[
        {"name": "علی & عمر", "weight": "3.5", "fixed_offset": "0.01"},
        {"name": "Noor", "weight": "3.5"}, {"name": "Sara", "weight": "1.5"},
    ])
    split = calculate_household_split(request)
    assert sum(share.amount for share in split.shares) == Decimal("100.00")
    assert split.shares[0].amount > split.shares[1].amount
    assert parse_qs(urlsplit(split.whatsapp_url).query)["text"] == [split.whatsapp_text]


def test_zero_weights_and_negative_fixed_shares_are_rejected():
    with pytest.raises(ServiceError, match="positive weight"):
        calculate_household_split(SplitRequest(total_amount=10, mode="sub_meter", members=[{"name": "A", "weight": 0}]))
    with pytest.raises(ServiceError, match="every member"):
        calculate_household_split(SplitRequest(total_amount=10, mode="fixed", members=[
            {"name": "A", "fixed_offset": -25}, {"name": "B"},
        ]))
