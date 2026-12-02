from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, field_validator, model_validator

from .engine.parsers import parse_billing_month, parse_consumer_ref, parse_date, parse_decimal


Provider = Literal["lesco", "ke", "sngpl"]
Category = Literal["protected", "unprotected", "lifeline", "tou", "domestic", "unsupported"]
Confidence = Literal["high", "medium", "low"]
CriticalField = Literal[
    "provider", "consumer_ref", "billing_month", "due_date", "tariff_category",
    "units_consumed", "gas_volume_hm3", "six_month_history", "payable_within_due_date",
]
DemoId = Literal["normal", "cliff", "meter-mismatch"]
Language = Literal["en", "ur"]

Money = Annotated[Decimal, Field(max_digits=13, decimal_places=2), BeforeValidator(
    lambda value: parse_decimal(value, currency=True)
)]
NonnegativeMoney = Annotated[Money, Field(ge=0)]
Measure = Annotated[Decimal, Field(ge=0, max_digits=13, decimal_places=6), BeforeValidator(parse_decimal)]
PositiveMeasure = Annotated[Measure, Field(gt=0)]
UsageDelta = Annotated[Decimal, Field(max_digits=9, decimal_places=6), BeforeValidator(parse_decimal)]
BillDate = Annotated[date, BeforeValidator(parse_date), Field(ge=date(1900, 1, 1), le=date(2199, 12, 31))]
BillingMonth = Annotated[str, BeforeValidator(parse_billing_month)]
ConsumerRef = Annotated[str, BeforeValidator(parse_consumer_ref)]


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MonthlyUsage(InputModel):
    month: BillingMonth
    units: Measure


class LineItems(InputModel):
    energy_cost: Money | None = None
    fixed_charges: Money | None = None
    meter_rent: Money | None = None
    fpa: Money | None = None
    qtr_adj: Money | None = None
    fc_surcharge: Money | None = None
    nj_surcharge: Money | None = None
    gst: Money | None = None
    electricity_duty: Money | None = None
    income_tax: Money | None = None
    tv_fee: Money | None = None
    municipal_tax: Money | None = None
    arrears: Money | None = None
    credits: Money | None = None
    other_charges: Money | None = None


class ExtractedBill(InputModel):
    provider: Provider | None = None
    consumer_ref: ConsumerRef | None = None
    billing_month: BillingMonth | None = None
    due_date: BillDate | None = None
    tariff_date: BillDate | None = None
    tariff_category: Category | None = None
    meter_reading_prev: Measure | None = None
    meter_reading_curr: Measure | None = None
    meter_multiplier: PositiveMeasure | None = None
    meter_rollover: PositiveMeasure | None = None
    units_consumed: Measure | None = None
    peak_units: Measure | None = None
    off_peak_units: Measure | None = None
    sanctioned_load_kw: PositiveMeasure | None = None
    max_demand_kw: Measure | None = None
    gas_volume_hm3: Measure | None = None
    gas_mmbtu: Measure | None = None
    gas_gcv: PositiveMeasure | None = None
    gas_pressure_factor: PositiveMeasure | None = None
    six_month_history: list[MonthlyUsage] = Field(default_factory=list, max_length=6)
    line_items: LineItems = Field(default_factory=LineItems)
    line_items_complete: bool = False
    payable_within_due_date: Money | None = None
    payable_after_due_date: Money | None = None
    confidence: dict[CriticalField, Confidence] = Field(default_factory=dict)


class AnalyzeRequest(InputModel):
    bill: ExtractedBill | None = None
    demo_id: DemoId | None = None
    extra_units_delta: UsageDelta = Decimal(0)
    actual_meter_reading: Measure | None = None
    confirmed_fields: set[CriticalField] = Field(default_factory=set)

    @model_validator(mode="after")
    def check_source(self):
        if (self.bill is None) == (self.demo_id is None):
            raise ValueError("Provide either bill or demo_id.")
        return self


class MemberShareRule(InputModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60, pattern=r"^[^\r\n]+$")]
    fixed_offset: Money = Decimal(0)
    weight: Measure | None = None


class SplitRequest(InputModel):
    total_amount: NonnegativeMoney
    members: list[MemberShareRule] = Field(min_length=1, max_length=100)
    mode: Literal["equal", "fixed", "sub_meter"] = "equal"


class DisputeRequest(InputModel):
    bill: ExtractedBill
    actual_meter_reading: Measure | None = None
    confirmed_fields: set[CriticalField] = Field(default_factory=set)
    user_reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""


class ReminderRequest(InputModel):
    provider: Provider
    consumer_ref: ConsumerRef
    due_date: BillDate
    amount: NonnegativeMoney
    offset_days: list[Annotated[int, Field(strict=True, ge=1, le=365)]] = Field(
        default_factory=lambda: [3, 1], min_length=1, max_length=10
    )
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def check_confirmation(cls, value):
        if value is not True:
            raise ValueError("Confirm the reminder before scheduling it.")
        return value


class SpeechRequest(InputModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    language: Language = "ur"


class AnalyzeAction(InputModel):
    action: Literal["analyze"]
    request: AnalyzeRequest


class DemoRequest(InputModel):
    demo_id: DemoId


class DemoAction(InputModel):
    action: Literal["demo"]
    request: DemoRequest


class SplitAction(InputModel):
    action: Literal["split"]
    request: SplitRequest


class DisputeAction(InputModel):
    action: Literal["dispute"]
    request: DisputeRequest


class ReminderAction(InputModel):
    action: Literal["reminder"]
    request: ReminderRequest


ChatAction = Annotated[AnalyzeAction | DemoAction | SplitAction | DisputeAction | ReminderAction, Field(discriminator="action")]

PROVIDER_NAMES: dict[Provider, str] = {"lesco": "LESCO", "ke": "K-Electric", "sngpl": "SNGPL"}
