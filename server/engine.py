"""VOICEVOX Nemo engine: process supervision and HTTP client.

The engine is itself a FastAPI app. On the Hugging Face Space our own API
must own port 7860, so the engine runs as a child process on an internal
port and we gate readiness on it. When `VOICEVOX_URL` is set (the docker
compose profile, or a developer's desktop VOICEVOX) no child is spawned and
this module is a plain client.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
from typing import Any

import httpx

from .config import Config

log = logging.getLogger(__name__)

# The engine loads ONNX voice models on first synthesis, so readiness is not
# instant even once the port answers.
_READY_TIMEOUT_S = 180.0
_READY_POLL_S = 1.0


class EngineUnavailable(RuntimeError):
    """The engine is not (yet) able to serve requests."""


class VoicevoxEngine:
    """Owns the engine subprocess (when we spawn it) and talks to it."""

    def __init__(self, config: Config) -> None:
        self._config = config
        self._process: subprocess.Popen[bytes] | None = None
        self._client: httpx.AsyncClient | None = None
        self._ready = False
        # Distinct from "not ready": the client shows a waking state for
        # `starting` and hides the coach entirely once we give up.
        self._starting = False
        self._ready_task: asyncio.Task[None] | None = None
        self._version: str | None = None
        self._speakers: list[dict[str, Any]] | None = None

    # --- lifecycle ------------------------------------------------------

    async def start(self) -> None:
        """Spawn the engine if we own it and begin waiting for it, in the
        background.

        Called from FastAPI's lifespan, which means it MUST return promptly:
        uvicorn does not bind the port until lifespan startup completes, so
        awaiting readiness here would leave the whole app -- including the
        static UI and the health probe -- unreachable for as long as the
        engine takes to load, or for the full timeout when it is not
        installed at all.

        Loading in the background is also the behaviour a sleeping Space
        needs: the page must be able to render and report "waking up" while
        the ONNX models are still coming in.
        """
        self._client = httpx.AsyncClient(
            base_url=self._config.engine_base_url,
            timeout=httpx.Timeout(60.0, connect=5.0),
        )

        if self._config.spawns_engine and not self._spawn():
            # Nothing to wait for -- no engine binary and no external URL.
            self._starting = False
            return

        self._starting = True
        self._ready_task = asyncio.create_task(self._watch_ready())

    async def _watch_ready(self) -> None:
        try:
            await self._await_ready()
        except Exception as exc:  # noqa: BLE001 - degradation is the point
            log.warning("VOICEVOX engine unavailable: %s", exc)
        finally:
            self._starting = False

    def _spawn(self) -> bool:
        """Start the engine subprocess. False when there is nothing to start."""
        cfg = self._config
        run_py = cfg.engine_dir / "run.py"
        if not run_py.exists():
            log.warning("engine not installed at %s; not spawning", run_py)
            return False

        cmd = [
            cfg.engine_python,
            str(run_py),
            "--voicelib_dir", str(cfg.voicelib_dir),
            "--host", "127.0.0.1",
            "--port", str(cfg.engine_port),
            "--cpu_num_threads", str(cfg.engine_threads),
        ]
        if cfg.runtime_dir is not None:
            # Matches what the official image's own CMD passes; the engine
            # cannot load its ONNX models without being told where the
            # runtime lives.
            cmd += ["--runtime_dir", str(cfg.runtime_dir)]
        log.info("starting VOICEVOX Nemo engine: %s", " ".join(cmd))
        self._process = subprocess.Popen(
            cmd,
            cwd=str(cfg.engine_dir),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )
        return True

    async def _await_ready(self) -> None:
        assert self._client is not None
        deadline = asyncio.get_running_loop().time() + _READY_TIMEOUT_S
        last: Exception | None = None
        while asyncio.get_running_loop().time() < deadline:
            if self._process is not None and self._process.poll() is not None:
                raise EngineUnavailable(
                    f"engine exited with code {self._process.returncode}"
                )
            try:
                response = await self._client.get("/version")
                response.raise_for_status()
                self._version = response.text.strip().strip('"')
                self._ready = True
                log.info("VOICEVOX engine ready (version %s)", self._version)
                return
            except Exception as exc:  # noqa: BLE001 - retried below
                last = exc
                await asyncio.sleep(_READY_POLL_S)
        raise EngineUnavailable(f"engine did not become ready: {last}")

    async def stop(self) -> None:
        if self._ready_task is not None and not self._ready_task.done():
            self._ready_task.cancel()
            try:
                await self._ready_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._ready_task = None
        self._starting = False
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        if self._process is not None and self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._process.kill()
        self._process = None
        self._ready = False

    # --- state ----------------------------------------------------------

    @property
    def ready(self) -> bool:
        """Whether the engine answered /version and has not since died."""
        if self._process is not None and self._process.poll() is not None:
            self._ready = False
        return self._ready

    @property
    def starting(self) -> bool:
        """Still loading. The client shows a waking state rather than an error."""
        return self._starting and not self.ready

    @property
    def version(self) -> str | None:
        return self._version

    async def ensure_ready(self) -> None:
        """Re-probe once if we think the engine is down.

        Covers the case where the engine was slow to load rather than truly
        broken, so a learner's second attempt succeeds without a restart.
        """
        if self.ready:
            return
        if self._client is None:
            raise EngineUnavailable("engine client not initialised")
        try:
            response = await self._client.get("/version", timeout=5.0)
            response.raise_for_status()
        except Exception as exc:  # noqa: BLE001
            raise EngineUnavailable(str(exc)) from exc
        self._version = response.text.strip().strip('"')
        self._ready = True

    # --- API ------------------------------------------------------------

    def _require(self) -> httpx.AsyncClient:
        if self._client is None:
            raise EngineUnavailable("engine client not initialised")
        return self._client

    def _mark_down(self, exc: Exception) -> None:
        """Drop readiness after a failed call.

        `ready` can only see a *spawned* child exiting. With VOICEVOX_URL set
        there is no child at all, so an external engine that dies would leave
        `_ready` true forever: /api/health would keep advertising the coach
        and `ensure_ready` would keep returning without probing anything. A
        failed request is the only evidence available in that configuration,
        so it is treated as evidence.
        """
        log.warning("VOICEVOX request failed (%s); marking engine not ready", exc)
        self._ready = False

    async def speakers(self) -> list[dict[str, Any]]:
        """Cached /speakers payload (it never changes while the engine runs)."""
        if self._speakers is None:
            self._speakers = await self._json("GET", "/speakers")
        return self._speakers

    async def _json(self, method: str, path: str, **kwargs: Any) -> Any:
        """One request, with failures recorded against engine readiness."""
        try:
            response = await self._require().request(method, path, **kwargs)
            response.raise_for_status()
        except EngineUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            self._mark_down(exc)
            raise
        return response.json()

    async def audio_query(self, text: str, style_id: int) -> dict[str, Any]:
        return await self._json(
            "POST", "/audio_query", params={"text": text, "speaker": style_id}
        )

    async def mora_data(self, accent_phrases: list[dict[str, Any]], style_id: int) -> list[dict[str, Any]]:
        """Recompute per-mora pitch and length after editing accent.

        Required after an accent override: the moras returned by
        /audio_query carry pitches predicted for the engine's *own* accent
        guess, so changing `accent` without this leaves the contour
        describing the old pattern.
        """
        return await self._json(
            "POST", "/mora_data", params={"speaker": style_id}, json=accent_phrases
        )

    async def synthesis(self, query: dict[str, Any], style_id: int) -> bytes:
        try:
            response = await self._require().post(
                "/synthesis", params={"speaker": style_id}, json=query
            )
            response.raise_for_status()
        except EngineUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            self._mark_down(exc)
            raise
        return response.content
