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
        ]


class _StubOrchestrator:
    """Records what the endpoint resolved, without synthesizing anything."""

    last_style: int | None = None

    async def reference_for(self, reading, accent_num, style_id, pos=None):
        _StubOrchestrator.last_style = style_id
        raise RuntimeError("synthesis not attempted in this test")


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
