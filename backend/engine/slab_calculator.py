from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, computed_field

from ..errors import ServiceError
from ..models import ExtractedBill
from .money import round_pkr
from .tariff_data import Band, ElectricityTariff, GasTariff, TariffInfo, get_tariff


PriceCategory = Literal["protected", "unprotected", "lifeline", "tou"]


class PriceQuote(BaseModel):
    usage: Decimal
    category: PriceCategory
    energy_cost: Decimal
    fixed_charges: Decimal | None
    meter_rent: Decimal = Decimal(0)

    @computed_field
    @property
    def subtotal(self) -> Decimal | None:
        if self.fixed_charges is None:
            return None
        return self.energy_cost + self.fixed_charges + self.meter_rent


class Projection(BaseModel):
    tariff: TariffInfo
    usage_unit: Literal["kWh", "Hm3"]
    current: PriceQuote
    baseline: PriceQuote
    projected: PriceQuote
    energy_cost_delta: Decimal
    subtotal_delta: Decimal | None
    safe_units: Decimal | None = None
    crosses_protected_cliff: bool = False
    next_slab_threshold: Decimal | None = None
    winter_average_hm3: Decimal | None = None


def _month_index(month: str) -> int:
    year, number = map(int, month.split("-"))
    return year * 12 + number - 1


def previous_usage(bill: ExtractedBill, months: int = 6) -> list[Decimal]:
    current = _month_index(bill.billing_month)
    history = {row.month: row.units for row in bill.six_month_history}
    return [units for month, units in history.items() if current - months <= _month_index(month) < current]


def winter_average(bill: ExtractedBill) -> Decimal | None:
    year, month = map(int, bill.billing_month.split("-"))
    february = (year if month > 2 else year - 1) * 12 + 1
    winter = {
        _month_index(row.month): row.units for row in bill.six_month_history
        if february - 3 <= _month_index(row.month) <= february
    }
    return sum(winter.values()) / 4 if len(winter) == 4 else None


def usage_amount(bill: ExtractedBill) -> Decimal | None:
    if bill.provider == "sngpl":
        return bill.gas_volume_hm3
    if bill.units_consumed is None and bill.peak_units is not None and bill.off_peak_units is not None:
        return bill.peak_units + bill.off_peak_units
    return bill.units_consumed


def _band_quote(
    bands: tuple[Band, ...], usage: Decimal, *, previous_slab: bool = False,
) -> tuple[Decimal, Band]:
    for index, band in enumerate(bands):
        if band.up_to is None or usage <= band.up_to:
            previous = bands[index - 1] if index and previous_slab else None
            if previous is None:
                return usage * band.rate, band
            return previous.up_to * previous.rate + (usage - previous.up_to) * band.rate, band
    raise ValueError("Usage exceeded the tariff's final band.")


def _electricity_category(
    category: PriceCategory, usage: Decimal, history: list[Decimal], schedule: ElectricityTariff,
) -> PriceCategory:
    limit = schedule.protected[-1].up_to
    if usage > limit or any(value > limit for value in history):
        return "unprotected"
    if category == "lifeline" and max([usage, *history]) <= schedule.lifeline[-1].up_to:
        return "lifeline"
    if category in ("lifeline", "protected") or len(history) == 6:
        return "protected"
    return "unprotected"


def _electricity_quote(
    bill: ExtractedBill, schedule: ElectricityTariff, category: PriceCategory, usage: Decimal,
) -> tuple[PriceQuote, Band]:
    bands = getattr(schedule, category)
    variable, band = _band_quote(bands, usage, previous_slab=category == "protected")
    fixed = Decimal(0)
    if band.fixed:
        fixed = None if bill.sanctioned_load_kw is None else round_pkr(band.fixed * bill.sanctioned_load_kw)
    return PriceQuote(usage=usage, category=category, energy_cost=round_pkr(variable), fixed_charges=fixed), band


def _tou_projection(
    bill: ExtractedBill, schedule: ElectricityTariff, usage: Decimal, projected: Decimal,
) -> Projection:
    if bill.peak_units is None or bill.off_peak_units is None:
        raise ServiceError(422, "tou_breakdown_required", "Enter both peak and off-peak units.")
    if bill.peak_units + bill.off_peak_units != usage:
        raise ServiceError(422, "tou_total_mismatch", "Check the total against the peak and off-peak readings.")
    fixed = None
    if bill.sanctioned_load_kw is not None and bill.max_demand_kw is not None:
        load = max(bill.sanctioned_load_kw / 2, bill.max_demand_kw)
        fixed = round_pkr(schedule.tou_fixed_per_kw * load)
    current = PriceQuote(usage=usage, category="tou", fixed_charges=fixed, energy_cost=round_pkr(
        bill.peak_units * schedule.tou_peak_rate + bill.off_peak_units * schedule.tou_off_peak_rate
    ))
    peak = bill.peak_units * projected / usage if usage else Decimal(0)
    next_cost = round_pkr(peak * schedule.tou_peak_rate + (projected - peak) * schedule.tou_off_peak_rate)
    return _projection(schedule.info, "kWh", current, current, current.model_copy(
        update={"usage": projected, "energy_cost": next_cost}
    ))


