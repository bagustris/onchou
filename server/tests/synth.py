"""Synthetic speech for tests, so the DSP can be verified without a TTS engine.

Each mora is a harmonic source at a chosen F0 passed through two resonators,
which gives every vowel a distinct spectral envelope (so MFCCs can tell them
apart) while letting F0 be set independently (so pitch accent can be varied
without touching the phonemes).

That independence is exactly the property the alignment stage claims to rely
on, which makes this the right tool to test it: we can synthesize the same
word with a deliberately wrong accent and check the boundaries still land.
"""

from __future__ import annotations

import numpy as np
from scipy import signal

SR = 16000

# First two formants, in Hz. Ordinary textbook values -- they only need to be
# far enough apart that MFCCs distinguish them.
FORMANTS = {
    "a": (800.0, 1200.0),
    "i": (300.0, 2300.0),
    "u": (350.0, 1100.0),
    "e": (500.0, 1900.0),
    "o": (500.0, 900.0),
}


def _resonator(freq: float, bandwidth: float = 90.0) -> tuple[np.ndarray, np.ndarray]:
    r = np.exp(-np.pi * bandwidth / SR)
    theta = 2 * np.pi * freq / SR
    a = np.array([1.0, -2 * r * np.cos(theta), r * r])
    b = np.array([1.0 - r])
    return b, a


def voiced_mora(vowel: str, f0_hz: float, duration_s: float) -> np.ndarray:
    """A harmonic vowel at a given pitch."""
    n = int(duration_s * SR)
    t = np.arange(n) / SR

    # Band-limited pulse train: harmonics at 1/k amplitude up to Nyquist.
    source = np.zeros(n)
    for k in range(1, int((SR / 2) / f0_hz)):
        source += np.sin(2 * np.pi * k * f0_hz * t) / k

    out = source
    for formant in FORMANTS[vowel]:
        b, a = _resonator(formant)
        out = signal.lfilter(b, a, out)

    # Taper the edges so mora joins do not produce clicks that the F0 tracker
    # would read as spurious onsets.
    ramp = min(int(0.005 * SR), n // 4)
    if ramp > 0:
        window = np.ones(n)
        window[:ramp] = np.linspace(0, 1, ramp)
        window[-ramp:] = np.linspace(1, 0, ramp)
        out = out * window

    peak = np.max(np.abs(out))
    return (out / peak * 0.8) if peak > 0 else out


def devoiced_mora(vowel: str, duration_s: float) -> np.ndarray:
    """A whispered mora: the same resonances driven by noise, so there is no F0."""
    n = int(duration_s * SR)
    source = np.random.default_rng(0).normal(0.0, 1.0, n)
    out = source
    for formant in FORMANTS[vowel]:
        b, a = _resonator(formant, bandwidth=200.0)
        out = signal.lfilter(b, a, out)
    peak = np.max(np.abs(out))
    return (out / peak * 0.25) if peak > 0 else out


def word(
    moras: list[tuple[str, str]],
    *,
    base_f0: float = 180.0,
    mora_duration_s: float = 0.14,
    rate: float = 1.0,
    devoiced_indices: tuple[int, ...] = (),
    silence_s: float = 0.1,
) -> tuple[np.ndarray, list[tuple[float, float]]]:
    """Synthesize a word and return it with its true mora boundaries.

    `moras` is a list of (vowel, level) where level is 'H' or 'L'. The two
    levels are four semitones apart, comfortably above the 3-semitone
    threshold the nucleus detector uses.
    """
    pieces: list[np.ndarray] = [np.zeros(int(silence_s * SR))]
    bounds: list[tuple[float, float]] = []
    cursor = silence_s
    duration = mora_duration_s * rate

    for index, (vowel, level) in enumerate(moras):
        if index in devoiced_indices:
            piece = devoiced_mora(vowel, duration)
        else:
            f0 = base_f0 * (2 ** (4 / 12)) if level == "H" else base_f0
            piece = voiced_mora(vowel, f0, duration)
        pieces.append(piece)
        bounds.append((cursor, cursor + duration))
        cursor += duration

    pieces.append(np.zeros(int(silence_s * SR)))
    return np.concatenate(pieces).astype(np.float32), bounds


def levels_for(accent_num: int, n_moras: int) -> list[str]:
    """H/L per mora for a Kanjium accent number (no trailing pseudo-mora)."""
    levels = []
    for i in range(n_moras):
        if accent_num == 0:
            levels.append("L" if i == 0 else "H")
        elif accent_num == 1:
            levels.append("H" if i == 0 else "L")
        else:
            levels.append("L" if i == 0 else ("H" if i < accent_num else "L"))
    return levels
