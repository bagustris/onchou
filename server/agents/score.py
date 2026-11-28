"""Score agent: measurements in, evidence bundle out. Pure and deterministic.

Two different questions get answered here and it is worth keeping them apart,
because conflating them is the bug in the current client-side scoring:

- **What did the pitch do?** Answered per mora, relative to the speaker's own
  median, and rendered as H/L so the browser can draw the learner's contour
  next to the target with the diagram code it already has. This is
  *descriptive*.
- **Where did the accent fall?** Answered from the *differences* between
  consecutive morae, not from their levels. Japanese pitch accent is a drop,
  not a set of absolute heights, so a word can sit entirely above a speaker's
  median and still be unambiguously atamadaka. This is *diagnostic*, and it
  is what the verdict is built on.

The existing `js/mora-segment.js` only does the first and treats it as the
second, which is why a quiet or compressed recording can score badly while
being perfectly correct.
"""

from __future__ import annotations

import numpy as np

from ..accent import accent_type, mora_count
from ..models import Alignment, AsrResult, Evidence, KaraokeTiming, LearnerMora, Reference
from .align import AlignmentResult
from .analyze import FRAME_S, Features, smooth_f0

# A fall smaller than this is within normal wobble and is not an accent
# nucleus. Japanese accentual drops are large; 3 semitones is a conservative
# floor that still catches a compressed or tired voice.
MIN_DROP_SEMITONES = 3.0

# How far a mora may sit from the reference's own pitch and still count as
# matching. Deliberately below MIN_DROP_SEMITONES: anything smaller than a
# real accentual drop is not an accent error, and at this distance the two
# are not audibly different.
MATCH_TOLERANCE_SEMITONES = 2.0

# Below this a mora has no usable pitch. Measured against real TTS rather
# than chosen a priori: an utterance-final low mora routinely goes creaky and
# came in at 0.25 voiced, which a stricter threshold discarded outright --
# taking the accent's own falling target with it and making atamadaka words
# undetectable. The absolute frame floor stops a one-frame tracker blip from
# defining a mora's pitch when the ratio happens to look acceptable.
MIN_VOICED_RATIO = 0.20
# A pitchless reference mora that is not devoiced (the silence of っ) is
# matched when the learner's version of it is mostly unvoiced too.
QUIET_MAX_VOICED_RATIO = 0.5
MIN_VOICED_FRAMES = 3

# Devoicing is only called when the pitch is gone *and* the waveform is
# genuinely aperiodic. F0 absence alone is not evidence: the tracker can drop
# out mid-vowel on a perfectly voiced mora. Measured separation on synthetic
# voiced vs whispered vowels is roughly 0.77 against 0.25-0.45, so the
# threshold sits in the middle of a wide gap rather than on a cliff edge.
DEVOICED_MAX_VOICED_RATIO = 0.30
DEVOICED_MAX_PERIODICITY = 0.55

# Speech this close to the end of the recording is treated as still going when
# the window closed. The -40 dB trim stops a frame or two short of the true
# last sample, so an exact comparison would never fire.
KARAOKE_CUT_OFF_MARGIN_S = 0.06


