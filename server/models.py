"""Shared data contracts.

The `Evidence` bundle is the spine of the whole pipeline: every agent either
contributes a slice of it or reads it. It is also the only thing the LLM
judge ever sees -- audio never reaches the model, which keeps the judge
cheap, reproducible, and incapable of hallucinating from a waveform.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Level = Literal["H", "L", "unclear"]
Confidence = Literal["high", "low"]
AccentType = Literal["heiban", "atamadaka", "nakadaka", "odaka", "unknown"]


class ReferenceMora(BaseModel):
    """One mora of the synthesized reference, with known ground truth."""

    kana: str = Field(description="Mora text as VOICEVOX rendered it")
    consonant: str | None = None
    vowel: str
    devoiced: bool = Field(description="True when VOICEVOX upper-cased the vowel")
    level: Level = Field(description="Expected H/L from the Kanjium accent rule")
    rel_semitones: float | None = Field(
        default=None,
        description=(
            "The pitch the engine actually assigned this mora, in semitones "
            "relative to the reference's own median. None where the engine "
            "reported no pitch at all (devoiced or unvoiced)."
        ),
    )
    start_s: float
    # Where the consonant ends and the vowel begins. Devoicing is a property
    # of the vowel, and measuring across the consonant picks up the previous
    # mora's voicing bleeding over the boundary.
    vowel_start_s: float
    end_s: float
    # The mora immediately after the word: what separates heiban from odaka,
    # and where an otherwise-unmeasurable accent lands.
    is_particle: bool = False
    # False for the rest of the carrier frame, which is spoken so the prosody
    # is natural but is not part of the exercise and is never judged.
    is_scored: bool = True


class Reference(BaseModel):
    """The TTS reference for one word: ground truth plus timing."""

    reading: str
    # The full sentence spoken, e.g. さくらです. The learner is prompted with
    # this, not with the bare word.
    carrier_text: str
    accent_num: int
    accent_type: AccentType
    style_id: int
    scored_moras: int = Field(
        description="How many leading morae are judged: the word plus one"
    )
    moras: list[ReferenceMora]
    duration_s: float
    # The speedScale this audio was rendered at. All timings above already
    # include it, so consumers never need to rescale.
    speed: float = 1.0
    # True when any mora needed an approximate phone3 spelling (loanword
    # onsets); surfaced so the ASR comparison can discount those morae.
    approximated: bool = False


class LearnerMora(BaseModel):
    """Per-mora measurements of the learner's attempt."""

    index: int
    kana: str
    # Pitch relative to the speaker's own median, in semitones. Absolute Hz
    # is meaningless across speakers; semitones-from-own-median is not.
    rel_semitones: float | None
    # Change from the previous mora. Japanese accent is a *drop*, so this is
    # the quantity that actually carries the accent, not the level itself.
    delta_semitones: float | None
    level: Level
    deviation_semitones: float | None = Field(
        default=None,
        description=(
            "How far this mora sits from the reference's pitch at the same "
            "mora, in semitones. Positive means the learner was higher. "
            "Reported because it is the intuitive quantity, but NOT what the "
            "verdict uses -- each contour is normalised to its own median, "
            "which partly cancels the difference between two different accent "
            "patterns."
        ),
    )
    step_deviation_semitones: float | None = Field(
        default=None,
        description=(
            "How far the step INTO this mora differs from the reference's "
            "step at the same place. This is what the verdict is built on: "
            "differences between consecutive morae are immune to any constant "
            "offset, so the two contours' normalisation cannot wash them out. "
            "Pitch accent is a pattern of steps, so this is also the quantity "
            "that actually describes it. When the reference voices of the "
            "learner's gender were all measured, this is the distance from "
            "the RANGE of steps they produce (0 inside it), not from one voice."
        ),
    )
    reference_step_range_semitones: list[float] | None = Field(
        default=None,
        description=(
            "[lowest, highest] step into this mora across the reference "
            "voices of the learner's gender; None when judged against one voice"
        ),
    )
    duration_ratio: float | None
    voiced_ratio: float
    devoiced: bool | None = Field(
        default=None, description="Only set when the reference expects devoicing here"
    )


class Alignment(BaseModel):
    confidence: Confidence
    cost: float = Field(description="Mean per-step DTW path cost")
    method: Literal["dtw", "linear"] = Field(
        description="`linear` means DTW was rejected and per-mora claims are suppressed"
    )


