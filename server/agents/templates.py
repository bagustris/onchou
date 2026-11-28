"""Deterministic feedback, rendered straight from the evidence bundle.

This exists for three reasons, and only one of them is being a fallback:

1. It answers instantly. The score and the correction appear while the
   learner still remembers what they just said, instead of after a local
   model has spent fifteen seconds on 2 vCPU.
2. It is the oracle the LLM judge is tested against. The model may phrase
   things better, but it must not reach a *different* verdict, and having a
   deterministic verdict to compare against is what makes that checkable.
3. It is the floor the system degrades to when there is no model, no key,
   and no network -- which on a free Space is a normal Tuesday.

Everything here is a pure function of `Evidence`.
"""

from __future__ import annotations

from ..models import Evidence, MoraNote, Verdict
from .score import MATCH_TOLERANCE_SEMITONES

# Duration ratios outside this band are worth mentioning; inside it, normal
# variation. Deliberately wide -- learners are not metronomes, and nagging
# about timing distracts from the pitch, which is the point of the exercise.
SLOW_MORA_RATIO = 1.8
FAST_MORA_RATIO = 0.55

# How much of an utterance must differ before the recogniser is allowed to
# claim the learner said something else. See `_said_something_else` -- this is
# set from the recogniser's measured error on known-correct audio, not picked.
MISPRONUNCIATION_RATIO = 0.75

_TYPE_JA = {
    "heiban": "平板型",
    "atamadaka": "頭高型",
    "nakadaka": "中高型",
    "odaka": "尾高型",
    "unknown": "判別できません",
}

_TYPE_EN = {
    "heiban": "heiban (flat)",
    "atamadaka": "atamadaka (drop after the first mora)",
    "nakadaka": "nakadaka (drop inside the word)",
    "odaka": "odaka (drop after the last mora)",
    "unknown": "unclear",
}


def render(evidence: Evidence) -> Verdict:
    """Turn evidence into a verdict plus per-mora advice."""
    notes: list[MoraNote] = []

    if _too_unclear(evidence):
        return Verdict(
            verdict="wrong",
            primary_error="unclear_recording",
            mora_notes=[],
            summary_ja="録音がうまく聞き取れませんでした。静かな場所で、もう少しはっきり話してみてください。",
            summary_en=(
                "The recording was too unclear to measure. Try again somewhere "
                "quieter, a little louder and closer to the microphone."
            ),
            source="template",
        )

    devoicing_notes = _devoicing_notes(evidence)

    if _said_something_else(evidence):
        # Checked before anything about pitch. Correcting the accent of a word
        # the learner did not say would be confidently answering the wrong
        # question, and it is the failure they would most want to know about.
        return Verdict(
            verdict="wrong",
            primary_error="mispronunciation",
            mora_notes=[],
            summary_ja=(
                f"「{evidence.carrier_text}」と聞こえませんでした。"
                "お手本をもう一度聞いて、同じ音で言ってみてください。"
            ),
            summary_en=(
                f"That did not sound like {evidence.carrier_text}. Listen to the "
                "model again and match the sounds before worrying about pitch."
            ),
            source="template",
        )

    if not evidence.accent_measurable:
        # The drop would have to land on a devoiced mora, so F0 cannot show
        # it either way. Report what *is* measurable and say plainly that the
        # accent could not be checked, rather than inventing a verdict.
        notes = devoicing_notes + _timing_notes(evidence) + _karaoke_notes(evidence)
        return Verdict(
            verdict="close",
            primary_error="not_measurable",
            mora_notes=notes[:3],
            summary_ja=(
                "この語はアクセントの下がり目が無声化する拍に来るため、"
                "音の高さからは判定できません。無声化と拍の長さを確認してください。"
            ),
            summary_en=(
                "The pitch drop in this word lands on a devoiced mora, so it "
                "cannot be measured from pitch at all. Check the devoicing and "
                "the mora lengths instead."
            ),
            source="template",
        )

    if evidence.alignment.confidence != "high":
        # A rejected alignment means the mora boundaries fell back to a linear
        # guess, so every per-mora number describes a span that may not be the
        # mora it is labelled with. Suppressing only the notes was not enough:
        # the verdict, the primary error and both summaries were still derived
        # from those same numbers, and the summary named a specific mora. The
        # honest answer is that nothing about this attempt can be judged --
        # including "correct", which would be just as unsupported.
        return Verdict(
            verdict="close",
            primary_error="alignment_uncertain",
            mora_notes=[],
            summary_ja=(
                "録音とお手本をうまく対応づけられませんでした。"
                "お手本と同じ速さで、はっきり言い直してみてください。"
            ),
            summary_en=(
                "Your recording could not be lined up against the model closely "
                "enough to judge it. Try again at a similar speed to the model, "
                "and a little more clearly."
            ),
            source="template",
        )

    # The verdict is a similarity judgment, not a classification. Recovering
    # which accent type a speaker produced is only ~58% reliable from F0,
    # because the engine's own prosody smears the fall across morae; saying
    # "you produced atamadaka" would therefore be wrong about two times in
    # five, and a confident wrong correction is this system's worst failure.
    # Distance from the reference flags 74% of wrong accents and has never
    # falsely flagged correct speech in measurement.
    accent_ok = _within_tolerance(evidence)

    notes.extend(_accent_notes(evidence))
    notes.extend(devoicing_notes)
    notes.extend(_timing_notes(evidence))
    notes.extend(_karaoke_notes(evidence))

    primary = _primary_error(evidence, accent_ok, devoicing_notes)
    verdict = _verdict_word(evidence, accent_ok, primary)

    return Verdict(
        verdict=verdict,
        primary_error=primary,
        mora_notes=notes[:4],
        summary_ja=_summary_ja(evidence, accent_ok, primary),
        summary_en=_summary_en(evidence, accent_ok, primary),
        source="template",
    )


