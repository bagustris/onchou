"""ASR agent: what the learner actually said, with devoicing marked.

Pitch analysis can tell a learner their accent is wrong. It cannot tell them
they said the wrong word, or that they voiced a vowel that should have been
whispered -- both of which a listener would notice immediately. This fills
that gap using `Rudy-Ong/ASR_JA_Vowel_Devoicing`, a Conformer trained to emit
devoicing directly: upper-case `I`/`U` for devoiced high vowels, lower case
for voiced.

The reason this is cheap rather than a second system is that the two
alphabets already agree. VOICEVOX returns phonemes in the OpenJTalk
inventory and marks a devoiced vowel by upper-casing it; the model's phone3
vocabulary is the same inventory with the same convention. Reference and
hypothesis compare directly, with no kana round-trip in between, and the
upstream repo's own Needleman-Wunsch aligner can be reused unchanged.

Known limitation, stated wherever this surfaces: the model is trained on JSUT
basic5000, which is read speech from a single speaker. Expect it to degrade
on other voices, and treat a disagreement as weaker evidence than the pitch
measurement.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

import numpy as np

from .. import phonemes
from ..config import Config
from ..models import AsrResult

log = logging.getLogger(__name__)

_VENDOR = Path(__file__).resolve().parents[1] / "vendor" / "asr"

# Tokenizer control symbols, never part of a transcript. `pau` is a real
# token (an ideographic comma) but carries no pronunciation, and the upstream
# repo excludes it from scoring, so it is dropped here too.
_SPECIAL = {"<pad>", "<sos>", "<eos>", "<unk>", "<sp>", "pau"}


def _ensure_vendor_path() -> None:
    """Put the vendored tree on sys.path.

    Its modules import each other as `scripts.*`, mirroring the upstream
    layout. Kept separate from model loading because the alignment helpers
    below are pure and useful without torch -- tying the path setup to
    `_load` made them silently return "unknown" for every mora whenever the
    model had not been loaded yet.
    """
    if str(_VENDOR) not in sys.path:
        sys.path.insert(0, str(_VENDOR))


class AsrAgent:
    """Lazy-loaded phone recogniser. Absent or disabled means no `asr` block."""

    def __init__(self, config: Config) -> None:
        self._config = config
        self._model = None
        self._tokenizer = None
        self._module = None
        self._unavailable = False
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        checkpoint = self._config.asr_checkpoint
        return (
            self._config.asr_enabled
            and checkpoint is not None
            and checkpoint.exists()
            and not self._unavailable
        )

    @property
    def loaded(self) -> bool:
        return self._model is not None

    async def _ensure_loaded(self):
        """Load on first use. Costs a few seconds and ~100 MB of weights."""
        if self._model is not None or self._unavailable:
            return self._model
        async with self._lock:
            if self._model is not None or self._unavailable:
                return self._model
            try:
                await asyncio.to_thread(self._load)
                log.info("ASR model loaded from %s", self._config.asr_checkpoint)
            except Exception as exc:  # noqa: BLE001 - degradation is intended
                log.warning("ASR unavailable (%s); continuing without it", exc)
                self._unavailable = True
        return self._model

    def _load(self) -> None:
        _ensure_vendor_path()
        import inference_r3 as module

        vocab = _VENDOR / "tokenizer_romaji_rev_vocab.json"
        tokenizer = module.JapaneseRomajiRevTokenizer3.from_vocab(vocab)
        self._model = module.load_model(self._config.asr_checkpoint, tokenizer)
        self._tokenizer = tokenizer
        self._module = module

    async def transcribe(self, samples: np.ndarray, reference_moras) -> AsrResult | None:
        """Recognise `samples` and compare against the reference's phonemes.

        `samples` is mono float32 at 16 kHz -- the same decode the alignment
        stage already produced, so the audio is read once and used twice.
        """
        if not self.enabled:
            return None
        if await self._ensure_loaded() is None:
            return None
        try:
            return await asyncio.to_thread(self._run, samples, reference_moras)
        except Exception as exc:  # noqa: BLE001
            log.warning("ASR failed (%s); continuing without it", exc)
            return None

    def _run(self, samples: np.ndarray, reference_moras) -> AsrResult:
        module = self._module
        tokenizer = self._tokenizer

        mel = self._mel(samples)
        ids = module.greedy_decode(self._model, mel, tokenizer)

        # Decoded straight from the vocabulary rather than through the
        # module's `format_transcript`, which produces a *display* string --
        # middle-dot separated with devoiced vowels in brackets, e.g.
        # "sh·[I]·t e". That is for humans reading CLI output; feeding it
        # onward as if it were a token list yields confident nonsense.
        tokens = [
            tokenizer.vocab[i] for i in ids
            if 0 <= i < len(tokenizer.vocab) and tokenizer.vocab[i] not in _SPECIAL
        ]

        from scripts.kana import phone3_tokens_to_kana

        try:
            kana = phone3_tokens_to_kana(tokens)
        except Exception:  # noqa: BLE001 - display only, never fatal
            kana = "".join(tokens)

        expected, vowel_at = expected_phones(reference_moras)
        return AsrResult(
            phones=tokens,
            kana=kana,
            expected_phones=expected,
            matches_expected=_phones_match(tokens, expected),
            devoiced_by_mora=_devoicing_by_mora(tokens, expected, vowel_at),
        )

    def _mel(self, samples: np.ndarray):
        """Log-mel exactly as the model was trained, from samples in memory.

        Deliberately reuses the vendored transforms rather than rebuilding
        them: the mel parameters are part of the checkpoint's contract (16 kHz,
        80 bins, n_fft 1024, hop 256), and a transform that differs even
        slightly from training produces confident nonsense rather than an
        error.
        """
        import torch

        module = self._module
        waveform = torch.from_numpy(np.ascontiguousarray(samples, dtype=np.float32))
        if waveform.ndim == 1:
            waveform = waveform.unsqueeze(0)

        mel = module._db_transform(module._mel_transform(waveform)).squeeze(0).T
        if mel.shape[0] > module.MAX_FRAMES:
            mel = mel[: module.MAX_FRAMES]
        if getattr(self._model, "cmvn", False):
            mel = module.apply_cmvn(mel)
        if mel.shape[0] < module.MAX_FRAMES:
            pad = torch.zeros(module.MAX_FRAMES - mel.shape[0], module.N_MELS)
            mel = torch.cat([mel, pad])
        return mel


def expected_phones(reference_moras) -> tuple[list[str], list[int]]:
    """The reference's phone sequence, plus where each mora's vowel sits in it.

    The vowel is always the last token of a mora, which is what makes the
    positions recoverable at all -- devoicing is a property of the vowel, so
    that is the token the alignment has to land on.
    """
    tokens: list[str] = []
    vowel_at: list[int] = []
    for mora in reference_moras:
        mora_tokens, _ = phonemes.mora_to_phone3(mora.consonant, mora.vowel)
        tokens.extend(mora_tokens)
        vowel_at.append(len(tokens) - 1)
    return tokens, vowel_at


def _devoicing_by_mora(
    recognised: list[str], expected: list[str], vowel_at: list[int]
) -> list[bool | None]:
    """Did the learner devoice each mora, according to the model?

    Uses the upstream repo's own Needleman-Wunsch aligner, which is exactly
    what it was written for. It returns token *values* rather than positions,
    so reference indices are recovered by walking the columns: every column
    carrying a reference token consumes the next one.

    A mora paired with a gap -- the model heard nothing there, or inserted
    something extra -- yields None rather than a guess. Silence about a mora
    is better than a confident claim the alignment does not support.
    """
    _ensure_vendor_path()
    try:
        from scripts.devoicing_eval import GAP, nw_align
    except Exception as exc:  # noqa: BLE001
        log.warning("devoicing aligner unavailable (%s)", exc)
        return [None] * len(vowel_at)

    columns = nw_align(recognised, expected)
    heard_at: dict[int, str | None] = {}
    reference_index = -1
    for heard, reference in columns:
        if reference is GAP:
            continue  # an insertion; it consumes no reference position
        reference_index += 1
        heard_at[reference_index] = heard

    out: list[bool | None] = []
    for index in vowel_at:
        token = heard_at.get(index)
        if token is None:
            out.append(None)
            continue
        # Only trust the model's *case* where it agrees on the vowel's
        # identity. Devoicing is encoded as case, so a token that is a
        # different vowel entirely carries no usable voicing opinion about
        # this mora. Measured on synthesized さくらです the model heard
        # "sh i" where "s U" was expected and would otherwise have reported
        # a correctly devoiced す as voiced -- a false correction produced
        # purely by a recognition error.
        expected_vowel = expected[index]
        if token.lower() != expected_vowel.lower():
            out.append(None)
            continue
        out.append(token in phonemes.PHONE3_DEVOICED)
    return out


def _phones_match(recognised: list[str], expected: list[str]) -> bool:
    """Whether the learner said the expected sounds, devoicing aside.

    Devoicing is judged separately and per mora, so it must not also decide
    this: a learner who says the right word but voices one vowel has not said
    a different word. Comparison is therefore case-insensitive, which is
    exactly the distinction phone3 encodes with case.
    """
    if not expected:
        return True
    return [token.lower() for token in recognised] == [token.lower() for token in expected]