def score(
    *,
    word: str,
    reference: Reference,
    learner: Features,
    alignment: AlignmentResult,
    asr: AsrResult | None = None,
    karaoke: tuple[float, float] | None = None,
    range_references: list[Reference] | None = None,
) -> Evidence:
    """Build the evidence bundle for one attempt.

    `karaoke` is (lead_in_s, tolerance_s) when the recording was made against
    the pitch-accent time bar; None leaves the evidence exactly as it was.

    `range_references` are the same sentence at the same accent in the other
    voices of the reference's gender (see `_step_ranges`). Each pitch step is
    then judged against the range those voices span instead of against the
    one voice alone. None, or an empty list, is the single-voice comparison.
    """
    boundaries = alignment.boundaries
    # Only the word and the mora right after it are judged. The rest of the
    # carrier frame is aligned and measured -- its audio is what makes the
    # prosody natural and gives DTW more to anchor on -- but it is context,
    # so it never reaches the score or the feedback.
    n_moras = min(reference.scored_moras, len(reference.moras), len(boundaries))

    median_f0 = _median_f0(learner.f0)
    rate = _speaking_rate(learner, reference)
    # The per-mora pitch is read from the smoothed contour; whether a mora is
    # voiced at all, and every devoicing call, still comes from the raw one,
    # so bridging a short gap can never hide a devoiced vowel.
    pitch_f0 = smooth_f0(learner.f0)

    measures = [
        _measure_mora(learner, boundaries[i], reference.moras[i], median_f0, rate, pitch_f0)
        for i in range(n_moras)
    ]

    rel = [m["rel_semitones"] for m in measures]

    # A mora the reference devoices carries no pitch, so whatever the tracker
    # found inside its window is not that mora's pitch. Mask those positions
    # out of BOTH series before taking steps: `_deltas` measures from the last
    # measurable mora, so if one side skipped a position and the other did
    # not, the two step series would be measured across different spans and
    # would not be comparable at all. Feeding the reference's own audio back
    # in exposed this immediately -- a mora mismatched against itself.
    rel_for_nucleus = [
        None if ref_mora.devoiced else value
        for value, ref_mora in zip(rel, reference.moras)
    ]
    reference_rel_all = [
        None if m.devoiced else m.rel_semitones for m in reference.moras[:n_moras]
    ]

    deltas = _deltas(rel_for_nucleus)
    reference_deltas = _deltas(reference_rel_all)
    ranges = _step_ranges(reference, range_references or [], n_moras)

    moras: list[LearnerMora] = []
    for index, (measure, delta) in enumerate(zip(measures, deltas)):
        ref_mora = reference.moras[index]
        ref_delta = reference_deltas[index]
        step_range = ranges[index]
        if delta is None or ref_delta is None:
            step_deviation = None
        elif step_range is not None:
            # Inside the span the voices produce is a deviation of zero;
            # outside it, the distance to the nearer edge, signed so the
            # feedback can still say which way to move.
            low, high = step_range
            step_deviation = delta - min(max(delta, low), high)
        else:
            step_deviation = delta - ref_delta
        # Distance from the reference at the same mora. This is what the
        # verdict is built on: both sides were measured the same way, so
        # declination, voice range and recording level all cancel.
        learner_rel = measure["rel_semitones"]
        deviation = (
            None if learner_rel is None or ref_mora.rel_semitones is None
            else learner_rel - ref_mora.rel_semitones
        )
        moras.append(LearnerMora(
            index=index,
            kana=ref_mora.kana,
            rel_semitones=_round(learner_rel),
            delta_semitones=_round(delta),
            level=measure["level"],
            deviation_semitones=_round(deviation),
            step_deviation_semitones=_round(step_deviation),
            reference_step_range_semitones=(
                None if step_range is None
                else [_round(step_range[0]), _round(step_range[1])]
            ),
            duration_ratio=_round(measure["duration_ratio"]),
            voiced_ratio=round(measure["voiced_ratio"], 3),
            devoiced=_devoicing_call(measure, ref_mora, asr, index),
        ))

    # The verdict is judged over the word AND the mora after it: that mora is
    # the only place heiban and odaka differ, and where the engine often
    # lands a word's drop. Treating it as always correct (tried on branch
    # feat/karaoke-word-scoring) dropped wrong accents caught from 75% to 45%
    # with no fewer false alarms. It is still left out of the COUNT -- see
    # `_agreement`, which counts the word's morae only.
    worst_index, max_deviation = _worst_deviation(moras)

    nucleus = _detect_nucleus(rel_for_nucleus)

    # The reference's OWN realisation, measured by the identical rule. This is
    # the thing the learner is actually imitating, and comparing against it
    # rather than against the abstract accent rule is what makes the
    # comparison fair.
    #
    # It matters because VOICEVOX predicts pitch with a neural model, not a
    # step function. Told to produce atamadaka ねこです it emits a 0.4-semitone
    # dip after ね and a 4.5-semitone fall two morae later, because natural
    # declination across the phrase outweighs the accentual drop. Judged
    # against the abstract rule the engine's own audio scores as wrong; judged
    # against itself, a learner who matches it scores as right.
    reference_nucleus = _detect_nucleus(reference_rel_all)

    measurable = _accent_is_measurable(reference_rel_all, reference.accent_num)
    n_word_moras = mora_count(reference.reading)
    detected_type = (
        accent_type(nucleus, n_word_moras) if nucleus > 0 else "heiban"
    )

    # With a low-confidence alignment the per-mora numbers are not trustworthy
    # enough to name a specific mora, so the utterance-level verdict stands
    # alone and the detected type is withheld rather than guessed.
    if not alignment.confident or not measurable:
        detected_type = "unknown"

    matched, unclear, word_total = _agreement(moras, reference)

    return Evidence(
        word=word,
        reading=reference.reading,
        carrier_text=reference.carrier_text,
        target_accent_type=reference.accent_type,
        target_nucleus=reference.accent_num,
        detected_accent_type=detected_type,
        detected_nucleus=nucleus,
        reference_nucleus=reference_nucleus,
        accent_measurable=measurable,
        moras=moras,
        reference=reference.moras[:n_moras],
        alignment=Alignment(
            confidence="high" if alignment.confident else "low",
            cost=round(alignment.cost, 4) if np.isfinite(alignment.cost) else -1.0,
            method="dtw" if alignment.method == "dtw" else "linear",
        ),
        asr=asr,
        karaoke=(
            None if karaoke is None
            else karaoke_timing(reference, learner, karaoke[0], karaoke[1])
        ),
        matched=matched,
        # The word's own morae only. The carrier frame -- including its
        # first mora, which still informs the verdict about the drop after
        # the word -- is never part of the count: たまご is out of 3, not 4.
        total=word_total,
        unclear=unclear,
        max_deviation_semitones=_round(max_deviation),
        worst_mora_index=worst_index,
        reference_voices=[reference.style_id] + [
            r.style_id for r in (range_references or []) if r.style_id != reference.style_id
        ],
    )


