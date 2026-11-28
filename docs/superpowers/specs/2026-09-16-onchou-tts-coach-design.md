# onchou — VOICEVOX Nemo TTS + pronunciation coach — Design

Supersedes part of
`docs/superpowers/specs/2026-09-04-onchou-pitch-accent-trainer-design.md`.
That spec states "staying serverless is a hard requirement" and lists "any
cloud/model/server dependency" as a v1 non-goal. **That constraint is
deliberately retired here**, and this document is the authority for
everything server-side. The original spec remains authoritative for the
static app's own behaviour, which is unchanged.

## Problem

The shipped pipeline reaches the limit of what a browser can do without a
reference. Three specific things it cannot do:

1. **Segment morae correctly.** `js/mora-segment.js` divides the voiced span
   into equal-width time slots. Morae are not equal length, so the slots
   drift out of step with the speech, and
   `docs/2026-09-05-pitch-accent-evaluation-research-plan.md` already names
   nakadaka as the pattern this is expected to fail on.
2. **Judge devoicing at all.** Nothing in the app knows which morae should
   devoice, so a learner who voices the う in です is never told.
3. **Give a correct reference.** `window.speechSynthesis` picks whatever
   Japanese voice the device has, and that voice's accent dictionary is not
   Kanjium's. The learner can be scored against one pattern while hearing
   another.

## Goal

An optional coach that fixes all three, without the static app regressing in
any way when it is absent.

## Architecture

One container serves the UI and the API from one origin (the Hugging Face
Space). That removes CORS, any backend-URL setting, and the cross-origin
cold-start handshake. The static files are not modified in shape, so the same
tree still deploys to GitHub Pages and behaves exactly as before, with the
coach simply never appearing.

```
FastAPI (port 7860)
  /                 the existing index.html, js/, style.css, data/
  /api/health       is there a coach, and is its engine up
  /api/warm         readiness while a sleeping Space resumes
  /api/voices       Nemo styles, labelled male/female
  /api/reference    WAV + per-mora ground truth
  /api/attempt      learner audio -> evidence + feedback
  subprocess        VOICEVOX Nemo engine, 127.0.0.1:50121
  lazy              llama-cpp-python + Qwen3-1.7B Q4_K_M
```

Five agents behind a plain `asyncio` orchestrator (`server/orchestrator.py`).
No agent framework: the graph is fixed, nothing branches on model output, and
a framework would cost cold-start seconds on 2 vCPU for nothing.

| Agent | Module | Degrades to |
|---|---|---|
| Reference | `agents/reference.py` | 503; client keeps `speechSynthesis` |
| Analyze | `agents/analyze.py` | 422 (a recording that cannot be read is fatal) |
| Align | `agents/align.py` | linear boundaries, per-mora claims suppressed |
| Score | `agents/score.py` | — (pure) |
| Judge | `agents/judge.py` | deterministic templates |

## Reference: imposing Kanjium's accent on VOICEVOX

VOICEVOX has its own accent dictionary and will disagree with
`data/words.json`. Since `accentNum` is what the learner is scored against,
it is also what must be synthesized. `agents/reference.py` therefore
overrides `accent_phrases[0].accent` and calls `/mora_data` to recompute
per-mora pitch for the imposed accent — without that second call the contour
still describes the engine's original guess.

Multiple accent phrases are merged into one first. OpenJTalk splits compounds
and particles, and a nucleus position only means anything within a single
phrase.

### Every word is practised inside a carrier frame

The unit of practice is a sentence, not a word: `さくら` is elicited as
`さくらです`. The word plus **one** following mora is scored; the rest of the
frame is spoken so the prosody is natural but is never judged.

One change fixes two separate problems, and both are about what follows the
word rather than the word itself:

- Heiban and odaka are identical across a word's own morae. The app's diagram
  has always drawn a trailing hollow dot for this reason; inside a frame that
  dot becomes a real, measurable mora instead of a prediction.
- A word whose accent falls onto a devoiced final mora is unmeasurable in
  isolation. です is the textbook case: the drop lands on a す that carries no
  pitch at all, and nothing follows it.

**The frame is chosen by part of speech**, which `tools/annotate-pos.py`
writes into `data/words.json` as a `pos` field at build time. Two frames,
because two is all the grammar needs:

| Part of speech | Frame | Example | Share |
|---|---|---|---|
| noun, adjective, adverb, suffix | です | 肉です, 厳しいです | 86% |
| dictionary-form verb | から | 食べるから | 14% |

`〜です` after a dictionary-form verb is not Japanese, which is why verbs need
their own. から was chosen by measuring candidates against the engine, not by
taste:

| Candidate | Accent phrases | heiban/odaka separation |
|---|---|---|
| 〜んです, 〜こと, 〜とき | **2** | unusable |
| 〜ので | 1 | 0.3 st |
| 〜よ | 1 | 2.2 st, but single mora |
| **〜から** | **1** | **1.0-1.5 st** |

A frame that splits into a second accent phrase is useless here: the mora
after the word then belongs to a different phrase, its pitch is reset, and it
says nothing about the word's accent, which is the one thing the frame exists
to provide. 〜よ works acoustically but is a single mora, so the scored mora
would sit utterance-final where the voice trails off and goes creaky.

The tagger reads the kanji surface and mislabels compounds built on verb
stems -- お守り tags as 動詞 because 守り is one. Requiring the *reading* to
end in an u-row kana rejects those, since a dictionary-form verb always does.

Conjugating verbs instead (食べる → 食べます) was rejected: Japanese verb
accent changes under conjugation, so Kanjium's dictionary-form number would
no longer describe what was synthesized. The same objection rules out real
corpus sentences, where the target word usually appears conjugated and
mid-phrase.

**Known sensitivity limit**: the heiban/odaka separation the frame provides
is only 1.0-2.3 semitones in the engine's own realisation, for both frames.
That is below the 2.0 st match tolerance in many cases, and is why roughly
26% of wrong accents go unflagged. That pair is genuinely the hard one.

Verified against the engine: `さくらです` comes back as a **single** accent
phrase, so the target word starts the phrase and a non-zero Kanjium number
transfers directly. Heiban still needs the nucleus pushed past the whole
phrase, frame included.

### Why the following mora is load-bearing

VOICEVOX's `accent` is a 1-based nucleus position that the engine clamps to
the phrase's mora count (see `text_analyzer.py`'s
`accent = accent if accent <= len(moras) else len(moras)`). There is no
encoding for "no drop at all": **within one accent phrase, heiban and odaka
are the same thing.**

That is not an engine limitation, it is a fact about the language, and the
app's own diagram has always acknowledged it with a trailing hollow dot. It is
why the carrier frame above exists: the mora after the word is the only place
the distinction can appear, so heiban places the nucleus past the whole
phrase and odaka leaves it on the last word mora. `server/accent.py`'s
`voicevox_accent` owns this.

This also closes a gap the research plan flagged: it wanted a recording
protocol that continues past the word so a *real* trailing pitch exists to
validate against. Now one does, for every word rather than only the ambiguous
patterns.

### What the engine gives us for free

Each mora arrives with `consonant`, `vowel`, `consonant_length`,
`vowel_length`, and an **upper-cased vowel when it devoices** (`U`, not `u`).
That is per-mora timing and devoicing ground truth with no analysis of the
waveform at all. The engine also splits ー / っ / ん correctly, which the
client's kana-based `moraSplit` approximates.

`mora.pitch` **is** used, for the reference's own contour. Its units were not
documented anywhere, which is why the first implementation avoided it; they
were then established against a live engine, where 女声1 reported 5.55 for a
mora whose measured F0 was 257 Hz and `e**5.55 = 257.2`. It is natural-log Hz.

That unlocked the comparison the verdict rests on: the reference's intended
contour, normalised to its own median, sits directly alongside the learner's
measured one. The learner's side is still measured with Praat, so the two are
normalised the same way and both lose their absolute pitch.

## Alignment

MFCCs (C1–C12 plus deltas, CMVN, 25 ms / 10 ms) and DTW against the
synthesized reference, transferring its known mora boundaries onto the
learner's timeline.

The load-bearing property is that **the alignment must survive a wrong
accent**. If the warp followed pitch, a learner who puts the drop in the
wrong place would also have their morae mislocated, and the coach would
describe the wrong syllable precisely when it matters most. MFCCs describe
the spectral envelope, so the phoneme sequence aligns regardless of what the
pitch is doing. C0 is dropped because it is loudness, not phonetics.

