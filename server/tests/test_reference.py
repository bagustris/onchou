"""Tests for the reference agent and the orchestrator, against a stub engine.

`agents/reference.py` holds the most consequential logic in the server -- it
decides what accent VOICEVOX is told to synthesize, and it computes the mora
boundaries everything downstream anchors to. Both are wrong in ways that
would be invisible in the output audio: the wrong accent still produces
fluent speech, and boundaries that are uniformly early still produce a
plausible-looking score.

The stub records exactly what would have been sent to the engine, so those
two decisions can be asserted directly rather than inferred.

    python server/tests/test_reference.py
"""

from __future__ import annotations

import asyncio
import io
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from server.accent import mora_split
from server.agents.judge import Judge
from server.agents.reference import ReferenceAgent
from server.cache import ReferenceCache
from server.config import Config
from server.orchestrator import Orchestrator
from server.tests import synth

# Kana -> (consonant, vowel) for the readings used below. Only needs to cover
# what the tests actually synthesize.
_KANA = {
    "ね": ("n", "e"), "こ": ("k", "o"), "あ": (None, "a"), "の": ("n", "o"),
    "ひ": ("h", "i"), "と": ("t", "o"), "が": ("g", "a"), "で": ("d", "e"),
    "す": ("s", "U"), "さ": ("s", "a"), "く": ("k", "u"), "ら": ("r", "a"),
}

PRE_PHONEME = 0.1
CONSONANT_S = 0.04
VOWEL_S = 0.10


class StubEngine:
    """Stands in for VOICEVOX, recording what it was asked to do."""

    def __init__(self, *, split_phrases: bool = False) -> None:
        self.version = "stub-0.24"
        self.split_phrases = split_phrases
        self.audio_query_text: str | None = None
        self.sent_accent: int | None = None
        self.sent_phrase_count: int | None = None
        self.sent_speed: float | None = None
        self.synthesis_calls = 0

    async def ensure_ready(self) -> None:
        return None

    def _moras_for(self, text: str) -> list[dict]:
        moras = []
        for kana in mora_split(text):
            consonant, vowel = _KANA.get(kana, (None, "a"))
            moras.append({
                "text": kana,
                "consonant": consonant,
                "consonant_length": CONSONANT_S if consonant else None,
                "vowel": vowel,
                "vowel_length": VOWEL_S,
                "pitch": 5.5,
            })
        return moras

    async def audio_query(self, text: str, style_id: int) -> dict:
        self.audio_query_text = text
        moras = self._moras_for(text)
        if self.split_phrases and len(moras) > 2:
            # Mimic OpenJTalk splitting a compound or a trailing particle
            # into separate accent phrases.
            phrases = [
                {"moras": moras[:-1], "accent": 1, "pause_mora": None, "is_interrogative": False},
                {"moras": moras[-1:], "accent": 1, "pause_mora": None, "is_interrogative": False},
            ]
        else:
            phrases = [
                {"moras": moras, "accent": 1, "pause_mora": None, "is_interrogative": False}
            ]
        return {
            "accent_phrases": phrases,
            "speedScale": 1.0, "pitchScale": 0.0, "intonationScale": 1.0,
            "volumeScale": 1.0, "prePhonemeLength": PRE_PHONEME,
            "postPhonemeLength": 0.1, "outputSamplingRate": 24000,
            "outputStereo": False,
        }

    async def mora_data(self, accent_phrases: list[dict], style_id: int) -> list[dict]:
        self.sent_phrase_count = len(accent_phrases)
        self.sent_accent = accent_phrases[0]["accent"]
        return accent_phrases

    async def synthesis(self, query: dict, style_id: int) -> bytes:
        self.synthesis_calls += 1
        self.sent_speed = query["speedScale"]
        moras = [m for p in query["accent_phrases"] for m in p["moras"]]
        spec = [(m["vowel"].lower() if m["vowel"] in "AIUEO" else m["vowel"], "H") for m in moras]
        spec = [(v if v in synth.FORMANTS else "a", level) for v, level in spec]
        samples, _ = synth.word(spec, mora_duration_s=CONSONANT_S + VOWEL_S, silence_s=PRE_PHONEME)
        buffer = io.BytesIO()
        sf.write(buffer, samples, synth.SR, format="WAV")
        return buffer.getvalue()


