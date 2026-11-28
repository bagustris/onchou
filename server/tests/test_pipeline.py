"""Tests for the analysis, alignment and scoring stages.

Run directly (no test framework required, matching js/__tests__):

    python server/tests/test_pipeline.py

The alignment tests are the ones that matter. The whole design rests on one
claim -- that mora boundaries transfer correctly even when the learner's
pitch accent is wrong -- and if that claim fails the system confidently
points at the wrong syllable. So it is tested directly rather than assumed.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from server.agents import align as align_mod
from server.agents import analyze, score as score_mod, templates
from server.models import Reference, ReferenceMora
from server.tests import synth

WORD = [("a", "L"), ("o", "H"), ("i", "H"), ("o", "L")]


def _features(samples: np.ndarray) -> analyze.Features:
    return analyze.extract(samples, trim=True)


def _reference(
    bounds: list[tuple[float, float]],
    levels: list[str],
    *,
    accent_num: int,
    devoiced: tuple[int, ...] = (),
    duration: float = 1.0,
) -> Reference:
    # The reference's own contour, matching what synth.word actually renders:
    # H and L are four semitones apart, so relative to the median they sit at
    # +2 and -2. Scoring compares the learner against these numbers, so a
    # fixture that left them unset would make every mora unmeasurable.
    moras = [
        ReferenceMora(
            kana=f"m{i}", consonant=None, vowel=WORD[i][0],
            devoiced=i in devoiced, level=levels[i],
            rel_semitones=None if i in devoiced else (2.0 if levels[i] == "H" else -2.0),
            # No consonant in these synthetic morae, so the vowel starts
            # immediately and the vowel window is the whole mora.
            start_s=start, vowel_start_s=start, end_s=end,
        )
        for i, (start, end) in enumerate(bounds)
    ]
    reading = "".join(f"m{i}" for i in range(len(bounds)))
    return Reference(
        reading=reading,
        carrier_text=reading,
        accent_num=accent_num, accent_type="nakadaka", style_id=0,
        # These synthetic fixtures have no carrier frame: every mora they
        # define is part of the exercise, so all of them are scored.
        scored_moras=len(bounds),
        moras=moras, duration_s=duration,
    )


def _max_boundary_error(got: list[tuple[float, float]], want: list[tuple[float, float]]) -> float:
    return max(abs(g[0] - w[0]) for g, w in zip(got, want))


def test_decode_and_extract_shapes() -> None:
    samples, _ = synth.word([(v, l) for v, l in WORD])
    features = _features(samples)
    n = features.mfcc.shape[1]
    assert features.f0.size == n
    assert features.rms.size == n
    assert features.periodicity.size == n
    assert features.frame_times.size == n
    # 24 rows: C1..C12 plus their deltas. C0 is dropped on purpose.
    assert features.mfcc.shape[0] == 24
    assert features.start_s < features.end_s


def test_speech_bounds_exclude_leading_silence() -> None:
    samples, bounds = synth.word(WORD, silence_s=0.25)
    features = _features(samples)
    # Speech should be found near the first mora, not at t=0.
    assert features.start_s > 0.15, features.start_s
    assert abs(features.start_s - bounds[0][0]) < 0.08


def test_alignment_recovers_boundaries_at_same_rate() -> None:
    levels = [l for _, l in WORD]
    ref_samples, ref_bounds = synth.word(WORD)
    lrn_samples, lrn_bounds = synth.word(WORD)

    result = align_mod.align(_features(lrn_samples), _features(ref_samples), ref_bounds)
    assert result.method == "dtw", f"expected DTW, got {result.method} (cost {result.cost})"
    error = _max_boundary_error(result.boundaries, lrn_bounds)
    assert error < 0.05, f"boundary error {error:.3f}s too large"


def test_alignment_survives_a_slower_speaker() -> None:
    """A learner speaking 1.4x slower must still get correct boundaries."""
    ref_samples, ref_bounds = synth.word(WORD)
    lrn_samples, lrn_bounds = synth.word(WORD, rate=1.4)

    result = align_mod.align(_features(lrn_samples), _features(ref_samples), ref_bounds)
    error = _max_boundary_error(result.boundaries, lrn_bounds)
    assert error < 0.07, f"boundary error {error:.3f}s at 1.4x (method {result.method})"


def test_alignment_survives_a_faster_speaker() -> None:
    ref_samples, ref_bounds = synth.word(WORD)
    lrn_samples, lrn_bounds = synth.word(WORD, rate=0.7)

    result = align_mod.align(_features(lrn_samples), _features(ref_samples), ref_bounds)
    error = _max_boundary_error(result.boundaries, lrn_bounds)
    assert error < 0.07, f"boundary error {error:.3f}s at 0.7x (method {result.method})"


def test_alignment_survives_a_wrong_accent() -> None:
    """The property the entire design depends on.

    Same phonemes, deliberately wrong pitch pattern. If the warp followed
    pitch, the boundaries would shift and every per-mora claim would point at
    the wrong syllable -- precisely when the learner most needs it to be right.
    """
    ref_samples, ref_bounds = synth.word(WORD)
    wrong = [(vowel, "H" if level == "L" else "L") for vowel, level in WORD]
    lrn_samples, lrn_bounds = synth.word(wrong)

    result = align_mod.align(_features(lrn_samples), _features(ref_samples), ref_bounds)
    error = _max_boundary_error(result.boundaries, lrn_bounds)
    assert error < 0.05, f"boundary error {error:.3f}s with inverted accent"


def test_alignment_survives_a_different_voice_pitch() -> None:
    """A learner an octave below the reference voice still aligns."""
    ref_samples, ref_bounds = synth.word(WORD, base_f0=220.0)
    lrn_samples, lrn_bounds = synth.word(WORD, base_f0=110.0)

    result = align_mod.align(_features(lrn_samples), _features(ref_samples), ref_bounds)
    error = _max_boundary_error(result.boundaries, lrn_bounds)
    assert error < 0.07, f"boundary error {error:.3f}s across an octave"


def test_nucleus_detection_for_each_accent_type() -> None:
    """Synthesized correct speech must be classified as the pattern it encodes.

    Nakadaka is the case the existing equal-slot algorithm was predicted to
    fail, so it is the one that justifies the change.
    """
    vowels = ["a", "o", "i", "o"]
    for accent_num in (0, 1, 2, 3):
        levels = synth.levels_for(accent_num, len(vowels))
        moras = list(zip(vowels, levels))
        samples, bounds = synth.word(moras)
        features = _features(samples)
        reference = _reference(bounds, levels, accent_num=accent_num)

        result = align_mod.align(features, features, bounds)
        evidence = score_mod.score(
            word="test", reference=reference, learner=features, alignment=result,
        )
        assert evidence.detected_nucleus == accent_num, (
            f"accent {accent_num}: detected {evidence.detected_nucleus} "
            f"from levels {[m.level for m in evidence.moras]}"
        )


def test_devoiced_mora_does_not_drag_the_nucleus_late() -> None:
    """Regression: a devoiced mora must not be trusted for accent placement.

    Found only against a real engine. VOICEVOX's あのひと at accent 2 has a
    devoiced ひ, and the F0 fall that belongs after の physically continues
    across it -- so the devoiced mora's window reports a confident high pitch
    that is really the tail of the previous mora. Read naively, the nucleus
    lands on mora 3 instead of mora 2, and the learner is corrected toward
    the wrong syllable.

    Reproduced here without an engine: mora 2 is marked devoiced in the
    reference while the audio still carries a high pitch there.
    """
    vowels = ["a", "o", "i", "o"]
    # Audio where the pitch stays high through mora 2 and only falls at
    # mora 3 -- exactly the contaminated contour the engine produces.
    contaminated = [("a", "L"), ("o", "H"), ("i", "H"), ("o", "L")]
    samples, bounds = synth.word(contaminated)
    features = _features(samples)

    target_levels = ["L", "H", "L", "L"]  # accent 2
    reference = _reference(bounds, target_levels, accent_num=2, devoiced=(2,))

    result = align_mod.align(features, features, bounds)
    evidence = score_mod.score(
        word="test", reference=reference, learner=features, alignment=result,
    )

    assert evidence.detected_nucleus == 2, (
        f"nucleus {evidence.detected_nucleus}: the fall across a devoiced mora "
        "must be attributed to the last mora that could carry pitch"
    )
    # The mora is still reported, just not trusted for the accent decision.
    assert len(evidence.moras) == 4


def test_accent_measurability_distinguishes_two_devoicing_cases() -> None:
    """A devoiced mora after the nucleus is only fatal when nothing follows.

    Two cases that look alike and must not be treated alike:

    - あのひと (accent 2) has a devoiced ひ immediately after the nucleus, but
      と follows and is voiced, so the fall is still observable as の→と. This
      must stay measurable, or correct speech gets a "cannot tell".
    - です (accent 1) has the fall land on a devoiced す with nothing after it.
      The information is simply absent from the signal, and claiming the
      learner never dropped their pitch would be correcting them for
      pronouncing it properly.
    """
    vowels = ["a", "o", "i", "o"]
    levels = ["L", "H", "L", "L"]

    # Gap in the middle, voiced mora afterwards -> measurable.
    samples, bounds = synth.word(list(zip(vowels, levels)))
    features = _features(samples)
    reference = _reference(bounds, levels, accent_num=2, devoiced=(2,))
    result = align_mod.align(features, features, bounds)
    evidence = score_mod.score(
        word="test", reference=reference, learner=features, alignment=result,
    )
    assert evidence.accent_measurable is True
    assert evidence.detected_nucleus == 2

    # Devoiced final mora carrying the drop, nothing after it -> not measurable.
    two = [("a", "H"), ("o", "L")]
    samples2, bounds2 = synth.word(two, devoiced_indices=(1,))
    features2 = _features(samples2)
    reference2 = _reference(bounds2, ["H", "L"], accent_num=1, devoiced=(1,))
    result2 = align_mod.align(features2, features2, bounds2)
    evidence2 = score_mod.score(
        word="test", reference=reference2, learner=features2, alignment=result2,
    )
    assert evidence2.accent_measurable is False, (
        f"rel={[m.rel_semitones for m in evidence2.moras]}"
    )

    verdict = templates.render(evidence2)
    assert verdict.primary_error == "not_measurable", verdict.primary_error
    # It must not accuse the learner of failing to drop their pitch.
    assert "never dropped" not in verdict.summary_en


def test_rejected_alignment_makes_no_claim_at_all() -> None:
    """Regression: a low-confidence alignment must suppress the whole verdict.

    Gating only the per-mora notes was not enough. `verdict`, `primary_error`
    and both summaries were still derived from the same untrusted numbers, and
    the summary named a specific mora -- so a rejected alignment could still
    report "correct", or point at a syllable the boundaries may never have
    covered.
    """
    vowels = ["a", "o", "i", "o"]
    levels = synth.levels_for(2, 4)
    samples, bounds = synth.word(list(zip(vowels, levels)))
    features = _features(samples)
    reference = _reference(bounds, levels, accent_num=2)

    rejected = align_mod.AlignmentResult(
        align_mod._linear_boundaries(features, features, bounds),
        method="linear", cost=float("inf"), confident=False,
    )
    evidence = score_mod.score(
        word="test", reference=reference, learner=features, alignment=rejected,
    )
    verdict = templates.render(evidence)

    assert verdict.primary_error == "alignment_uncertain", verdict.primary_error
    assert verdict.mora_notes == []
    # No mora may be named in either summary.
    for summary in (verdict.summary_ja, verdict.summary_en):
        for mora in evidence.moras:
            assert mora.kana not in summary, (mora.kana, summary)
    # And it must not claim success either, which would be equally unfounded.
    assert verdict.verdict != "correct"


def test_audio_longer_than_the_limit_is_rejected_at_decode() -> None:
    """The byte cap does not bound decoded length; this does.

    A heavily compressed upload stays under the size limit and still expands
    into an arbitrarily long waveform, which F0 extraction, DTW and ASR all
    pay for.
    """
    long_audio = np.zeros(int(analyze.SAMPLE_RATE * 20), dtype=np.float32)
    try:
        analyze.check_duration(long_audio, max_seconds=15.0)
    except analyze.AudioDecodeError as exc:
        assert "20s" in str(exc) and "15s" in str(exc), str(exc)
    else:
        raise AssertionError("20s of audio passed a 15s limit")

    # Something inside the limit passes untouched.
    analyze.check_duration(np.zeros(int(analyze.SAMPLE_RATE * 3), dtype=np.float32), 15.0)


def test_devoicing_detected_only_when_present() -> None:
    vowels = ["a", "o", "i", "o"]
    levels = synth.levels_for(2, 4)
    moras = list(zip(vowels, levels))

    # Mora 2 whispered: no F0, noise-like spectrum.
    devoiced_samples, bounds = synth.word(moras, devoiced_indices=(2,))
    voiced_samples, _ = synth.word(moras)

    reference = _reference(bounds, levels, accent_num=2, devoiced=(2,))

    for samples, expected in ((devoiced_samples, True), (voiced_samples, False)):
        features = _features(samples)
        result = align_mod.align(features, features, bounds)
        evidence = score_mod.score(
            word="test", reference=reference, learner=features, alignment=result,
        )
        assert evidence.moras[2].devoiced is expected, (
            f"mora 2 devoiced={evidence.moras[2].devoiced}, expected {expected} "
            f"(voiced_ratio {evidence.moras[2].voiced_ratio})"
        )
        # Morae the reference does not devoice are not judged on devoicing.
        assert evidence.moras[0].devoiced is None


def test_low_confidence_alignment_suppresses_per_mora_claims() -> None:
    """A rejected alignment must not produce confident per-mora corrections."""
    vowels = ["a", "o", "i", "o"]
    levels = synth.levels_for(2, 4)
    samples, bounds = synth.word(list(zip(vowels, levels)))
    features = _features(samples)
    reference = _reference(bounds, levels, accent_num=2)

    rejected = align_mod.AlignmentResult(
        align_mod._linear_boundaries(features, features, bounds),
        method="linear", cost=float("inf"), confident=False,
    )
    evidence = score_mod.score(
        word="test", reference=reference, learner=features, alignment=rejected,
    )
    assert evidence.alignment.confidence == "low"
    assert evidence.detected_accent_type == "unknown"

    verdict = templates.render(evidence)
    assert verdict.mora_notes == [], "no per-mora notes may survive a low-confidence align"


def test_templates_cover_every_outcome() -> None:
    """The deterministic renderer must produce usable text for each error class."""
    vowels = ["a", "o", "i", "o"]
    target_levels = synth.levels_for(2, 4)
    reference_bounds = synth.word(list(zip(vowels, target_levels)))[1]
    reference = _reference(reference_bounds, target_levels, accent_num=2)

    for spoken_accent in (0, 1, 2, 3):
        levels = synth.levels_for(spoken_accent, 4)
        samples, bounds = synth.word(list(zip(vowels, levels)))
        features = _features(samples)
        result = align_mod.align(features, features, reference_bounds)
        evidence = score_mod.score(
            word="test", reference=reference, learner=features, alignment=result,
        )
        verdict = templates.render(evidence)

        assert verdict.summary_ja and verdict.summary_en
        assert verdict.source == "template"
        if spoken_accent == 2:
            assert verdict.verdict == "correct", verdict.summary_en
            assert verdict.primary_error == "none"
        else:
            assert verdict.verdict in ("close", "wrong")
            assert verdict.primary_error != "none"


def test_silence_is_reported_as_unclear_not_wrong() -> None:
    """An empty recording must not be graded as a pronunciation error."""
    vowels = ["a", "o", "i", "o"]
    levels = synth.levels_for(2, 4)
    bounds = synth.word(list(zip(vowels, levels)))[1]
    reference = _reference(bounds, levels, accent_num=2)

    quiet = (np.random.default_rng(1).normal(0, 1e-4, int(0.8 * synth.SR))).astype(np.float32)
    features = _features(quiet)
    result = align_mod.align(features, features, bounds)
    evidence = score_mod.score(
        word="test", reference=reference, learner=features, alignment=result,
    )
    verdict = templates.render(evidence)
    assert verdict.primary_error == "unclear_recording", verdict.summary_en


KARAOKE_LEAD_IN = 1.0
KARAOKE_TOLERANCE = 0.25


def _karaoke_case(
    *, silence_s: float = KARAOKE_LEAD_IN, rate: float = 1.0, cut_at_s: float | None = None
) -> str:
    """Classify a synthetic learner against a reference that spans 0.56 s."""
    levels = synth.levels_for(2, 4)
    moras = list(zip(["a", "o", "i", "o"], levels))
    _, ref_bounds = synth.word(moras)
    reference = _reference(ref_bounds, levels, accent_num=2)

    samples, _ = synth.word(moras, silence_s=silence_s, rate=rate)
    if cut_at_s is not None:
        samples = samples[: int(cut_at_s * synth.SR)]
    timing = score_mod.karaoke_timing(
        reference, _features(samples), KARAOKE_LEAD_IN, KARAOKE_TOLERANCE
    )
    assert timing.expected_onset_s == KARAOKE_LEAD_IN
    assert abs(timing.expected_end_s - (KARAOKE_LEAD_IN + 0.56)) < 1e-6
    return timing.issue


def test_karaoke_timing_classifies_each_issue() -> None:
    assert _karaoke_case() == "none"
    # Starting 0.6 s before the cue, and 0.6 s after it.
    assert _karaoke_case(silence_s=0.4) == "early"
    assert _karaoke_case(silence_s=1.6) == "late"
    # Right start, but the speech runs long or finishes short.
    assert _karaoke_case(rate=1.8) == "too_slow"
    assert _karaoke_case(rate=0.4) == "too_fast"
    # Recording ends while the learner is still speaking: reported as a
    # cut-off rather than as a (meaningless) end offset.
    assert _karaoke_case(cut_at_s=1.3) == "cut_off"
    # A late start is also cut off -- it has to be, the bar ends on time --
    # but the start is what the learner should fix, so it wins.
    assert _karaoke_case(silence_s=1.6, cut_at_s=2.0) == "late"


def test_karaoke_timing_reports_signed_offsets_and_tempo() -> None:
    levels = synth.levels_for(2, 4)
    moras = list(zip(["a", "o", "i", "o"], levels))
    _, ref_bounds = synth.word(moras)
    reference = _reference(ref_bounds, levels, accent_num=2)

    samples, _ = synth.word(moras, silence_s=0.4, rate=1.5)
    timing = score_mod.karaoke_timing(reference, _features(samples), 1.0, 0.25)
    assert timing.onset_offset_s < -0.4, timing.onset_offset_s   # early is negative
    assert timing.tempo_ratio is not None and 1.3 < timing.tempo_ratio < 1.7
    assert timing.ran_past_end is False


def _karaoke_evidence(*, lead_in: float, tolerance: float, rate: float = 1.0):
    levels = synth.levels_for(2, 4)
    moras = list(zip(["a", "o", "i", "o"], levels))
    # The reference is always spoken at the normal pace; only the learner's
    # rate varies, which is what makes a slow attempt run past the bar.
    ref_samples, bounds = synth.word(moras, silence_s=0.6)
    samples, _ = synth.word(moras, silence_s=0.6, rate=rate)
    features = _features(samples)
    reference = _reference(bounds, levels, accent_num=2)
    result = align_mod.align(features, _features(ref_samples), bounds)
    return score_mod.score(
        word="test", reference=reference, learner=features, alignment=result,
        karaoke=None if lead_in < 0 else (lead_in, tolerance),
    )


def test_karaoke_late_start_is_timing_feedback_not_a_pitch_error() -> None:
    plain = _karaoke_evidence(lead_in=-1, tolerance=0.0)
    assert plain.karaoke is None
    baseline = templates.render(plain)
    assert baseline.verdict == "correct" and baseline.primary_error == "none"

    # Same audio, but the bar said to start at 0.0 s: the learner was ~0.6 s late.
    late = _karaoke_evidence(lead_in=0.0, tolerance=0.2)
    assert late.karaoke is not None and late.karaoke.issue == "late", late.karaoke
    verdict = templates.render(late)
    assert verdict.primary_error == "timing", verdict.primary_error
    assert verdict.verdict == "close", verdict.verdict
    assert [n.index for n in verdict.mora_notes] == [0], verdict.mora_notes
    assert "late" in verdict.summary_en and "pitch matches" in verdict.summary_en
    assert "遅" in verdict.summary_ja
    assert "遅すぎ" in verdict.mora_notes[0].issue

    # The pitch evidence itself is untouched by the pitch-accent mode context.
    assert late.matched == plain.matched and late.max_deviation_semitones == plain.max_deviation_semitones


def test_karaoke_end_issues_attach_to_the_last_scored_mora() -> None:
    # Starting on cue (lead-in == the 0.6 s the audio starts at) but 1.8x slow.
    slow = _karaoke_evidence(lead_in=0.6, tolerance=0.25, rate=1.8)
    assert slow.karaoke is not None and slow.karaoke.issue == "too_slow", slow.karaoke
    verdict = templates.render(slow)
    assert verdict.primary_error == "timing"
    assert verdict.mora_notes and verdict.mora_notes[-1].index == slow.moras[-1].index
    assert "finished" in verdict.summary_en


def test_karaoke_none_issue_changes_nothing() -> None:
    plain = templates.render(_karaoke_evidence(lead_in=-1, tolerance=0.0))
    on_cue = _karaoke_evidence(lead_in=0.6, tolerance=0.3)
    assert on_cue.karaoke is not None and on_cue.karaoke.issue == "none", on_cue.karaoke
    assert templates.render(on_cue) == plain


def test_judge_prompt_mentions_karaoke_timing_only_when_present() -> None:
    from server.agents.judge import _build_prompt

    late = _karaoke_evidence(lead_in=0.0, tolerance=0.2)
    prompt = _build_prompt(late, templates.render(late))
    assert "Pitch-accent mode timing: onset +" in prompt and "issue=late" in prompt, prompt

    plain = _karaoke_evidence(lead_in=-1, tolerance=0.0)
    assert "Pitch-accent mode timing" not in _build_prompt(plain, templates.render(plain))


def test_agreement_counts_every_word_mora_and_nothing_else() -> None:
    """たまごです: 3 word morae plus で. The total is always 3, whatever was
    reached, and a devoiced mora counts when the learner devoiced it."""
    from server.models import LearnerMora

    def ref(kana, rel, devoiced=False, particle=False):
        return ReferenceMora(kana=kana, vowel="U" if devoiced else "a", devoiced=devoiced,
                             level="H", rel_semitones=rel, start_s=0, vowel_start_s=0, end_s=0.1,
                             is_particle=particle)

    def learner(i, kana, rel, step_dev, devoiced=None, voiced=0.9):
        return LearnerMora(index=i, kana=kana, rel_semitones=rel, delta_semitones=None, level="H",
                           step_deviation_semitones=step_dev, duration_ratio=1.0,
                           voiced_ratio=voiced, devoiced=devoiced)

    reference = Reference(
        reading="たまご", carrier_text="たまごです", accent_num=2, accent_type="nakadaka",
        style_id=1, scored_moras=4, duration_s=1.0,
        moras=[ref("た", -1.0), ref("ま", 1.0), ref("ご", 2.0), ref("で", -2.5, particle=True)],
    )
    # Only the first mora right; ご never reached; で wildly off.
    moras = [learner(0, "た", -1.0, None), learner(1, "ま", -3.0, -4.0),
             learner(2, "ご", None, None, voiced=0.0), learner(3, "で", 5.0, 9.0)]
    matched, unclear, total = score_mod._agreement(moras, reference)
    assert total == 3, "the frame's で must not be counted"
    assert (matched, unclear) == (1, 1), (matched, unclear)

    # A devoiced mora (す of すき): matched only when the learner devoiced it.
    reference = Reference(
        reading="すき", carrier_text="すきです", accent_num=2, accent_type="odaka",
        style_id=1, scored_moras=3, duration_s=1.0,
        moras=[ref("す", None, devoiced=True), ref("き", 1.0), ref("で", -2.0, particle=True)],
    )
    for learner_devoiced, expected in ((True, 1), (False, 0)):
        moras = [learner(0, "す", None, None, devoiced=learner_devoiced, voiced=0.1),
                 learner(1, "き", 1.0, 0.5), learner(2, "で", -2.0, 0.0)]
        matched, _, total = score_mod._agreement(moras, reference)
        assert total == 2
        assert matched == expected + 1, (learner_devoiced, matched)


def test_the_frame_mora_is_judged_but_not_counted() -> None:
    """A heiban word (3 morae) plus its frame mora. Dropping on the frame
    mora -- saying it odaka -- is still a pitch error, with a note on that
    mora, but the count stays the word's 3/3."""
    vowels = ["a", "o", "i", "o"]
    ref_levels = ["L", "H", "H", "H"]
    ref_samples, ref_bounds = synth.word(list(zip(vowels, ref_levels)))
    reference = _reference(ref_bounds, ref_levels, accent_num=0)
    reference.moras[3].is_particle = True
    reference.scored_moras = 4  # the word plus the frame mora, as served
    ref_features = _features(ref_samples)

    def judge(levels):
        samples, _ = synth.word(list(zip(vowels, levels)))
        learner = _features(samples)
        alignment = align_mod.align(learner, ref_features, ref_bounds)
        evidence = score_mod.score(word="w", reference=reference, learner=learner, alignment=alignment)
        return evidence, templates.render(evidence)

    # Pitch only: this synthetic fixture's durations sit right at the
    # per-mora timing threshold, so timing notes come and go with it.
    pitch_errors = ("accent_place", "no_drop", "extra_drop")

    evidence, verdict = judge(["L", "H", "H", "L"])   # odaka-style drop on the frame
    assert evidence.total == 3, evidence.total
    assert evidence.matched == 3, evidence.matched
    assert verdict.primary_error in pitch_errors, verdict.primary_error
    assert any(note.index == 3 for note in verdict.mora_notes), verdict.mora_notes

    evidence, verdict = judge(["L", "H", "H", "H"])   # correct
    assert evidence.matched == 3 and evidence.total == 3
    assert verdict.primary_error not in pitch_errors, verdict.primary_error

    evidence, verdict = judge(["L", "L", "H", "H"])   # wrong inside the word
    assert evidence.total == 3
    assert verdict.primary_error in pitch_errors, "an error inside the word must still be caught"


