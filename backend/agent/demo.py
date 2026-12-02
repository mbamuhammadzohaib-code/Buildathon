from collections.abc import Iterator
from uuid import UUID

from pydantic import BaseModel

from ..db import Reminder, ReminderStore
from ..demo_samples import DemoPreset
from ..engine.dispute import DisputeDraft, draft_dispute_message
from ..engine.splitter import SplitResult, calculate_household_split
from ..models import AnalyzeRequest, DisputeRequest, MemberShareRule, ReminderRequest, SplitRequest
from .orchestrator import AnalysisResult, Event, analysis_events


class DemoResult(BaseModel):
    scenario: DemoPreset
    analysis: AnalysisResult
    result: SplitResult | Reminder | DisputeDraft | None = None


def demo_events(preset: DemoPreset, store: ReminderStore, session: UUID | None) -> Iterator[Event]:
    for event, data in analysis_events(AnalyzeRequest(demo_id=preset.id, extra_units_delta=preset.extra_units_delta)):
        if isinstance(data, AnalysisResult):
            analysis = data
        else:
            yield event, data
    if analysis.status != "complete":
        yield "final_response", DemoResult(scenario=preset, analysis=analysis)
        return

    bill = analysis.bill
    if preset.action == "split":
        tool = "calculate_household_split"
        yield "tool_call", {"tool": tool}
        result = calculate_household_split(SplitRequest(
            total_amount=bill.payable_within_due_date,
            members=[MemberShareRule(name=name) for name in ("Ali", "Noor", "Sara")],
        ))
    elif preset.action == "reminder":
        tool = "schedule_due_reminder"
        yield "tool_call", {"tool": tool}
        result = store.schedule(ReminderRequest(
            provider=bill.provider, consumer_ref=bill.consumer_ref, due_date=bill.due_date,
            amount=bill.payable_within_due_date, confirmed=True,
        ), session)
    else:
        tool = "draft_dispute_message"
        yield "tool_call", {"tool": tool}
        result = draft_dispute_message(DisputeRequest(bill=bill, actual_meter_reading=analysis.actual_meter_reading), analysis.audit)

    yield "tool_result", {"tool": tool, "result": result.model_dump(mode="json")}
    yield "final_response", DemoResult(scenario=preset, analysis=analysis, result=result)
