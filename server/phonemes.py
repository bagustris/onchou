"""Phoneme inventories and the VOICEVOX <-> phone3 alphabet bridge.

The useful accident this module exists to exploit: VOICEVOX and the
`ASR_JA_Vowel_Devoicing` phone3 tokenizer describe Japanese with the *same*
OpenJTalk phoneme set and the *same* convention for marking a devoiced
vowel (upper-case it). Reference and hypothesis therefore live in one token
space and can be aligned directly, with no kana round-trip in between.

The inventories below are transcribed from
`voicevox_engine/tts_pipeline/phoneme.py` (release-0.24) and from
`doc/tokenizer_romaji_rev_vocab.json` in the ASR repo, so the mismatch is
precise rather than assumed. There are exactly three consonants VOICEVOX can
emit that phone3 has no token for, plus three devoiced vowels phone3 never
marks. Both are handled explicitly below rather than silently dropped.
"""

from __future__ import annotations

from typing import Iterable

# --- VOICEVOX inventory (voicevox_engine/tts_pipeline/phoneme.py) ----------

# Mora-tail phonemes. Note `N` (moraic ん), `cl` (geminate っ) and `pau`
# (pause) all arrive in a Mora's `vowel` field, not its `consonant` field.
VOICEVOX_BASE_VOWELS = frozenset({"pau", "N", "a", "cl", "e", "i", "o", "u"})
VOICEVOX_DEVOICED_VOWELS = frozenset({"A", "E", "I", "O", "U"})
VOICEVOX_VOWELS = VOICEVOX_BASE_VOWELS | VOICEVOX_DEVOICED_VOWELS

VOICEVOX_CONSONANTS = frozenset({
    "b", "by", "ch", "d", "dy", "f", "g", "gw", "gy", "h", "hy", "j",
    "k", "kw", "ky", "m", "my", "n", "ny", "p", "py", "r", "ry", "s",
    "sh", "t", "ts", "ty", "v", "w", "y", "z",
})

# --- phone3 inventory (doc/tokenizer_romaji_rev_vocab.json) ----------------

PHONE3_SPECIAL = ("<pad>", "<sos>", "<eos>", "<unk>", "<sp>")

PHONE3_VOCAB = frozenset({
    "I", "N", "U", "a", "b", "by", "ch", "cl", "d", "dy", "e", "f", "g",
    "gy", "h", "hy", "i", "j", "k", "ky", "m", "my", "n", "ny", "o", "p",
    "pau", "py", "r", "ry", "s", "sh", "t", "ts", "u", "v", "w", "y", "z",
})

# The three consonants VOICEVOX can produce that phone3 has no token for.
# All three are labialised/palatalised onsets that only occur in loanword
# kana (クァ, グァ, ティ). Mapping them to their plain counterpart is an
# approximation, so it is recorded here explicitly and surfaced to callers
# via `approximated` rather than hidden.
PHONE3_CONSONANT_FALLBACK = {"kw": "k", "gw": "g", "ty": "t"}

# phone3 only ever upper-cases the two high vowels, because those are the
# only ones that devoice in standard Japanese. VOICEVOX's type permits A/E/O
# as well, so those fold to lower case and keep their devoicing in the
# separate boolean the rest of the pipeline actually reads.
PHONE3_DEVOICED = frozenset({"I", "U"})


def is_devoiced(vowel: str) -> bool:
    """Whether a VOICEVOX vowel token marks a devoiced vowel."""
    return vowel in VOICEVOX_DEVOICED_VOWELS


def voiced_form(vowel: str) -> str:
    """The voiced spelling of a vowel token (`U` -> `u`, `a` -> `a`)."""
    return vowel.lower() if vowel in VOICEVOX_DEVOICED_VOWELS else vowel


def to_phone3_vowel(vowel: str) -> str:
    """Render a VOICEVOX vowel as a phone3 token.

    Devoiced high vowels keep their upper case, since that is exactly what
    phone3 encodes. Devoiced A/E/O have no phone3 spelling and fold down.
    """
    if vowel in PHONE3_DEVOICED:
        return vowel
    if vowel in VOICEVOX_DEVOICED_VOWELS:
        return vowel.lower()
    return vowel


def to_phone3_consonant(consonant: str) -> tuple[str, bool]:
    """Render a VOICEVOX consonant as a phone3 token.

    Returns `(token, approximated)`; `approximated` is true when the exact
    phoneme has no phone3 equivalent and a near neighbour was substituted.
    """
    if consonant in PHONE3_CONSONANT_FALLBACK:
        return PHONE3_CONSONANT_FALLBACK[consonant], True
    return consonant, False


def mora_to_phone3(consonant: str | None, vowel: str) -> tuple[list[str], bool]:
    """Convert one VOICEVOX mora into its phone3 token sequence.

    Returns `(tokens, approximated)`. A mora is at most two tokens: an
    optional onset followed by the mora tail.
    """
    tokens: list[str] = []
    approximated = False
    if consonant:
        token, approx = to_phone3_consonant(consonant)
        tokens.append(token)
        approximated = approximated or approx
    tokens.append(to_phone3_vowel(vowel))
    return tokens, approximated


def unknown_tokens(tokens: Iterable[str]) -> list[str]:
    """Tokens that fall outside the phone3 vocabulary.

    Used by the alphabet self-check: if this is ever non-empty for real
    VOICEVOX output, the shared-alphabet assumption has broken and the
    comparison needs a real mapping layer rather than a fallback table.
    """
    return [t for t in tokens if t not in PHONE3_VOCAB]


# Vowel families for devoicing scoring. The ASR repo's
# `compute_vowel_confusion` is tokenizer-agnostic and takes exactly this
# shape, so it can be handed straight through.
VOWEL_GROUPS = {"i": ("i", "I"), "u": ("u", "U")}