def _step_ranges(
    reference: Reference, others: list[Reference], n_moras: int
) -> list[tuple[float, float] | None]:
    """Per mora, the span of pitch steps the reference voices produce.

    Judging against one voice told correct speech it was wrong whenever the
    learner's voice shaped a step differently from that voice -- which two
    natural voices routinely do by more than the tolerance. Measured
    leave-one-voice-out over the nine Nemo voices on 30 held-out verbs
    (docs/superpowers/specs/2026-11-22-onchou-karaoke-design.md), a range
    over the other voices of the learner's gender cut correct takes flagged
    from 44% to 13% for women and from 51% to 21% for men at the same 2.0
    semitone tolerance.

    Steps are taken over the reference's devoicing mask for every voice, so
    each voice's step at mora i spans the same morae as the learner's. The
    reference's own step is always inside the range. A mora where only the
    reference has a step, or no other voice was given, has None: the
    ordinary single-voice comparison.
    """
    if not others:
        return [None] * n_moras
    mask = [m.devoiced for m in reference.moras[:n_moras]]

    def steps(ref: Reference) -> list[float | None]:
        values = [
            None if masked or index >= len(ref.moras) or ref.moras[index].devoiced
            else ref.moras[index].rel_semitones
            for index, masked in enumerate(mask)
        ]
        return _deltas(values)

    own = steps(reference)
    per_voice = [steps(r) for r in others if len(r.moras) >= n_moras]
    out: list[tuple[float, float] | None] = []
    for index in range(n_moras):
        if own[index] is None:
            out.append(None)
            continue
        values = [own[index]] + [s[index] for s in per_voice if s[index] is not None]
        out.append(None if len(values) < 2 else (min(values), max(values)))
    return out


def karaoke_timing(
    reference: Reference, learner: Features, lead_in_s: float, tolerance_s: float
) -> KaraokeTiming:
    """Compare when and for how long the learner spoke with the time bar.

    The span is the whole carrier sentence, because that is what the bar
    shows -- not just the scored word. Learner bounds are the -40 dB trim
    limits on the recording's own timeline, the same clock the lead-in is
    measured on.
    """
    ref_span = max(0.0, reference.moras[-1].end_s - reference.moras[0].start_s)
    learner_span = max(0.0, learner.end_s - learner.start_s)

    expected_onset = lead_in_s
    expected_end = lead_in_s + ref_span
    onset_offset = learner.start_s - expected_onset
    end_offset = learner.end_s - expected_end
    ran_past_end = learner.end_s >= learner.duration_s - KARAOKE_CUT_OFF_MARGIN_S

    # First match wins, and the onset goes first because it is usually the
    # cause: a start later than the tolerance necessarily runs past the end of
    # the bar, so checking the cut-off first reported the symptom ("ran past
    # the end") instead of what to fix ("start sooner"). A cut-off recording
    # has an unknowable true end, so it still outranks anything that reads
    # the end. js/karaoke.js classifies its live frames in the same order.
    if onset_offset < -tolerance_s:
        issue = "early"
    elif onset_offset > tolerance_s:
        issue = "late"
    elif ran_past_end:
        issue = "cut_off"
    elif end_offset > tolerance_s:
        issue = "too_slow"
    elif end_offset < -tolerance_s:
        issue = "too_fast"
    else:
        issue = "none"

    return KaraokeTiming(
        lead_in_s=lead_in_s,
        tolerance_s=tolerance_s,
        expected_onset_s=round(expected_onset, 3),
        expected_end_s=round(expected_end, 3),
        onset_offset_s=round(onset_offset, 3),
        end_offset_s=round(end_offset, 3),
        tempo_ratio=(
            round(learner_span / ref_span, 3) if ref_span > 0 and learner_span > 0 else None
        ),
        ran_past_end=bool(ran_past_end),
        issue=issue,
    )


