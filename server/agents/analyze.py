"""Analyze agent: decode audio and extract the features everything else uses.

Two consumers with different needs, both served from one decode:

- The alignment stage wants MFCCs, because they describe the spectral
  envelope and are largely indifferent to pitch. That indifference is the
  point: a learner with the *wrong* accent still produces the right
  phonemes, so alignment must not depend on the very thing being judged.
- The scoring stage wants F0, energy and spectral flatness, which is where
  the pitch accent and the devoicing actually live.

F0 comes from Praat via parselmouth. That is a deliberate choice rather than
convenience: the repo's own evaluation plan
(docs/2026-09-05-pitch-accent-evaluation-research-plan.md) names Praat as the
reference extractor to benchmark against, so using it here means the shipped
server and the future evaluation cannot disagree about what the F0 was.
"""

from __future__ import annotations

import io
import logging
import shutil
import subprocess
from dataclasses import dataclass

import numpy as np

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
FRAME_LENGTH = 400   # 25 ms at 16 kHz
HOP_LENGTH = 160     # 10 ms at 16 kHz
FRAME_S = HOP_LENGTH / SAMPLE_RATE  # seconds per analysis frame
N_MELS = 40
N_MFCC = 13          # C0 is dropped below, leaving C1..C12

# Human speech F0 bounds, wide enough to cover a low male voice and a high
# female one without admitting octave errors from noise.
F0_FLOOR_HZ = 60.0
F0_CEILING_HZ = 500.0


class AudioDecodeError(ValueError):
    """The upload could not be decoded as audio."""


@dataclass
class Features:
    """Everything measured from one recording, on a common 10 ms grid."""

    samples: np.ndarray        # mono float32 at SAMPLE_RATE
    mfcc: np.ndarray           # (n_features, n_frames), CMVN-normalised
    f0: np.ndarray             # (n_frames,) Hz, NaN where unvoiced
    rms: np.ndarray            # (n_frames,)
    periodicity: np.ndarray    # (n_frames,) peak normalised autocorrelation, 0..1
    frame_times: np.ndarray    # (n_frames,) seconds
    start_s: float             # first frame of speech after trimming
    end_s: float               # last frame of speech after trimming

    @property
    def duration_s(self) -> float:
        return len(self.samples) / SAMPLE_RATE

    @property
    def speech_duration_s(self) -> float:
        return max(0.0, self.end_s - self.start_s)


# Learner pitch smoothing (agents/score.py). A Gaussian removes the
# frame-to-frame jitter one voice has and another does not, before it reaches
# the per-mora pitch. Short interior dropouts (under 80 ms) are bridged so a
# tracker blip mid-vowel does not split a contour; longer gaps are real
# silence or devoicing and stay unvoiced.
#
# 20 ms, measured through the shipped same-gender range on 30 held-out verbs
# at 2.0 st (correct flagged / wrong caught): women 13%/49% -> 12%/49%, men
# 21%/66% -> 20%/65%. 40 ms was worse for men (29%/68%): wide enough to
# blur a real accentual drop across the mora boundary, shrinking a 4 st fall
# to about 3.4 st on a 140 ms mora.
SMOOTH_SIGMA_S = 0.02
SMOOTH_BRIDGE_S = 0.08


def smooth_f0(
    f0: np.ndarray, sigma_s: float = SMOOTH_SIGMA_S, bridge_s: float = SMOOTH_BRIDGE_S,
) -> np.ndarray:
    """Gaussian-smoothed F0 in Hz, smoothed in semitones, NaN kept where unvoiced.

    Smoothing happens on a log scale because pitch is perceived that way: a
    straight average in Hz would pull a fall towards its higher end. Only
    voiced frames (plus bridged short gaps) contribute, normalised by the
    kernel weight actually present, so the contour is not dragged towards
    zero at the edges of a voiced stretch.
    """
    f0 = np.asarray(f0, dtype=float)
    voiced = ~np.isnan(f0)
    if voiced.sum() < 3 or sigma_s <= 0:
        return f0.copy()

    index = np.arange(f0.size)
    semitones = np.full(f0.size, np.nan)
    semitones[voiced] = 12.0 * np.log2(f0[voiced])
    filled = np.interp(index, index[voiced], semitones[voiced])

    keep = voiced.copy()
    max_gap = bridge_s / FRAME_S
    gap_start: int | None = None
    for i in range(f0.size):
        if not voiced[i] and gap_start is None:
            gap_start = i
        elif voiced[i] and gap_start is not None:
            # Interior gaps only: a gap touching the start has no voiced
            # frame before it to bridge from.
            if gap_start > 0 and (i - gap_start) < max_gap:
                keep[gap_start:i] = True
            gap_start = None

    sigma = sigma_s / FRAME_S
    radius = int(3 * sigma) + 1
    kernel = np.exp(-0.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
    weight = np.convolve(keep.astype(float), kernel, mode="same")
    total = np.convolve(np.where(keep, filled, 0.0), kernel, mode="same")
    out = np.full(f0.size, np.nan)
    ok = keep & (weight > 1e-9)
    out[ok] = 2.0 ** (total[ok] / weight[ok] / 12.0)
    return out


def decode_audio(data: bytes) -> np.ndarray:
    """Decode arbitrary uploaded audio to mono float32 at 16 kHz.

    libsndfile handles wav/flac/ogg, but browsers record WebM/Opus (Chrome)
    which it cannot open at all, and learners uploading their own files bring
    mp3/m4a. ffmpeg is therefore the fallback rather than an optional extra --
    without it the "upload a file" path only works for a minority of inputs.
    """
    try:
        import soundfile as sf

        samples, sample_rate = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
        samples = samples.mean(axis=1)
        return _resample(samples, sample_rate)
    except Exception as exc:  # noqa: BLE001 - fall through to ffmpeg
        log.debug("soundfile could not decode (%s); trying ffmpeg", exc)

    return _decode_with_ffmpeg(data)


def _decode_with_ffmpeg(data: bytes) -> np.ndarray:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise AudioDecodeError(
            "unsupported audio format and ffmpeg is not installed"
        )
    try:
        result = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error",
                "-i", "pipe:0",
                "-f", "f32le", "-ac", "1", "-ar", str(SAMPLE_RATE),
                "pipe:1",
            ],
            input=data, capture_output=True, timeout=60, check=True,
        )
    except subprocess.CalledProcessError as exc:
        raise AudioDecodeError(
            f"could not decode audio: {exc.stderr.decode('utf-8', 'replace')[:200]}"
        ) from exc
    except subprocess.SubprocessError as exc:
        raise AudioDecodeError(f"audio decoding failed: {exc}") from exc

    samples = np.frombuffer(result.stdout, dtype=np.float32)
    if samples.size == 0:
        raise AudioDecodeError("decoded audio was empty")
    return samples.copy()


