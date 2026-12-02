import asyncio
import json
from datetime import datetime, timedelta
from uuid import uuid4

import httpx
import pytest

from backend.agent.media import OpenAIMedia
from backend.config import Settings
from backend.engine.ics_builder import PAKISTAN
from backend.main import create_app
from backend.models import SpeechRequest


@pytest.fixture
def exercise_api(tmp_path):
    app = create_app(Settings(database_path=tmp_path / "api.sqlite3"))

    def run(scenario):
        async def exercise():
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    await scenario(client)
        asyncio.run(exercise())

    return run


def test_offline_cliff_stream_split_and_dispute(exercise_api):
    async def scenario(client):
        data = {"demo_id": "cliff", "extra_units_delta": 15}
        response = await client.post("/api/analyze", json=data)
        assert response.status_code == 200
        projection = response.json()["projection"]
        assert projection["safe_units"] == "6"
        assert projection["energy_cost_delta"] == "4640.96"
        assert projection["subtotal_delta"] == "4740.96"

        response = await client.post("/api/chat/stream", json={"action": "analyze", "request": data})
        assert response.headers["content-type"].startswith("text/event-stream")
        assert '"tool": "audit_and_project_slabs"' in response.text
        assert response.text.index("event: tool_call") < response.text.index("event: final_response")

        response = await client.post("/api/split", json={"total_amount": 100, "members": [
            {"name": "Ali"}, {"name": "Noor"}, {"name": "Sara"},
        ]})
        assert [share["amount"] for share in response.json()["shares"]] == ["33.34", "33.33", "33.33"]

        result = (await client.post("/api/analyze", json={"demo_id": "meter-mismatch"})).json()
        assert result["audit"]["findings"][0]["code"] == "meter_overread"
        response = await client.post("/api/dispute", json={"bill": result["bill"], "actual_meter_reading": result["actual_meter_reading"]})
        assert response.status_code == 200
        assert "DEMO00001" in response.json()["text_en"]
        assert response.json()["mailto_url"].startswith("mailto:")
    exercise_api(scenario)


def test_judge_presets_run_one_followup_after_real_bill_analysis(exercise_api):
    async def scenario(client):
        page = await client.get("/demo")
        assert page.status_code == 200 and "Try a sample bill" in page.text
        assert (await client.get("/demo-assets/demo.js")).status_code == 200
        presets = (await client.get("/api/demos")).json()
        expected = {
            "normal": ("sngpl", "calculate_household_split"),
            "cliff": ("lesco", "schedule_due_reminder"),
            "meter-mismatch": ("ke", "draft_dispute_message"),
        }
        assert [preset["id"] for preset in presets] == list(expected)
        headers = {"X-Session-ID": str(uuid4())}
        for preset in presets:
            provider, followup = expected[preset["id"]]
            response = await client.post("/api/chat/stream", json={
                "action": "demo", "request": {"demo_id": preset["id"]},
            }, headers=headers)
            assert response.status_code == 200
            events = [(frame[7:frame.index("\n")], json.loads(frame.split("\ndata: ", 1)[1]))
                      for frame in response.text.strip().split("\n\n")]
            assert [data["tool"] for event, data in events if event == "tool_call"] == [
                "load_demo_bill", "verify_bill_sanity", "audit_and_project_slabs", followup,
            ]
            assert [event for event, _ in events].count("final_response") == 1
            final = events[-1][1]
            assert final["analysis"]["bill"]["provider"] == provider
            assert final["analysis"]["audit"]["line_items_checked"]
            assert final["analysis"]["status"] == "complete"
            result = final["result"]
            if preset["action"] == "split":
                assert [share["amount"] for share in result["shares"]] == ["466.67", "466.67", "466.66"]
            elif preset["action"] == "reminder":
                assert final["analysis"]["projection"]["projected"]["usage"] == "209"
                calendar = await client.get(result["calendar_url"], headers=headers)
                assert calendar.status_code == 200 and calendar.text.count("BEGIN:VALARM") == 2
                reminders = (await client.get("/api/reminders", headers=headers)).json()
                assert [reminder["id"] for reminder in reminders] == [result["id"]]
            else:
                assert final["analysis"]["audit"]["findings"][0]["code"] == "meter_overread"
                assert "DEMO00001" in result["text_en"]
    exercise_api(scenario)