def test_steps_are_judged_against_the_range_of_the_reference_voices() -> None:
    """A step any reference voice makes is not an error; one outside them is
    measured from the nearer edge, keeping its sign."""
    import copy

    vowels = ["a", "o", "i", "o"]
    ref_levels = ["L", "H", "H", "H"]
    ref_samples, ref_bounds = synth.word(list(zip(vowels, ref_levels)))
    reference = _reference(ref_bounds, ref_levels, accent_num=0)
    reference.style_id = 10005
    ref_features = _features(ref_samples)

    # A second voice that rises one mora later: steps 0, +4, 0 instead of
    # +4, 0, 0. Together the two span [0, +4] at m1 and m2.
    other = copy.deepcopy(reference)
    other.style_id = 10007
    for mora, value in zip(other.moras, (-2.0, -2.0, 2.0, 2.0)):
        mora.rel_semitones = value

    def judge(levels, voices):
        samples, _ = synth.word(list(zip(vowels, levels)))
        learner = _features(samples)
        alignment = align_mod.align(learner, ref_features, ref_bounds)
        return score_mod.score(
            word="w", reference=reference, learner=learner, alignment=alignment,
            range_references=voices,
        )

    late_rise = ["L", "L", "H", "H"]
    single = judge(late_rise, None)
    assert abs(single.max_deviation_semitones) > score_mod.MATCH_TOLERANCE_SEMITONES, single.max_deviation_semitones
    assert single.reference_voices == [10005]
    assert all(m.reference_step_range_semitones is None for m in single.moras)

    ranged = judge(late_rise, [other])
    assert abs(ranged.max_deviation_semitones) <= score_mod.MATCH_TOLERANCE_SEMITONES, ranged.max_deviation_semitones
    assert ranged.reference_voices == [10005, 10007]
    assert ranged.moras[1].reference_step_range_semitones == [0.0, 4.0], ranged.moras[1]

    # A fall where both voices rise is outside the range and still caught,
    # measured from the range's lower edge (0), not from either voice.
    falling = judge(["H", "L", "L", "L"], [other])
    step = falling.moras[1]
    assert step.step_deviation_semitones < -score_mod.MATCH_TOLERANCE_SEMITONES, step
    assert abs(step.step_deviation_semitones - step.delta_semitones) < 0.05, step


