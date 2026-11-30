"""Tests for the HTTP layer's input handling, with no engine running.

These cover the guards rather than the pipeline: what the endpoints accept,
what they refuse, and how they resolve a voice. They need no VOICEVOX, which
is the point -- validation must happen before anything is synthesized.

    python server/tests/test_api.py

Skips with a printed notice when FastAPI's test client is unavailable, so the
rest of the suite still runs.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def _client():
    from fastapi.testclient import TestClient

    from server import app as app_module

    # The lifespan starts the engine; these tests deliberately run without
    # one, so the app is exercised directly rather than through `with`.
    client = TestClient(app_module.app)
    app_module.app.state.engine = _StubEngine()
    app_module.app.state.judge = _StubFlag()
    app_module.app.state.asr = _StubFlag()
    app_module.app.state.orchestrator = _StubOrchestrator()
    return client, app_module


class _StubFlag:
    enabled = False
    loaded = False


class _StubEngine:
    """An engine that is up and offers the real Nemo style id range."""

    version = "stub"
    ready = True
    starting = False

    async def ensure_ready(self) -> None:
        return None

    async def speakers(self):
        return [
            {"name": "女声1", "styles": [{"name": "ノーマル", "id": 10005, "type": "talk"}]},
            {"name": "男声1", "styles": [{"name": "ノーマル", "id": 10001, "type": "talk"}]},
            {"name": "女声2", "styles": [{"name": "ノーマル", "id": 10007, "type": "talk"}]},
            {"name": "男声2", "styles": [{"name": "ノーマル", "id": 10000, "type": "talk"}]},
        ]


class _StubOrchestrator:
    """Records what the endpoint resolved, without synthesizing anything."""

    last_style: int | None = None

    last_speed: float | None = None

    async def reference_for(self, reading, accent_num, style_id, pos=None, speed=1.0):
        _StubOrchestrator.last_style = style_id
        _StubOrchestrator.last_speed = speed
        raise RuntimeError("synthesis not attempted in this test")

    last_attempt: dict | None = None

    async def attempt(self, **kwargs):
        _StubOrchestrator.last_attempt = kwargs
        raise RuntimeError("scoring not attempted in this test")


def _skip(reason: str) -> None:
    print(f"  skipped: {reason}")


def test_reading_must_be_kana() -> None:
    try:
        client, _ = _client()
    except Exception as exc:  # noqa: BLE001
        return _skip(f"test client unavailable ({exc})")

    for reading in ["hello", "猫", "", "ねこ!", "<script>"]:
        response = client.get("/api/reference", params={"reading": reading, "accentNum": 0})
        assert response.status_code == 422, (reading, response.status_code)

    # A long reading is refused before it reaches the synthesizer's cache.
    response = client.get(
        "/api/reference", params={"reading": "あ" * 50, "accentNum": 0}
    )
    assert response.status_code == 422


def test_accent_must_fit_the_word() -> None:
    try:
        client, _ = _client()
    except Exception as exc:  # noqa: BLE001
        return _skip(f"test client unavailable ({exc})")

    # ねこ has two morae, so 3 describes a fall that cannot happen.
    response = client.get("/api/reference", params={"reading": "ねこ", "accentNum": 3})
    assert response.status_code == 422, response.status_code

    response = client.get("/api/reference", params={"reading": "ねこ", "accentNum": -1})
    assert response.status_code == 422


def test_pos_must_be_a_known_frame() -> None:
    try:
        client, _ = _client()
    except Exception as exc:  # noqa: BLE001
        return _skip(f"test client unavailable ({exc})")

    response = client.get(
        "/api/reference",
        params={"reading": "ねこ", "accentNum": 1, "pos": "adjective"},
    )
    assert response.status_code == 422, response.status_code


def test_omitted_style_resolves_to_a_real_voice() -> None:
    """Regression: the default used to be 0, which is not a Nemo speaker.

    Nemo's talk styles start at 10000, so any caller that omitted the
    parameter sent an invalid speaker and got a synthesis failure instead of
    a sensible default voice.
    """
    try:
        client, _ = _client()
    except Exception as exc:  # noqa: BLE001
        return _skip(f"test client unavailable ({exc})")

    _StubOrchestrator.last_style = None
    client.get("/api/reference", params={"reading": "ねこ", "accentNum": 1})
    assert _StubOrchestrator.last_style == 10005, _StubOrchestrator.last_style

    # An explicitly requested style that exists is honoured.
    client.get(
        "/api/reference",
        params={"reading": "ねこ", "accentNum": 1, "styleId": 10001},
    )
    assert _StubOrchestrator.last_style == 10001

    # One that does not exist is refused rather than passed through.
    response = client.get(
        "/api/reference",
        params={"reading": "ねこ", "accentNum": 1, "styleId": 42},
    )
    assert response.status_code == 422, response.status_code


def test_oversized_upload_is_refused() -> None:
    try:
        client, app_module = _client()
    except Exception as exc:  # noqa: BLE001
        return _skip(f"test client unavailable ({exc})")

    limit = app_module.config.max_upload_bytes
    payload = io.BytesIO(b"\0" * (limit + 1024))
    response = client.post(
        "/api/attempt",
        files={"audio": ("a.wav", payload, "audio/wav")},
        data={"word": "猫", "reading": "ねこ", "accentNum": "1"},
    )
    assert response.status_code == 413, response.status_code

    # And an empty one is a 422, not a crash.
    response = client.post(
        "/api/attempt",
        files={"audio": ("a.wav", io.BytesIO(b""), "audio/wav")},
        data={"word": "猫", "reading": "ねこ", "accentNum": "1"},
    )
    assert response.status_code == 422, response.status_code



def test_streaming_talk_styles_are_voices_and_singing_is_not() -> None:
    """Engine 0.26 reports its talk styles as "streaming_talk"."""
    from server.voices import describe_voices

    voices = describe_voices([
        {"name": "女声1", "styles": [{"name": "ノーマル", "id": 10005, "type": "streaming_talk"}]},
        {"name": "男声1", "styles": [{"name": "ノーマル", "id": 10001, "type": "talk"}]},
        {"name": "女声2", "styles": [{"name": "うた", "id": 6000, "type": "sing"}]},
    ])
    assert [v["styleId"] for v in voices] == [10005, 10001], voices

def test_speed_must_be_sane_and_is_snapped() -> None:
    try:
        client, _ = _client()
    except Exception as exc:  # noqa: BLE001
        return _skip(f"test client unavailable ({exc})")

    for speed in ["0.1", "0.24", "2.5", "100", "nan", "inf", "-1", "fast"]:
        for path in ("/api/reference", "/api/reference/detail"):
            response = client.get(
                path, params={"reading": "ねこ", "accentNum": 1, "speed": speed}
            )
            assert response.status_code == 422, (path, speed, response.status_code)

    # Reaches the orchestrator snapped to the nearest 0.05, which keeps the
    # disk cache's key space bounded.
    for sent, want in (("0.77", 0.75), ("1.0", 1.0), ("1.18", 1.2), ("0.5", 0.5), ("0.25", 0.25)):
        _StubOrchestrator.last_speed = None
        client.get(
            "/api/reference", params={"reading": "ねこ", "accentNum": 1, "speed": sent}
        )
        assert _StubOrchestrator.last_speed == want, (sent, _StubOrchestrator.last_speed)

    # Omitted means normal speed.
    _StubOrchestrator.last_speed = None
    client.get("/api/reference", params={"reading": "ねこ", "accentNum": 1})
    assert _StubOrchestrator.last_speed == 1.0

    # The attempt endpoint validates it too.
    response = client.post(
        "/api/attempt",
        files={"audio": ("a.wav", io.BytesIO(b"x"), "audio/wav")},
        data={"word": "猫", "reading": "ねこ", "accentNum": "1", "speed": "9"},
    )
    assert response.status_code == 422, response.status_code


def test_karaoke_context_is_all_or_nothing_and_bounded() -> None:
    try:
        client, _ = _client()
    except Exception as exc:  # noqa: BLE001
        return _skip(f"test client unavailable ({exc})")

    def post(**extra):
        return client.post(
            "/api/attempt",
            files={"audio": ("a.wav", io.BytesIO(b"x"), "audio/wav")},
            data={"word": "猫", "reading": "ねこ", "accentNum": "1", **extra},
        )

    # One without the other.
    assert post(karaokeLeadInS="1.5").status_code == 422
    assert post(karaokeToleranceS="0.5").status_code == 422

    bad = [
        {"karaokeLeadInS": "-0.1", "karaokeToleranceS": "0.5"},
        {"karaokeLeadInS": "10.5", "karaokeToleranceS": "0.5"},
        {"karaokeLeadInS": "1.5", "karaokeToleranceS": "0"},
        {"karaokeLeadInS": "1.5", "karaokeToleranceS": "3.5"},
        {"karaokeLeadInS": "nan", "karaokeToleranceS": "0.5"},
        {"karaokeLeadInS": "1.5", "karaokeToleranceS": "inf"},
    ]
    for fields in bad:
        response = post(**fields)
        assert response.status_code == 422, (fields, response.status_code)

    # A valid pair gets through validation and reaches the pipeline intact.
    _StubOrchestrator.last_attempt = None
    post(karaokeLeadInS="1.5", karaokeToleranceS="0.5", speed="0.77")
    got = _StubOrchestrator.last_attempt
    assert got is not None and got["karaoke"] == (1.5, 0.5), got
    assert got["speed"] == 0.75, got
    _StubOrchestrator.last_attempt = None
    post()
    assert _StubOrchestrator.last_attempt["karaoke"] is None


def test_attempt_is_judged_against_every_voice_of_the_chosen_gender() -> None:
    """The reference voice the learner picks stands in for their own voice
    type: a male pick brings in every male voice and no female one."""
    try:
        client, _ = _client()
    except Exception as exc:  # noqa: BLE001
        return _skip(f"test client unavailable ({exc})")

    def send(style):
        _StubOrchestrator.last_attempt = None
        client.post(
            "/api/attempt",
            data={"word": "猫", "reading": "ねこ", "accentNum": "1", "styleId": str(style)},
            files={"audio": ("a.wav", b"RIFF0000WAVE", "audio/wav")},
        )
        return _StubOrchestrator.last_attempt

    got = send(10001)
    assert got["style_id"] == 10001
    assert got["range_style_ids"] == [10001, 10000], got["range_style_ids"]
    got = send(10007)
    assert got["range_style_ids"] == [10007, 10005], got["range_style_ids"]


def test_learner_gender_picks_the_range_and_the_alignment_voice() -> None:
    """A man who listens to a female voice is still aligned against, and
    judged by the range of, the male voices."""
    try:
        client, _ = _client()
    except Exception as exc:  # noqa: BLE001
        return _skip(f"test client unavailable ({exc})")

    def send(style, gender):
        _StubOrchestrator.last_attempt = None
        response = client.post(
            "/api/attempt",
            data={"word": "猫", "reading": "ねこ", "accentNum": "1", "styleId": str(style),
                  "learnerGender": gender},
            files={"audio": ("a.wav", b"RIFF0000WAVE", "audio/wav")},
        )
        return response, _StubOrchestrator.last_attempt

    _, got = send(10005, "male")
    assert got["style_id"] == 10001, got["style_id"]
    assert got["range_style_ids"] == [10001, 10000], got["range_style_ids"]
    _, got = send(10001, "male")
    assert got["style_id"] == 10001 and got["range_style_ids"] == [10001, 10000]
    _, got = send(10001, "female")
    assert got["style_id"] == 10005 and got["range_style_ids"] == [10005, 10007]
    response, got = send(10005, "robot")
    assert response.status_code == 422 and got is None, response.status_code


def test_same_gender_styles_cover_the_group_with_the_choice_first() -> None:
    from server.voices import same_gender_style_ids
    voices = [
        {"styleId": 10005, "gender": "female"}, {"styleId": 10001, "gender": "male"},
        {"styleId": 10007, "gender": "female"}, {"styleId": 10000, "gender": "male"},
        {"styleId": 1, "gender": "unknown"},
    ]
    assert same_gender_style_ids(voices, 10000) == [10000, 10001]
    assert same_gender_style_ids(voices, 10005) == [10005, 10007]
    # Unknown gender or an unlisted style: just the one voice.
    assert same_gender_style_ids(voices, 1) == [1]
    assert same_gender_style_ids(voices, 999) == [999]


def _main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"ok   {test.__name__}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {test.__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"ERR  {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(_main())
