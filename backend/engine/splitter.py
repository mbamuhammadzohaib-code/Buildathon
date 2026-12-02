from decimal import Decimal
from fractions import Fraction
from urllib.parse import quote

from pydantic import BaseModel

from ..errors import ServiceError
from ..models import SplitRequest
from .money import round_pkr


class MemberShare(BaseModel):
    name: str
    amount: Decimal


class SplitResult(BaseModel):
    total_amount: Decimal
    shares: list[MemberShare]
    whatsapp_text: str
    whatsapp_url: str


def calculate_household_split(request: SplitRequest) -> SplitResult:
    names = [member.name.casefold() for member in request.members]
    if len(set(names)) != len(names):
        raise ServiceError(422, "duplicate_member", "Give each household member a distinct name.")
    if request.mode == "equal" and any(member.fixed_offset for member in request.members):
        raise ServiceError(422, "fixed_mode_required", "Choose fixed or sub_meter to include rupee offsets.")
    if request.mode != "sub_meter" and any(member.weight is not None for member in request.members):
        raise ServiceError(422, "sub_meter_mode_required", "Choose sub_meter to use meter weights.")
    if request.mode == "sub_meter" and any(member.weight is None for member in request.members):
        raise ServiceError(422, "missing_meter_weight", "Enter each member's meter weight. Use 0 for zero usage.")

    total = int(request.total_amount * 100)
    offsets = [int(member.fixed_offset * 100) for member in request.members]
    weights = [Fraction(member.weight if request.mode == "sub_meter" else 1) for member in request.members]
    pool = total - sum(offsets)
    weight_total = sum(weights)
    if pool < 0 or not weight_total:
        raise ServiceError(422, "invalid_split", "Keep total offsets within the bill and use at least one positive weight.")
    exact_shares = [offset + pool * weight / weight_total for offset, weight in zip(offsets, weights)]
    if min(exact_shares) < 0:
        raise ServiceError(422, "negative_member_share", "Adjust the offsets so every member owes zero or more.")
    cents = [int(value) for value in exact_shares]
    remainders = sorted(range(len(cents)), key=lambda i: exact_shares[i] - cents[i], reverse=True)
    for index in remainders[:total - sum(cents)]:
        cents[index] += 1

    shares = [MemberShare(name=member.name, amount=round_pkr(Decimal(value) / 100))
              for member, value in zip(request.members, cents)]
    text = "\n".join([
        "Utility bill split / بل کی تقسیم",
        f"Total / کل رقم — PKR {request.total_amount:,.2f}",
        *(f"{share.name} — PKR {share.amount:,.2f}" for share in shares),
    ])
    return SplitResult(total_amount=round_pkr(request.total_amount), shares=shares, whatsapp_text=text,
                       whatsapp_url=f"https://wa.me/?text={quote(text, safe='')}")
