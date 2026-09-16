"""Orchestrator: the fixed pipeline every attempt runs through.

Plain asyncio, no agent framework. The graph here has no branching on model
output, no tool selection and no loop -- it is reference and analysis in
parallel, then align, score, judge. A framework would add cold-start seconds
and a dependency to a box with 2 vCPU and nothing to gain.

Concurrency is capped by a semaphore sized to the core count. The CPU-bound
stages (decode, F0, MFCC, DTW) run in threads so the event loop keeps
serving the static UI and the health probe while a verdict is being computed.
"""

from __future__ import annotations

import asyncio
import logging

from .agents import align as align_mod
from .agents import analyze, score as score_mod, templates
from .agents.asr import AsrAgent
from .agents.judge import Judge
from .agents.reference import ReferenceAgent, ReferenceResult
from .config import Config
from .models import AttemptResponse, Evidence, Verdict

log = logging.getLogger(__name__)


class Orchestrator:
    def __init__(
        self,
        config: Config,
        reference: ReferenceAgent,
        judge: Judge,
        asr: AsrAgent | None = None,
    ) -> None:
        self._config = config
        self._reference = reference
        self._judge = judge
        # Optional by construction: when ASR is off, `transcribe` returns None
        # and the evidence simply carries no `asr` block.
        self._asr = asr if asr is not None else AsrAgent(config)
        self._semaphore = asyncio.Semaphore(config.max_concurrent_jobs)

    async def reference_for(
        self, reading: str, accent_num: int, style_id: int, pos: str | None = None
    ) -> ReferenceResult:
        async with self._semaphore:
            return await self._reference.build(reading, accent_num, style_id, pos)

    async def attempt(
        self,
        *,
        word: str,
        reading: str,
        accent_num: int,
        style_id: int,
        audio: bytes,
        pos: str | None = None,
    ) -> AttemptResponse:
        """Full pipeline for one recorded or uploaded attempt."""
        async with self._semaphore:
            # The reference is usually a cache hit and the learner's audio
            # always needs decoding, so these genuinely overlap on a cold word.
            reference_task = asyncio.create_task(
                self._reference.build(reading, accent_num, style_id, pos)
            )
            learner_task = asyncio.create_task(asyncio.to_thread(_analyse_learner, audio))

            try:
                reference_result = await reference_task
            except Exception:
                learner_task.cancel()
                raise

            try:
                learner_features = await learner_task
            except Exception:
                raise

            reference_features = await asyncio.to_thread(
                _analyse_reference, reference_result.wav
            )

            boundaries = [(m.start_s, m.end_s) for m in reference_result.reference.moras]

            # Alignment and recognition are independent: one asks where the
            # morae are, the other asks what was said. Both are CPU-bound and
            # run off the event loop.
            alignment, asr_result = await asyncio.gather(
                asyncio.to_thread(
                    align_mod.align, learner_features, reference_features, boundaries
                ),
                self._asr.transcribe(
                    learner_features.samples, reference_result.reference.moras
                ),
            )

            evidence = score_mod.score(
                word=word,
                reference=reference_result.reference,
                learner=learner_features,
                alignment=alignment,
                asr=asr_result,
            )

        # The judge runs outside the semaphore: it is the slowest stage and
        # holding a core slot through it would serialise everything behind it.
        verdict = await self._judge_verdict(evidence)
        return AttemptResponse(evidence=evidence, verdict=verdict)

    async def _judge_verdict(self, evidence: Evidence) -> Verdict:
        base = templates.render(evidence)
        return await self._judge.run(evidence, base)


def _analyse_learner(audio: bytes) -> analyze.Features:
    samples = analyze.decode_audio(audio)
    return analyze.extract(samples, trim=True)


def _analyse_reference(wav: bytes) -> analyze.Features:
    """Analyse the reference with the same extractor as the learner.

    Symmetry is the point: VOICEVOX does report a per-mora `pitch`, but its
    units are not documented anywhere we could verify, so depending on them
    numerically would be building on an assumption. Running Praat over the
    synthesized waveform instead means both sides of the comparison are
    measured the same way and the units cancel.
    """
    samples = analyze.decode_audio(wav)
    return analyze.extract(samples, trim=True)