def _worst_deviation(moras: list[LearnerMora]) -> tuple[int | None, float | None]:
    """The worst step error, and by how much (signed).

    Uses the step rather than the level. Levels are each normalised to their
    own contour's median, which shrinks the gap between two genuinely
    different accent patterns -- a heiban and a nakadaka rendering of the same
    word come out only 2 semitones apart per mora instead of 4, right on the
    tolerance. Steps are immune to that because a constant offset cancels.

    Signed rather than absolute so the feedback can say which way to move,
    which is the difference between a correction a learner can act on and one
    they cannot.
    """
    worst_index: int | None = None
    worst: float | None = None
    for mora in moras:
        if mora.step_deviation_semitones is None:
            continue
        if worst is None or abs(mora.step_deviation_semitones) > abs(worst):
            worst = mora.step_deviation_semitones
            worst_index = mora.index
    return worst_index, worst


def _devoicing_call(measure: dict, ref_mora, asr: AsrResult | None, index: int) -> bool | None:
    """Did the learner devoice this mora?

    Only asked where the reference devoices; elsewhere it is not part of the
    exercise and stays None.

    The recogniser wins when it has an opinion. It was trained for this
    specific distinction and reports it directly, whereas the acoustic test
    here is a proxy built from voicing ratio and periodicity. The proxy
    remains the fallback, so turning ASR off changes how well this works but
    not whether it works.
    """
    if not ref_mora.devoiced:
        return None
    if asr is not None and index < len(asr.devoiced_by_mora):
        from_model = asr.devoiced_by_mora[index]
        if from_model is not None:
            return from_model
    return measure["devoiced"]


def _median_f0(f0: np.ndarray) -> float | None:
    voiced = f0[~np.isnan(f0)]
    if voiced.size == 0:
        return None
    return float(np.median(voiced))


def _speaking_rate(learner: Features, reference: Reference) -> float:
    """Learner speech duration over reference duration.

    Used to normalise per-mora durations so a uniformly slow speaker is not
    told every single mora was too long.
    """
    ref_span = max(reference.duration_s, 1e-6)
    return max(learner.speech_duration_s, 1e-6) / ref_span


def _vowel_window(features: Features, bounds: tuple[float, float], ref_mora) -> slice:
    """Frames covering the vowel portion of the learner's mora.

    The learner's mora span comes from the alignment, which has no internal
    structure, so the reference's consonant/vowel proportion is transferred
    onto it. That is the same assumption the alignment already makes at mora
    level, applied one level down.
    """
    start_s, end_s = bounds
    ref_duration = ref_mora.end_s - ref_mora.start_s
    if ref_duration <= 0:
        return _frames_in(features, start_s, end_s)

    fraction = (ref_mora.vowel_start_s - ref_mora.start_s) / ref_duration
    fraction = min(max(fraction, 0.0), 0.9)
    vowel_start = start_s + (end_s - start_s) * fraction
    return _frames_in(features, vowel_start, end_s)


def _frames_in(features: Features, start_s: float, end_s: float) -> slice:
    first = max(0, int(round(start_s / FRAME_S)))
    last = min(features.f0.size, max(first + 1, int(round(end_s / FRAME_S))))
    return slice(first, last)