Tempo is absorbed *before* DTW by linearly stretching the reference to the
learner's speech duration, so DTW only corrects local variation and the
Sakoe-Chiba band can stay tight. The step pattern `[[1,1],[1,2],[2,1]]`
bounds local slope to [1/2, 2], making degenerate runs impossible by
construction.

A result is rejected — falling back to linear boundaries with
`confidence: "low"`, and suppressing every per-mora claim — when mean path
cost or drift from the diagonal exceeds threshold. Saying nothing about
individual morae is strictly better than confidently naming the wrong one.

## Scoring

Two questions, kept separate, because conflating them is the existing bug:

- **Descriptive**: per-mora H/L relative to the speaker's own median, so the
  browser can draw the learner's contour with the diagram code it already has.
- **Diagnostic**: the nucleus, found from the *differences* between
  consecutive morae. Japanese accent is a drop, not a set of absolute
  heights; a word can sit entirely above a speaker's median and still be
  unambiguously atamadaka. `js/mora-segment.js` only does the first and
  treats it as the second.

**A devoiced mora is withheld from the accent decision.** It cannot carry
pitch, so whatever the tracker reports inside its window is not that mora's
pitch. On real TTS this is not hypothetical: あのひと at accent 2 has a
devoiced ひ, the fall that belongs after の physically continues across it,
and the devoiced mora reports a confident high value that is really the tail
of の. Read naively the nucleus lands on mora 3, and the learner is corrected
toward the wrong syllable. The fall is therefore attributed to the last mora
that could carry pitch. Regression-tested offline in
`test_devoiced_mora_does_not_drag_the_nucleus_late`.

### The verdict is similarity, never classification

The system does **not** tell a learner which accent pattern they produced,
because it cannot know reliably. Told to synthesize a known accent, VOICEVOX's
neural prosody does not put the F0 fall where the accent rule says: for
`ねこです` at atamadaka it emits a 0.4-semitone dip after ね and a 4.5-semitone
fall two morae later, because declination across the phrase outweighs the
accentual drop.

Measured over 100 stratified words, recovering the intended accent from the
engine's own contour:

| Rule | Accuracy |
|---|---|
| Largest inter-mora fall | 39% |
| Peak-of-contour rule | 58% (heiban 72%, odaka 32%) |

Raising the threshold trades heiban against odaka and never wins both. At 58%
a classification claim would be wrong about two times in five, and a
confident wrong correction is this system's worst failure.

Comparing the learner against the reference instead, over 40 words against
every wrong accent for each:

| Tolerance | Wrong accents flagged | Correct speech falsely flagged |
|---|---|---|
| 2.0 st | 74% | **0%** |
| 3.0 st | 50% | 0% |

So the verdict is per-mora distance from the reference, and Kanjium's accent
type stays on the diagram as the *target* label, where it is authoritative.

**The comparison is on steps, not levels.** Each contour is normalised to its
own median, which partly cancels the very difference being measured: a heiban
and a nakadaka rendering of the same word come out only 2 semitones apart per
mora instead of 4, landing exactly on the tolerance. Differences between
consecutive morae are immune to any constant offset, and pitch accent is a
pattern of steps anyway. Both series must mask out the same devoiced positions
before taking steps, or they are measured across different spans -- feeding
the reference's own audio back in caught that immediately, with a mora
mismatching against itself.

**Some accents cannot be measured at all, and the system says so.** A fall is
only observable with a measurable mora on each side of it. です is the
textbook case: the drop lands on す, which is devoiced and carries no pitch,
and nothing follows it. A perfectly pronounced です is therefore
indistinguishable from a flat one by F0 alone, so `accent_measurable` is
false and the verdict says the accent could not be checked rather than
claiming the learner never dropped their pitch. Getting this wrong would
correct people for pronouncing one of the language's most common endings
properly.

The rule is specifically *no voiced mora after the nucleus*, not *the next
mora is devoiced*. あのひと has a devoiced ひ immediately after its nucleus
and is still recovered correctly from の→と; treating the two alike made
correct nakadaka speech report "cannot tell".

**Devoicing** is called when a mora the reference devoices has both a low
voiced-frame ratio and low periodicity (peak normalised autocorrelation),
measured over the **vowel only**. Measured across the whole mora it produces
a false positive on correct speech: the window opens on the consonant and
catches the tail of the previous mora's voicing, which told VOICEVOX's own
audio it had failed to devoice its ひ. The consonant length comes from the
engine, so the split point is known rather than estimated.