def test_step_ranges_follow_the_reference_devoicing_mask() -> None:
    """Every voice's step at mora i must span the same morae as the
    learner's, so a mora the reference devoices is skipped for all voices."""
    bounds = [(0.1 * i, 0.1 * (i + 1)) for i in range(4)]
    reference = _reference(bounds, ["H", "H", "L", "L"], accent_num=2, devoiced=(1,))
    other = _reference(bounds, ["H", "H", "H", "L"], accent_num=2)
    ranges = score_mod._step_ranges(reference, [other], 4)
    assert ranges[0] is None and ranges[1] is None, ranges
    # m0 -> m2 across the devoiced m1: reference -4, the other voice 0.
    assert ranges[2] == (-4.0, 0.0), ranges
    assert ranges[3] == (-4.0, 0.0), ranges
    assert score_mod._step_ranges(reference, [], 4) == [None] * 4


def test_smoothing_removes_jitter_but_keeps_silence_and_level() -> None:
    """smooth_f0 averages frame-to-frame wobble away, keeps a steady pitch
    where it is, bridges only short dropouts, and never invents pitch across
    a real gap."""
    rng = np.random.default_rng(0)
    steady = 200.0 * 2 ** (rng.normal(0.0, 0.5, 60) / 12)   # +-0.5 st jitter
    f0 = np.concatenate([steady, np.full(3, np.nan), steady, np.full(30, np.nan), steady])
    out = analyze.smooth_f0(f0)

    def spread(values):
        st = 12 * np.log2(values[~np.isnan(values)])
        return float(np.std(np.diff(st)))

    assert spread(out[:60]) < spread(f0[:60]) / 3, (spread(out[:60]), spread(f0[:60]))
    assert abs(12 * np.log2(np.nanmedian(out[:60]) / 200.0)) < 0.3
    # A 30 ms dropout is bridged; a 300 ms gap stays unvoiced.
    assert not np.isnan(out[60:63]).any(), out[60:63]
    assert np.isnan(out[123:153]).all(), out[123:153]
    # Too little to smooth: returned unchanged.
    tiny = np.array([np.nan, 180.0, np.nan])
    assert np.array_equal(np.isnan(analyze.smooth_f0(tiny)), np.isnan(tiny))


def test_smoothing_never_hides_a_devoiced_mora() -> None:
    """Voicing and devoicing are read from the raw contour: a bridged gap
    inside a whispered vowel must not make it look voiced."""
    vowels = ["a", "i", "o"]
    levels = ["H", "H", "L"]
    ref_samples, ref_bounds = synth.word(list(zip(vowels, levels)), devoiced_indices=(1,))
    reference = _reference(ref_bounds, levels, accent_num=2, devoiced=(1,))
    ref_features = _features(ref_samples)
    samples, _ = synth.word(list(zip(vowels, levels)), devoiced_indices=(1,))
    learner = _features(samples)
    evidence = score_mod.score(
        word="w", reference=reference, learner=learner,
        alignment=align_mod.align(learner, ref_features, ref_bounds),
    )
    assert evidence.moras[1].devoiced is True, evidence.moras[1]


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
