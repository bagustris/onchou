"""Pitch-accent notation: mora splitting, target H/L patterns, and the
Kanjium <-> VOICEVOX accent mapping.

Everything here is pure (no I/O, no audio, no network) so it is directly
unit-testable, and deliberately mirrors the browser-side rules rather than
inventing parallel ones:

- `mora_split` is a port of `PitchDiagram.moraSplit` in js/pitch-diagram.js
  (itself ported from kotoba's `moraSplit`).
- `pitch_levels` is a port of `PitchDiagram.pitchLevels`, including its
  trailing pseudo-mora entry.

Keeping these in lockstep matters: the server and the client must agree on
what "mora 3" means, or per-mora feedback will point at the wrong syllable.
The `js/__tests__/coach-test.js` cross-check asserts the two implementations
agree on the whole of data/words.json.
"""

from __future__ import annotations

from typing import Literal

Level = Literal["H", "L"]
AccentType = Literal["heiban", "atamadaka", "nakadaka", "odaka"]

# Small-kana yoon that merge into the preceding mora. Mirrors SMALL_KANA in
# js/pitch-diagram.js exactly -- note that this set deliberately excludes
# っ / ん / ー, which are morae in their own right.
SMALL_KANA = frozenset("ゃゅょぁぃぅぇぉゎャュョァィゥェォヮ")


def mora_split(reading: str) -> list[str]:
    """Split a kana reading into morae.

    Port of `PitchDiagram.moraSplit`: a small kana merges into the previous
    mora if there is one, everything else starts a new mora.
    """
    moras: list[str] = []
    for ch in reading or "":
        if ch in SMALL_KANA and moras:
            moras[-1] += ch
        else:
            moras.append(ch)
    return moras


def mora_count(reading: str) -> int:
    """Number of morae in a kana reading."""
    return len(mora_split(reading))


def pitch_levels(n_moras: int, accent_num: int) -> list[Level]:
    """One 'H'/'L' per mora plus one trailing pseudo-mora.

    Port of `PitchDiagram.pitchLevels`. The trailing entry represents the
    pitch of whatever follows the word and is the only thing distinguishing
    heiban from odaka, which are identical across the word's own morae.
    """
    levels: list[Level] = []
    for i in range(n_moras):
        if accent_num == 0:
            levels.append("L" if i == 0 else "H")
        elif accent_num == 1:
            levels.append("H" if i == 0 else "L")
        else:
            levels.append("L" if i == 0 else ("H" if i < accent_num else "L"))
    levels.append("H" if accent_num == 0 else "L")
    return levels


def accent_type(accent_num: int, n_moras: int) -> AccentType:
    """Classify a Kanjium accent number into the four traditional patterns."""
    if accent_num == 0:
        return "heiban"
    if accent_num == 1:
        # A 1-mora word with accent 1 is odaka by the standard definition
        # (the drop lands after the word's only mora), but it is also
        # atamadaka; the convention followed here matches the diagram, which
        # treats accent 1 as head-high.
        return "atamadaka"
    if accent_num >= n_moras:
        return "odaka"
    return "nakadaka"