def _resample(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    if sample_rate == SAMPLE_RATE:
        return samples.astype(np.float32, copy=False)
    import librosa

    return librosa.resample(
        samples.astype(np.float32), orig_sr=sample_rate, target_sr=SAMPLE_RATE
    )


def check_duration(samples: np.ndarray, max_seconds: float) -> None:
    """Reject audio that is too long, before anything expensive touches it.

    The byte limit on the upload does not bound this: a heavily compressed or
    low-bitrate file stays well under it and still decodes to an arbitrarily
    long waveform. F0 extraction, MFCCs, DTW and ASR all scale with that
    length, so the check belongs immediately after decode rather than after
    the pipeline has already run.
    """
    seconds = samples.size / SAMPLE_RATE
    if seconds > max_seconds:
        raise AudioDecodeError(
            f"audio is {seconds:.0f}s; the limit is {max_seconds:.0f}s"
        )


def extract(samples: np.ndarray, *, trim: bool = True) -> Features:
    """Compute the full feature set for one recording."""
    import librosa

    if samples.ndim > 1:
        samples = samples.mean(axis=0)
    samples = np.ascontiguousarray(samples, dtype=np.float32)

    if samples.size < FRAME_LENGTH:
        raise AudioDecodeError("recording is too short to analyse")

    peak = float(np.max(np.abs(samples))) if samples.size else 0.0
    if peak > 0:
        # Normalise level so thresholds below are comparable across mics.
        samples = samples / peak

    rms = librosa.feature.rms(
        y=samples, frame_length=FRAME_LENGTH, hop_length=HOP_LENGTH, center=True
    )[0]
    periodicity = _periodicity(samples)

    mel = librosa.feature.melspectrogram(
        y=samples, sr=SAMPLE_RATE, n_fft=FRAME_LENGTH,
        hop_length=HOP_LENGTH, n_mels=N_MELS, center=True,
    )
    mfcc = librosa.feature.mfcc(S=librosa.power_to_db(mel), n_mfcc=N_MFCC)
    # Drop C0: it is overall loudness, which varies with mic gain and
    # distance and carries no phonetic information worth aligning on.
    mfcc = mfcc[1:]
    mfcc = np.vstack([mfcc, librosa.feature.delta(mfcc)])
    mfcc = _cmvn(mfcc)

    n_frames = min(mfcc.shape[1], rms.shape[0], periodicity.shape[0])
    mfcc, rms, periodicity = mfcc[:, :n_frames], rms[:n_frames], periodicity[:n_frames]
    frame_times = np.arange(n_frames) * FRAME_S

    f0 = _extract_f0(samples, n_frames)
    start_s, end_s = _speech_bounds(rms, frame_times) if trim else (
        float(frame_times[0]), float(frame_times[-1])
    )

    return Features(
        samples=samples, mfcc=mfcc, f0=f0, rms=rms, periodicity=periodicity,
        frame_times=frame_times, start_s=start_s, end_s=end_s,
    )


def _periodicity(samples: np.ndarray) -> np.ndarray:
    """Peak normalised autocorrelation per frame, in the plausible F0 range.

    This is the devoicing discriminator, and it is deliberately independent of
    the F0 tracker: the false positive worth guarding against is a tracker
    dropout on a genuinely voiced mora, which a measure derived from that same
    tracker could never catch.

    Spectral flatness was the obvious candidate and was measured first; it
    does not work. Formant structure keeps the spectrum peaky whether the
    excitation is a glottal pulse train or noise, so voiced and whispered
    vowels both come out flat-ish and indistinguishable. Periodicity separates
    them cleanly because it asks the right question -- is there a repeating
    waveform -- rather than asking about spectral shape.
    """
    import librosa

    padded = np.pad(samples, (FRAME_LENGTH // 2, FRAME_LENGTH // 2))
    frames = librosa.util.frame(
        padded, frame_length=FRAME_LENGTH, hop_length=HOP_LENGTH
    ).astype(np.float64)
    frames = frames - frames.mean(axis=0, keepdims=True)

    size = 1 << int(np.ceil(np.log2(2 * FRAME_LENGTH)))
    spectrum = np.fft.rfft(frames, n=size, axis=0)
    autocorr = np.fft.irfft(spectrum * np.conj(spectrum), n=size, axis=0)[:FRAME_LENGTH]

    energy = autocorr[0:1].copy()
    energy[energy <= 0] = 1e-12
    autocorr = autocorr / energy

    lag_min = int(SAMPLE_RATE / F0_CEILING_HZ)
    lag_max = min(int(SAMPLE_RATE / F0_FLOOR_HZ), FRAME_LENGTH - 1)
    if lag_max <= lag_min:
        return np.zeros(frames.shape[1])
    return np.clip(autocorr[lag_min:lag_max].max(axis=0), 0.0, 1.0)


def _cmvn(features: np.ndarray) -> np.ndarray:
    """Per-utterance mean/variance normalisation.

    Removes the constant offset a particular microphone and room impose, so
    DTW compares what was said rather than what recorded it.
    """
    mean = features.mean(axis=1, keepdims=True)
    std = features.std(axis=1, keepdims=True)
    std[std < 1e-8] = 1.0
    return (features - mean) / std


def _extract_f0(samples: np.ndarray, n_frames: int) -> np.ndarray:
    """F0 per frame in Hz, NaN where unvoiced. Praat first, pyin as fallback."""
    step = HOP_LENGTH / SAMPLE_RATE
    try:
        import parselmouth

        sound = parselmouth.Sound(samples.astype(np.float64), sampling_frequency=SAMPLE_RATE)
        pitch = sound.to_pitch(
            time_step=step, pitch_floor=F0_FLOOR_HZ, pitch_ceiling=F0_CEILING_HZ
        )
        values = np.asarray(pitch.selected_array["frequency"], dtype=np.float64)
        values[values == 0.0] = np.nan
        return _fit_length(values, n_frames)
    except Exception as exc:  # noqa: BLE001 - fallback below
        log.debug("parselmouth unavailable or failed (%s); using pyin", exc)

    import librosa

    f0, _, _ = librosa.pyin(
        samples, fmin=F0_FLOOR_HZ, fmax=F0_CEILING_HZ, sr=SAMPLE_RATE,
        frame_length=FRAME_LENGTH * 2, hop_length=HOP_LENGTH,
    )
    return _fit_length(np.asarray(f0, dtype=np.float64), n_frames)


def _fit_length(values: np.ndarray, n_frames: int) -> np.ndarray:
    """Pad or truncate a per-frame series onto the common frame grid.

    Praat and librosa disagree by a frame or two about centring; the
    difference is 10 ms and not worth resampling for, but the arrays must be
    the same length for indexing to be safe.
    """
    if values.size == n_frames:
        return values
    if values.size > n_frames:
        return values[:n_frames]
    padded = np.full(n_frames, np.nan)
    padded[: values.size] = values
    return padded


# How far below the loudest frame still counts as speech. Expressed in dB
# because that is the scale speech energy actually varies on, and set this
# low deliberately: a devoiced mora is genuinely 30 dB quieter than a voiced
# one. An earlier linear 8% threshold (about -22 dB) cut the devoiced す off
# the end of です entirely, which collapsed both mora windows into で and
# then reported that the speaker had failed to devoice it -- while also
# losing the accent's falling target. Japanese devoices high vowels
# constantly (です, ます, every -し and -く ending), so this is a large class
# of words rather than an edge case.
SPEECH_FLOOR_DB = 40.0


def _speech_bounds(rms: np.ndarray, frame_times: np.ndarray) -> tuple[float, float]:
    """First and last frame carrying speech, relative to the loudest frame.

    Relative rather than absolute, because recording level varies by orders
    of magnitude between a laptop mic and a headset.
    """
    if rms.size == 0:
        return 0.0, 0.0
    peak = float(rms.max())
    if peak <= 0:
        return float(frame_times[0]), float(frame_times[-1])

    threshold = max(peak * (10.0 ** (-SPEECH_FLOOR_DB / 20.0)), 1e-6)
    speech = np.flatnonzero(rms >= threshold)
    if speech.size == 0:
        return float(frame_times[0]), float(frame_times[-1])
    return float(frame_times[speech[0]]), float(frame_times[speech[-1]])
