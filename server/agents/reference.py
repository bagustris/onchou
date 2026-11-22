"""Reference agent: turn a word into synthesized audio plus ground truth.

This is where Kanjium's authority is imposed on VOICEVOX. The engine has its
own accent dictionary and will happily synthesize a different accent than
`data/words.json` says is correct; if that were left alone the learner would
be scored against one pattern and hear another.

What comes back is worth more than audio: VOICEVOX reports each mora's
consonant, vowel, duration and -- by upper-casing the vowel -- whether it
devoices. That is per-mora ground truth with exact timing, which is what the
alignment stage anchors to.
"""

from __future__ import annotations

import hashlib
import json
import math
import logging
from dataclasses import dataclass
from typing import Any

from .. import phonemes
from ..accent import (
    accent_type,
    carrier_text,
    frame_for,
    mora_count,
    scored_mora_count,
    spoken_moras,
    target_pattern,
    voicevox_accent,
)
from ..cache import ReferenceCache
from ..engine import VoicevoxEngine
from ..models import Reference, ReferenceMora

log = logging.getLogger(__name__)


class UnreadableReading(ValueError):
    """The reading could not be analysed into morae (not kana, or empty)."""

# We drive the query ourselves so the mora timeline is predictable: the query's
# consonant_length/vowel_length are unscaled, so `_build_reference` divides them
# by speedScale to get the durations actually rendered, and mono output keeps
# the analysis stage from having to downmix.
_OUTPUT_SAMPLE_RATE = 24000


@dataclass
class ReferenceResult:
    reference: Reference
    wav: bytes


class ReferenceAgent:
    def __init__(self, engine: VoicevoxEngine, cache: ReferenceCache) -> None:
        self._engine = engine
        self._cache = cache

    def cache_key(
        self, reading: str, accent_num: int, style_id: int, frame: str,
        speed: float = 1.0,
    ) -> str:
        raw = "|".join([
            reading,
            str(accent_num),
            str(style_id),
            frame,
            # Fixed-width so 1, 1.0 and 1.00 cannot become three entries for
            # the same audio.
            f"{speed:.2f}",
            self._engine.version or "unknown",
        ])
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()

    async def build(
        self, reading: str, accent_num: int, style_id: int, pos: str | None = None,
        speed: float = 1.0,
    ) -> ReferenceResult:
        """Synthesize the carrier sentence for `reading` at the Kanjium accent."""
        # Readiness first, because the cache key includes the engine version
        # and `ensure_ready` is what discovers it. Keying before this made the
        # first request of every process write under an "unknown" key that no
        # later request would ever look up again.
        await self._engine.ensure_ready()

        # The frame is part of what is synthesized, so it belongs in the key.
        key = self.cache_key(reading, accent_num, style_id, frame_for(pos), speed)

        cached = self._cache.get(key)
        if cached is not None:
            payload, wav = cached
            return ReferenceResult(Reference.model_validate(payload), wav)

        query = await self._query(reading, accent_num, style_id, pos, speed)
        wav = await self._engine.synthesis(query, style_id)
        reference = _build_reference(
            query=query,
            reading=reading,
            accent_num=accent_num,
            style_id=style_id,
            pos=pos,
            speed=speed,
        )

        self._cache.put(key, json.loads(reference.model_dump_json()), wav)
        return ReferenceResult(reference, wav)

    async def plan(
        self, reading: str, accent_num: int, style_id: int, pos: str | None = None,
        speed: float = 1.0,
    ) -> Reference:
        """The reference's per-mora ground truth WITHOUT synthesizing audio.

        `rel_semitones` is the engine's own pitch plan (`mora.pitch`), which
        is fixed by the query alone, so the other voices that define a pitch
        step's accepted range (agents/score.py) cost two light engine calls
        each instead of a synthesis. A full build already cached under the
        same inputs is reused rather than re-queried.
        """
        await self._engine.ensure_ready()
        frame = frame_for(pos)
        build_key = self.cache_key(reading, accent_num, style_id, frame, speed)
        cached = self._cache.get(build_key)
        if cached is not None:
            return Reference.model_validate(cached[0])
        key = self.cache_key(reading, accent_num, style_id, frame + "|plan", speed)
        cached = self._cache.get(key)
        if cached is not None:
            return Reference.model_validate(cached[0])

        query = await self._query(reading, accent_num, style_id, pos, speed)
        reference = _build_reference(
            query=query,
            reading=reading,
            accent_num=accent_num,
            style_id=style_id,
            pos=pos,
            speed=speed,
        )
        self._cache.put(key, json.loads(reference.model_dump_json()), b"")
        return reference

    async def _query(
        self, reading: str, accent_num: int, style_id: int, pos: str | None,
        speed: float,
    ) -> dict[str, Any]:
        """The finished synthesis query: carrier text, imposed accent, pitch."""
        text = carrier_text(reading, pos)
        query = await self._engine.audio_query(text, style_id)

        query["speedScale"] = speed
        query["outputStereo"] = False
        query["outputSamplingRate"] = _OUTPUT_SAMPLE_RATE

        phrases = _merge_accent_phrases(query["accent_phrases"])
        if not phrases or not phrases[0].get("moras"):
            # The engine could not parse the text into a single mora, which
            # in practice means the reading was not kana at all (mojibake, an
            # empty string, punctuation). A 500 is the wrong answer to bad
            # input, so this is raised as something the caller can report.
            raise UnreadableReading(
                f"VOICEVOX produced no morae for {reading!r}; expected a kana reading"
            )

        # The accent position counts from the start of the phrase, and the
        # target word always starts it, so a non-zero Kanjium number transfers
        # directly. Heiban needs the whole phrase length, frame included.
        phrases[0]["accent"] = voicevox_accent(accent_num, len(phrases[0]["moras"]))

        # Pitch must be recomputed for the accent we just imposed, or the
        # contour still describes the engine's original guess.
        query["accent_phrases"] = await self._engine.mora_data(phrases, style_id)
        return query