def _agent(engine: StubEngine, tmp: Path) -> ReferenceAgent:
    return ReferenceAgent(engine, ReferenceCache(tmp, 16))


def _tmpdir(name: str) -> Path:
    import tempfile
    path = Path(tempfile.mkdtemp(prefix=f"onchou-{name}-"))
    return path


def test_every_word_is_synthesized_inside_the_carrier_frame() -> None:
    engine = StubEngine()
    result = asyncio.run(_agent(engine, _tmpdir("naka")).build("あのひと", 2, 0))

    assert engine.audio_query_text == "あのひとです", engine.audio_query_text
    assert engine.sent_accent == 2, "Kanjium accent must transfer unchanged"
    assert result.reference.accent_type == "nakadaka"
    assert result.reference.carrier_text == "あのひとです"
    # 4 word morae + で + す are spoken; 4 + 1 are judged.
    assert len(result.reference.moras) == 6
    assert result.reference.scored_moras == 5
    assert [m.is_scored for m in result.reference.moras] == [True] * 5 + [False]


def test_heiban_pushes_the_nucleus_past_the_whole_phrase() -> None:
    """Heiban has no native VOICEVOX encoding; this is how it is expressed."""
    engine = StubEngine()
    result = asyncio.run(_agent(engine, _tmpdir("heiban")).build("あのひと", 0, 0))

    # 6 morae in あのひとです: the nucleus sits past all of them, so the engine
    # never inserts a fall anywhere -- including on で, which is the mora that
    # separates heiban from odaka.
    assert engine.sent_accent == 6, engine.sent_accent
    particle = result.reference.moras[4]
    assert particle.is_particle is True
    assert particle.level == "H", "the frame's first mora must stay high"


def test_odaka_drops_on_the_frame() -> None:
    engine = StubEngine()
    result = asyncio.run(_agent(engine, _tmpdir("odaka")).build("あのひと", 4, 0))

    assert engine.sent_accent == 4, "nucleus stays on the last word mora"
    particle = result.reference.moras[4]
    assert particle.is_particle is True
    assert particle.level == "L", "the frame's first mora must drop"


def test_heiban_and_odaka_are_synthesized_differently() -> None:
    """If these collapsed, the learner would be trained on an untruth."""
    heiban_engine, odaka_engine = StubEngine(), StubEngine()
    asyncio.run(_agent(heiban_engine, _tmpdir("h2")).build("あのひと", 0, 0))
    asyncio.run(_agent(odaka_engine, _tmpdir("o2")).build("あのひと", 4, 0))

    # Same sentence spoken, different accent imposed on it.
    assert heiban_engine.audio_query_text == odaka_engine.audio_query_text
    assert heiban_engine.sent_accent != odaka_engine.sent_accent


def test_accent_phrases_are_merged_before_the_override() -> None:
    """A nucleus position only means something within a single phrase.

    Real OpenJTalk splits あのひとです into あの and ひとです, so without the
    merge the accent would be imposed on the wrong half of the word.
    """
    engine = StubEngine(split_phrases=True)
    result = asyncio.run(_agent(engine, _tmpdir("merge")).build("あのひと", 0, 0))

    assert engine.sent_phrase_count == 1, "phrases must be merged"
    assert engine.sent_accent == 6
    assert len(result.reference.moras) == 6, "no mora may be lost in the merge"


