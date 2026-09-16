"""Align agent: put the reference's known mora boundaries onto the learner's
timeline.

The existing browser implementation splits the learner's voiced span into
equal-width slots. That is a reasonable guess with no reference to hand, but
it assumes every mora takes the same time, which is exactly wrong for
nakadaka words -- the repo's own research plan predicts that as the failure
case. Having a synthesized reference changes the problem: VOICEVOX reports
precisely where each mora starts and ends in the reference, so the job
becomes transferring those boundaries rather than guessing them.

Three properties this has to hold onto, in order of importance:

1. **Alignment must survive a wrong accent.** If the warping path were
   influenced by pitch, a learner who puts the drop in the wrong place would
   also get their morae mislocated, and the system would then describe the
   wrong mora. MFCCs describe the spectral envelope, so a correct phoneme
   sequence aligns regardless of what the pitch is doing. This is why the
   features are MFCCs and not anything F0-derived.
2. **Tempo differences must not eat the whole warp budget.** A learner
   speaking half as fast as the TTS is normal. Rather than asking DTW to
   discover that, the reference is linearly stretched to the learner's
   speech duration first, so DTW only has to fix what is left. This makes
   the equal-slot assumption the explicit starting prior and keeps the band
   tight enough to stay meaningful.
3. **A bad alignment must announce itself.** When the warp looks degenerate
   the result is downgraded to linear boundaries and every per-mora claim is
   suppressed. Confidently pointing at the wrong mora is worse than saying
   nothing about individual morae.
"""

from __future__ import annotations

import logging

import numpy as np

from .analyze import FRAME_S, Features

log = logging.getLogger(__name__)

# Sakoe-Chiba band as a fraction of sequence length. After linear
# normalisation the residual warp should be small; a quarter of the
# utterance is generous for that and still rules out wild paths.
BAND_RADIUS = 0.25
MIN_BAND_FRAMES = 50

# Mean per-step cosine distance above which the match is not trusted. On
# CMVN'd MFCC+delta a good match sits well under this; a learner saying a
# different word, or a recording that is mostly noise, sits above it.
MAX_MEAN_COST = 0.60

# How far the path may stray from the diagonal, as a fraction of the mean
# mora duration. Beyond this the boundary transfer is not meaningfully
# better than the linear prior it started from.
MAX_DRIFT_MORAS = 0.75


class AlignmentResult:
    """Learner-timeline boundaries for each reference mora."""

    def __init__(
        self,
        boundaries: list[tuple[float, float]],
        *,
        method: str,
        cost: float,
        confident: bool,
    ) -> None:
        self.boundaries = boundaries
        self.method = method
        self.cost = cost
        self.confident = confident


def align(
    learner: Features,
    reference: Features,
    reference_boundaries: list[tuple[float, float]],
) -> AlignmentResult:
    """Map reference mora boundaries onto the learner's recording.

    `reference_boundaries` are (start, end) seconds in the reference audio,
    straight from VOICEVOX's per-mora durations.
    """
    if not reference_boundaries:
        return AlignmentResult([], method="linear", cost=float("inf"), confident=False)

    linear = _linear_boundaries(learner, reference, reference_boundaries)

    try:
        return _dtw_boundaries(learner, reference, reference_boundaries, linear)
    except Exception as exc:  # noqa: BLE001 - degradation is intended
        log.warning("DTW alignment failed (%s); falling back to linear", exc)
        return AlignmentResult(linear, method="linear", cost=float("inf"), confident=False)