def _said_something_else(evidence: Evidence) -> bool:
    """Whether the recogniser heard a materially different utterance.

    Very conservative, and the threshold is measured rather than chosen. Fed
    the engine's own audio -- a perfect performance by construction -- the
    recogniser still differs from the expected phones by a median of 11-30%
    of the utterance and up to 70%. It is trained on human read speech from
    one speaker and is well outside that domain on synthesized carrier
    sentences.

    Thresholds tried against 30 known-correct utterances across both frames:
    one third accused 8 of 25; one half accused 2 of 30; three quarters
    accused none. Hence 0.75.

    Be honest about what that buys: at this bar the check only fires on
    grossly different speech -- a different word, silence, another language --
    not on a subtly mispronounced sound. It should do better on real human
    speech, which is the recogniser's actual training domain, but that is not
    something measurable here. Pitch remains the primary signal, and falsely
    telling someone they mispronounced a word they said correctly is far
    worse than staying quiet.

    With ASR off this is never true at all.
    """
    asr = evidence.asr
    if asr is None or asr.matches_expected or not asr.expected_phones:
        return False

    distance = _edit_distance(
        [t.lower() for t in asr.phones],
        [t.lower() for t in asr.expected_phones],
    )
    return distance > MISPRONUNCIATION_RATIO * len(asr.expected_phones)


def _edit_distance(a: list[str], b: list[str]) -> int:
    previous = list(range(len(b) + 1))
    for i, item in enumerate(a, start=1):
        current = [i]
        for j, other in enumerate(b, start=1):
            current.append(min(
                previous[j] + 1,
                current[j - 1] + 1,
                previous[j - 1] + (item != other),
            ))
        previous = current
    return previous[-1]


def _too_unclear(evidence: Evidence) -> bool:
    """Whether measurement failed badly enough that any verdict would be noise."""
    if evidence.total == 0:
        return True
    return evidence.unclear > evidence.total / 2


def _mora_label(evidence: Evidence, index: int) -> str:
    if 0 <= index < len(evidence.moras):
        return evidence.moras[index].kana
    return "?"


def _within_tolerance(evidence: Evidence) -> bool:
    """Whether every measurable mora sits close enough to the reference."""
    if evidence.max_deviation_semitones is None:
        # Nothing measurable to compare; the caller handles that separately.
        return True
    return abs(evidence.max_deviation_semitones) <= MATCH_TOLERANCE_SEMITONES


