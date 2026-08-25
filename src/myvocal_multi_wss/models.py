from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

from .errors import ValidationError


FORMATS = {
    "mp3_44100_64",
    "mp3_44100_96",
    "mp3_44100_128",
    "mp3_44100_192",
    "pcm_8000",
    "pcm_16000",
    "pcm_22050",
    "pcm_24000",
    "pcm_44100",
    "ulaw_8000",
}
MODELS = {"flash_v2_5", "multilingual_v2"}
PRIORITIES = {"dedicated_concurrency"}
LANGUAGE_PATTERN = re.compile(r"^[a-z]{2,3}$")


@dataclass(frozen=True)
class ConnectionOptions:
    api_key: str
    voice_id: str
    base_url: str = "wss://api.voicelibrary.co"
    model_id: str = "flash_v2_5"
    priority: str = "dedicated_concurrency"
    format: str | None = None
    output_format: str | None = None
    language_code: str | None = None
    idle_timeout: int = 20
    direct_streaming: bool | None = None
    timestamps: bool | None = None
    seed: int | None = None
    auto_mode: bool | None = None
    open_timeout: float = 15.0

    def __post_init__(self) -> None:
        if not isinstance(self.api_key, str) or not self.api_key:
            raise ValidationError("api_key is required")
        if not isinstance(self.voice_id, str) or not self.voice_id:
            raise ValidationError("voice_id is required")
        if self.priority not in PRIORITIES:
            raise ValidationError("priority must be dedicated_concurrency")
        if self.model_id not in MODELS:
            raise ValidationError(f"unsupported model_id: {self.model_id}")
        if self.format and self.output_format and self.format != self.output_format:
            raise ValidationError("format conflicts with output_format")
        if self.effective_format not in FORMATS:
            raise ValidationError(f"unsupported format: {self.effective_format}")
        if self.language_code is not None and (
            not isinstance(self.language_code, str)
            or not LANGUAGE_PATTERN.fullmatch(self.language_code)
        ):
            raise ValidationError("language_code must be 2-3 lowercase ASCII letters")
        if (
            not isinstance(self.idle_timeout, int)
            or isinstance(self.idle_timeout, bool)
            or not 1 <= self.idle_timeout <= 180
        ):
            raise ValidationError("idle_timeout must be between 1 and 180")
        for name in ("direct_streaming", "timestamps", "auto_mode"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, bool):
                raise ValidationError(f"{name} must be a boolean")
        if self.seed is not None and (
            not isinstance(self.seed, int)
            or isinstance(self.seed, bool)
            or not 0 <= self.seed <= 4294967295
        ):
            raise ValidationError("seed must be between 0 and 4294967295")
        if self.open_timeout <= 0:
            raise ValidationError("open_timeout must be positive")
        parsed = urlsplit(self.base_url)
        if parsed.scheme != "wss" or not parsed.netloc:
            raise ValidationError("base_url must be an absolute wss URL")

    @property
    def effective_format(self) -> str:
        return self.format or self.output_format or "pcm_16000"

    def headers(self) -> dict[str, str]:
        return {"api-key": self.api_key}

    def build_url(self) -> str:
        base = urlsplit(self.base_url.rstrip("/"))
        base_path = base.path.rstrip("/")
        path = (
            f"{base_path}/enterprise/v1/tts/"
            f"{quote(self.voice_id, safe='')}/websocket/multi"
        )
        query: list[tuple[str, str]] = [
            ("priority", self.priority),
            ("model_id", self.model_id),
            ("format", self.effective_format),
        ]
        if self.language_code:
            query.append(("language_code", self.language_code))
        query.append(("idleTimeout", str(self.idle_timeout)))
        if self.direct_streaming is not None:
            query.append(("directStreaming", _bool(self.direct_streaming)))
        if self.timestamps is not None:
            query.append(("Timestamps", _bool(self.timestamps)))
        if self.seed is not None:
            query.append(("seed", str(self.seed)))
        if self.auto_mode is not None:
            query.append(("auto_mode", _bool(self.auto_mode)))
        return urlunsplit((base.scheme, base.netloc, path, urlencode(query), ""))


@dataclass(frozen=True)
class VoiceSettings:
    stability: float | None = None
    similarity_boost: float | None = None
    style: float | None = None
    use_speaker_boost: bool | None = None

    def __post_init__(self) -> None:
        for name in ("stability", "similarity_boost", "style"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not 0.0 <= value <= 1.0
            ):
                raise ValidationError(f"{name} must be between 0 and 1")
        if self.use_speaker_boost is not None and not isinstance(
            self.use_speaker_boost, bool
        ):
            raise ValidationError("use_speaker_boost must be a boolean")

    def to_wire(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for name in (
            "stability",
            "similarity_boost",
            "style",
            "use_speaker_boost",
        ):
            value = getattr(self, name)
            if value is not None:
                values[name] = value
        return values


def _bool(value: bool) -> str:
    return "true" if value else "false"
