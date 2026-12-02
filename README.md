# HisaabAgent backend

HisaabAgent helps households read Pakistani utility bills, estimate the cost of crossing a tariff slab, and split a bill down to the paisa. The FastAPI backend handles residential LESCO, K-Electric, and SNGPL bills. It returns short English and Urdu summaries, prepares complaint drafts, and schedules due-date reminders with a calendar download.

## Run locally

From the project root, use Python 3.11 or newer.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements-dev.txt
./scripts/start-backend.sh
```

The default address is `http://127.0.0.1:8000`. Open `/docs` for the interactive API reference or `/openapi.json` for the schema. `GET /api/health` reports whether photo and voice credentials are configured.

## One-click judge demo

Open [the demo page](http://127.0.0.1:8000/demo) and select a scenario. Each includes a fictional bill and a prewritten request. The bill is parsed, audited and priced, then the requested tool runs and its result appears beside the live trace. The three runs work offline and require no typing, uploads, or media credentials.

| Scenario | What the judge sees |
| --- | --- |
| **Split a gas bill** | A PKR 1,400 SNGPL bill divided equally between Ali, Noor, and Sara, with a WhatsApp-ready draft. |
| **Check the 200-unit cliff** | A 194 kWh LESCO bill projected at 209 kWh, plus a downloadable calendar reminder for the fictional due date. |
| **Dispute a meter reading** | A 27-unit discrepancy on a K-Electric bill and a complaint draft in English and Urdu. |

Try a synthetic bill with 194 kWh and a 15 kWh increase. The estimate is PKR 4,640.96 more for energy, or PKR 4,740.96 including the modeled fixed-charge change at a sanctioned load of 2 kW.

```sh
curl -sS http://127.0.0.1:8000/api/analyze \
  -H 'Content-Type: application/json' \
  -d '{"demo_id":"cliff","extra_units_delta":15}'

curl -NsS http://127.0.0.1:8000/api/chat/stream \
  -H 'Content-Type: application/json' \
  -d '{"action":"demo","request":{"demo_id":"normal"}}'
```

`GET /api/demos` supplies the labels and prompts for embedding the same scenarios in another frontend. The IDs are `normal`, `cliff`, and `meter-mismatch`. Use `action: "demo"` to run the preset through its follow-up. The final event includes `scenario`, `analysis`, and the follow-up `result`. Pass a browser-generated UUID v4 in `X-Session-ID` when running `cliff` and when fetching its `result.calendar_url`.

## Frontend integration

| Method and path | Request and result |
| --- | --- |
| `POST /api/analyze` | JSON with either `bill` or `demo_id`. Accepts `extra_units_delta`, `actual_meter_reading`, and `confirmed_fields`. Returns the bill, audit, projection, and `summary.en` / `summary.ur`. |
| `POST /api/analyze/image` | Multipart `file` with a JPEG, PNG, or WebP up to 8 MiB. Returns the same analysis shape. Add `?stream=true` for live extraction and audit events. |
| `POST /api/chat/stream` | JSON with `action` and `request`. Use `demo` with `{ "demo_id": "…" }` for a full preset. Use `analyze`, `split`, `dispute`, or `reminder` with the matching REST request body for individual tasks. |
| `POST /api/split` | JSON with `total_amount`, `mode`, and `members`. Each member has a `name` and, where applicable, a `fixed_offset` or `weight`. Returns exact shares and a WhatsApp share link. |
| `POST /api/dispute` | JSON with `bill`, an optional `actual_meter_reading`, and optionally `user_reason` or `confirmed_fields`. Returns English and Urdu drafts and a `mailto_url` for review. |
| `POST /api/reminders` | JSON with `provider`, `consumer_ref`, `due_date`, `amount`, and `confirmed: true`. Optional `offset_days` defaults to `[3, 1]`. Send `X-Session-ID`. |
| `GET /api/reminders` | Lists reminders and alarm states for the session in `X-Session-ID`. |
| `GET /api/reminders/{id}/calendar.ics` | Downloads the calendar event and future alarms. Send the same `X-Session-ID`. |
| `POST /api/voice/transcribe` | Multipart `file` with WebM, MP4, OGG, WAV, FLAC, or MP3 audio up to 8 MiB. Returns `text`. |
| `POST /api/voice/speech` | JSON with `text` and `language` (`en` or `ur`). Returns an MP3. Use `summary[language]` for the short bill readout. |
| `GET /api/tariffs` | Lists tariff notifications, effective dates, and source URLs. |

Dates are `YYYY-MM-DD` and bill months are `YYYY-MM` in responses. Inputs also accept day-first Pakistani dates, English or Urdu month names, and localized numeric digits. Use strings for consumer references and amounts. Decimal response values, including money and usage, serialize as strings.

When analysis returns `needs_confirmation`, use `audit.confirmation_fields` to highlight the values to check. Resubmit the edited `bill` and the names of the reviewed fields in `confirmed_fields`. Acknowledging an unreadable optional field preserves its empty value. Provider, bill month, tariff category, and the relevant usage value are required for a projection. A `projection_unavailable` response retains the parsed bill and audit and includes a `projection_error` with a code and message.

Use browser `fetch` and read the response stream for these POST routes. SSE frames use `tool_call`, `tool_result`, `needs_confirmation`, and `final_response`, with JSON in `data`. A terminal `error` frame carries a `code` and `message` after the stream has opened. Ordinary HTTP errors use `{ "error": { "code": "…", "message": "…" } }`.

Split modes are `equal`, `fixed`, and `sub_meter`. Fixed offsets are signed PKR amounts allocated first. The remaining balance is divided equally or by relative meter weight. A stable largest-remainder calculation allocates any last paisa. For a dispute, reuse the analyzed `bill` and `actual_meter_reading`. Enter a physical reading from the same meter taken at or after the printed reading date.

Generate a UUID v4 once per browser session with `crypto.randomUUID()` and retain it for reminder access. Identical submissions for the same session and bill return the same reminder. Use `fetch` with the session header to download `calendar_url` as a blob. Reminders record `pending`, `fired`, or `missed` in SQLite. APScheduler checks for due alarms every 15 seconds, and the calendar app handles imported alerts at 9 a.m. Pakistan time on the configured days.

## Tariff assumptions

- LESCO and K-Electric use the uniform consumer-end residential schedule effective 12 February 2026. Protected users receive the previous-slab rate on the first 100 kWh. The eligibility check uses the current month and six completed prior months where available. A usage test crossing from 200 to 201 kWh applies unprotected pricing. Time-of-use estimates hold the observed peak share constant. [NEPRA S.R.O. 279(I)/2026](https://nepra.org.pk/tariff/Tariff/Notifications/2026/02%20Feb/S.R.O.%20279%281%292026%20dated%2012-02-2026.pdf), [K-Electric tariff FAQ](https://ke.com.pk/faqs/)
- SNGPL uses the domestic natural-gas sale schedule effective 1 July 2025. Send printed `gas_volume_hm3` for usage and `gas_gcv` or printed `gas_mmbtu` for conversion. A gas what-if uses Hm³ and assumes a standard 30-day cycle with a constant conversion factor. For protected billing, monthly usage beyond 0.90 Hm³ is modeled at unprotected rates while winter eligibility is based on the last November–February average. [OGRA gas sale notices](https://ogra.org.pk/index.php/consumer-gas-prices), [published domestic gas schedule](https://www.ssgc.com.pk/web/?page_id=103)
- Both what-if scenarios use the applicable version for the bill. `energy_cost_delta` is the change in base energy and `subtotal_delta` includes available fixed charges and gas meter rent. The statement's total comes from `payable_within_due_date`. Bills from before the first supported schedule return a tariff availability error. In a month with a mid-month rate change, use `tariff_date` to identify the published schedule to apply.
- Line-item reconciliation requires `line_items_complete: true` and independent, signed charges. Compare against the due-date total and omit printed subtotals. Meter math accepts an explicit `meter_multiplier` or `meter_rollover` when the register requires one. Gas meter readings are in m³ and require the printed pressure factor for comparison to billed Hm³.

Add a dated JSON file under `backend/tariffs/` when the regulator publishes a revision. Keep the effective date, notification, and source with the rates. The service validates every table at startup and chooses the latest applicable version for each provider.

## Photo and voice configuration

Set `OPENAI_API_KEY` in the backend environment to enable photo extraction, Urdu/English transcription, and speech generation. The default models are `gpt-4.1-mini`, `gpt-4o-mini-transcribe`, and `gpt-4o-mini-tts`. Override them with `HISAAB_VISION_MODEL`, `HISAAB_TRANSCRIPTION_MODEL`, and `HISAAB_SPEECH_MODEL`, and set `HISAAB_SPEECH_VOICE` to override `alloy`. Photo and audio routes send the supplied media to OpenAI for processing. SQLite stores reminder details and alarm state; the app discards uploaded files after processing.

The frontend can use the transcript to collect inputs for a typed action and the browser's speech synthesis to read `summary` when server speech is unavailable. Upload photos and recordings as `FormData` and let the browser set the multipart boundary.

## Deploy

Run `docker compose up --build` from the project root to start the backend with a persistent named volume. The Compose binding is local. Use `HISAAB_PORT` to change the host port.

For a hosted backend, build with the project root as the Docker context and `backend/Dockerfile` as the Dockerfile. The image listens on `$PORT` or 8000 and runs as UID 10001. Mount a writable persistent volume at `/data`, or set `HISAAB_DATABASE_PATH` to a writable SQLite file on the volume. Keep one service replica for the SQLite-backed scheduler and set `HISAAB_CORS_ORIGINS` to a comma-separated list of frontend origins. The defaults cover localhost and 127.0.0.1 on port 3000.

Use `/api/health` for health checks. Serve the browser app and API over HTTPS for mobile microphone and camera access. Configure the hosting proxy to stream SSE responses without buffering.

## QA

```sh
.venv/bin/python -m pytest -q
docker compose config --quiet
```

The test suite covers 199, 200, and 201 kWh for both electricity providers, SNGPL gas band transitions, localized bill data, missing readings, duplicate reminder submissions, calendar alarms, SSE, and upload errors. Photo and voice tests use simulated provider responses.