def _primary_error(evidence: Evidence, accent_ok: bool, devoicing_notes: list[MoraNote]) -> str:
    if not accent_ok:
        # Described by what the pitch did, not by naming an accent pattern.
        # `detected_nucleus` and `reference_nucleus` are still carried in the
        # evidence for the LLM to reason with, but neither decides this.
        if evidence.detected_nucleus == 0 and evidence.reference_nucleus:
            return "no_drop"
        if evidence.reference_nucleus == 0 and evidence.detected_nucleus:
            return "extra_drop"
        return "accent_place"
    if devoicing_notes:
        return "devoicing"
    if _timing_notes(evidence) or _karaoke_notes(evidence):
        return "timing"
    return "none"


def _verdict_word(evidence: Evidence, accent_ok: bool, primary: str) -> str:
    """How severe the result is, scaled by how far off the pitch was.

    Severity tracks the size of the error rather than the distance between
    accent positions, so it cannot disagree with the number shown beside it --
    which is exactly the contradiction that made the old wording say
    "Correct" and "3 of 4 morae matched" in the same breath.
    """
    if accent_ok and primary == "none":
        return "correct"
    if accent_ok:
        # The pitch -- the thing being trained -- matched, so this is not a
        # failure even when devoicing or timing is off.
        return "close"

    deviation = abs(evidence.max_deviation_semitones or 0.0)
    return "close" if deviation <= 2 * MATCH_TOLERANCE_SEMITONES else "wrong"


def _word_moras(evidence: Evidence) -> list:
    """The learner's morae for the word itself, without the carrier frame.

    Used for timing and devoicing notes, which are about the word itself.
    Pitch notes still cover the mora after the word -- see `_accent_notes`.
    """
    return [
        mora for mora, ref in zip(evidence.moras, evidence.reference)
        if not ref.is_particle
    ]


def _accent_notes(evidence: Evidence) -> list[MoraNote]:
    """Per-mora pitch corrections, worst first.

    Each note names a mora and a direction, because that is something a
    learner can act on. No note claims what accent pattern they produced --
    see `render` for why that claim is not supportable from F0.
    """
    off = [
        # Includes the mora after the word: a wrong drop there is a real
        # pitch error worth naming, even though that mora is not counted.
        mora for mora in evidence.moras
        if mora.step_deviation_semitones is not None
        and abs(mora.step_deviation_semitones) > MATCH_TOLERANCE_SEMITONES
    ]
    off.sort(key=lambda m: abs(m.step_deviation_semitones or 0.0), reverse=True)

    notes: list[MoraNote] = []
    for mora in off[:2]:
        deviation = mora.step_deviation_semitones or 0.0
        previous = _mora_label(evidence, mora.index - 1)
        too_high = deviation > 0
        # Phrased as a relationship between two morae, because that is what a
        # step error is and what the learner can actually adjust.
        direction_ja = "上がりすぎています" if too_high else "下がりすぎています"
        fix_ja = "下げて" if too_high else "上げて"
        notes.append(MoraNote(
            index=mora.index,
            issue=f"「{previous}」から「{mora.kana}」への動きが、お手本より{direction_ja}。",
            advice=(
                f"「{previous}」に対して「{mora.kana}」をもう少し{fix_ja}ください。"
                "お手本をもう一度聞いて、同じ動きに合わせてみましょう。"
            ),
        ))
    return notes


def _devoicing_notes(evidence: Evidence) -> list[MoraNote]:
    """Morae where the reference devoices and the learner did not, or vice versa."""
    notes: list[MoraNote] = []
    for mora, ref_mora in zip(_word_moras(evidence), evidence.reference):
        if not ref_mora.devoiced or mora.devoiced is None:
            continue
        if mora.devoiced:
            continue
        notes.append(MoraNote(
            index=mora.index,
            issue=f"「{mora.kana}」の母音がはっきり出ています。",
            advice=(
                f"ここは無声化する場所です。「{mora.kana}」は声帯を震わせず、"
                "ささやくように短く発音してください。"
            ),
        ))
    return notes


