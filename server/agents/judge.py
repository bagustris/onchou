"""Judge agent: a local LLM that writes the coaching, not the verdict.

The division of labour here is deliberate and is the thing that makes a 1.7B
model safe to use. The verdict, the primary error and which mora is at fault
are *measured* in score.py and templates.py. The model is handed those
conclusions and asked only to express them well: natural Japanese and
English, phrased for a learner, with concrete physical advice.

It is never asked to decide whether the learner was right. A small model
asked to reason about semitone deltas will sometimes get it wrong, and a
confident wrong correction is worse than a blunt correct one. So the fields
it can influence are prose only, and everything else is copied through.

Output is constrained with a GBNF grammar rather than by asking nicely.
llama.cpp then cannot emit anything but a conforming object, which removes
the schema-drift failure that otherwise makes small models unusable here.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from ..config import Config
from ..models import Evidence, MoraNote, Verdict

log = logging.getLogger(__name__)

# Only the prose fields. `verdict` and `primary_error` are not in the grammar
# because the model is not permitted to change them.
GRAMMAR = r'''
root   ::= "{" ws "\"summary_ja\":" ws string "," ws "\"summary_en\":" ws string "," ws "\"notes\":" ws notes ws "}"
notes  ::= "[" ws "]" | "[" ws note (ws "," ws note)* ws "]"
note   ::= "{" ws "\"index\":" ws integer "," ws "\"advice\":" ws string ws "}"
string ::= "\"" char* "\""
char   ::= [^"\\] | "\\" ["\\/bfnrt]
integer ::= [0-9] | [1-9] [0-9]*
ws     ::= [ \t\n]*
'''

_SYSTEM = (
    "You are a Japanese pronunciation coach specialising in pitch accent. "
    "You are given the result of an acoustic analysis that has ALREADY decided "
    "whether the learner was correct and what the error was. Do not re-judge it "
    "and do not contradict it. Your only job is to express that conclusion "
    "clearly and encouragingly, in natural Japanese and natural English, with "
    "concrete physical advice the learner can act on. Keep each summary to one "
    "or two sentences. Never mention semitones, frames, algorithms or numbers "
    "the learner cannot hear."
)

_MAX_TOKENS = 320


class Judge:
    """Lazy-loaded local GGUF judge with a hard fallback to templates."""

    def __init__(self, config: Config) -> None:
        self._config = config
        self._llm: Any | None = None
        self._unavailable = False
        self._lock = asyncio.Lock()
        # Separate from the load lock above. `llama_cpp.Llama` holds one model
        # and one context; two concurrent `create_chat_completion` calls on it
        # are not safe. The orchestrator also bounds this, but the guarantee
        # belongs here, next to the object it protects, rather than depending
        # on every caller remembering.
        self._generation_lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        """Whether an LLM verdict is actually achievable.

        Checks the weights exist rather than merely that a path was
        configured: the path is always set by the image, so without this
        /api/health cheerfully reports an LLM judge on a build that was made
        with WITH_JUDGE=0 and has no model at all.
        """
        path = self._config.judge_model_path
        return (
            self._config.judge_enabled
            and path is not None
            and path.exists()
            and not self._unavailable
        )

    @property
    def loaded(self) -> bool:
        return self._llm is not None

    async def _ensure_loaded(self) -> Any | None:
        """Load the model on first use.

        Deliberately not loaded at startup: on a sleeping free Space the cold
        path is already 30-60 seconds of container resume, and most first
        requests are for reference audio rather than a verdict.
        """
        if self._llm is not None or self._unavailable:
            return self._llm
        async with self._lock:
            if self._llm is not None or self._unavailable:
                return self._llm
            path = self._config.judge_model_path
            if path is None or not path.exists():
                log.info("judge model not present at %s; using templates", path)
                self._unavailable = True
                return None
            try:
                self._llm = await asyncio.to_thread(self._load, path)
                log.info("judge model loaded from %s", path)
            except Exception as exc:  # noqa: BLE001 - degradation is intended
                log.warning("judge model failed to load (%s); using templates", exc)
                self._unavailable = True
        return self._llm

    def _load(self, path) -> Any:
        from llama_cpp import Llama

        return Llama(
            model_path=str(path),
            n_ctx=2048,
            n_threads=self._config.judge_threads,
            verbose=False,
        )

    async def run(self, evidence: Evidence, base: Verdict) -> Verdict:
        """Rewrite `base`'s prose using the model, or return it unchanged."""
        if not self.enabled:
            return base
        llm = await self._ensure_loaded()
        if llm is None:
            return base

        try:
            async with self._generation_lock:
                raw = await asyncio.wait_for(
                    asyncio.to_thread(self._generate, llm, evidence, base),
                    timeout=self._config.judge_timeout_s,
                )
        except asyncio.TimeoutError:
            log.info("judge timed out after %.0fs; using templates", self._config.judge_timeout_s)
            return base
        except Exception as exc:  # noqa: BLE001
            log.warning("judge failed (%s); using templates", exc)
            return base

        merged = _merge(base, raw)
        return merged if merged is not None else base

    def _generate(self, llm: Any, evidence: Evidence, base: Verdict) -> dict[str, Any] | None:
        from llama_cpp import LlamaGrammar

        grammar = LlamaGrammar.from_string(GRAMMAR, verbose=False)
        prompt = _build_prompt(evidence, base)

        response = llm.create_chat_completion(
            messages=[
                {"role": "system", "content": _SYSTEM},
                {"role": "user", "content": prompt},
            ],
            grammar=grammar,
            temperature=0.0,
            max_tokens=_MAX_TOKENS,
        )
        text = response["choices"][0]["message"]["content"]
        try:
            return json.loads(text)
        except ValueError:
            log.info("judge returned unparseable JSON despite grammar")
            return None


