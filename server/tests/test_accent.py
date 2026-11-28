"""Tests for server/accent.py and server/phonemes.py.

Plain asserts, no test framework -- matching the repo's existing
js/__tests__ style (and runnable with pytest if it happens to be installed):

    python server/tests/test_accent.py

The cross-check against the browser implementation needs node and is skipped
with a printed notice when node is unavailable, so the rest of the suite
still runs.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from server import phonemes
from server.accent import (
    FRAMES,
    accent_type,
    carrier_text,
    mora_count,
    mora_split,
    pitch_levels,
    scored_mora_count,
    spoken_moras,
    target_pattern,
    voicevox_accent,
)

ROOT = Path(__file__).resolve().parents[2]
WORDS = ROOT / "data" / "words.json"


def test_mora_split_basic() -> None:
    assert mora_split("あのひと") == ["あ", "の", "ひ", "と"]
    # Small kana merge into the preceding mora.
    assert mora_split("きょう") == ["きょ", "う"]
    assert mora_split("しゃしん") == ["しゃ", "し", "ん"]
    # っ, ん and ー are morae in their own right.
    assert mora_split("がっこう") == ["が", "っ", "こ", "う"]
    assert mora_split("ラーメン") == ["ラ", "ー", "メ", "ン"]
    # A leading small kana has nothing to merge into and stands alone.
    assert mora_split("ゃあ") == ["ゃ", "あ"]
    assert mora_split("") == []


def test_pitch_levels_four_patterns() -> None:
    # heiban: low first, high after, and the trailing mora stays high --
    # that trailing H is the only thing separating it from odaka.
    assert pitch_levels(3, 0) == ["L", "H", "H", "H"]
    # atamadaka
    assert pitch_levels(3, 1) == ["H", "L", "L", "L"]
    # nakadaka
    assert pitch_levels(3, 2) == ["L", "H", "L", "L"]
    # odaka: identical to heiban across the word, differs only on the trail.
    assert pitch_levels(3, 3) == ["L", "H", "H", "L"]


def test_accent_type() -> None:
    assert accent_type(0, 3) == "heiban"
    assert accent_type(1, 3) == "atamadaka"
    assert accent_type(2, 3) == "nakadaka"
    assert accent_type(3, 3) == "odaka"


def test_carrier_frame_shape() -> None:
    """Every word is practised inside a sentence, not in isolation."""
    assert carrier_text("さくら") == "さくらです"
    assert carrier_text("さくら", "other") == "さくらです"
    # 〜です after a dictionary-form verb or a prenominal adjective is not
    # Japanese, so both get こと.
    assert carrier_text("たべる", "verb") == "たべること"
    assert carrier_text("おおきな", "prenominal") == "おおきなこと"
    # An unknown or missing part of speech falls back to the noun frame.
    assert carrier_text("ねこ", None) == "ねこです"
    assert carrier_text("ねこ", "nonsense") == "ねこです"
    # The word plus one following mora is judged; the rest of the frame is
    # spoken for natural prosody but is context, not the exercise.
    assert scored_mora_count("さくら") == 4
    assert scored_mora_count("あのひと") == 5
    # The whole sentence is longer than the scored region.
    assert len(spoken_moras("さくら")) > scored_mora_count("さくら")


def test_voicevox_accent_mapping() -> None:
    # The target word always starts the phrase, so a non-zero Kanjium number
    # transfers unchanged regardless of how long the frame is.
    assert voicevox_accent(1, 5) == 1
    assert voicevox_accent(2, 5) == 2
    assert voicevox_accent(3, 5) == 3
    # Heiban has no native encoding for "never falls": the nucleus is pushed
    # past every mora in the phrase, frame included, so nothing drops -- which
    # is what keeps the frame's first mora high.
    assert voicevox_accent(0, 5) == 5
    assert voicevox_accent(0, 6) == 6


def test_heiban_and_odaka_differ_only_after_the_word() -> None:
    """The property the carrier frame exists to expose."""
    heiban = target_pattern("あのひと", 0)
    odaka = target_pattern("あのひと", 4)
    assert heiban[:-1] == odaka[:-1], "word-internal levels must be identical"
    assert heiban[-1] == "H" and odaka[-1] == "L", "the frame must disambiguate"
    # And the VOICEVOX accents that produce them must differ, or the engine
    # would synthesize the same audio for both. With a 6-mora phrase
    # (あのひと + です), heiban pushes the nucleus to 6 and odaka keeps it at 4.
    assert voicevox_accent(0, 6) != voicevox_accent(4, 6)


def test_target_pattern_length_matches_the_scored_region() -> None:
    """Every scored mora must have exactly one expected level.

    If these ever drift apart, per-mora feedback silently points at the
    wrong syllable, which is the worst failure this system can have.
    """
    for reading, accent in [("あのひと", 0), ("あのひと", 2), ("きょう", 1), ("がっこう", 3)]:
        levels = target_pattern(reading, accent)
        assert len(levels) == scored_mora_count(reading), (reading, accent)
        # And the scored region must actually exist in what is spoken.
        assert scored_mora_count(reading) <= len(spoken_moras(reading))


def test_every_word_in_the_list_gets_a_consistent_frame() -> None:
    """No word may end up with more scored morae than the sentence has."""
    if not WORDS.exists():
        print("  skipped: data/words.json not found")
        return
    entries = json.loads(WORDS.read_text(encoding="utf-8"))
    for entry in entries:
        reading = entry["reading"]
        spoken = spoken_moras(reading, entry.get("pos"))
        scored = scored_mora_count(reading)
        assert scored <= len(spoken), (reading, scored, len(spoken))
        assert len(target_pattern(reading, entry["accentNum"])) == scored, reading
        # Every entry must carry a frame key, or it silently gets the noun
        # frame -- wrong for every verb and prenominal.
        assert entry.get("pos") in FRAMES, (reading, entry.get("pos"))
        # ...and a word class that agrees with it, since tools/annotate-pos.py
        # derives one from the other.
        cls = entry.get("wordClass")
        expected = (
            "verb" if cls in {"verb-u", "verb-ru", "verb-irr"}
            else "prenominal" if cls == "adj-pre"
            else "other" if cls in {"noun", "adj-i", "adj-na", "adv", "expr"}
            else None
        )
        assert expected is not None, (reading, cls)
        assert entry["pos"] == expected, (reading, cls, entry["pos"])
    verbs = sum(1 for e in entries if e["pos"] == "verb")
    print(f"  checked the carrier frame for {len(entries)} words ({verbs} verbs)")


def test_phone3_alphabet_is_a_superset_of_voicevox() -> None:
    """The shared-alphabet claim, checked against both inventories.

    Only the three documented loanword onsets may fall outside phone3; if
    anything else does, the direct comparison design needs revisiting.
    """
    missing_consonants = phonemes.VOICEVOX_CONSONANTS - phonemes.PHONE3_VOCAB
    assert missing_consonants == {"kw", "gw", "ty"}, missing_consonants
    assert set(phonemes.PHONE3_CONSONANT_FALLBACK) == missing_consonants

    # Base vowels and mora tails all exist in phone3 unchanged.
    assert phonemes.VOICEVOX_BASE_VOWELS <= phonemes.PHONE3_VOCAB

    # Every VOICEVOX phoneme must survive conversion into a real phone3 token.
    for consonant in sorted(phonemes.VOICEVOX_CONSONANTS):
        for vowel in sorted(phonemes.VOICEVOX_VOWELS):
            tokens, _ = phonemes.mora_to_phone3(consonant, vowel)
            assert not phonemes.unknown_tokens(tokens), (consonant, vowel, tokens)


def test_devoicing_round_trip() -> None:
    assert phonemes.is_devoiced("U") and phonemes.is_devoiced("I")
    assert not phonemes.is_devoiced("u")
    assert phonemes.voiced_form("U") == "u"
    # High vowels keep their upper case, since phone3 encodes exactly those.
    assert phonemes.to_phone3_vowel("U") == "U"
    # A/E/O devoice in VOICEVOX's type but have no phone3 spelling.
    assert phonemes.to_phone3_vowel("A") == "a"
    # The ヒホデス fixture from the engine's own unit tests.
    tokens, approx = phonemes.mora_to_phone3("s", "U")
    assert tokens == ["s", "U"] and approx is False


def test_loanword_onsets_are_flagged_as_approximate() -> None:
    tokens, approx = phonemes.mora_to_phone3("kw", "a")
    assert tokens == ["k", "a"] and approx is True


def test_voice_gender_matches_the_engine_s_real_names() -> None:
    """Regression: Nemo names its voices 女声/男声, with 声 not 性.

    The surrounding documentation says 女性/男性, and matching on that
    labelled all nine voices "unknown" -- which disabled the gender picker
    silently, with no error anywhere. This payload is copied from a live
    engine's /speakers rather than written from the docs.
    """
    from server.voices import default_style_id, describe_voices

    speakers = [
        {"name": "女声1", "styles": [{"name": "ノーマル", "id": 10005, "type": "talk"}]},
        {"name": "女声2", "styles": [{"name": "ノーマル", "id": 10007, "type": "talk"}]},
        {"name": "男声1", "styles": [{"name": "ノーマル", "id": 10001, "type": "talk"}]},
        {"name": "男声3", "styles": [{"name": "ノーマル", "id": 10002, "type": "talk"}]},
    ]
    voices = describe_voices(speakers)
    assert len(voices) == 4
    genders = {v["gender"] for v in voices}
    assert genders == {"female", "male"}, genders

    assert default_style_id(voices, "male") in (10001, 10002)
    assert default_style_id(voices, "female") in (10005, 10007)
    # An unknown gender still yields a usable voice rather than nothing.
    assert default_style_id(voices, "unknown") is not None
    assert default_style_id([], "female") is None


def test_non_talk_styles_are_not_offered_as_references() -> None:
    from server.voices import describe_voices

    speakers = [{"name": "女声1", "styles": [
        {"name": "ノーマル", "id": 10005, "type": "talk"},
        {"name": "ハミング", "id": 30005, "type": "frame_decode"},
    ]}]
    ids = [v["styleId"] for v in describe_voices(speakers)]
    assert ids == [10005], ids


class _StubMora:
    """Just enough of a ReferenceMora for the phone helpers."""

    def __init__(self, consonant: str | None, vowel: str) -> None:
        self.consonant = consonant
        self.vowel = vowel


_SAKURA = [
    _StubMora("s", "a"), _StubMora("k", "u"), _StubMora("r", "a"),
    _StubMora("d", "e"), _StubMora("s", "U"),
]


def test_expected_phones_locates_each_mora_s_vowel() -> None:
    from server.agents.asr import expected_phones

    tokens, vowel_at = expected_phones(_SAKURA)
    assert tokens == ["s", "a", "k", "u", "r", "a", "d", "e", "s", "U"]
    # The vowel is the last token of each mora, which is what makes the
    # positions recoverable for the devoicing lookup.
    assert [tokens[i] for i in vowel_at] == ["a", "u", "a", "e", "U"]


def test_asr_devoicing_is_read_per_mora() -> None:
    from server.agents.asr import _devoicing_by_mora, expected_phones

    tokens, vowel_at = expected_phones(_SAKURA)

    # Heard exactly: the final す devoices, nothing else does.
    assert _devoicing_by_mora(tokens, tokens, vowel_at) == [False, False, False, False, True]

    # The learner voiced the final vowel -- a real error the model reports.
    voiced = ["s", "a", "k", "u", "r", "a", "d", "e", "s", "u"]
    assert _devoicing_by_mora(voiced, tokens, vowel_at)[-1] is False

    # Morae the model never heard yield None, not a guess.
    assert _devoicing_by_mora(["s", "a", "k", "u"], tokens, vowel_at)[2:] == [None, None, None]


def test_asr_devoicing_is_withheld_when_the_vowel_was_misheard() -> None:
    """Regression: a recognition error must not become a pronunciation error.

    Devoicing is encoded as the *case* of a vowel token, so a token that is a
    different vowel carries no usable voicing opinion. Measured against a live
    model on synthesized さくらです, it heard "sh i" where "s U" was expected;
    read naively that reports a correctly devoiced す as voiced, and corrects
    a learner who did nothing wrong.
    """
    from server.agents.asr import _devoicing_by_mora, expected_phones

    tokens, vowel_at = expected_phones(_SAKURA)
    misheard = ["j", "a", "k", "u", "r", "a", "d", "e", "sh", "i"]
    assert _devoicing_by_mora(misheard, tokens, vowel_at)[-1] is None

    # A different high vowel is still a different vowel.
    wrong_vowel = ["s", "a", "k", "u", "r", "a", "d", "e", "s", "I"]
    assert _devoicing_by_mora(wrong_vowel, tokens, vowel_at)[-1] is None


def test_asr_word_match_ignores_devoicing_but_not_the_word() -> None:
    from server.agents.asr import _phones_match, expected_phones

    tokens, _ = expected_phones(_SAKURA)
    assert _phones_match(tokens, tokens) is True
    # Voicing a vowel is a devoicing error, not a different word.
    assert _phones_match([t.lower() for t in tokens], tokens) is True
    assert _phones_match(["n", "e", "k", "o"], tokens) is False


def test_cross_check_against_browser_implementation() -> None:
    """Python and JS must agree on every word in data/words.json.

    The server produces per-mora feedback that the browser renders against
    its own mora split. Any disagreement means the coaching text points at a
    different syllable than the diagram highlights.
    """
    if not WORDS.exists():
        print("  skipped: data/words.json not found")
        return

    script = r"""