def _timing_notes(evidence: Evidence) -> list[MoraNote]:
    notes: list[MoraNote] = []
    for mora in _word_moras(evidence):
        if mora.duration_ratio is None:
            continue
        if mora.duration_ratio >= SLOW_MORA_RATIO:
            notes.append(MoraNote(
                index=mora.index,
                issue=f"「{mora.kana}」が長すぎます。",
                advice="他の拍と同じ長さで発音してください。",
            ))
        elif mora.duration_ratio <= FAST_MORA_RATIO:
            notes.append(MoraNote(
                index=mora.index,
                issue=f"「{mora.kana}」が短すぎます。",
                advice="この拍をもう少ししっかり発音してください。",
            ))
    return notes


def _karaoke_issue(evidence: Evidence) -> str | None:
    karaoke = evidence.karaoke
    if karaoke is None or karaoke.issue == "none":
        return None
    return karaoke.issue


def _karaoke_notes(evidence: Evidence) -> list[MoraNote]:
    """One note when the learner missed the pitch-accent time bar.

    Early and late are about where speech began, so they hang on the first
    mora; the rest describe the end or the pace and hang on the last judged
    mora, which is where the learner would feel it.
    """
    issue = _karaoke_issue(evidence)
    if issue is None or not evidence.moras:
        return []
    karaoke = evidence.karaoke
    assert karaoke is not None

    if issue == "early":
        return [MoraNote(
            index=0,
            issue=f"始めるのが早すぎます（約{abs(karaoke.onset_offset_s):.1f}秒）。",
            advice="カーソルが最初の音に来てから話し始め、バーに合わせて言ってみましょう。",
        )]
    if issue == "late":
        return [MoraNote(
            index=0,
            issue=f"始めるのが遅すぎます（約{abs(karaoke.onset_offset_s):.1f}秒）。",
            advice="カーソルが最初の音に来たらすぐ話し始め、バーに合わせて言ってみましょう。",
        )]

    words = _word_moras(evidence)
    last = (words or evidence.moras)[-1].index
    if issue == "too_slow":
        return [MoraNote(
            index=last,
            issue=f"バーより約{abs(karaoke.end_offset_s):.1f}秒遅く終わっています。",
            advice="お手本の速さに合わせて、もう少しテンポよく言ってみましょう。",
        )]
    if issue == "too_fast":
        return [MoraNote(
            index=last,
            issue=f"バーより約{abs(karaoke.end_offset_s):.1f}秒早く終わっています。",
            advice="バーの動きに合わせて、もう少しゆっくり言ってみましょう。",
        )]
    return [MoraNote(
        index=last,
        issue="録音が終わるまで話し続けていました。",
        advice="バーの終わりまでに言い終えるよう、始めるタイミングと速さを合わせてみましょう。",
    )]


def _karaoke_summary_ja(evidence: Evidence) -> str:
    karaoke = evidence.karaoke
    assert karaoke is not None
    target = _TYPE_JA.get(evidence.target_accent_type, "")
    score = f"語の{evidence.matched}/{evidence.total}拍一致"
    head = f"高さはお手本どおりです（{target}・{score}）。"
    issue = karaoke.issue
    if issue == "early":
        return head + f"始めるのが約{abs(karaoke.onset_offset_s):.1f}秒早すぎました。カーソルが最初の音に来てから始めましょう。"
    if issue == "late":
        return head + f"始めるのが約{abs(karaoke.onset_offset_s):.1f}秒遅すぎました。カーソルが最初の音に来たらすぐ始めましょう。"
    if issue == "too_slow":
        return head + f"バーより約{abs(karaoke.end_offset_s):.1f}秒遅く終わりました。もう少しテンポよく言いましょう。"
    if issue == "too_fast":
        return head + f"バーより約{abs(karaoke.end_offset_s):.1f}秒早く終わりました。もう少しゆっくり言いましょう。"
    return head + "録音が終わるまで話し続けていました。バーに合わせて始めて、終わりまでに言い終えましょう。"


