import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_path: Path = Path(__file__).resolve().parent / "data" / "hisaab.sqlite3"
    cors_origins: tuple[str, ...] = ("http://localhost:3000", "http://127.0.0.1:3000")
    api_key: str | None = field(default=None, repr=False)
    vision_model: str = "gpt-4.1-mini"
    transcription_model: str = "gpt-4o-mini-transcribe"
    speech_model: str = "gpt-4o-mini-tts"
    speech_voice: str = "alloy"

    @classmethod
    def from_env(cls):
        origins = os.getenv("HISAAB_CORS_ORIGINS")
        return cls(
            database_path=Path(os.getenv("HISAAB_DATABASE_PATH", cls.database_path)),
            cors_origins=tuple(origin.strip() for origin in origins.split(",") if origin.strip())
            if origins is not None else cls.cors_origins,
            api_key=os.getenv("OPENAI_API_KEY", "").strip() or None,
            vision_model=os.getenv("HISAAB_VISION_MODEL", cls.vision_model),
            transcription_model=os.getenv("HISAAB_TRANSCRIPTION_MODEL", cls.transcription_model),
            speech_model=os.getenv("HISAAB_SPEECH_MODEL", cls.speech_model),
            speech_voice=os.getenv("HISAAB_SPEECH_VOICE", cls.speech_voice),
        )