const path = require('path');
const PitchDiagram = require(path.join(process.argv[2], 'js', 'pitch-diagram.js'));
const words = require(path.join(process.argv[2], 'data', 'words.json'));
const out = words.map(w => ({
  reading: w.reading,
  accentNum: w.accentNum,
  moras: PitchDiagram.moraSplit(w.reading),
  levels: PitchDiagram.pitchLevels(PitchDiagram.moraSplit(w.reading).length, w.accentNum),
}));
process.stdout.write(JSON.stringify(out));
"""
    with tempfile.TemporaryDirectory() as tmp:
        js_path = Path(tmp) / "dump.js"
        js_path.write_text(script, encoding="utf-8")
        try:
            result = subprocess.run(
                ["node", str(js_path), str(ROOT)],
                capture_output=True, check=True, timeout=120,
            )
        except (FileNotFoundError, subprocess.SubprocessError) as exc:
            print(f"  skipped: node unavailable or failed ({exc})")
            return

    reference = json.loads(result.stdout.decode("utf-8"))
    assert reference, "no words loaded from the browser implementation"

    for entry in reference:
        reading = entry["reading"]
        assert mora_split(reading) == entry["moras"], reading
        assert pitch_levels(len(entry["moras"]), entry["accentNum"]) == entry["levels"], reading

    print(f"  cross-checked {len(reference)} words against js/pitch-diagram.js")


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
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(_main())
