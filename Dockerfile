# onchou coach: the static PWA and its API in one container.
#
# One image serves both the Hugging Face Space and `docker compose` self-
# hosting. On a Space this is the whole application; self-hosted, the compose
# file can instead point VOICEVOX_URL at a separate engine container and this
# image skips spawning its own.
#
# Built FROM the official Nemo engine image rather than assembling the engine
# from source. The source route downloads the OpenJTalk dictionary from a
# SourceForge mirror at build time, which is a single point of failure outside
# anyone's control -- it failed with an unresolvable host the first time this
# was built, and would fail the same way on a Space rebuild. The published
# image already contains the engine, the core, the dictionary and ONNX
# Runtime, pinned together in a combination its maintainers tested.
FROM voicevox/voicevox_nemo_engine:cpu-latest

USER root

# ffmpeg is not optional. Chrome's MediaRecorder produces WebM/Opus, which
# libsndfile cannot open at all, and learners uploading their own files bring
# mp3 and m4a. Without ffmpeg the "upload a file" path only works for a
# minority of real inputs.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        libsndfile1 \
        curl \
    && rm -rf /var/lib/apt/lists/*

# --- application environment ---------------------------------------------
# A venv rather than installing alongside the engine. The engine's own
# dependencies live in uid 1000's user site (/home/user/.local), pinned to
# versions its maintainers chose; a venv disables user-site lookup, so the
# two environments cannot pull each other's numpy or FastAPI out from under
# them. Both run the image's Python 3.11.
#
# Note for the phase-2 ASR: Rudy-Ong/ASR_JA_Vowel_Devoicing declares
# requires-python >= 3.12, so it will need either its own interpreter added
# here or a check that its code actually runs on 3.11. Picking a 3.12 base
# was the original plan and was dropped when the engine image became the
# base -- the engine is the harder constraint.
ENV APP_VENV=/opt/appenv
RUN /opt/python/bin/python3 -m venv $APP_VENV \
    && $APP_VENV/bin/pip install --no-cache-dir --upgrade pip

COPY requirements.txt /tmp/requirements.txt
RUN $APP_VENV/bin/pip install --no-cache-dir -r /tmp/requirements.txt \
      --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu

# --- ASR (devoicing-aware phone recogniser) ------------------------------
# Torch comes from the CPU wheel index. The upstream project's own
# requirements resolve CUDA bindings and cuda-toolkit on Linux, which would
# add several gigabytes to an image that will never see a GPU.
#
# Only torch and torchaudio are installed, not the upstream training stack --
# no gradio, wandb or matplotlib. The model code itself is vendored under
# server/vendor/asr, pinned, so a change upstream cannot silently alter what
# this image recognises.
ARG WITH_ASR=1
ARG ASR_URL=https://media.githubusercontent.com/media/Rudy-Ong/ASR_JA_Vowel_Devoicing/main/models/model_bs8_lr1e-3_dw5.pt
RUN mkdir -p /opt/models && \
    if [ "$WITH_ASR" = "1" ]; then \
      $APP_VENV/bin/pip install --no-cache-dir torch torchaudio \
        --index-url https://download.pytorch.org/whl/cpu && \
      curl -sSfL "$ASR_URL" -o /opt/models/asr.pt \
      || echo "ASR checkpoint download failed; server will run pitch-only"; \
    fi

# --- judge model ---------------------------------------------------------
# Baked at build time so a cold start does not also pay a download. The
# official Qwen/Qwen3-1.7B-GGUF repo publishes only Q8_0 (~1.8 GB); the
# community Q4_K_M is roughly 1.1 GB and about twice as fast on 2 vCPU,
# which is the difference between a usable and an unusable wait here.
# A failed download is not fatal: the server falls back to the deterministic
# template feedback, which is always available.
ARG JUDGE_REPO=unsloth/Qwen3-1.7B-GGUF
ARG JUDGE_FILE=Qwen3-1.7B-Q4_K_M.gguf
ARG WITH_JUDGE=1
RUN if [ "$WITH_JUDGE" = "1" ]; then \
      curl -sSfL "https://huggingface.co/${JUDGE_REPO}/resolve/main/${JUDGE_FILE}" \
        -o /opt/models/judge.gguf \
      || echo "judge model download failed; falling back to templates"; \
    fi

# --- application ---------------------------------------------------------
# The whole static site plus the server package. The static files are
# unmodified, which is what lets the same tree keep deploying to GitHub Pages.
WORKDIR /home/user/app
COPY --chown=user:user . .
RUN chown -R user:user /home/user/app /opt/models

ENV ENGINE_DIR=/opt/voicevox_engine \
    VOICELIB_DIR=/opt/voicevox_core \
    RUNTIME_DIR=/opt/onnxruntime/lib \
    ENGINE_PYTHON=/opt/python/bin/python3 \
    ENGINE_PORT=50121 \
    JUDGE_MODEL=/opt/models/judge.gguf \
    ASR_CHECKPOINT=/opt/models/asr.pt \
    STATIC_DIR=/home/user/app \
    CACHE_DIR=/tmp/onchou-cache \
    ENABLE_ASR=1 \
    PORT=7860

# uid 1000, which is what Hugging Face Spaces expects and what the engine's
# dependencies are installed for -- the subprocess inherits this user and so
# finds /home/user/.local.
USER user

EXPOSE 7860

# The base image's ENTRYPOINT prints the engine README and execs its
# argument; harmless, but this image's entry point is our API, so it is
# cleared to keep the startup path obvious.
ENTRYPOINT []

# Single worker on purpose: the engine subprocess and the judge model are
# per-process state, and a second worker would duplicate both on a box with
# 2 vCPU and no memory to spare.
CMD ["sh", "-c", "$APP_VENV/bin/uvicorn server.app:app --host 0.0.0.0 --port ${PORT} --workers 1"]