def _merge_accent_phrases(phrases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse the query into a single accent phrase.

    OpenJTalk may split a compound word, or a word plus its particle, across
    several accent phrases. Kanjium gives one accent for the whole word, and
    a nucleus position only means something within one phrase, so the phrases
    are merged before the override. Any pause mora between them is dropped --
    a single word should not contain a pause, and keeping one would insert
    silence in the middle of the reference the learner is imitating.
    """
    if not phrases:
        return phrases
    merged: dict[str, Any] = {
        "moras": [],
        "accent": phrases[0].get("accent", 1),
        "pause_mora": None,
        "is_interrogative": False,
    }
    for phrase in phrases:
        merged["moras"].extend(phrase.get("moras", []))
    return [merged]


def _relative_semitones(log_hz: list[float]) -> list[float | None]:
    """Per-mora semitones relative to the median, from natural-log Hz.

    Normalising to the contour's own median is what makes the reference
    directly comparable with the learner: both sides lose their absolute
    pitch and keep only the shape, so a low male voice and a high female one
    produce the same numbers for the same accent.
    """
    voiced = sorted(value for value in log_hz if value > 0.0)
    if not voiced:
        return [None] * len(log_hz)
    middle = len(voiced) // 2
    median = (
        voiced[middle] if len(voiced) % 2
        else (voiced[middle - 1] + voiced[middle]) / 2.0
    )
    # log-Hz differences convert to semitones by 12 / ln(2).
    scale = 12.0 / math.log(2.0)
    return [
        round((value - median) * scale, 2) if value > 0.0 else None
        for value in log_hz
    ]


def _build_reference(
    *,
    query: dict[str, Any],
    reading: str,
    accent_num: int,
    style_id: int,
    pos: str | None = None,
    speed: float = 1.0,
) -> Reference:
    """Derive per-mora ground truth and timing from the finished query."""
    moras: list[dict[str, Any]] = []
    for phrase in query["accent_phrases"]:
        moras.extend(phrase.get("moras", []))
        pause = phrase.get("pause_mora")
        if pause:
            moras.append(pause)

    expected = target_pattern(reading, accent_num)
    kana_moras = spoken_moras(reading, pos)
    # Everything past the scored region is the rest of the frame: spoken so
    # the prosody is natural, but not the exercise and never judged.
    scored = scored_mora_count(reading)

    # The synthesized waveform opens with prePhonemeLength seconds of
    # silence, so the mora timeline is offset by it. Without this every mora
    # boundary would be early by ~0.1s, which at a 10ms hop is ten frames.
    #
    # Every length the query reports is unscaled: the engine applies
    # speedScale last, dividing the pre/post silence, pause moras and each
    # phoneme alike. So all of them are divided here, or every boundary after
    # the first would describe a rendering that never happened.
    cursor = float(query.get("prePhonemeLength", 0.0)) / speed

    # The contour the engine intends, normalised the same way the learner's
    # is. `mora.pitch` is natural-log Hz -- verified against a live engine,
    # where 女声1 reported 5.55 for a mora whose measured F0 was 257 Hz, and
    # e**5.55 = 257.2. Zero means "no pitch here" rather than a real value.
    reference_semitones = _relative_semitones([float(m.get("pitch") or 0.0) for m in moras])

    out: list[ReferenceMora] = []
    approximated = False
    for index, mora in enumerate(moras):
        consonant = mora.get("consonant")
        vowel = mora["vowel"]
        consonant_length = float(mora.get("consonant_length") or 0.0) / speed
        duration = consonant_length + float(mora["vowel_length"]) / speed
        start, end = cursor, cursor + duration
        vowel_start = start + consonant_length
        cursor = end

        _, approx = phonemes.mora_to_phone3(consonant, vowel)
        approximated = approximated or approx

        # VOICEVOX's mora count can disagree with the kana split for unusual
        # readings; fall back to the engine's own text rather than indexing
        # past the end of our expectation.
        level = expected[index] if index < len(expected) else "L"
        kana = kana_moras[index] if index < len(kana_moras) else mora.get("text", "")

        out.append(ReferenceMora(
            kana=kana,
            consonant=consonant,
            vowel=vowel,
            devoiced=phonemes.is_devoiced(vowel),
            level=level,
            start_s=start,
            vowel_start_s=vowel_start,
            end_s=end,
            is_particle=index == scored - 1,
            is_scored=index < scored,
            rel_semitones=reference_semitones[index],
        ))

    if len(out) < scored:
        log.warning(
            "reference produced %d morae but %d are scored for %s",
            len(out), scored, reading,
        )

    duration = cursor + float(query.get("postPhonemeLength", 0.0)) / speed
    return Reference(
        reading=reading,
        carrier_text=carrier_text(reading, pos),
        accent_num=accent_num,
        accent_type=accent_type(accent_num, mora_count(reading)),
        style_id=style_id,
        scored_moras=scored,
        moras=out,
        duration_s=duration,
        speed=speed,
        approximated=approximated,
    )
