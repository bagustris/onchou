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
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .agents.analyze import AudioDecodeError
from .agents.asr import AsrAgent
from .agents.judge import Judge
from .agents.reference import ReferenceAgent, UnreadableReading
from .cache import ReferenceCache
from .config import load_config
from .engine import EngineUnavailable, VoicevoxEngine
from .models import AttemptResponse
from .orchestrator import Orchestrator
from .voices import describe_voices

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
async def reference(reading: str, accentNum: int, styleId: int = 0, pos: str = "other") -> Response:
    """Reference audio for one word. Returns WAV with the ground truth in headers.

    Audio comes back as a body rather than base64 in JSON so the browser can
    hand the URL straight to an <audio> element and let the HTTP cache do its
    job. The per-mora detail travels alongside it as a JSON header.
    """
    orchestrator: Orchestrator = app.state.orchestrator
    try:
        result = await orchestrator.reference_for(reading, accentNum, styleId, pos)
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
            "Cache-Control": "public, max-age=86400",
        },
    )


@app.get("/api/reference/detail")
async def reference_detail(reading: str, accentNum: int, styleId: int = 0, pos: str = "other") -> dict:
    """The same ground truth as JSON, for clients that want it without the audio."""
    orchestrator: Orchestrator = app.state.orchestrator
    try:
        result = await orchestrator.reference_for(reading, accentNum, styleId, pos)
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
    styleId: int = Form(0),
    pos: str = Form("other"),
) -> AttemptResponse:
    """Score one recorded or uploaded attempt."""
    data = await audio.read()
    if not data:
        raise HTTPException(status_code=422, detail="empty upload")
    if len(data) > config.max_upload_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"audio exceeds {config.max_upload_bytes // (1024 * 1024)} MB",
        )

    orchestrator: Orchestrator = app.state.orchestrator
    try:
        return await orchestrator.attempt(
            word=word, reading=reading, accent_num=accentNum,
            style_id=styleId, audio=data, pos=pos,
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