def test_mora_boundaries_account_for_the_leading_silence() -> None:
    """prePhonemeLength offsets the whole timeline.

    Ignoring it would put every boundary ~0.1s early, which at a 10 ms hop is
    ten frames -- most of a short mora.
    """
    engine = StubEngine()
    result = asyncio.run(_agent(engine, _tmpdir("bounds")).build("ねこ", 1, 0))

    moras = result.reference.moras
    assert abs(moras[0].start_s - PRE_PHONEME) < 1e-6, moras[0].start_s
    # Durations come from consonant_length + vowel_length.
    assert abs((moras[0].end_s - moras[0].start_s) - (CONSONANT_S + VOWEL_S)) < 1e-6
    # Contiguous and forward-ordered.
    for previous, current in zip(moras, moras[1:]):
        assert abs(current.start_s - previous.end_s) < 1e-6


def test_speed_scales_every_boundary_and_the_engine_query() -> None:
    """The query's lengths are unscaled; the rendered audio is divided by speed.

    VOICEVOX applies speedScale to the pre/post silence as well as to every
    phoneme, so a reference that only rescaled the morae would still place
    each boundary wrong at any speed but 1.0.
    """
    base_engine, slow_engine = StubEngine(), StubEngine()
    base = asyncio.run(_agent(base_engine, _tmpdir("sp1")).build("ねこ", 1, 0)).reference
    slow = asyncio.run(
        _agent(slow_engine, _tmpdir("sp2")).build("ねこ", 1, 0, speed=0.75)
    ).reference

    assert base_engine.sent_speed == 1.0, base_engine.sent_speed
    assert slow_engine.sent_speed == 0.75, slow_engine.sent_speed
    assert slow.speed == 0.75 and base.speed == 1.0
    assert len(slow.moras) == len(base.moras)
    for fast_mora, slow_mora in zip(base.moras, slow.moras):
        for field in ("start_s", "vowel_start_s", "end_s"):
            want = getattr(fast_mora, field) / 0.75
            assert abs(getattr(slow_mora, field) - want) < 1e-9, (field, slow_mora)
    assert abs(slow.duration_s - base.duration_s / 0.75) < 1e-9


def test_speed_is_part_of_the_cache_key() -> None:
    agent = _agent(StubEngine(), _tmpdir("speedkey"))
    keys = {agent.cache_key("ねこ", 1, 0, "frame", s) for s in (0.75, 0.9, 1.0, 1.2)}
    assert len(keys) == 4, "each speed must be its own cache entry"
    # Formatting must be stable so equal speeds can never split the cache.
    assert agent.cache_key("ねこ", 1, 0, "frame", 1) == agent.cache_key("ねこ", 1, 0, "frame", 1.0)

    tmp = _tmpdir("speedcache")
    engine = StubEngine()
    cached = _agent(engine, tmp)
    asyncio.run(cached.build("ねこ", 1, 0, speed=1.0))
    engine.audio_query_text = None
    result = asyncio.run(cached.build("ねこ", 1, 0, speed=0.75))
    assert engine.audio_query_text is not None, "a new speed must not hit the old entry"
    assert result.reference.speed == 0.75


def test_devoiced_vowel_is_carried_through() -> None:
    """VOICEVOX upper-cases a devoiced vowel; that is the ground truth."""
    engine = StubEngine()
    result = asyncio.run(_agent(engine, _tmpdir("devoice")).build("です", 1, 0))

    vowels = [m.vowel for m in result.reference.moras]
    assert "U" in vowels, vowels
    assert result.reference.moras[vowels.index("U")].devoiced is True
    assert result.reference.moras[0].devoiced is False


def test_reference_is_cached_by_its_inputs() -> None:
    tmp = _tmpdir("cache")
    engine = StubEngine()
    agent = _agent(engine, tmp)

    asyncio.run(agent.build("ねこ", 1, 0))
    engine.audio_query_text = None
    asyncio.run(agent.build("ねこ", 1, 0))
    assert engine.audio_query_text is None, "second build should hit the cache"

    # A different accent is a different reference and must not be served
    # from the first one's entry, even though the sentence spoken is
    # identical -- the accent imposed on it is not.
    asyncio.run(agent.build("ねこ", 2, 0))
    assert engine.audio_query_text == "ねこです", engine.audio_query_text