**Energy trimming runs to -40 dB, not -22 dB.** A devoiced mora is genuinely
about 30 dB quieter than a voiced one. The original linear 8% threshold cut
the devoiced す off the end of です entirely, collapsing both mora windows
into で. Since Japanese devoices high vowels constantly, that silently broke
a large class of ordinary words rather than an edge case.
Spectral flatness was the obvious candidate and was measured first; it does
not work, because formant structure keeps the spectrum peaky whether the
excitation is glottal or noise. Periodicity separates the two cleanly
(~0.77 voiced against ~0.25–0.45 whispered on synthetic vowels). Crucially it
is independent of the F0 tracker, so a tracker dropout on a genuinely voiced
mora cannot masquerade as devoicing.

## Judge

The model writes the coaching; it does not decide the verdict. Verdict,
primary error and which mora is at fault are all measured, and
`agents/templates.py` already renders them deterministically. The LLM is
handed those conclusions and asked only to express them well.

This is what makes a 1.7B model safe here. Asked to reason about semitone
deltas it would sometimes be confidently wrong, and a wrong correction is
worse than a blunt correct one. Output is constrained by a GBNF grammar
rather than by prompting, so schema drift is impossible; Qwen3's thinking
mode is disabled with `/no_think`, since a reasoning block would consume the
entire latency budget on 2 vCPU.

`templates.py` is built first and is not merely a fallback: it answers
instantly while the learner still remembers what they said, and it is the
oracle the LLM path is tested against.

## Packaging

The image is built **FROM `voicevox/voicevox_nemo_engine:cpu-latest`** rather
than assembling the engine from source. The source route runs the core's
`download.sh`, which fetches the OpenJTalk dictionary from a SourceForge
mirror — a single point of failure outside anyone's control, and it failed
with an unresolvable host on the first build attempt here. It would fail the
same way on a Space rebuild, at which point the Space is simply down. The
published image already contains the engine, core, dictionary and ONNX
Runtime in a combination its maintainers tested together.

Two consequences worth knowing:

- **The app gets its own venv** at `/opt/appenv`. The engine's dependencies
  live in uid 1000's user site (`/home/user/.local`), pinned by its
  maintainers; a venv disables user-site lookup, so neither environment can
  pull the other's numpy or FastAPI out from under it. Both run the image's
  Python 3.11.
- **The engine needs `--runtime_dir`.** The base image's own CMD passes it,
  and the engine cannot load its ONNX models without it. `RUNTIME_DIR` is
  therefore part of the config rather than assumed.

The container runs as uid 1000, which is both what Spaces expects and what
the engine's dependencies were installed for — the spawned subprocess
inherits that user and so finds its own packages.

Phase-2 note: the ASR repo declares `requires-python >= 3.12`, and this base
provides 3.11. Adding it will need either a second interpreter or a check
that its code actually runs on 3.11. Python 3.11 was not chosen for its own
sake — the engine image is the harder constraint, and 3.11 also has the
widest wheel coverage for the scientific stack, which matters more here than
any interpreter speedup would.

## Testing

- `server/tests/test_accent.py` — notation, the Kanjium/VOICEVOX mapping, the
  phone3 alphabet claim, and a cross-check that the Python mora split and H/L
  rules agree with `js/pitch-diagram.js` across **all 1967 words**. Any drift
  there would make per-mora feedback point at a different syllable than the
  diagram highlights.
- `server/tests/test_pipeline.py` — alignment and scoring against synthetic
  speech from `server/tests/synth.py`, which generates vowels with
  independently controllable formants and F0. That independence is what lets
  the wrong-accent property be tested directly rather than assumed.
- `server/tests/test_reference.py` — the accent override and mora-boundary
  maths against a stub engine that records what it was asked to synthesize.
  Both decisions are wrong in ways that are invisible in the output audio: a
  wrong accent still sounds fluent, and uniformly early boundaries still
  produce a plausible score.
- `server/tests/test_live_engine.py` — the real engine. Skips when none is
  reachable. Its strongest check feeds the engine's own synthesis back in as
  a learner recording and requires the detected nucleus to match the accent
  that was synthesized. **Every scoring bug so far was found here and by
  nothing else** — synthetic speech is the right tool for isolating one
  property, but it cannot catch a wrong assumption about real speech.
