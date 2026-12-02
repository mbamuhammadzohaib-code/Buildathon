import json
from collections.abc import Iterator
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from ..demo_samples import demo_bill
from ..engine.bill_auditor import AuditReport, add_tariff_findings, verify_bill_sanity
from ..engine.slab_calculator import Projection, audit_and_project_slabs, usage_amount
from ..errors import ServiceError
from ..models import AnalyzeRequest, CriticalField, ExtractedBill, PROVIDER_NAMES


class BilingualSummary(BaseModel):
    en: str
    ur: str


class AnalysisResult(BaseModel):
    status: Literal["complete", "needs_confirmation", "projection_unavailable"]
    bill: ExtractedBill
    actual_meter_reading: Decimal | None = None
    audit: AuditReport
    projection: Projection | None = None
    projection_error: dict[str, str] | None = None
    summary: BilingualSummary


Event = tuple[str, BaseModel | dict[str, object]]


def format_sse(event: Event) -> str:
    kind, payload = event
    data = payload.model_dump_json() if isinstance(payload, BaseModel) else json.dumps(payload, ensure_ascii=False)
    return f"event: {kind}\ndata: {data}\n\n"


def _summarize(bill: ExtractedBill, audit: AuditReport, projection: Projection | None) -> BilingualSummary:
    if audit.confirmation_fields:
        return BilingualSummary(en="Please review the highlighted bill fields so I can explain the charges.",
                                ur="بل کی وضاحت کے لیے نشان زدہ معلومات کی تصدیق کریں۔")
    name = PROVIDER_NAMES[bill.provider]
    amount = bill.payable_within_due_date
    usage = usage_amount(bill)
    unit_en, unit_ur = ("Hm³ of gas", "گھریلو گیس کے ایچ ایم کیوب") if bill.provider == "sngpl" else ("kWh", "یونٹ")
    en = [f"{name} billed {usage:f} {unit_en}."]
    ur = [f"{name} کے بل میں {usage:f} {unit_ur} استعمال درج ہے۔"]
    if amount is not None:
        en.append(f"The amount due is {amount:,.2f} rupees.")
        ur.append(f"بل {amount:,.2f} روپے ہے۔")
    if bill.due_date is not None:
        en.append(f"Pay by {bill.due_date:%d %B}.")
        ur.append(f"ادائیگی کی آخری تاریخ {bill.due_date:%d-%m-%Y} ہے۔")
    review = next((finding for finding in audit.findings if finding.severity == "review"), None)
    if review:
        en.append(review.message)
        ur.append(review.message_ur)
    elif projection and projection.crosses_protected_cliff:
        delta = projection.subtotal_delta if projection.subtotal_delta is not None else projection.energy_cost_delta
        en.append(f"Your scenario crosses the protected limit and adds {delta:,.2f} rupees before tax and adjustments.")
        ur.append(f"اس صورت میں پروٹیکٹڈ حد پار ہو گی اور ٹیکس اور ایڈجسٹمنٹ سے پہلے {delta:,.2f} روپے بڑھیں گے۔")
    elif projection and projection.safe_units is not None and projection.safe_units <= 15:
        en.append(f"You have {projection.safe_units:f} units of room before crossing the protected limit.")
        ur.append(f"پروٹیکٹڈ حد تک {projection.safe_units:f} یونٹ باقی ہیں۔")
    elif bill.line_items.fpa:
        en.append(f"The fuel price adjustment is {bill.line_items.fpa:,.2f} rupees.")
        ur.append(f"ایندھن کی قیمت کی ایڈجسٹمنٹ {bill.line_items.fpa:,.2f} روپے ہے۔")
    return BilingualSummary(en=" ".join(en), ur=" ".join(ur))


def bill_events(
    bill: ExtractedBill, delta: Decimal, actual: Decimal | None, confirmed: set[CriticalField],
) -> Iterator[Event]:
    audit_tool = "verify_bill_sanity"
    yield "tool_call", {"tool": audit_tool}
    audit = verify_bill_sanity(bill, actual, confirmed)
    yield "tool_result", {"tool": audit_tool, "result": audit.model_dump(mode="json")}
    projection = None
    error = None
    status = "complete"
    if audit.confirmation_fields:
        status = "needs_confirmation"
        yield "needs_confirmation", {"fields": audit.confirmation_fields}
    else:
        projection_tool = "audit_and_project_slabs"
        yield "tool_call", {"tool": projection_tool}
        try:
            projection = audit_and_project_slabs(bill, delta)
        except ServiceError as exc:
            status = "projection_unavailable"
            error = exc.as_dict()
            yield "tool_result", {"tool": projection_tool, "error": error}
        else:
            add_tariff_findings(bill, audit, projection)
            yield "tool_result", {"tool": projection_tool, "result": projection.model_dump(mode="json")}
    yield "final_response", AnalysisResult(
        status=status, bill=bill, actual_meter_reading=actual, audit=audit, projection=projection, projection_error=error,
        summary=_summarize(bill, audit, projection),
    )


def analysis_events(request: AnalyzeRequest) -> Iterator[Event]:
    bill, actual = request.bill, request.actual_meter_reading
    if request.demo_id is not None:
        yield "tool_call", {"tool": "load_demo_bill"}
        bill, sample_reading = demo_bill(request.demo_id)
        if actual is None:
            actual = sample_reading
        yield "tool_result", {"tool": "load_demo_bill", "result": bill.model_dump(mode="json")}
    yield from bill_events(bill, request.extra_units_delta, actual, request.confirmed_fields)