def _electricity_projection(
    bill: ExtractedBill, schedule: ElectricityTariff, usage: Decimal, projected: Decimal,
) -> Projection:
    if any(value != value.to_integral_value() for value in (usage, projected)):
        raise ServiceError(422, "whole_kwh_required", "Use whole kWh for electricity usage and changes.")
    if bill.tariff_category == "tou":
        return _tou_projection(bill, schedule, usage, projected)
    history = previous_usage(bill)
    if bill.tariff_category == "domestic" and len(history) < 6 and not any(
        value > schedule.protected[-1].up_to for value in [usage, *history]
    ):
        raise ServiceError(422, "electricity_category_required", "Enter the printed protection status or six prior months.")
    category = bill.tariff_category if bill.tariff_category != "domestic" else "unprotected"
    current_category = _electricity_category(category, usage, history, schedule)
    next_history = [*previous_usage(bill, 5), usage]
    baseline_category = _electricity_category(current_category, usage, next_history, schedule)
    projected_category = _electricity_category(current_category, projected, next_history, schedule)
    current, _ = _electricity_quote(bill, schedule, current_category, usage)
    baseline, band = _electricity_quote(bill, schedule, baseline_category, usage)
    scenario, _ = _electricity_quote(bill, schedule, projected_category, projected)
    eligible = baseline_category in ("protected", "lifeline")
    return _projection(
        schedule.info, "kWh", current, baseline, scenario,
        safe_units=schedule.protected[-1].up_to - usage if eligible else None,
        crosses_protected_cliff=eligible and projected_category == "unprotected",
        next_slab_threshold=band.up_to,
    )


def _gas_quote(
    bill: ExtractedBill, schedule: GasTariff, category: PriceCategory, volume: Decimal, usage: Decimal,
) -> tuple[PriceQuote, Band]:
    if category == "protected" and volume > schedule.protected[-1].up_to:
        category = "unprotected"
    bands = schedule.protected if category == "protected" else schedule.unprotected
    if bill.gas_gcv is not None:
        energy_per_hm3 = bill.gas_gcv / schedule.mmbtu_divisor
    elif usage > 0 and bill.gas_mmbtu:
        energy_per_hm3 = bill.gas_mmbtu / usage
    else:
        raise ServiceError(422, "gas_conversion_required", "Enter the printed GCV or both gas volume and MMBTU.")
    variable, band = _band_quote(bands, volume, previous_slab=volume <= schedule.previous_slab_max_hm3)
    first = bands[0]
    variable = max(variable, first.up_to * first.rate)
    return PriceQuote(
        usage=volume, category=category, energy_cost=round_pkr(variable * energy_per_hm3),
        fixed_charges=round_pkr(band.fixed), meter_rent=round_pkr(schedule.meter_rent),
    ), band


def _projection(
    tariff: TariffInfo, unit: Literal["kWh", "Hm3"], current: PriceQuote, baseline: PriceQuote,
    projected: PriceQuote, **options,
) -> Projection:
    subtotal_delta = None
    if projected.subtotal is not None and baseline.subtotal is not None:
        subtotal_delta = projected.subtotal - baseline.subtotal
    return Projection(
        tariff=tariff, usage_unit=unit, current=current, baseline=baseline, projected=projected,
        energy_cost_delta=projected.energy_cost - baseline.energy_cost, subtotal_delta=subtotal_delta,
        **options,
    )


def audit_and_project_slabs(bill: ExtractedBill, extra_units_delta: Decimal = Decimal(0)) -> Projection:
    usage = usage_amount(bill)
    if bill.provider is None or bill.billing_month is None or bill.tariff_category is None or usage is None:
        raise ServiceError(422, "missing_projection_inputs", "Enter the provider, billing month, tariff category, and usage.")
    if bill.tariff_category == "unsupported":
        raise ServiceError(422, "tariff_unsupported", "Choose a supported domestic residential tariff.")
    projected = usage + extra_units_delta
    if projected < 0:
        raise ServiceError(422, "negative_projected_usage", "Reduce the usage change so projected consumption is at least zero.")
    schedule = get_tariff(bill.provider, bill.billing_month, bill.tariff_date)
    if isinstance(schedule, ElectricityTariff):
        return _electricity_projection(bill, schedule, usage, projected)
    average = winter_average(bill)
    category = bill.tariff_category
    if category == "domestic" and average is not None:
        category = "protected" if average <= schedule.protected[-1].up_to else "unprotected"
    if category not in ("protected", "unprotected"):
        raise ServiceError(422, "gas_category_required", "Enter the printed gas tariff category (protected or unprotected).")
    current, band = _gas_quote(bill, schedule, category, usage, usage)
    scenario, _ = _gas_quote(bill, schedule, category, projected, usage)
    return _projection(
        schedule.info, "Hm3", current, current, scenario, next_slab_threshold=band.up_to,
        winter_average_hm3=average,
    )