def _measure_mora(
    learner: Features,
    bounds: tuple[float, float],
    ref_mora,
    median_f0: float | None,
    rate: float,
    pitch_f0: np.ndarray | None = None,
) -> dict:
    start_s, end_s = bounds
    window = _frames_in(learner, start_s, end_s)

    f0 = learner.f0[window]
    is_voiced = ~np.isnan(f0)
    voiced = f0[is_voiced]
    voiced_ratio = float(voiced.size / max(f0.size, 1))

    rel_semitones = None
    level = "unclear"
    if (median_f0 and voiced_ratio >= MIN_VOICED_RATIO
            and voiced.size >= MIN_VOICED_FRAMES):
        source = voiced
        if pitch_f0 is not None:
            smoothed = pitch_f0[window][is_voiced]
            smoothed = smoothed[~np.isnan(smoothed)]
            if smoothed.size:
                source = smoothed
        mora_f0 = float(np.median(source))
        rel_semitones = 12.0 * float(np.log2(mora_f0 / median_f0))
        level = "H" if rel_semitones >= 0 else "L"

    # Devoicing is judged on the vowel alone. Measured across the whole mora
    # it produces a false positive on correct speech: the reference's own
    # audio, fed back in, was told it had failed to devoice ひ in あのひと,
    # because the mora window opens on the consonant and catches the tail of
    # the previous mora's voicing. VOICEVOX reports the consonant length, so
    # the split point is known rather than estimated.
    vowel_window = _vowel_window(learner, bounds, ref_mora)
    vowel_f0 = learner.f0[vowel_window]
    vowel_voiced = vowel_f0[~np.isnan(vowel_f0)]
    vowel_voiced_ratio = float(vowel_voiced.size / max(vowel_f0.size, 1))

    periodicity = learner.periodicity[vowel_window]
    mean_periodicity = float(np.mean(periodicity)) if periodicity.size else 0.0
    devoiced = (
        vowel_voiced_ratio <= DEVOICED_MAX_VOICED_RATIO
        and mean_periodicity <= DEVOICED_MAX_PERIODICITY
    )

    ref_duration = max(ref_mora.end_s - ref_mora.start_s, 1e-6)
    duration_ratio = (end_s - start_s) / (ref_duration * rate) if rate > 0 else None

    return {
        "rel_semitones": rel_semitones,
        "level": level,
        "voiced_ratio": voiced_ratio,
        "devoiced": devoiced,
        "duration_ratio": duration_ratio,
    }


def _deltas(rel: list[float | None]) -> list[float | None]:
    """Change in relative pitch from the last *measurable* mora.

    Not simply the previous mora: a devoiced mora has no pitch at all, and
    comparing against it would yield None and silently erase the accent.
    Measuring across the gap keeps the fall visible.

    The first measurable mora has no predecessor, so its delta is a real
    absence rather than a zero, and stays None.
    """
    deltas: list[float | None] = []
    previous_index: int | None = None
    for index, value in enumerate(rel):
        if value is None:
            deltas.append(None)
            continue
        deltas.append(None if previous_index is None else value - rel[previous_index])
        previous_index = index
    return deltas


def _detect_nucleus(rel: list[float | None]) -> int:
    """Where the accent falls, as a 1-based mora index (0 = never).

    Classified from the falls between measurable morae rather than from any
    absolute threshold. The largest qualifying fall wins: Japanese allows at
    most one accentual drop per word, so when several look like candidates
    the steepest is the real one and the rest are wobble.

    The subtlety is *where to attribute the fall* when the morae either side
    of it are not adjacent. A devoiced mora carries no pitch, so it cannot
    realise a drop; the fall then surfaces on the next voiced mora and the
    measured drop appears one mora late. Verified on real TTS: あのひと
    synthesized at accent 2 has a devoiced ひ, and the F0 fall lands on と,
    which read naively is accent 3.

    Attributing the fall to the position right after the last mora that was
    reliably high recovers the true accent, and reduces to the ordinary case
    when the two morae are adjacent.
    """
    best_nucleus = 0
    best_drop = 0.0
    previous_index: int | None = None

    for index, value in enumerate(rel):
        if value is None:
            continue
        if previous_index is not None:
            drop = rel[previous_index] - value
            if drop >= MIN_DROP_SEMITONES and drop > best_drop:
                best_drop = drop
                # 0-based `previous_index` is 1-based mora previous_index + 1,
                # and the pitch falls immediately after it.
                best_nucleus = previous_index + 1
        previous_index = index

    return best_nucleus