# Every word is practised inside a carrier frame rather than in isolation.
#
# Two problems disappear at once, and both are problems about *what follows
# the word* rather than about the word itself:
#
# 1. Heiban and odaka are identical across a word's own morae. The pitch only
#    reveals which one it is on whatever comes next, which is why the app's
#    diagram has always drawn a trailing hollow dot. In isolation that dot is
#    a prediction; inside a frame it becomes a real, measurable mora.
# 2. A word whose accent falls onto a devoiced final mora is unmeasurable in
#    isolation -- です is the textbook case, where the drop lands on a す that
#    carries no pitch at all. A voiced mora after the word gives the fall
#    somewhere to land.
#
# The frame is chosen by the `pos` key `tools/annotate-pos.py` derives from
# each word's `wordClass` in data/words.json:
#
#   nouns, い/な-adjectives, adverbs   other       ->  です   (肉です, 静かです)
#   dictionary-form verbs (u/ru/irr)   verb        ->  こと   (食べること)
#   prenominal adjectives (連体詞)      prenominal  ->  こと   (大きなこと)
#
# 〜です after a dictionary-form verb, or after 大きな, is not Japanese, which
# is why those need their own frame.
#
# Verbs used 〜から until 2026-11-22. こと was first rejected because the
# engine's own analysis puts it in a second accent phrase, which would reset
# the pitch of the very mora the frame exists to measure. But
# `_merge_accent_phrases` in agents/reference.py collapses the query into one
# phrase before the accent is imposed, so the split never reaches the audio.
# Remeasured on the live engine:
#
#   frame   heiban/odaka separation        false pitch errors on the engine's
#           (16 verbs, scored mora)        OWN audio, all 278 verbs, 1.0x / 0.75x
#   から    median 2.12 st (0.63-2.88)     6 (2.2%) / 7 (2.5%)
#   こと    median 1.77 st (0.49-2.56)     15 (5.4%) / 14 (5.0%)
#
# So こと is NOT free: it gives up ~17% of the separation on the hardest pair
# and roughly doubles the false "accent misplaced" verdicts a perfect
# imitation receives. It was chosen anyway, on 2026-11-22, for a frame that
# sounds like real speech (〜することが好き) rather than a clause cut off
# mid-reason. To go back, change "verb" to "から" here and in js/coach.js's
# FRAMES (the coach-test cross-check keeps the two in step).
#
# Rejected for every class, by the same measurement: 〜ので separates heiban
# from odaka by only 0.3 st, and 〜よ is a single mora, so the scored mora sits
# utterance-final where the voice trails off and goes creaky.
FRAMES = {"verb": "こと", "prenominal": "こと", "other": "です"}
DEFAULT_POS = "other"


def frame_for(pos: str | None) -> str:
    """The frame suffix for a part of speech, defaulting to the noun frame."""
    return FRAMES.get(pos or DEFAULT_POS, FRAMES[DEFAULT_POS])


def carrier_text(reading: str, pos: str | None = None) -> str:
    """The full sentence synthesized and elicited for a word."""
    return f"{reading}{frame_for(pos)}"


def scored_mora_count(reading: str) -> int:
    """How many morae are actually judged: the word plus one.

    The extra mora is the first of the frame, which is what distinguishes
    heiban from odaka and what gives an otherwise-unmeasurable accent
    somewhere to fall. The rest of the frame is spoken for natural prosody
    but is not scored -- it is context, not the exercise.
    """
    return mora_count(reading) + 1


def voicevox_accent(accent_num: int, phrase_moras: int) -> int:
    """Translate a Kanjium accent number into VOICEVOX's `accent` field.

    The two notations are NOT the same, and the difference is the subtle part
    of this whole integration:

    - Kanjium uses 0 for heiban and N for "the pitch drops after mora N",
      counted from the start of the word.
    - VOICEVOX's `accent` is a 1-based nucleus position within an accent
      phrase, which the engine clamps to the phrase's mora count
      (`accent = accent if accent <= len(moras) else len(moras)` in
      voicevox_engine/tts_pipeline/text_analyzer.py). There is no distinct
      encoding for "no drop at all".

    Because the target word always starts the phrase, a non-zero Kanjium
    number transfers unchanged. Heiban is the exception: it has to be
    expressed as a nucleus past every mora in the phrase, so the engine never
    inserts a fall anywhere -- including on the frame, which is exactly what
    keeps the frame's first mora high and separates heiban from odaka.

    `phrase_moras` is the length of the whole phrase, frame included, NOT the
    word's own mora count.
    """
    if accent_num == 0:
        return phrase_moras
    return accent_num


def target_pattern(reading: str, accent_num: int) -> list[Level]:
    """Expected H/L for each scored mora: the word plus the frame's first.

    This is exactly `pitch_levels`' output, trailing entry included -- the
    trailing pseudo-mora and the frame's first mora are the same thing, now
    that something is actually spoken there.
    """
    return pitch_levels(mora_count(reading), accent_num)


def spoken_moras(reading: str, pos: str | None = None) -> list[str]:
    """The mora sequence the learner is asked to produce, frame included."""
    return mora_split(carrier_text(reading, pos))