def test_confirmation_and_projection_errors_keep_partial_result(exercise_api):
    async def scenario(client):
        bill = {"provider": "lesco", "billing_month": "Nov-2026", "tariff_category": "protected",
                "units_consumed": 194, "confidence": {"units_consumed": "low"}}
        payload = {"bill": bill, "extra_units_delta": -200}
        response = await client.post("/api/analyze", json=payload)
        assert response.json()["status"] == "needs_confirmation"
        assert response.json()["audit"]["confirmation_fields"] == ["units_consumed"]
        response = await client.post("/api/analyze", json={**payload, "confirmed_fields": ["units_consumed"]})
        assert response.json()["projection_error"]["code"] == "negative_projected_usage"
    exercise_api(scenario)


def test_upload_limits_and_offline_media_fallback(exercise_api):
    async def scenario(client):
        response = await client.post("/api/analyze/image", files={"file": ("bill.png", b"", "image/png")})
        assert response.status_code == 422 and response.json()["error"]["code"] == "empty_upload"
        response = await client.post("/api/analyze/image", files={"file": ("bill.png", b"text", "image/png")})
        assert response.status_code == 415
        response = await client.post("/api/analyze/image?stream=true", files={"file": ("bill.png", b"\x89PNG\r\n\x1a\n", "image/png")})
        assert response.status_code == 200 and "event: error" in response.text and "media_unconfigured" in response.text
        response = await client.post("/api/analyze", content=b"x" * (1024 * 1024 + 1))
        assert response.status_code == 413

        async def large_chunks():
            yield b" " * (1024 * 1024)
            yield b" "
        response = await client.post("/api/analyze", content=large_chunks(), headers={"Content-Type": "application/json"})
        assert response.status_code == 413
    exercise_api(scenario)


def test_reminder_needs_confirmation_and_owner_for_calendar(exercise_api):
    async def scenario(client):
        data = {"provider": "lesco", "consumer_ref": "001234", "amount": "2525.00",
                "due_date": (datetime.now(PAKISTAN).date() + timedelta(days=7)).isoformat()}
        headers = {"X-Session-ID": str(uuid4())}
        response = await client.post("/api/reminders", json={**data, "confirmed": 1}, headers=headers)
        assert response.status_code == 422
        assert (await client.get("/api/reminders", headers=headers)).json() == []
        response = await client.post("/api/reminders", json={**data, "confirmed": True}, headers=headers)
        assert response.status_code == 200
        url = response.json()["calendar_url"]
        assert (await client.get(url, headers={"X-Session-ID": str(uuid4())})).status_code == 404
        response = await client.get(url, headers=headers)
        assert response.headers["content-type"].startswith("text/calendar")
        assert "001234" not in response.text
        assert response.text.count("BEGIN:VALARM") == 2
    exercise_api(scenario)


def test_media_adapter_uses_typed_fallback_and_mobile_audio_formats():
    seen = []

    def fake_provider(request):
        seen.append(request.url.path)
        assert request.headers["authorization"] == "Bearer fake"
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
                "content": '{"provider": "LESCO", "units_consumed": "unreadable"}',
            }}]})
        if request.url.path.endswith("/audio/transcriptions"):
            assert b'recording.mp4' in request.content
            return httpx.Response(200, json={"text": "Yeh bill kitna hai?"})
        return httpx.Response(200, content=b"ID3-synthetic", headers={"content-type": "audio/mpeg"})

    async def scenario():
        async with httpx.AsyncClient(base_url="https://example.test/v1/", transport=httpx.MockTransport(fake_provider)) as client:
            media = OpenAIMedia(Settings(api_key="fake"), client)
            bill = await media.extract_bill(b"synthetic", "image/png")
            assert bill.provider == "lesco" and bill.confidence["units_consumed"] == "low"
            assert await media.transcribe(b"synthetic", "mp4", "audio/mp4") == "Yeh bill kitna hai?"
            assert await media.speech(SpeechRequest(text="بل کی رقم", language="ur")) == b"ID3-synthetic"
    asyncio.run(scenario())
    assert seen == ["/v1/chat/completions", "/v1/audio/transcriptions", "/v1/audio/speech"]
