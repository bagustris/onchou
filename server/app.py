"""FastAPI application: the API plus the existing static site, one origin.

Serving index.html and js/ from here rather than from a second host is what
removes CORS, the backend-URL setting and the cross-origin cold-start
handshake from the picture entirely. The static files are untouched, so the
same tree still deploys to GitHub Pages and behaves exactly as it does today
when there is no server at all.

Every endpoint degrades rather than failing the page: if the engine never
came up, /api/health says so and the client quietly keeps using the
browser's own speech synthesis.
"""

from __future__ import annotations

import json
import logging
import math
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .accent import FRAMES, mora_count
from .agents.analyze import AudioDecodeError
from .agents.asr import AsrAgent
from .agents.judge import Judge
from .agents.reference import ReferenceAgent, UnreadableReading
from .cache import ReferenceCache
from .config import load_config
from .engine import EngineUnavailable, VoicevoxEngine
from .models import AttemptResponse
from .orchestrator import Orchestrator
from .voices import default_style_id, describe_voices, same_gender_style_ids

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)

config = load_config()


@asynccontextmanager
async def lifespan(app: FastAPI):
    engine = VoicevoxEngine(config)
    cache = ReferenceCache(config.cache_dir, config.cache_max_entries)
    judge = Judge(config)
    asr = AsrAgent(config)

    app.state.engine = engine
    app.state.judge = judge
    app.state.asr = asr
    app.state.orchestrator = Orchestrator(
        config, ReferenceAgent(engine, cache), judge, asr
    )

    await engine.start()
    try:
        yield
    finally:
        await engine.stop()


app = FastAPI(title="onchou coach", lifespan=lifespan, docs_url="/api/docs")


@app.get("/api/health")
async def health() -> dict:
    engine: VoicevoxEngine = app.state.engine
    judge: Judge = app.state.judge
    return {
        "status": "ok",
        "voicevox": {
            "ready": engine.ready,
            "starting": engine.starting,
            "version": engine.version,
        },
        "judge": {
            "enabled": judge.enabled,
            "loaded": judge.loaded,
        },
        "asr": {
            "enabled": app.state.asr.enabled,
            "loaded": app.state.asr.loaded,
        },
        # The client uses this to decide whether to offer the coach at all.
        "coach_available": engine.ready,
    }


@app.get("/api/warm")
async def warm() -> Response:
    """Readiness probe the client polls while a sleeping Space wakes up."""
    engine: VoicevoxEngine = app.state.engine
    if engine.ready:
        return JSONResponse({"ready": True})
    if engine.starting:
        return JSONResponse(
            {"ready": False, "starting": True, "detail": "engine is still starting"},
            status_code=503,
            headers={"Retry-After": "5"},
        )
    # Given up, or never had an engine to start. Distinct from "starting" so
    # the client stops polling and hides the coach instead of spinning.
    return JSONResponse(
        {"ready": False, "starting": False, "detail": "engine unavailable"},
        status_code=503,
    )


# Kana, the prolonged-sound mark, and the mora-splitting small kana. A reading
# is the only free-text field these endpoints take, and it is fed straight to
# a synthesizer whose output is then written to a disk cache -- on a public
# Space that is not something to leave open to arbitrary input.
_KANA = re.compile(r"^[぀-ゟ゠-ヿー]+$")
_MAX_READING_MORAS = 24


def _validated_reading(reading: str) -> str:
    if not reading or not _KANA.match(reading):
        raise HTTPException(
            status_code=422, detail="reading must be kana"
        )
    if mora_count(reading) > _MAX_READING_MORAS:
        raise HTTPException(
            status_code=422, detail=f"reading exceeds {_MAX_READING_MORAS} morae"
        )
    return reading


def _validated_accent(accent_num: int, reading: str) -> int:
    # Kanjium uses 0 for heiban and 1..N for a drop after mora N. Anything
    # past the word's own length describes a fall that cannot happen.
    if not 0 <= accent_num <= mora_count(reading):
        raise HTTPException(
            status_code=422,
            detail=f"accentNum must be between 0 and {mora_count(reading)}",
        )
    return accent_num


def _validated_pos(pos: str) -> str:
    if pos not in FRAMES:
        raise HTTPException(
            status_code=422, detail=f"pos must be one of {sorted(FRAMES)}"
        )
    return pos