def _build_prompt(evidence: Evidence, base: Verdict) -> str:
    """Compact, human-readable evidence. No audio, no raw frames.

    Qwen3 reasons itself into long think blocks unless told not to; `/no_think`
    is the documented switch and matters here because a reasoning block would
    blow the entire latency budget on a 2 vCPU box.
    """
    moras = " ".join(
        f"{i + 1}:{m.kana}({m.level})" for i, m in enumerate(evidence.moras)
    )
    target = " ".join(
        f"{i + 1}:{m.kana}({m.level}{',devoiced' if m.devoiced else ''})"
        for i, m in enumerate(evidence.reference)
    )

    lines = [
        "/no_think",
        f"Sentence practised: {evidence.carrier_text}",
        f"Word: {evidence.word} (reading {evidence.reading})",
        f"Target pattern: {evidence.target_accent_type}, drop after mora {evidence.target_nucleus or 'none'}",
        f"Target morae: {target}",
        f"Learner morae: {moras}",
        f"Learner pattern: {evidence.detected_accent_type}, drop after mora {evidence.detected_nucleus or 'none'}",
        f"Decision (do not change): verdict={base.verdict}, error={base.primary_error}",
        f"Morae matched: {evidence.matched} of {evidence.total}",
    ]

    if evidence.asr is not None:
        # Both signals, which is the point of running the recogniser: pitch
        # alone cannot tell a learner they said the wrong sound. The caveat is
        # included so the model weighs it appropriately rather than treating a
        # transcript as ground truth.
        lines.append(
            f"Sounds heard: {' '.join(evidence.asr.phones)} "
            f"(expected {' '.join(evidence.asr.expected_phones)})"
        )
        lines.append(
            "The recogniser is trained on one speaker's read speech, so small "
            "differences are more likely its error than the learner's. Mention "
            "segmental sounds only if the decision above already says so."
        )
    else:
        lines.append("No transcript available: do not comment on which sounds were said.")
    if evidence.karaoke is not None:
        k = evidence.karaoke
        lines.append(
            f"Pitch-accent mode timing: onset {k.onset_offset_s:+.2f}s, end {k.end_offset_s:+.2f}s "
            f"(tolerance {k.tolerance_s:.2f}s), issue={k.issue}"
        )
    if base.mora_notes:
        lines.append("Points to make:")
        for note in base.mora_notes:
            lines.append(f"  - mora {note.index + 1}: {note.issue} {note.advice}")
    lines.append(
        'Reply with JSON: {"summary_ja": ..., "summary_en": ..., '
        '"notes": [{"index": <0-based mora>, "advice": ...}]}'
    )
    return "\n".join(lines)


def _merge(base: Verdict, raw: dict[str, Any] | None) -> Verdict | None:
    """Take prose from the model, keep every decision from the measurement."""
    if not raw:
        return None
    summary_ja = str(raw.get("summary_ja") or "").strip()
    summary_en = str(raw.get("summary_en") or "").strip()
    if not summary_ja or not summary_en:
        return None

    advice_by_index = {}
    for note in raw.get("notes") or []:
        try:
            advice_by_index[int(note["index"])] = str(note["advice"]).strip()
        except (KeyError, TypeError, ValueError):
            continue

    notes = [
        MoraNote(
            index=note.index,
            issue=note.issue,
            advice=advice_by_index.get(note.index, note.advice) or note.advice,
        )
        for note in base.mora_notes
    ]

    return Verdict(
        verdict=base.verdict,
        primary_error=base.primary_error,
        mora_notes=notes,
        summary_ja=summary_ja,
        summary_en=summary_en,
        source="llm",
    )
