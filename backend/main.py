import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated
from uuid import UUID

import httpx
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import APIRouter, FastAPI, File, Header, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import UUID4
from starlette.concurrency import iterate_in_threadpool, run_in_threadpool
from starlette.exceptions import HTTPException

from .agent.demo import demo_events
from .agent.media import OpenAIMedia
from .agent.orchestrator import AnalysisResult, Event, analysis_events, bill_events, format_sse
from .config import Settings
from .db import Reminder, ReminderStore
from .demo_samples import DEMO_PRESETS, DemoPreset
from .engine.dispute import DisputeDraft, draft_dispute_message
from .engine.ics_builder import build_calendar
from .engine.splitter import SplitResult, calculate_household_split
from .engine.tariff_data import load_tariffs
from .errors import ServiceError
from .models import (
    AnalyzeAction, AnalyzeRequest, ChatAction, DemoAction, DisputeAction, DisputeRequest, PROVIDER_NAMES,
    ReminderAction, ReminderRequest, SpeechRequest, SplitRequest,
)
from .uploads import RequestLimitMiddleware, read_upload


api = APIRouter(prefix="/api")
SessionId = Annotated[UUID4, Header(alias="X-Session-ID")]
OptionalSessionId = Annotated[UUID4 | None, Header(alias="X-Session-ID")]
AudioFile = Annotated[UploadFile, File()]
_STORE_UNAVAILABLE = {"code": "reminder_store_unavailable", "message": "Reminder storage is temporarily unavailable."}
_DEMO_UI = Path(__file__).resolve().with_name("demo_ui")


def _analysis_result(request: AnalyzeRequest) -> AnalysisResult:
    return next(payload for kind, payload in analysis_events(request) if kind == "final_response")


def _dispute(request: DisputeRequest) -> DisputeDraft:
    result = _analysis_result(AnalyzeRequest(
        bill=request.bill, actual_meter_reading=request.actual_meter_reading, confirmed_fields=request.confirmed_fields,
    ))
    return draft_dispute_message(request, result.audit)


def _stream(events: AsyncIterator[Event]) -> StreamingResponse:
    async def encode() -> AsyncIterator[str]:
        try:
            async for event in events:
                yield format_sse(event)
        except ServiceError as exc:
            yield format_sse(("error", exc.as_dict()))
        except sqlite3.OperationalError:
            yield format_sse(("error", _STORE_UNAVAILABLE))

    return StreamingResponse(encode(), media_type="text/event-stream", headers={
        "Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no",
    })


@api.get("/health")
def health(request: Request):
    return {"status": "ok", "media_configured": bool(request.app.state.settings.api_key)}


@api.get("/demos", response_model=list[DemoPreset])
def demos():
    return list(DEMO_PRESETS.values())


@api.get("/tariffs")
def tariffs():
    return [{"providers": tariff.providers, **tariff.info.model_dump(mode="json")} for tariff in load_tariffs()]


@api.post("/analyze", response_model=AnalysisResult)
def analyze(payload: AnalyzeRequest):
    return _analysis_result(payload)


@api.post("/analyze/image", response_model=AnalysisResult, responses={200: {"content": {"text/event-stream": {}}}})
async def analyze_image(file: Annotated[UploadFile, File()], request: Request, stream: bool = False):
    data, mime_type, _ = await read_upload(file, "image")

    async def events() -> AsyncIterator[Event]:
        tool = "extract_bill_data"
        yield "tool_call", {"tool": tool}
        bill = await request.app.state.media.extract_bill(data, mime_type)
        yield "tool_result", {"tool": tool, "result": bill.model_dump(mode="json")}
        for event in bill_events(bill, Decimal(0), None, set()):
            yield event

    if stream:
        return _stream(events())
    async for kind, payload in events():
        if kind == "final_response":
            return payload


@api.post("/split", response_model=SplitResult)
def split(payload: SplitRequest):
    return calculate_household_split(payload)


@api.post("/dispute", response_model=DisputeDraft)
def dispute(payload: DisputeRequest):
    return _dispute(payload)


@api.post("/reminders", response_model=Reminder)
def schedule_reminder(payload: ReminderRequest, request: Request, session: SessionId):
    return request.app.state.reminders.schedule(payload, session)


@api.get("/reminders", response_model=list[Reminder])
def reminders(request: Request, session: SessionId):
    return request.app.state.reminders.list(session)