- `js/__tests__/coach-test.js` — the client's pure helpers, framework-free,
  run by the existing loop.

Both Python suites run standalone (`python server/tests/test_accent.py`) with
no test framework, matching this repo's convention.

## ASR: what the learner actually said

Pitch analysis cannot tell a learner they said the wrong word, or voiced a
vowel that should have been whispered. `server/agents/asr.py` fills that gap
with `Rudy-Ong/ASR_JA_Vowel_Devoicing`, a Conformer that emits devoicing
directly as upper-case `I`/`U`.

This is cheap rather than a second system because the alphabets already agree:
VOICEVOX's OpenJTalk phonemes and the model's phone3 vocabulary are the same
inventory with the same devoicing convention, so reference and hypothesis
compare directly and the upstream repo's own Needleman-Wunsch aligner is
reused unchanged to map recognised phones back onto morae.

Three things worth knowing:

- **The model wins on devoicing when it has an opinion.** It was trained for
  exactly that distinction; the acoustic voicing/periodicity test is a proxy
  and remains the fallback, so turning ASR off changes how well this works,
  not whether it works.
- **A wrong word outranks any pitch finding.** Correcting the accent of a word
  the learner did not say answers the wrong question. The check is deliberately
  conservative -- a single substituted phone is far more likely to be the
  recogniser than the learner.
- **Do not use the module's `format_transcript` for tokens.** It returns a
  human-readable display string, middle-dot separated with bracketed vowels
  (`sh·[I]·t e`). Passing that on as a token list produces confident nonsense
  that looks like a broken model. Decode from the vocabulary instead.

Its published accuracy is PER 2.61% on JSUT's own domain. Expect worse here:
JSUT is read speech from a single speaker, and short synthesized carrier
utterances are out of that distribution. On `さくらです` it heard `sh` for the
initial `s`. Treat a disagreement as weaker evidence than the pitch
measurement, which is why the judge is told as much in its prompt.

Audio is fed in as samples rather than a file path, so the single 16 kHz
decode already produced for alignment serves both stages.

## Non-goals

- **Precomputed reference data in the repo.** Everything is live from the
  backend by decision; nothing new is committed to `data/`.
- **Changing the offline algorithm.** `js/mora-segment.js` keeps its
  equal-slot behaviour. The research plan explicitly says algorithm changes
  should be driven by evaluation data rather than done speculatively, and the
  server does not need the client to change.

## Verified against a live engine

All four originally-open engine questions are now answered by running
`voicevox/voicevox_nemo_engine:cpu-latest`, and are locked down by
`server/tests/test_live_engine.py` (which skips when no engine is reachable):

1. **Port is 50121.** The image's CMD passes no `--port`, so it falls back to
   `run.py`'s default. The Nemo Docker README's `50021` example is wrong for
   this image — nothing listens there.
2. **Heiban arrives as `accent == mora count`.** さくら (Kanjium 0, 3 morae)
   comes back as `accent=3`, confirming there is no distinct "never falls"
   encoding and that `voicevox_accent` maps correctly.
3. **`/mora_data` is required and sufficient.** Editing `accent` alone leaves
   the pitches byte-identical; after `/mora_data` the contour changes shape,
   and the synthesized audio differs.
4. **The alphabet holds.** Over 400 sampled words: 25 distinct consonants and
   9 distinct vowels, all inside phone3. The three fallback onsets never
   occurred. VOICEVOX's mora count agreed with the browser's kana split on
   **400 of 400** words.

Two further facts worth recording, both found only by running it:

- The engine also disagrees with Kanjium in practice (はし comes back as
  accent 1 where Kanjium says 2), and `あのひと` is split into two accent
  phrases. Both confirm the override and merge steps are load-bearing rather
  than defensive.
- The CPU image is **1.73 GB** on disk. Docker Hub's 0.48 GB is the
  compressed download size.

### parselmouth is load-bearing, not a preference

`librosa.pyin` is wired as a fallback, and the difference is not cosmetic:
running without Praat, synthesized ねこ at accent 1 loses voicing after
0.27s, the accent's falling target disappears entirely, and atamadaka becomes
undetectable. With parselmouth the same audio scores correctly. If the
container ever ships without it, accent detection degrades badly and quietly.
