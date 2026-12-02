from typing import Literal

from fastapi import HTTPException, UploadFile
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .errors import ServiceError


UPLOAD_LIMIT = 8 * 1024 * 1024
_TOO_LARGE = {"code": "upload_too_large", "message": "Uploads must be 8 MiB or smaller."}


class RequestLimitMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        limit = UPLOAD_LIMIT + 65536 if headers.get("content-type", "").lower().startswith("multipart/form-data") else 1024 * 1024
        detail = _TOO_LARGE if limit > UPLOAD_LIMIT else {"code": "request_too_large", "message": "The JSON request must be 1 MiB or smaller."}
        content_length = headers.get("content-length", "")
        if content_length.isdigit() and (len(content_length) > 10 or int(content_length) > limit):
            await JSONResponse({"error": detail}, status_code=413)(scope, receive, send)
            return
        size = 0

        async def limited_receive() -> Message:
            nonlocal size
            message = await receive()
            if message["type"] == "http.request":
                size += len(message.get("body", b""))
                if size > limit:
                    raise HTTPException(status_code=413, detail=detail)
            return message

        async def private_send(message: Message) -> None:
            if message["type"] == "http.response.start" and scope["path"].startswith("/api/"):
                response_headers = message.setdefault("headers", [])
                if not any(key == b"cache-control" for key, _ in response_headers):
                    response_headers.append((b"cache-control", b"no-store"))
            await send(message)

        await self.app(scope, limited_receive, private_send)


def _image_type(data: bytes) -> tuple[str, str] | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    return None


def _audio_type(data: bytes) -> tuple[str, str] | None:
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "audio/webm", "webm"
    if data[4:8] == b"ftyp":
        return "audio/mp4", "mp4"
    if data.startswith(b"OggS"):
        return "audio/ogg", "ogg"
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        return "audio/wav", "wav"
    if data.startswith(b"fLaC"):
        return "audio/flac", "flac"
    if data.startswith(b"ID3") or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        return "audio/mpeg", "mp3"
    return None


async def read_upload(file: UploadFile, kind: Literal["image", "audio"]) -> tuple[bytes, str, str]:
    try:
        data = await file.read(UPLOAD_LIMIT + 1)
    finally:
        await file.close()
    if not data:
        raise ServiceError(422, "empty_upload", "Choose a nonempty file.")
    if len(data) > UPLOAD_LIMIT:
        raise ServiceError(413, _TOO_LARGE["code"], _TOO_LARGE["message"])
    detected = _image_type(data) if kind == "image" else _audio_type(data)
    if detected is None:
        formats = "JPEG, PNG, or WebP" if kind == "image" else "WebM, MP4, OGG, WAV, FLAC, or MP3"
        raise ServiceError(415, "unsupported_upload", f"Upload a supported {kind} file ({formats}).")
    mime_type, extension = detected
    return data, mime_type, extension
