from datetime import date
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from ..errors import ServiceError
from ..models import Provider


Nonnegative = Annotated[Decimal, Field(ge=0)]
Positive = Annotated[Decimal, Field(gt=0)]


class Band(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    up_to: Positive | None
    rate: Positive
    fixed: Nonnegative = Decimal(0)


class TariffInfo(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    effective_date: date
    notification: str
    source: str


class DomesticTariff(TariffInfo):
    providers: tuple[Provider, ...]
    protected: tuple[Band, ...] = Field(min_length=1)
    unprotected: tuple[Band, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def check_band_order(self):
        if self.protected[-1].up_to is None or self.unprotected[-1].up_to is not None:
            raise ValueError("Protected bands need a limit and unprotected bands need an open final band.")
        for bands in (self.protected, self.unprotected, getattr(self, "lifeline", ())):
            prior = Decimal(0)
            for band in bands[:-1]:
                if band.up_to is None or band.up_to <= prior:
                    raise ValueError("Tariff limits must increase in order.")
                prior = band.up_to
            if bands and bands[-1].up_to is not None and bands[-1].up_to <= prior:
                raise ValueError("The final tariff limit must exceed the previous limit.")
        return self

    @property
    def info(self) -> TariffInfo:
        return TariffInfo(effective_date=self.effective_date, notification=self.notification, source=self.source)


class ElectricityTariff(DomesticTariff):
    kind: Literal["electricity"]
    providers: tuple[Literal["lesco", "ke"], ...] = Field(min_length=1)
    lifeline: tuple[Band, ...] = Field(min_length=1)
    tou_peak_rate: Positive
    tou_off_peak_rate: Positive
    tou_fixed_per_kw: Nonnegative


class GasTariff(DomesticTariff):
    kind: Literal["gas"]
    providers: tuple[Literal["sngpl"], ...] = Field(min_length=1)
    meter_rent: Nonnegative
    previous_slab_max_hm3: Positive
    mmbtu_divisor: Positive


Tariff = Annotated[ElectricityTariff | GasTariff, Field(discriminator="kind")]
_TARIFF_DIRECTORY = Path(__file__).resolve().parents[1] / "tariffs"


@cache
def load_tariffs() -> tuple[Tariff, ...]:
    adapter = TypeAdapter(Tariff)
    tariffs = [adapter.validate_json(path.read_bytes()) for path in sorted(_TARIFF_DIRECTORY.glob("*.json"))]
    versions = [(provider, tariff.effective_date) for tariff in tariffs for provider in tariff.providers]
    if {provider for provider, _ in versions} != {"lesco", "ke", "sngpl"} or len(set(versions)) != len(versions):
        raise ValueError("Tariff data must provide unique dated schedules for all three providers.")
    return tuple(sorted(tariffs, key=lambda tariff: tariff.effective_date))


def get_tariff(provider: Provider, billing_month: str, tariff_date: date | None) -> Tariff:
    month_start = date.fromisoformat(f"{billing_month}-01")
    schedules = [tariff for tariff in load_tariffs() if provider in tariff.providers]
    if tariff_date is None and any(tariff.effective_date > month_start and
                                   tariff.effective_date.isoformat()[:7] == billing_month for tariff in schedules):
        raise ServiceError(422, "tariff_date_required", "Enter the tariff date for a bill in a month when rates changed.")
    as_of = tariff_date or month_start
    for tariff in reversed(schedules):
        if tariff.effective_date <= as_of:
            return tariff
    raise ServiceError(422, "tariff_unavailable", "This bill predates the earliest available tariff for the provider.")