@api.get("/reminders/{reminder_id}/calendar.ics", response_class=Response, responses={
    200: {"content": {"text/calendar": {}}},
})
def calendar(reminder_id: UUID, request: Request, session: SessionId):
    reminder = request.app.state.reminders.get(reminder_id, session)
    now = datetime.now(timezone.utc)
    offsets = [alarm.offset_days for alarm in reminder.alarms if alarm.status == "pending" and alarm.scheduled_for > now]
    content = build_calendar(reminder.id, PROVIDER_NAMES[reminder.provider], reminder.due_date,
                             reminder.amount, reminder.created_at, offsets)
    return Response(content, media_type="text/calendar; charset=utf-8", headers={
        "Content-Disposition": 'attachment; filename="hisaab-reminder.ics"',
    })


@api.post("/chat/stream", response_class=StreamingResponse, responses={200: {"content": {"text/event-stream": {}}}})
async def chat_stream(payload: ChatAction, request: Request, session: OptionalSessionId = None):
    if isinstance(payload, DemoAction):
        preset = DEMO_PRESETS[payload.request.demo_id]
        if preset.action == "reminder" and session is None:
            raise ServiceError(422, "session_required", "Send your session UUID in the X-Session-ID header.")
        return _stream(iterate_in_threadpool(demo_events(preset, request.app.state.reminders, session)))
    if isinstance(payload, ReminderAction) and session is None:
        raise ServiceError(422, "session_required", "Send your session UUID in the X-Session-ID header.")

    async def events() -> AsyncIterator[Event]:
        if isinstance(payload, AnalyzeAction):
            for event in analysis_events(payload.request):
                yield event
            return
        if isinstance(payload, ReminderAction):
            tool, operation = "schedule_due_reminder", request.app.state.reminders.schedule
            args = (payload.request, session)
        elif isinstance(payload, DisputeAction):
            tool, operation = "draft_dispute_message", _dispute
            args = (payload.request,)
        else:
            tool, operation = "calculate_household_split", calculate_household_split
            args = (payload.request,)
        yield "tool_call", {"tool": tool}
        result = await run_in_threadpool(operation, *args)
        yield "tool_result", {"tool": tool, "result": result.model_dump(mode="json")}
        yield "final_response", result

    return _stream(events())


@api.post("/voice/transcribe")
async def transcribe(file: AudioFile, request: Request):
    data, mime_type, extension = await read_upload(file, "audio")
    return {"text": await request.app.state.media.transcribe(data, extension, mime_type)}


@api.post("/voice/speech", response_class=Response, responses={200: {"content": {"audio/mpeg": {}}}})
async def speech(payload: SpeechRequest, request: Request):
    data = await request.app.state.media.speech(payload)
    return Response(data, media_type="audio/mpeg")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        load_tariffs()
        store = ReminderStore(settings.database_path)
        store.initialize()
        app.state.reminders = store
        scheduler = BackgroundScheduler(timezone=timezone.utc)
        scheduler.add_job(store.fire_due, "interval", seconds=15, coalesce=True, max_instances=1,
                          next_run_time=datetime.now(timezone.utc))
        async with httpx.AsyncClient(base_url="https://api.openai.com/v1/", timeout=httpx.Timeout(40, connect=5)) as client:
            app.state.media = OpenAIMedia(settings, client)
            scheduler.start()
            try:
                yield
            finally:
                scheduler.shutdown()

    app = FastAPI(title="HisaabAgent", version="0.1.0", lifespan=lifespan)
    app.add_middleware(RequestLimitMiddleware)
    app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins), allow_methods=["GET", "POST"],
                       allow_headers=["Content-Type", "X-Session-ID"], expose_headers=["Content-Disposition"])

    @app.exception_handler(ServiceError)
    async def service_error(_request: Request, exc: ServiceError):
        return JSONResponse({"error": exc.as_dict()}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, exc: RequestValidationError):
        fields = [{"loc": item["loc"], "message": item["msg"]} for item in exc.errors()]
        return JSONResponse({"error": {"code": "invalid_request", "message": "Check the submitted fields.",
                                       "fields": fields}}, status_code=422)

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException):
        detail = exc.detail if isinstance(exc.detail, dict) else {"code": "http_error", "message": exc.detail}
        return JSONResponse({"error": detail}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(sqlite3.OperationalError)
    async def store_error(_request: Request, _exc: sqlite3.OperationalError):
        return JSONResponse({"error": _STORE_UNAVAILABLE}, status_code=503)

    app.include_router(api)
    app.mount("/demo-assets", StaticFiles(directory=_DEMO_UI), name="demo-assets")

    @app.get("/", include_in_schema=False)
    @app.get("/demo", include_in_schema=False)
    def demo_page():
        return FileResponse(_DEMO_UI / "index.html")

    return app


app = create_app()