def _karaoke_summary_en(evidence: Evidence) -> str:
    karaoke = evidence.karaoke
    assert karaoke is not None
    target = _TYPE_EN.get(evidence.target_accent_type, "")
    score = f"{evidence.matched} of the word's {evidence.total} morae matched"
    head = f"Your pitch matches the model ({target}, {score}). "
    issue = karaoke.issue
    if issue == "early":
        return head + (
            f"You started about {abs(karaoke.onset_offset_s):.1f} s early "
            "— wait until the cursor reaches the first syllable."
        )
    if issue == "late":
        return head + (
            f"You started about {abs(karaoke.onset_offset_s):.1f} s late "
            "— begin when the cursor reaches the first syllable."
        )
    if issue == "too_slow":
        return head + (
            f"You finished about {abs(karaoke.end_offset_s):.1f} s after the bar "
            "— speak a little quicker to keep up with the cursor."
        )
    if issue == "too_fast":
        return head + (
            f"You finished about {abs(karaoke.end_offset_s):.1f} s before the bar "
            "— slow down a little to stay with the cursor."
        )
    return head + (
        "You were still speaking when the recording ended "
        "— start with the cursor and finish before the bar does."
    )


def _summary_ja(evidence: Evidence, accent_ok: bool, primary: str) -> str:
    """Japanese summary.

    The word's own accent type comes from Kanjium and is stated as the
    *target* -- that is authoritative. What is never stated is which pattern
    the learner produced, which F0 cannot reliably tell us.
    """
    target = _TYPE_JA.get(evidence.target_accent_type, "")
    score = f"語の{evidence.matched}/{evidence.total}拍一致"

    if accent_ok and primary == "none":
        return f"お手本とほぼ同じ高さで言えています（{target}・{score}）。"
    if accent_ok and primary == "devoicing":
        return f"高さはお手本どおりです（{target}）。あとは母音の無声化を意識しましょう（{score}）。"
    if accent_ok and primary == "timing" and _karaoke_issue(evidence):
        return _karaoke_summary_ja(evidence)
    if accent_ok:
        return f"高さはお手本どおりです（{target}）。拍の長さをそろえるとより自然です（{score}）。"

    worst = _worst_label(evidence)
    previous = _worst_previous_label(evidence)
    if primary == "no_drop":
        return f"この語は{target}です。お手本では下がるところが、下がっていません（{score}）。"
    if primary == "extra_drop":
        return f"この語は{target}で、途中で下げません。下がってしまっています（{score}）。"
    return f"「{previous}」から「{worst}」への高さの動きがお手本とちがいます（{target}・{score}）。"


def _summary_en(evidence: Evidence, accent_ok: bool, primary: str) -> str:
    target = _TYPE_EN.get(evidence.target_accent_type, "")
    score = f"{evidence.matched} of the word's {evidence.total} morae matched"

    if accent_ok and primary == "none":
        return f"Your pitch matches the model closely ({target}, {score})."
    if accent_ok and primary == "devoicing":
        return (
            f"Your pitch matches the model ({target}). Now work on devoicing "
            f"the marked vowel ({score})."
        )
    if accent_ok and primary == "timing" and _karaoke_issue(evidence):
        return _karaoke_summary_en(evidence)
    if accent_ok:
        return (
            f"Your pitch matches the model ({target}). Even out the mora "
            f"lengths and it will sound natural ({score})."
        )

    worst = _worst_label(evidence)
    previous = _worst_previous_label(evidence)
    deviation = evidence.max_deviation_semitones or 0.0
    if primary == "no_drop":
        return f"This word is {target}, but your pitch stayed level where the model falls ({score})."
    if primary == "extra_drop":
        return f"This word is {target}, so the pitch should stay level, but yours fell ({score})."
    direction = "rises" if deviation > 0 else "falls"
    return (
        f"Your pitch {direction} too much from {previous} to {worst}, by about "
        f"{abs(deviation):.0f} semitones ({target}, {score})."
    )


def _worst_previous_label(evidence: Evidence) -> str:
    if evidence.worst_mora_index is None:
        return "?"
    return _mora_label(evidence, evidence.worst_mora_index - 1)


def _worst_label(evidence: Evidence) -> str:
    if evidence.worst_mora_index is None:
        return "?"
    return _mora_label(evidence, evidence.worst_mora_index)