_MIN_SPEED, _MAX_SPEED = 0.25, 2.0


def _validated_speed(speed: float) -> float:
    if not math.isfinite(speed) or not _MIN_SPEED <= speed <= _MAX_SPEED:
        raise HTTPException(
            status_code=422,
            detail=f"speed must be between {_MIN_SPEED} and {_MAX_SPEED}",
        )
    # Snapped because speed is part of the disk cache key: an arbitrary float
    # would let one client fill the cache with near-identical syntheses.
    return round(speed * 20) / 20


def _validated_karaoke(
    lead_in_s: float | None, tolerance_s: float | None
) -> tuple[float, float] | None:
    if lead_in_s is None and tolerance_s is None:
        return None
    if lead_in_s is None or tolerance_s is None:
        raise HTTPException(
            status_code=422,
            detail="karaokeLeadInS and karaokeToleranceS must be sent together",
        )
    if not (math.isfinite(lead_in_s) and 0.0 <= lead_in_s <= 10.0):
        raise HTTPException(status_code=422, detail="karaokeLeadInS must be between 0 and 10")
    if not (math.isfinite(tolerance_s) and 0.0 < tolerance_s <= 3.0):
        raise HTTPException(
            status_code=422, detail="karaokeToleranceS must be above 0 and at most 3"
        )
    return lead_in_s, tolerance_s


async def _resolve_style(style_id: int | None) -> int:
    """Turn an omitted or unknown style into a real Nemo talk style.

    Nemo's talk styles start at 10000, so the old `styleId = 0` default was
    never a valid speaker -- any caller that omitted the parameter got a
    synthesis failure instead of a sensible voice.
    """
    engine: VoicevoxEngine = app.state.engine
    try:
        available = describe_voices(await engine.speakers())
    except Exception:  # noqa: BLE001 - engine errors surface at synthesis
        available = []

    known = {v["styleId"] for v in available}
    if style_id and style_id in known:
        return style_id
    if style_id and known:
        raise HTTPException(status_code=422, detail=f"unknown styleId {style_id}")

    resolved = default_style_id(available, "female")
    if resolved is None:
        raise HTTPException(status_code=503, detail="no voices available")
    return resolved


async def _scoring_voices(style_id: int, learner_gender: str | None) -> tuple[int, list[int]]:
    """The voice the take is aligned against, and the voices of the range.

    The range is every talk style of the learner's own gender
    (server/voices.py). Without `learner_gender` that is the gender of the
    voice they heard, as before. When they heard the other gender, the take
    is aligned against a voice of their own instead: across genders the MFCC
    alignment was rejected for over half of male takes (design doc, "Judging
    against a range of same-gender voices").
    """
    engine: VoicevoxEngine = app.state.engine
    try:
        available = describe_voices(await engine.speakers())
    except Exception:  # noqa: BLE001 - no listing just means no range
        return style_id, [style_id]
    heard = next((v["gender"] for v in available if v["styleId"] == style_id), "unknown")
    if learner_gender and heard != "unknown" and learner_gender != heard:
        style_id = default_style_id(available, learner_gender) or style_id
    return style_id, same_gender_style_ids(available, style_id)


@app.get("/api/voices")
async def voices() -> dict:
    engine: VoicevoxEngine = app.state.engine
    try:
        await engine.ensure_ready()
        raw = await engine.speakers()
    except Exception as exc:  # noqa: BLE001 - any failure here means no voices
        raise HTTPException(status_code=503, detail=f"voices unavailable: {exc}") from exc
    return {"voices": describe_voices(raw)}


