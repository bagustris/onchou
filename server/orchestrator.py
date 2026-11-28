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
from .models import AttemptResponse, Evidence, Reference, Verdict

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
        # The judge is deliberately outside the job semaphore, so it needs its
        # own bound. One at a time: llama_cpp holds a single model instance
        # that is not safe to generate on concurrently, and one CPU-bound
        # generation already saturates a 2 vCPU box.
        self._judge_semaphore = asyncio.Semaphore(1)

    async def reference_for(
        self, reading: str, accent_num: int, style_id: int, pos: str | None = None,
        speed: float = 1.0,
    ) -> ReferenceResult:
        async with self._semaphore:
            return await self._reference.build(reading, accent_num, style_id, pos, speed)

    async def attempt(
        self,
        *,
        word: str,
        reading: str,
        accent_num: int,
        style_id: int,
        audio: bytes,
        pos: str | None = None,
        speed: float = 1.0,
        karaoke: tuple[float, float] | None = None,
        range_style_ids: list[int] | None = None,
    ) -> AttemptResponse:
        """Full pipeline for one recorded or uploaded attempt.

        `karaoke` is (lead_in_s, tolerance_s) when the recording was made
        against the pitch-accent time bar.

        `range_style_ids` are the voices of the reference's gender; each
        pitch step is judged against the range they span (agents/score.py).
        Only `style_id` is synthesized and aligned against -- it is the voice
        the learner heard -- the others contribute their pitch plan alone.
        """
        async with self._semaphore:
            # The reference is usually a cache hit and the learner's audio
            # always needs decoding, so these genuinely overlap on a cold word.
            reference_task = asyncio.create_task(
                self._reference.build(reading, accent_num, style_id, pos, speed)
            )
            learner_task = asyncio.create_task(
                asyncio.to_thread(_analyse_learner, audio, self._config.max_audio_seconds)
            )
            range_task = asyncio.create_task(self._range_plans(
                reading, accent_num, style_id, pos, speed, range_style_ids or [],
            ))

            try:
                reference_result = await reference_task
            except Exception:
                learner_task.cancel()
                range_task.cancel()
                raise

            try:
                learner_features = await learner_task
            except Exception:
                range_task.cancel()
                raise
            range_references = await range_task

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
                karaoke=karaoke,
                range_references=range_references,
            )

        # The judge runs outside the semaphore: it is the slowest stage and
        # holding a core slot through it would serialise everything behind it.
        verdict = await self._judge_verdict(evidence)
        return AttemptResponse(evidence=evidence, verdict=verdict)

    async def _range_plans(
        self, reading: str, accent_num: int, style_id: int, pos: str | None,
        speed: float, style_ids: list[int],
    ) -> list[Reference]:
        """Pitch plans of the other same-gender voices, skipping any that fail.

        A voice that cannot be planned only narrows the range; it is not a
        reason to refuse the attempt, which can always fall back to the one
        voice the learner heard.
        """
        others = [s for s in dict.fromkeys(style_ids) if s != style_id]
        if not others:
            return []
        results = await asyncio.gather(
            *(self._reference.plan(reading, accent_num, s, pos, speed) for s in others),
            return_exceptions=True,
        )
        plans: list[Reference] = []
        for style, result in zip(others, results):
            if isinstance(result, BaseException):
                log.warning("pitch plan for style %s failed (%s); range narrowed", style, result)
            else:
                plans.append(result)
        return plans

    async def _judge_verdict(self, evidence: Evidence) -> Verdict:
        base = templates.render(evidence)
        async with self._judge_semaphore:
            return await self._judge.run(evidence, base)


def _analyse_learner(audio: bytes, max_seconds: float) -> analyze.Features:
    samples = analyze.decode_audio(audio)
    # Checked here, between decode and feature extraction, because this is the
    # first point at which the true duration is known and the last point
    # before anything expensive runs.
    analyze.check_duration(samples, max_seconds)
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
