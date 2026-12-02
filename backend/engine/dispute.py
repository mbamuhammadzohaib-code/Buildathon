from urllib.parse import quote, urlencode

from pydantic import BaseModel

from ..errors import ServiceError
from ..models import DisputeRequest, PROVIDER_NAMES
from .bill_auditor import AuditReport
from .slab_calculator import usage_amount


_BILLING_EMAILS = {"lesco": "ccms@pitc.com.pk", "ke": "customer.care@ke.com.pk", "sngpl": "billing@sngpl.com.pk"}


class DisputeDraft(BaseModel):
    subject: str
    text_en: str
    text_ur: str
    mailto_url: str


def draft_dispute_message(request: DisputeRequest, audit: AuditReport) -> DisputeDraft:
    bill = request.bill
    needed = ("provider", "consumer_ref", "billing_month")
    if any(getattr(bill, field) is None or field in audit.confirmation_fields for field in needed):
        raise ServiceError(422, "dispute_bill_details_required", "Confirm the provider, consumer reference, and billing month.")
    findings = [finding for finding in audit.findings if finding.severity == "review"]
    if not findings and not request.user_reason:
        raise ServiceError(422, "dispute_reason_required", "Enter what you want the utility to review.")

    provider = PROVIDER_NAMES[bill.provider]
    subject = f"Billing review request — {bill.billing_month} — {bill.consumer_ref}"
    lines_en = [f"Dear {provider} Billing Team,", "", "Please review my utility bill.",
                f"Consumer reference — {bill.consumer_ref}", f"Billing month — {bill.billing_month}"]
    lines_ur = [f"محترم {provider} بلنگ ٹیم،", "", "برائے مہربانی میرے بل کا جائزہ لیں۔",
                f"صارف کا حوالہ نمبر — {bill.consumer_ref}", f"بل کا مہینہ — {bill.billing_month}"]
    usage = usage_amount(bill)
    unit = "Hm³" if bill.provider == "sngpl" else "kWh"
    field = "gas_volume_hm3" if bill.provider == "sngpl" else "units_consumed"
    if usage is not None and field not in audit.confirmation_fields:
        lines_en.append(f"Billed consumption — {usage:f} {unit}")
        lines_ur.append(f"بل میں درج استعمال — {usage:f} {unit}")
    if bill.payable_within_due_date is not None and "payable_within_due_date" not in audit.confirmation_fields:
        lines_en.append(f"Amount payable — PKR {bill.payable_within_due_date:,.2f}")
        lines_ur.append(f"واجب الادا رقم — {bill.payable_within_due_date:,.2f} روپے")
    for finding in findings:
        details_en = details_ur = ""
        if finding.expected is not None and finding.observed is not None:
            details_en = f" Expected {finding.expected:f}, recorded {finding.observed:f}."
            details_ur = f" متوقع {finding.expected:f}، درج شدہ {finding.observed:f}۔"
        lines_en.append(f"- {finding.message}{details_en}")
        lines_ur.append(f"- {finding.message_ur}{details_ur}")
    if request.user_reason:
        lines_en.append(f"My concern — {request.user_reason}")
        lines_ur.append(f"میرا مسئلہ — {request.user_reason}")
    lines_en.extend(["", "Please verify the records, explain the charges, and correct the bill if needed.", "Thank you."])
    lines_ur.extend(["", "براہ کرم ریکارڈ کی تصدیق کریں، رقم کی وضاحت کریں اور ضرورت ہو تو بل درست کریں۔", "شکریہ۔"])
    text_en = "\n".join(lines_en)
    params = urlencode({"subject": subject, "body": "\r\n".join(lines_en)}, quote_via=quote)
    return DisputeDraft(subject=subject, text_en=text_en, text_ur="\n".join(lines_ur),
                        mailto_url=f"mailto:{_BILLING_EMAILS[bill.provider]}?{params}")
