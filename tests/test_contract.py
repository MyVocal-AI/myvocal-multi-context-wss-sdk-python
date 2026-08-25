import urllib.parse

import pytest

from myvocal_multi_wss import ConnectionOptions, ValidationError, VoiceSettings


def query(options: ConnectionOptions) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(options.build_url()).query)


def test_default_url_uses_current_wire_names() -> None:
    options = ConnectionOptions(api_key="test-key", voice_id="voice/id")

    url = options.build_url()
    values = query(options)

    assert "/enterprise/v1/tts/voice%2Fid/websocket/multi" in url
    assert values["priority"] == ["dedicated_concurrency"]
    assert values["model_id"] == ["flash_v2_5"]
    assert values["format"] == ["pcm_16000"]
    assert values["idleTimeout"] == ["20"]
    assert "inactivity_timeout" not in values
    assert options.headers() == {"api-key": "test-key"}


def test_all_query_options_serialize_with_exact_casing() -> None:
    options = ConnectionOptions(
        api_key="test-key",
        voice_id="voice",
        base_url="wss://api.eu.voicelibrary.co/",
        model_id="multilingual_v2",
        output_format="mp3_44100_128",
        language_code="en",
        idle_timeout=120,
        direct_streaming=True,
        timestamps=False,
        seed=4294967295,
        auto_mode=True,
    )

    values = query(options)

    assert values == {
        "priority": ["dedicated_concurrency"],
        "model_id": ["multilingual_v2"],
        "format": ["mp3_44100_128"],
        "language_code": ["en"],
        "idleTimeout": ["120"],
        "directStreaming": ["true"],
        "Timestamps": ["false"],
        "seed": ["4294967295"],
        "auto_mode": ["true"],
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("priority", "auto"),
        ("model_id", "unknown"),
        ("format", "wav"),
        ("language_code", "中文"),
        ("idle_timeout", 0),
        ("idle_timeout", 181),
        ("seed", -1),
        ("seed", 4294967296),
    ],
)
def test_invalid_connection_values_are_rejected(field: str, value: object) -> None:
    kwargs = {"api_key": "test-key", "voice_id": "voice", field: value}

    with pytest.raises(ValidationError):
        ConnectionOptions(**kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"direct_streaming": 1},
        {"timestamps": "true"},
        {"auto_mode": 0},
        {"seed": True},
    ],
)
def test_wrong_scalar_types_are_rejected(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ConnectionOptions(api_key="test-key", voice_id="voice", **kwargs)


def test_conflicting_format_aliases_are_rejected() -> None:
    with pytest.raises(ValidationError, match="conflicts"):
        ConnectionOptions(
            api_key="test-key",
            voice_id="voice",
            format="pcm_8000",
            output_format="pcm_16000",
        )


def test_voice_settings_keep_explicit_zero_and_false() -> None:
    settings = VoiceSettings(
        stability=0.0,
        similarity_boost=1.0,
        style=0.0,
        use_speaker_boost=False,
    )

    assert settings.to_wire() == {
        "stability": 0.0,
        "similarity_boost": 1.0,
        "style": 0.0,
        "use_speaker_boost": False,
    }


def test_voice_settings_ranges_are_validated() -> None:
    with pytest.raises(ValidationError, match="stability"):
        VoiceSettings(stability=1.1)