@app.get("/api/reference")
async def reference(
    reading: str, accentNum: int, styleId: int | None = None, pos: str = "other",
    speed: float = 1.0,
) -> Response:
    """Reference audio for one word. Returns WAV with the ground truth in headers.

    Audio comes back as a body rather than base64 in JSON so the browser can
    hand the URL straight to an <audio> element and let the HTTP cache do its
    job. The per-mora detail travels alongside it as a JSON header.
    """
    reading = _validated_reading(reading)
    accentNum = _validated_accent(accentNum, reading)
    pos = _validated_pos(pos)
    speed = _validated_speed(speed)
    styleId = await _resolve_style(styleId)

    orchestrator: Orchestrator = app.state.orchestrator
    try:
        result = await orchestrator.reference_for(
            reading, accentNum, styleId, pos, speed
        )
    except UnreadableReading as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except EngineUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        log.exception("reference synthesis failed")
        raise HTTPException(status_code=502, detail=f"synthesis failed: {exc}") from exc

    return Response(
        content=result.wav,
        media_type="audio/wav",
        headers={
            # HTTP header values are latin-1, and this payload is full of
            # kana. `ensure_ascii` escapes them to \uXXXX, which survives the
            # transport and JSON.parse's back to the same string in the
            # browser. Without it every single word 500s on the way out.
            "X-Onchou-Reference": json.dumps(
                result.reference.model_dump(mode="json"), ensure_ascii=True
            ),
            # Cached hard, but only safe because the client puts the engine
            # version in the URL (see js/coach.js referenceUrl). Without that
            # a learner could keep hearing a reference synthesized by the old
            # engine while /api/attempt scored them against a new one.
            "Cache-Control": "public, max-age=86400",
            "X-Onchou-Engine": app.state.engine.version or "unknown",
        },
    )


@app.get("/api/reference/detail")
async def reference_detail(
    reading: str, accentNum: int, styleId: int | None = None, pos: str = "other",
    speed: float = 1.0,
) -> dict:
    """The same ground truth as JSON, for clients that want it without the audio."""
    reading = _validated_reading(reading)
    accentNum = _validated_accent(accentNum, reading)
    pos = _validated_pos(pos)
    speed = _validated_speed(speed)
    styleId = await _resolve_style(styleId)

    orchestrator: Orchestrator = app.state.orchestrator
    try:
        result = await orchestrator.reference_for(
            reading, accentNum, styleId, pos, speed
        )
    except UnreadableReading as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except EngineUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return result.reference.model_dump()


@app.post("/api/attempt", response_model=AttemptResponse)
async def attempt(
    audio: UploadFile = File(...),
    word: str = Form(...),
    reading: str = Form(...),
    accentNum: int = Form(...),
    styleId: int | None = Form(None),
    pos: str = Form("other"),
    speed: float = Form(1.0),
    karaokeLeadInS: float | None = Form(None),
    karaokeToleranceS: float | None = Form(None),
    learnerGender: str | None = Form(None),
) -> AttemptResponse:
    """Score one recorded or uploaded attempt."""
    # Read one byte past the limit rather than the whole upload: `read()` with
    # no argument pulls the entire file in before the size check, so an
    # oversized request is fully materialised only to be rejected.
    data = await audio.read(config.max_upload_bytes + 1)
    if not data:
        raise HTTPException(status_code=422, detail="empty upload")
    if len(data) > config.max_upload_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"audio exceeds {config.max_upload_bytes // (1024 * 1024)} MB",
        )

    reading = _validated_reading(reading)
    accentNum = _validated_accent(accentNum, reading)
    pos = _validated_pos(pos)
    speed = _validated_speed(speed)
    karaoke = _validated_karaoke(karaokeLeadInS, karaokeToleranceS)
    styleId = await _resolve_style(styleId)
    if learnerGender not in (None, "", "female", "male"):
        raise HTTPException(status_code=422, detail="learnerGender must be female or male")
    styleId, range_style_ids = await _scoring_voices(styleId, learnerGender or None)

    orchestrator: Orchestrator = app.state.orchestrator
    try:
        return await orchestrator.attempt(
            word=word, reading=reading, accent_num=accentNum,
            style_id=styleId, audio=data, pos=pos, speed=speed, karaoke=karaoke,
            range_style_ids=range_style_ids,
        )
    except (AudioDecodeError, UnreadableReading) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except EngineUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        log.exception("attempt scoring failed")
        raise HTTPException(status_code=500, detail=f"scoring failed: {exc}") from exc


# --- static site ---------------------------------------------------------
# Mounted last so it cannot shadow /api. The service worker is served from
# the root scope on purpose; mounting the app anywhere else would silently
# break its scope.

_static = config.static_dir


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(_static / "index.html")


if (_static / "index.html").exists():
    app.mount("/", StaticFiles(directory=str(_static), html=True), name="static")
else:  # pragma: no cover - only when run outside the repo
    log.warning("static directory %s has no index.html; serving API only", _static)
