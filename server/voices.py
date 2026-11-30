"""Voice listing: flatten VOICEVOX's speaker/style tree and label gender.

Nemo's voices are deliberately character-free -- they are literally named
女性1-6 and 男性1-3 -- which is convenient twice over. It keeps the UI from
having to present anime characters to someone practising vocabulary, and it
makes the gender label trivially derivable rather than a lookup table that
would rot whenever the voice library changes.

Gender matters here for a technical reason, not a cosmetic one: the
alignment stage compares the learner's spectrum against the reference's, and
a large F0 gap between them leaks into the low MFCCs and degrades the warp.
Letting a learner pick a reference voice near their own range is the cheapest
available fix.
"""

from __future__ import annotations

from typing import Any, Literal

Gender = Literal["female", "male", "unknown"]


def _gender_of(name: str) -> Gender:
    """Derive gender from a Nemo speaker name.

    Matches on the leading character only. The engine actually names these
    女声1-6 and 男声1-3, with 声 ("voice") -- not 女性/男性 with 性
    ("gender"), which is what the surrounding documentation says and what an
    earlier version of this matched on, silently labelling every voice
    "unknown" and disabling the picker. Keying on 女 / 男 alone is correct
    for both spellings.
    """
    if not name:
        return "unknown"
    if name[0] == "女":
        return "female"
    if name[0] == "男":
        return "male"
    return "unknown"


_TALK_TYPES = (None, "talk", "streaming_talk")


def describe_voices(speakers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flatten /speakers into one entry per usable style."""
    voices: list[dict[str, Any]] = []
    for speaker in speakers or []:
        name = str(speaker.get("name", ""))
        gender = _gender_of(name)
        for style in speaker.get("styles", []) or []:
            # Nemo ships singing styles alongside speaking ones in some
            # versions; only the talk styles make sense as a pronunciation
            # reference. Engine 0.26 labels its talk styles "streaming_talk";
            # matching "talk" alone listed no voices at all, which hid the
            # coach without an error.
            style_type = style.get("type", "talk")
            if style_type not in _TALK_TYPES:
                continue
            voices.append({
                "styleId": style.get("id"),
                "name": name,
                "style": style.get("name"),
                "gender": gender,
            })
    voices.sort(key=lambda v: (v["gender"] != "female", str(v["name"]), v["styleId"] or 0))
    return voices


def default_style_id(voices: list[dict[str, Any]], gender: Gender) -> int | None:
    """First style matching a requested gender, else the first available."""
    for voice in voices:
        if voice["gender"] == gender:
            return voice["styleId"]
    return voices[0]["styleId"] if voices else None


def same_gender_style_ids(voices: list[dict[str, Any]], style_id: int) -> list[int]:
    """Every talk style of the same gender as `style_id`, `style_id` first.

    These are the voices whose pitch steps together define the accepted
    range for a pitch step (agents/score.py). The learner picks the
    reference voice nearest their own range, so its gender stands in for
    theirs: a man is judged against how all the male voices say the word,
    a woman against all the female ones. The learner is a person, not one
    of these voices, so none is left out -- the leave-one-voice-out split in
    the design doc existed only to keep the measurement honest.

    An unknown gender, or a style that is not listed, gives just the style
    itself, which reduces the range to the single-voice comparison.
    """
    gender = next((v["gender"] for v in voices if v["styleId"] == style_id), "unknown")
    if gender == "unknown":
        return [style_id]
    others = [v["styleId"] for v in voices if v["gender"] == gender and v["styleId"] != style_id]
    return [style_id] + others