def _linear_boundaries(
    learner: Features,
    reference: Features,
    reference_boundaries: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Proportional mapping of reference times into the learner's speech span.

    This is what the browser already does, generalised to use the reference's
    real mora proportions instead of equal slots -- so even the fallback is
    better informed than the current client-side behaviour.
    """
    ref_start = reference_boundaries[0][0]
    ref_end = reference_boundaries[-1][1]
    ref_span = max(ref_end - ref_start, 1e-6)

    lrn_start, lrn_end = learner.start_s, learner.end_s
    lrn_span = max(lrn_end - lrn_start, 1e-6)

    scale = lrn_span / ref_span
    return [
        (lrn_start + (start - ref_start) * scale, lrn_start + (end - ref_start) * scale)
        for start, end in reference_boundaries
    ]


def _frame_slice(features: Features) -> tuple[int, int]:
    """Frame indices bounding the speech portion of a recording."""
    start = int(round(features.start_s / FRAME_S))
    end = int(round(features.end_s / FRAME_S)) + 1
    start = max(0, min(start, features.mfcc.shape[1] - 1))
    end = max(start + 1, min(end, features.mfcc.shape[1]))
    return start, end


def _resample_columns(matrix: np.ndarray, n_out: int) -> np.ndarray:
    """Linearly resample a feature matrix along time to `n_out` columns."""
    n_in = matrix.shape[1]
    if n_in == n_out:
        return matrix
    source = np.linspace(0.0, n_in - 1, num=n_out)
    left = np.floor(source).astype(int)
    right = np.minimum(left + 1, n_in - 1)
    weight = (source - left).astype(matrix.dtype)
    return matrix[:, left] * (1.0 - weight) + matrix[:, right] * weight


def _dtw_boundaries(
    learner: Features,
    reference: Features,
    reference_boundaries: list[tuple[float, float]],
    linear: list[tuple[float, float]],
) -> AlignmentResult:
    import librosa

    ref_from, ref_to = _frame_slice(reference)
    lrn_from, lrn_to = _frame_slice(learner)

    ref_feat = reference.mfcc[:, ref_from:ref_to]
    lrn_feat = learner.mfcc[:, lrn_from:lrn_to]
    n_lrn = lrn_feat.shape[1]

    if n_lrn < 4 or ref_feat.shape[1] < 4:
        return AlignmentResult(linear, method="linear", cost=float("inf"), confident=False)

    # Step 2 of the docstring: absorb the tempo difference linearly so the
    # DTW band only has to cover local variation.
    ref_scaled = _resample_columns(ref_feat, n_lrn)

    band_rad = max(BAND_RADIUS, MIN_BAND_FRAMES / max(n_lrn, 1))
    accumulated, path = librosa.sequence.dtw(
        X=ref_scaled,
        Y=lrn_feat,
        metric="cosine",
        global_constraints=True,
        band_rad=min(band_rad, 1.0),
        # Every step advances both sequences, which bounds the local slope to
        # [1/2, 2] and makes a degenerate run of horizontal or vertical moves
        # impossible by construction.
        step_sizes_sigma=np.array([[1, 1], [1, 2], [2, 1]]),
        weights_add=np.array([0.0, 0.0, 0.0]),
        weights_mul=np.array([1.0, 1.0, 1.0]),
    )

    path = path[::-1]  # librosa returns the path end-first
    mean_cost = float(accumulated[-1, -1]) / max(len(path), 1)

    # Median learner frame per reference frame; median rather than mean so a
    # single wild pairing cannot drag a boundary.
    mapping = np.full(n_lrn, np.nan)
    for ref_idx in range(n_lrn):
        matches = path[path[:, 0] == ref_idx, 1]
        if matches.size:
            mapping[ref_idx] = float(np.median(matches))
    mapping = _fill_gaps(mapping)

    drift = float(np.nanmax(np.abs(mapping - np.arange(n_lrn))))

    ref_start = reference_boundaries[0][0]
    ref_end = reference_boundaries[-1][1]
    ref_span = max(ref_end - ref_start, 1e-6)

    def to_learner_time(t: float) -> float:
        # reference seconds -> scaled reference frame -> learner frame -> seconds
        fraction = (t - ref_start) / ref_span
        scaled_index = float(np.clip(fraction * (n_lrn - 1), 0, n_lrn - 1))
        low = int(np.floor(scaled_index))
        high = min(low + 1, n_lrn - 1)
        weight = scaled_index - low
        learner_frame = mapping[low] * (1 - weight) + mapping[high] * weight
        return (lrn_from + learner_frame) * FRAME_S

    boundaries = [(to_learner_time(s), to_learner_time(e)) for s, e in reference_boundaries]
    boundaries = _enforce_monotonic(boundaries)

    mean_mora_frames = max(n_lrn / max(len(reference_boundaries), 1), 1.0)
    confident = (
        mean_cost <= MAX_MEAN_COST
        and drift <= MAX_DRIFT_MORAS * mean_mora_frames
    )
    if not confident:
        log.info(
            "alignment not trusted (cost %.3f, drift %.1f frames); using linear",
            mean_cost, drift,
        )
        return AlignmentResult(linear, method="linear", cost=mean_cost, confident=False)

    return AlignmentResult(boundaries, method="dtw", cost=mean_cost, confident=True)


def _fill_gaps(mapping: np.ndarray) -> np.ndarray:
    """Interpolate reference frames the path never visited."""
    known = np.flatnonzero(~np.isnan(mapping))
    if known.size == 0:
        return np.arange(mapping.size, dtype=float)
    return np.interp(np.arange(mapping.size), known, mapping[known])


def _enforce_monotonic(boundaries: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Guarantee non-overlapping, forward-ordered mora spans.

    The median-per-frame mapping can produce a boundary a hair behind its
    predecessor; downstream code slices frame ranges with these and would
    silently get an empty mora.
    """
    result: list[tuple[float, float]] = []
    cursor = -np.inf
    for start, end in boundaries:
        start = max(start, cursor)
        end = max(end, start + FRAME_S)
        result.append((start, end))
        cursor = end
    return result