def test_plan_gives_the_pitch_plan_without_synthesizing() -> None:
    """The other voices of a range only need their pitch plan, so `plan`
    must not pay for a synthesis, and must agree with a full build."""
    tmp = _tmpdir("plan")
    engine = StubEngine()
    agent = _agent(engine, tmp)

    planned = asyncio.run(agent.plan("ねこ", 1, 10007))
    assert engine.synthesis_calls == 0, engine.synthesis_calls
    assert engine.sent_accent == 1

    built = asyncio.run(agent.build("ねこ", 1, 10007))
    assert [m.rel_semitones for m in planned.moras] == [m.rel_semitones for m in built.reference.moras]
    assert planned.scored_moras == built.reference.scored_moras

    # Served from the cache the second time, without touching the engine.
    engine.audio_query_text = None
    asyncio.run(agent.plan("ねこ", 1, 10007))
    assert engine.audio_query_text is None


def test_orchestrator_judges_against_the_range_of_same_gender_voices() -> None:
    """Only the voice the learner heard is synthesized; the rest add plans."""
    tmp = _tmpdir("orch-range")
    engine = StubEngine()
    config = Config()
    orchestrator = Orchestrator(config, _agent(engine, tmp), Judge(config))
    samples, _ = synth.word(
        [("e", "H"), ("o", "L"), ("e", "L"), ("u", "L")],
        mora_duration_s=CONSONANT_S + VOWEL_S, silence_s=PRE_PHONEME,
    )
    buffer = io.BytesIO()
    sf.write(buffer, samples, synth.SR, format="WAV")

    response = asyncio.run(orchestrator.attempt(
        word="猫", reading="ねこ", accent_num=1, style_id=10005,
        audio=buffer.getvalue(), range_style_ids=[10005, 10007, 10004],
    ))
    assert engine.synthesis_calls == 1, engine.synthesis_calls
    assert response.evidence.reference_voices == [10005, 10007, 10004], response.evidence.reference_voices


def test_orchestrator_produces_evidence_and_a_verdict() -> None:
    """End-to-end through every stage except the real engine."""
    tmp = _tmpdir("orch")
    engine = StubEngine()
    config = Config()
    orchestrator = Orchestrator(config, _agent(engine, tmp), Judge(config))

    # The learner says the whole sentence あのひとです: six morae, of which
    # the first five are judged.
    samples, _ = synth.word(
        [("a", "L"), ("o", "H"), ("i", "L"), ("o", "L"), ("e", "L"), ("u", "L")],
        mora_duration_s=CONSONANT_S + VOWEL_S, silence_s=PRE_PHONEME,
    )
    buffer = io.BytesIO()
    sf.write(buffer, samples, synth.SR, format="WAV")

    response = asyncio.run(orchestrator.attempt(
        word="あの人", reading="あのひと", accent_num=2, style_id=0,
        audio=buffer.getvalue(),
    ))

    evidence, verdict = response.evidence, response.verdict
    assert evidence.word == "あの人"
    assert evidence.carrier_text == "あのひとです"
    assert evidence.target_nucleus == 2
    # Word (4) plus the frame's first mora. The rest of です is context and
    # must never reach the score.
    assert len(evidence.moras) == 5, len(evidence.moras)
    # The count is the word's own morae (あのひと = 4); the frame's で is
    # measured for the verdict but never counted.
    assert evidence.total == 4
    assert evidence.alignment.method in ("dtw", "linear")
    # With no judge model configured, the deterministic renderer must answer.
    assert verdict.source == "template"
    assert verdict.summary_ja and verdict.summary_en
    assert verdict.verdict in ("correct", "close", "wrong")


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
