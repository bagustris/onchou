"""Runtime configuration, all via environment variables.

Defaults are chosen for the free Hugging Face Space (one container, 2 vCPU,
no persistent disk). Self-hosting overrides the same names, so there is one
configuration surface rather than two.
"""

from __future__ import annotations

import os
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

# VOICEVOX Nemo's own run.py defaults to 50121 (not 50021 -- the Docker
# README's example maps a different port, and the two disagree). We launch
# the engine ourselves and pass --port explicitly, so this is the value that
# actually decides it rather than something to probe for.
DEFAULT_ENGINE_PORT = 50121


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ[name])
    except (KeyError, ValueError):
        return default


@dataclass(frozen=True)
class Config:
    """Resolved settings for one process."""

    # --- VOICEVOX -------------------------------------------------------
    # When set, an engine is already running somewhere (the docker compose
    # profile, or a developer's desktop VOICEVOX) and we must not spawn one.
    voicevox_url: str | None = field(
        default_factory=lambda: os.environ.get("VOICEVOX_URL") or None
    )
    engine_port: int = field(default_factory=lambda: _env_int("ENGINE_PORT", DEFAULT_ENGINE_PORT))
    engine_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("ENGINE_DIR", "/opt/voicevox/engine"))
    )
    voicelib_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("VOICELIB_DIR", "/opt/voicevox_core"))
    )
    # ONNX Runtime shared libraries. The official image's own CMD passes
    # --runtime_dir, and the engine cannot load its models without it.
    runtime_dir: Path | None = field(
        default_factory=lambda: (
            Path(os.environ["RUNTIME_DIR"]) if os.environ.get("RUNTIME_DIR") else None
        )
    )
    engine_threads: int = field(default_factory=lambda: _env_int("VV_CPU_NUM_THREADS", 2))
    # The engine pins its own FastAPI/numpy versions, which will not always
    # agree with the analysis stack's. It therefore gets its own virtualenv
    # and is launched with that interpreter rather than ours; outside Docker
    # this falls back to the current interpreter for local development.
    engine_python: str = field(
        default_factory=lambda: os.environ.get("ENGINE_PYTHON") or sys.executable
    )

    # --- judge ----------------------------------------------------------
    judge_model_path: Path | None = field(
        default_factory=lambda: (
            Path(os.environ["JUDGE_MODEL"]) if os.environ.get("JUDGE_MODEL") else None
        )
    )
    judge_enabled: bool = field(default_factory=lambda: _env_bool("ENABLE_JUDGE", True))
    judge_threads: int = field(default_factory=lambda: _env_int("JUDGE_THREADS", 2))
    judge_timeout_s: float = field(default_factory=lambda: float(os.environ.get("JUDGE_TIMEOUT", "30")))

    # --- ASR (phase 2, off by default on the free Space) ----------------
    asr_enabled: bool = field(default_factory=lambda: _env_bool("ENABLE_ASR", False))
    asr_checkpoint: Path | None = field(
        default_factory=lambda: (
            Path(os.environ["ASR_CHECKPOINT"]) if os.environ.get("ASR_CHECKPOINT") else None
        )
    )

    # --- limits ---------------------------------------------------------
    # An attempt at a single word. Generous enough for a slow learner saying
    # a long word plus a particle, small enough that a stray upload cannot
    # exhaust a 2 vCPU box.
    max_upload_bytes: int = field(default_factory=lambda: _env_int("MAX_UPLOAD_BYTES", 5 * 1024 * 1024))
    max_audio_seconds: float = field(default_factory=lambda: float(os.environ.get("MAX_AUDIO_SECONDS", "15")))

    # Free Spaces have no persistent disk, so the reference cache is
    # deliberately ephemeral and capped rather than unbounded.
    # Defaults via tempfile rather than a literal "/tmp" so a local run on
    # Windows or macOS lands somewhere writable; in the container this
    # resolves to /tmp anyway.
    cache_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("CACHE_DIR") or (Path(tempfile.gettempdir()) / "onchou-cache")
        )
    )
    cache_max_entries: int = field(default_factory=lambda: _env_int("CACHE_MAX_ENTRIES", 512))

    # Matches the 2 vCPU free tier; raise when self-hosting on real cores.
    max_concurrent_jobs: int = field(default_factory=lambda: _env_int("MAX_CONCURRENT_JOBS", 2))

    static_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("STATIC_DIR", ".")).resolve()
    )

    @property
    def spawns_engine(self) -> bool:
        """True when this process is responsible for the engine's lifetime."""
        return self.voicevox_url is None

    @property
    def engine_base_url(self) -> str:
        return self.voicevox_url or f"http://127.0.0.1:{self.engine_port}"


def load_config() -> Config:
    return Config()