def _accent_is_measurable(rel: list[float | None], accent_num: int) -> bool:
    """Whether F0 could show this word's accent at all.

    A pitch fall is only observable if there is a measurable mora on *both*
    sides of it. Japanese devoices high vowels constantly, and です is the
    textbook case: the accent falls onto す, which is devoiced and carries no
    pitch whatsoever. A perfectly pronounced です is therefore indistinguishable
    from a flat one by F0 alone -- so the honest answer is "cannot tell", not
    "your pitch never dropped", which would correct a learner who did nothing
    wrong on one of the most common endings in the language.

    Heiban (0) is exempt: it asserts the *absence* of a fall, which the
    measurable morae can still support.
    """
    if accent_num <= 0:
        return True
    # The fall sits between 1-based mora `accent_num` and the one after it,
    # which are 0-based accent_num - 1 and accent_num.
    before, after = accent_num - 1, accent_num
    if after >= len(rel):
        # Odaka within the word: the drop lands on the following particle,
        # which is why those words are elicited with one.
        return True
    if before >= len(rel) or rel[before] is None:
        return False

    # The mora immediately after the nucleus being devoiced is NOT enough to
    # make the accent unmeasurable -- the fall simply surfaces later, and the
    # nucleus detector already compares across the gap. あのひと has a devoiced
    # ひ right after its nucleus and is still recovered correctly from の→と.
    # What actually defeats measurement is having no voiced mora after the
    # nucleus at all, which is です: the drop lands on す and nothing follows.
    return any(value is not None for value in rel[after:])


def _agreement(moras: list[LearnerMora], reference: Reference) -> tuple[int, int, int]:
    """Per-mora agreement with the reference's own realisation.

    Compared against how the reference *sounds*, not against the abstract
    Kanjium pattern. Those two disagree more often than they look like they
    should: declination pulls a phrase-final mora below the median even when
    the rule calls it high, so a perfectly imitated heiban word would report
    "correct" and "3 of 4 morae matched" in the same breath. Measuring both
    sides the same way removes the contradiction, because whatever bends the
    learner's contour bends the reference's too.

    Agreement is measured as a *distance* in semitones, not as H/L sign
    agreement. Sign agreement thresholds at exactly the median, so a mora
    sitting near it flips category on a fraction of a semitone: feeding the
    reference's own audio back in scored 2 of 5, with a largest deviation of
    1.1 semitones that no listener could hear. A tolerance below the
    3-semitone floor that defines a real accentual drop keeps genuine errors
    failing while inaudible ones pass.

    An unclear mora is neither right nor wrong -- the same three-way treatment
    `js/mora-segment.js` already uses -- but it still counts toward the total.

    Only the WORD's morae are counted, and all of them are: the total is
    always the word's mora count, so a learner who gets two of three right
    reads 2/3, never 2/2. A mora with no pitch in the reference (devoiced, or
    the silence of っ) is matched when the learner kept it quiet too --
    devoiced as judged by `_devoicing_call`, otherwise mostly unvoiced. The
    carrier frame is evidence for the verdict but never part of this count.

    Returns (matched, unclear, total).
    """
    n_word = max(0, min(len(moras), reference.scored_moras - 1))
    matched = 0
    unclear = 0
    for index, mora in enumerate(moras[:n_word]):
        ref_mora = reference.moras[index]
        if ref_mora.rel_semitones is None:
            if ref_mora.devoiced:
                if mora.devoiced is None:
                    unclear += 1
                elif mora.devoiced:
                    matched += 1
            elif mora.voiced_ratio < QUIET_MAX_VOICED_RATIO:
                matched += 1
            continue
        if index == 0:
            # The first mora has no step into it, so it is judged on level
            # alone -- there is nothing else available, and an utterance's
            # opening pitch is the one place a raw level means something.
            reference_level = reference.moras[index].rel_semitones
            if mora.rel_semitones is None or reference_level is None:
                unclear += 1
            elif abs(mora.rel_semitones - reference_level) <= MATCH_TOLERANCE_SEMITONES:
                matched += 1
            continue

        if mora.step_deviation_semitones is None:
            # One side or the other has no pitch here (devoiced, or unvoiced
            # in the recording), so there is nothing to agree about.
            unclear += 1
            continue
        if abs(mora.step_deviation_semitones) <= MATCH_TOLERANCE_SEMITONES:
            matched += 1
    return matched, unclear, n_word


def _round(value: float | None) -> float | None:
    return None if value is None else round(float(value), 2)