class AsrResult(BaseModel):
    """What the learner actually said. Absent entirely when ASR is disabled."""

    phones: list[str] = Field(description="Recognised phone3 tokens, devoicing in case")
    kana: str = Field(description="The same thing rendered as kana, for display")
    expected_phones: list[str] = Field(
        default_factory=list, description="What the reference says at the same place"
    )
    matches_expected: bool = Field(
        description="Whether the same sounds were produced, ignoring devoicing"
    )
    devoiced_by_mora: list[bool | None] = Field(
        default_factory=list,
        description=(
            "Per scored mora: did the learner devoice it? Taken from the model "
            "rather than from acoustics when available, since the model was "
            "trained for exactly this and the acoustic test is a proxy. None "
            "where the aligner could not pair that mora with anything."
        ),
    )


class KaraokeTiming(BaseModel):
    """How the learner's timing compared with the pitch-accent time bar.

    The browser records a fixed window and cues the reference speech to start
    `lead_in_s` into it; this says whether the learner actually spoke there.
    """

    lead_in_s: float = Field(description="Where in the recording the reference speech was cued")
    tolerance_s: float = Field(
        description="Allowed slack either side, already scaled for speed by the client"
    )
    expected_onset_s: float = Field(description="Equal to lead_in_s")
    expected_end_s: float = Field(description="lead_in_s plus the reference speech span")
    onset_offset_s: float = Field(
        description="Learner speech start minus expected_onset_s (negative = early)"
    )
    end_offset_s: float = Field(description="Learner speech end minus expected_end_s")
    tempo_ratio: float | None = Field(
        description="Learner speech span over reference speech span; None if undefined"
    )
    ran_past_end: bool = Field(
        description="Speech was still going when the recording window closed"
    )
    issue: Literal["none", "early", "late", "too_slow", "too_fast", "cut_off"]


class Evidence(BaseModel):
    """Everything the judge is allowed to reason from."""

    word: str
    reading: str
    carrier_text: str
    target_accent_type: AccentType
    target_nucleus: int = Field(description="1-based mora after which pitch should drop; 0 = never")
    detected_accent_type: AccentType
    detected_nucleus: int
    reference_nucleus: int = Field(
        default=0,
        description=(
            "Where the fall lands in the reference's own audio, measured by "
            "the same rule as the learner's. This is what the learner is "
            "imitating, and what the verdict compares against -- the engine's "
            "neural prosody does not place the fall exactly where the abstract "
            "accent rule would."
        ),
    )
    accent_measurable: bool = Field(
        default=True,
        description=(
            "False when the accent cannot be recovered from F0 at all, because "
            "every mora that would have to carry the drop is devoiced. Not a "
            "failure of the recording: the information is absent from the "
            "speech signal, and no verdict about the accent is honest."
        ),
    )
    moras: list[LearnerMora]
    reference: list[ReferenceMora]
    alignment: Alignment
    matched: int
    total: int
    unclear: int
    max_deviation_semitones: float | None = Field(
        default=None,
        description="Largest per-mora distance from the reference contour",
    )
    worst_mora_index: int | None = Field(
        default=None,
        description="Which mora that was, or None when every mora is within tolerance",
    )
    asr: AsrResult | None = None
    # Only present for pitch-accent attempts; everything else behaves as before.
    karaoke: KaraokeTiming | None = None
    reference_voices: list[int] = Field(
        default_factory=list,
        description=(
            "Style ids whose pitch steps the learner was judged against, the "
            "voice they heard first. One entry means a single-voice comparison."
        ),
    )


class MoraNote(BaseModel):
    index: int = Field(description="0-based mora index into `moras`")
    issue: str
    advice: str


class Verdict(BaseModel):
    """The judge's output. Identical shape whether written by the LLM or the
    deterministic templates, so the client cannot tell which produced it and
    neither path can drift from the other."""

    verdict: Literal["correct", "close", "wrong"]
    primary_error: Literal[
        "none",
        "accent_place",
        "no_drop",
        "extra_drop",
        "devoicing",
        "timing",
        "unclear_recording",
        # The accent could not be measured because the morae that would carry
        # the drop are devoiced. Distinct from an error by the learner.
        "not_measurable",
        # The recogniser heard different sounds from the ones expected. Ranked
        # above any pitch finding: correcting someone's accent on a word they
        # did not say is not useful.
        "mispronunciation",
        # The alignment was rejected, so the per-mora numbers describe morae
        # that may not be where they were measured. No claim about the
        # pronunciation is supportable, including a positive one.
        "alignment_uncertain",
    ]
    mora_notes: list[MoraNote] = Field(default_factory=list)
    summary_ja: str
    summary_en: str
    source: Literal["llm", "template"] = "template"


class AttemptResponse(BaseModel):
    evidence: Evidence
    verdict: Verdict
