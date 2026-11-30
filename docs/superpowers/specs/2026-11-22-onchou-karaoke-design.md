# onchou — pitch-accent mode and speech rate — Design

Extends `docs/superpowers/specs/2026-09-16-onchou-tts-coach-design.md`. The
pitch-accent mode exists only alongside the coach, because it is paced by the
VOICEVOX reference's per-mora timing, which a browser voice never reports.
The static app is unchanged when there is no coach.

## Problem

The coach judges a take after it ends. Two things it cannot do from there:

1. **Make the learner read the kana.** A learner who knows the word recites
   it from memory, often in their own rhythm, so the attempt measures recall
   rather than the pitch pattern being taught.
2. **Show the error while it is happening.** "The step from ま to ご is
   2 semitones off" arrives a second later as a sentence. By then the learner
   no longer remembers what their voice did on ご.

## What it does

With the coach and the pitch-accent setting both on, Record starts a guided take:

```
mic open:   |-- count-in --|-m-|====== reference speech ======|-m-|
recording:                 |-m-|====== reference speech ======|-m-|
karaoke t:                 -m   0                              span span+m
```

- The **time bar and the recording are the speech region plus a small
  margin m** (`BASE_BAR_MARGIN_S = 0.15` s at 1.0x, ÷ speed), so the
  count-in ends 0.15 s before speech is due. The margin keeps a slightly
  early start or a trailing last mora from being cut off. Voice already
  present when the bar opens reads as **early**; voice still present at its
  end reads as **cut off**. The 0.5 s timing tolerance is separate and still
  governs late / too-slow / too-fast and how far the alignment may shift the
  take.
- The **cursor follows the newest pitch hop** rather than the audio clock,
  through the same alignment the hops are drawn with, so it always sits on
  the current pitch.

- A **count-in** (3 beats) gives the learner time to look up from the button.
  The mic opens at its start but nothing is recorded or judged until the
  cursor enters the bar (`PitchDetect`'s `preRollMs`). When the count-in was
  recorded, the mic's own start-up click in it was tracked as voice. The
  pitch-accent mode read that as the learner's start and shifted the whole take.
  Opening the mic early also lets it warm up before the bar. Speech begun
  during the count-in therefore shows as voice already present when the bar
  opens, and that reads as **early**.
- A **lyric line** shows the carrier sentence's hiragana, large, with the
  mora currently due highlighted. The kanji is dimmed for the take.
- A **pitch lane** draws one bar per mora at the reference's own pitch
  (`rel_semitones`), as tall as the hit tolerance. Each hop of the learner's
  live pitch paints its slice of the bar green or red as it is spoken, and is
  drawn as a dot. A devoiced mora is a dashed outline: it carries no pitch.
- A **time bar** runs from `−tolerance` to the reference's end
  `+ tolerance`. The recording stops by itself at the end of it.

The take is then submitted to `/api/attempt` exactly like an ordinary
recording, with the cue position added, so the coach's verdict and feedback
remain authoritative. The pitch-accent mode adds its own result line on top, with the
on-target percentage, the syllables matched and the timing.

The pitch-accent mode is silent. Playing the reference during the take would put it
into the microphone, which is the corruption `startRecordingFlow` already
guards against. The learner listens with Play first, then reads along.

## Speech rate

A new setting offers 0.25×, 0.5×, 1.0× and 1.25×. It is VOICEVOX's
`speedScale`, sent as `speed` on `/api/reference`, `/api/reference/detail`
and `/api/attempt`. The server validates 0.25–2.0 and snaps to 0.05, because
speed is part of the disk cache key. The client omits `speed` at 1.0, so
existing cached reference URLs stay valid.

VOICEVOX reports unscaled phoneme lengths and applies `speedScale` last, to
every length, including the pre- and post-phoneme silence. `_build_reference`
therefore divides all of them by `speed`. Without that, every mora boundary
describes audio that was never rendered. `test_live_engine.py` checks this
against a real engine, and it passed against
`voicevox_nemo_engine:cpu-latest` on 2026-11-22.

In the same session, the engine's own audio was fed back as a pitch-accent take
at 0.75×, 1.0× and 1.2×, for さくらです, あのひとです, たべるから and ねこです.
It was padded with silence the way the browser records, with the count-in
and tolerance before it and tolerance after. All 12 takes came back
`correct`, with no timing issue. Onset and end offsets were within 0.12 s,
against tolerances of 0.42–0.67 s, and DTW alignment held at every speed.

**Every tolerance is a duration, so each one scales with 1/speed.** At
0.75× the learner says every mora 1.33× longer. Holding them to the 1.0×
slack would penalise exactly the slowed-down practice the setting exists for.

| Tolerance | At 1.0× | Scales |
|---|---|---|
| Bar margin either side of the speech | 0.50 s | ÷ speed |
| Hop-to-mora slack | 0.12 s, capped at 35% of the mora | ÷ speed |
| Count-in | 3 × 0.5 s | ÷ speed |
| Pitch | 2.0 st | no; same as the server's `MATCH_TOLERANCE_SEMITONES` |

## Live scoring: steps, not levels

The first implementation matched each hop's level against the bar, after
removing a running median offset between the two voices. Run in Chrome with
a synthetic voice, **a completely flat reading of a 4-semitone fall scored
100%**: the median offset lands halfway down the fall, which puts both halves
exactly 2 st from their bars. This is the same trap the coach design
describes for median normalisation, and the fix is the same: judge **steps**.

A hop in mora *k* is compared with the learner's own level on the last
earlier mora that carries pitch, which is the running median of the hops
heard there, plus the reference's step between the two. Devoiced morae are
skipped on both sides, as the server's `_deltas` does. The first pitched mora
has nothing before it, so it is placed by a running offset and cannot fail on
its own.

Two details exist because the browser test caught them:

- **The slack must not compare a mora with itself.** A hop near the end of
  mora *k* may be judged against mora *k+1*. That candidate is anchored on
  the mora before *k*, not on *k*, because anchoring on *k* makes a flat
  contour always match.
- **The slack is capped at 35% of the mora.** A fixed 120 ms is most of a
  short mora. Letting a hop match its neighbour's pitch for most of the mora
  hides the error this mode exists to show.

Octave errors, which YIN-family trackers produce on creaky voices, are folded
back to within ±9 st. A real accent step is a few semitones.

The result line reports the hop percentage and the syllables matched, and is
coloured green only when no judged syllable missed. A missed drop is one short
mora, so a hop percentage alone still read about 80% on a flat reading.

## Timing feedback

The client sends `karaokeLeadInS`, where reference speech was cued in the
recording, and `karaokeToleranceS`. The lead-in includes the measured gap
between the MediaRecorder's start and the tap's frame zero. The server adds
`evidence.karaoke` (`KaraokeTiming`): the onset and end offsets, the tempo
ratio, whether speech ran past the bar, and one `issue`.

Both sides classify in the same order: **early → late → cut_off → too_slow
→ too_fast**. The onset comes first because it is usually the cause. A start
later than the tolerance necessarily runs past the end of the bar, and
checking `cut_off` first reported the symptom instead of what to fix.

The client compares the end of voicing with the end of the last mora that
carries pitch. A final devoiced す is whispered and never heard by the
tracker, so comparing with the sentence end would call every correct です
"too fast". The server measures energy at −40 dB, which does include the
whispered mora, so it compares with the full span.

A timing issue becomes a note and, when pitch and devoicing are fine, the
primary error `timing`. Pitch still outranks it, and it never makes a
verdict `wrong`.

## Real-time pitch: aubio in `third-party/`

Three backends were considered: aubio, an ONNX model (CREPE or similar), and
Performous.

- **aubio** via `aubiojs`, a 200 KB single-file WebAssembly build that runs
  in the browser with no server round trip. **Chosen.**
- **ONNX** would need onnxruntime-web, several MB of WebAssembly, plus a
  model, for a 2-semitone tolerance that YIN already meets.
- **Performous** is a C++ desktop game. Its pitch code would have to be
  ported, and it is GPL as well.

Running it on a server was ruled out: a round trip per hop to a sleeping free
Space cannot keep up with a live cursor.

`js/pcm-tap-worklet.js` streams every microphone sample to the main thread.
`js/live-pitch.js` runs aubio's `yinfast` on each 10.7 ms hop. Frame times
come from the sample count, so a busy main thread delays frames but never
shifts them. `PitchDetect.startRecording` takes the tracker as an option and
otherwise behaves exactly as before. The fallbacks are ScriptProcessor, then
the old AnalyserNode polling. Without aubio, it uses PitchDetect's own
autocorrelation estimator.

aubio's default method, `yinfft`, reports a confidence of 0 on every input
in this build, so it cannot separate voice from noise. The measurements are
in `third-party/aubiojs/NOTICE.md`.

**Licence.** aubio is GPL-3.0-or-later, so shipping the WebAssembly to
browsers distributes GPL code. onchou has no declared licence. Whether that
is acceptable is the project owner's call. Deleting `third-party/aubiojs/`
makes every tracker use the fallback with no other change. The Chrome test
below confirms the fallback still flags a missed drop.

## Verification

- `js/__tests__/karaoke-test.js`: timeline and tolerance scaling; a faithful
  imitation in another key scores 100%; a flat reading misses exactly the
  step mora; octave folding; each timing issue; the same lateness forgiven at
  0.75×.
- `js/__tests__/live-pitch-test.js`: both backends track a 150→220 Hz step
  within 0.5 st, report silence as unvoiced, and time frames by sample count.
  aubio rejects white noise.
- Server: `test_reference.py` (speed scaling, cache keys), `test_pipeline.py`
  (timing classification, notes, verdict), `test_api.py` (validation),
  `test_live_engine.py` (speed against a real engine; skips without one,
  10/10 passed against a live engine).
- In Chrome, with a synthetic voice as the microphone and a mock coach:
  - Correct speech scored 100% at both 1.0× and 0.75×.
  - A flat reading turned exactly the drop syllable red.
  - The take auto-stopped, sent the right `speed`, lead-in and tolerance,
    and rendered the coach verdict.
  - Stopping early worked, light and dark modes worked, and the
    no-WebAssembly fallback worked.
  - Not yet tested with a real voice on a real microphone, or on a phone.

## Non-goals

- **Pitch-accent mode without the coach.** The reference timing and contour come from
  VOICEVOX. A browser voice has neither.
- **Replacing the coach's verdict.** The live colouring is guidance. The
  server's step comparison, alignment and devoicing check remain the verdict.

## Addendum, same day: frames, word classes, scoring and alignment

### Verbs use 〜こと, and every word carries a `wordClass`

The verb frame is now 〜こと (食べること), not 〜から. The coach design
rejected こと because the engine's raw analysis puts it in a second accent
phrase. But `_merge_accent_phrases` collapses the query into one phrase
before the accent is imposed, so the split never reaches the audio.

It was measured on the live engine in two ways:
- **Separation.** Over 16 verbs (8 heiban, 8 accented), how far apart heiban
  and odaka renderings sit on the scored mora.
- **False alarms.** Over all 278 verbs, the engine's own audio fed back as
  the learner. Any pitch error is a false alarm, since that audio is a
  perfect imitation.

| Frame | Separation (median) | False alarms at 1.0× | False alarms at 0.75× |
|---|---|---|---|
| から | 2.12 st (0.63–2.88) | 6/278 (2.2%) | 7/278 (2.5%) |
| こと | 1.77 st (0.49–2.56) | 15/278 (5.4%) | 14/278 (5.0%) |

**こと is not free.** It costs about 17% of the separation on the hardest
pair and roughly doubles the false "accent misplaced" verdicts, for example
on かけあうこと and よぶこと. The 16-verb sample alone had shown none, which is
why the full run was needed. It was chosen for sounding like real speech
(〜することが好き). Going back is a one-word change in `server/accent.py` and
`js/coach.js`.

`tools/annotate-pos.py` now writes a `wordClass` per word: noun, verb-u,
verb-ru, verb-irr, adj-i, adj-na, adj-pre, adv or expr. It derives `pos`, the
frame key, from that class: verb, prenominal or other. Four words changed
frame, and all four were ungrammatical before:
- 含まれる and 知らせる are passive and causative verbs, which the tagger had
  ended on an auxiliary.
- 大きな and 小さな are prenominal (連体詞), and 「大きなです」 is not
  Japanese. They now get こと.

### The carrier frame is drawn, always correct, and never counted

The target diagram, in coach mode, and the pitch-accent mode show the whole sentence's
pitch, with kana under the diagram's dots. **Only the word's own morae are
scored.** The whole frame (です, こと) is always treated as correct: in the
pitch-accent mode it shows green when its turn passes, it never turns red, and it
never counts. On the server, the frame's first mora is still measured and
reported in the evidence. But it is left out of the worst-step check that
decides the verdict, and out of every note.

This was decided on 2026-11-22, after a first version kept the frame's first
mora scored. That mora is the only place heiban and odaka differ, so
**neither the score nor the coach's verdict tells those two apart now**. The
measured effect is in the last section.

### The score is over every mora of the word

Earlier, the score covered only syllables that had judged hops, so a take
stopped after the first syllable read "100% (1/1)". Now the total is always
the word's mora count, so たまご is out of 3. Two right reads 2/3, never 2/2.
A devoiced mora or っ is one of the word's morae too, and counts as right when
the learner keeps it quiet. Specifically:
- Every scored mora with a pitch target gets a verdict.
- A mora with too little voice is a miss.
- The score is morae hit out of all of them.

The result is green only when no scored mora missed.

### Judging on the reference's timeline

In Chrome, using the real engine's voice as the microphone, a correct
reading started about 0.15 s off scored 1 of 4. That offset is inside the
timing tolerance and normal for someone reading along, and the coach scored
the same take 4 of 4. Each hop was being judged against whichever bar was
under it in real time. The pitch-accent mode now aligns the take the way the coach
does before comparing:

- **Start shift.** The start is the first sustained voicing. It is measured
  from the vowel when the first consonant is voiceless, since the tracker
  can't hear the t of た. The take is shifted by that amount, capped at the
  tolerance.
- **Stretch only for a clear pace difference.** The end anchor is weaker
  because a voice trails off at the end of a sentence. On the engine's own
  たべること, that alone read as a 10% pace difference, and stretching by it
  pushed こ out of its window. The take is stretched only when the paces
  differ by more than 15%.
- **Outlier hops dropped first.** Hops more than 7 st from the take's own
  median are removed before alignment. In Chrome, five hops about 10 st low
  at the onset of た set the start 0.1 s early.
- **Live view uses the same judgement.** It redraws from a snapshot of it
  every 50 ms, aligned by start only because the end isn't known yet.
  Earlier, a cruder live pass showed two red syllables on a correct reading
  that the final result then turned green.

Timing feedback still uses the raw times.

**Tried and reverted:** requesting the microphone without the browser's
noise suppression, echo cancellation and gain control. The live tracker
liked it, but the same stream is what the coach receives. Without noise
suppression, the quiet tail after the speech survived the server's −40 dB
trim. The take then looked 1.3× longer than the model, and the coach
rejected the alignment for both a correct and a wrong reading.

**Result, real engine, exact timing:**

| Word | Correct accent | Wrong accent |
|---|---|---|
| たまご | 100% | 75% (said heiban) |
| さくら | 100% | 75% (said odaka) |
| ねこ | 100% | 33% (said heiban) |
| たべる | 100% | 75% (said heiban) |
| おとうと | 100% | 80% (said heiban) |
| あのひと | 100% | not tested |

In Chrome with the fake microphone, たまご scored 4/4 when correct and 3/4
when flat, and the coach agreed both times. The README's step-by-step
screenshots come from those runs.

### Measured: what treating the frame as always correct costs

On the live engine, 40 words were drawn from data/words.json, 10 per accent
type, with 2–4 morae each. The engine's audio at every *other* accent was
scored as the learner, against the reference at the word's real accent.
Both rules ran on identical audio:

| Rule | False alarms on correct audio | Wrong accents caught | heiban ↔ odaka | Other |
|---|---|---|---|---|
| Frame's first mora scored (branch `feat/karaoke`) | 1/40 | 91/122 (75%) | 5/20 | 86/102 |
| Frame always correct (branch `feat/karaoke-word-scoring`) | 1/40 | 55/122 (45%) | 0/20 | 55/102 |

The loss is not confined to heiban/odaka. VOICEVOX often realises a word's
drop on the mora after it, a lag the coach design already documents. With
that mora always correct, many nakadaka and atamadaka errors disappear too:
たまご said flat scores 3/3. False alarms on the engine's own verbs barely
move. With 〜こと they fell from 15/278 to 13/278, because they come from
inside the word.

To restore the old behaviour, check out `feat/karaoke`.

## The middle option (branch `feat/karaoke-middle`)

Chosen after the measurement above. Each mora in the sentence has one of
three roles:

| Role | Example | Judged (green/red, verdict, notes) | Counted in the score |
|---|---|---|---|
| The word | た ま ご | yes | yes |
| The mora after the word | で, こ | yes | no |
| The rest of the frame | す, と | no (always shown correct) | no |

The count reads out of the word's own morae, as asked (たまご out of 3). A
wrong drop after the word still turns that mora red. It also keeps the result
from going green and adds 「で」の高さが違います to the pitch-accent line, and
the coach still gives it as a pitch error. Detection matches `feat/karaoke`
(measured below).

## Why feat/karaoke still misses 31 of 122 wrong accents

The same 40-word sample was run on the exact `feat/karaoke` code, in a
separate worktree. In this test the "learner" is the engine saying the wrong
accent. None of the misses came from a rejected alignment or an unmeasurable
accent. They fall into two groups:

**25 of 31: the model voice says the two accents almost the same.**
`engine_sep` is the largest step difference between the engine's own
renditions of the right and the wrong accent, from its per-mora pitch. For
all 25 it is at or below the 2.0 st match tolerance (0.57–1.95 st), so there
is no difference big enough to catch. This is the "known sensitivity limit"
the coach design names, and it is mostly about odaka:

| Pair (target → said) | Misses |
|---|---|
| odaka → heiban | 8 |
| heiban → odaka | 6 |
| nakadaka → odaka | 5 |
| odaka → nakadaka | 3 |
| odaka → atamadaka | 1 |
| nakadaka → atamadaka | 1 |
| nakadaka → nakadaka (other drop) | 1 |

Examples: 川 said heiban (1.72 st apart), 押す said odaka (0.76 st), 用量
said odaka (0.57 st). Two of the 25, both 靴, were reported as an unclear
recording rather than a pitch error.

**6 of 31: the engine does make a difference, but measurement shrinks it.**
The engine's renditions differ by 2.27–2.96 st, just over the tolerance.
After F0 tracking and alignment, the measured deviation is 1.13–2.0 st, just
under it. Cases: 娘 and 足 said atamadaka, 六つ said nakadaka, 現金 with the
drop one mora early, 模様 said odaka, and 数学 said nakadaka.

What would help:
- **Group 1 can't be fixed by scoring.** The test learner is the TTS, so a
  human's wrong accent may well be more distinct than the engine's. That
  needs real learner recordings to settle.
- **Group 2 is sensitive to the tolerance.** At 1.5 st these 6 would
  probably be caught. The coach design measured the 2.0 st point as 74%
  caught with no false alarms, so any change has to be re-measured for false
  alarms first.

## Judging against a range of same-gender voices

### The problem: one reference voice

Every number above uses one engine voice as the learner and another as the
reference. Two natural voices shape the same accent differently, often by
more than the 2.0 st tolerance. So correct speech was flagged whenever the
learner's voice differed from the reference's.

Scoring sharper alignment or smoother pitch didn't fix it:

- **DTW boundaries were not the cause.** The true mora boundaries removed
  almost none of the false alarms.
- **Gaussian smoothing helped only a little.** Smoothing the learner's F0
  over 40 ms cut 男声1's false alarms from 9/30 to 5/30, and caught fewer
  wrong accents.

### What changed

The fix judges each pitch step against all the voices of the learner's
gender:

- **Which voices.** The learner's gender is taken from the reference voice
  they pick (the 女性 / 男性 setting). The voices are then all six female
  ones, or all three male ones.
- **The rule.** A step that falls anywhere in the span those voices produce
  has a deviation of 0. A step outside the span is measured from the nearer
  edge and keeps its sign.
- **The tolerance is unchanged.** It stays at 2.0 st, and the verdict rules
  are untouched.
- **Code:** `_step_ranges` and `score(range_references=...)` in
  `server/agents/score.py`, and `same_gender_style_ids` in
  `server/voices.py`.
- **Cost.** Only the voice the learner hears is synthesized and aligned
  against. The other voices give their pitch plan from `ReferenceAgent.plan`,
  which is `audio_query` plus `mora_data` with no synthesis, and it is cached.

### How it was measured

- **Leave one voice out.** Each of the 9 Nemo voices played the learner in
  turn and was left out of its own range.
- **Data.** 30 held-out verbs (seed 21) with frame こと, every take said at
  the right accent and at every wrong one.
- **Verdict.** Each take got the app's own verdict from `templates.render`,
  so an "alignment uncertain" result is not judged.
- **Scripts:** `range_test.py` and `range_gender.py` in the session
  scratchpad.

### Results at the shipped tolerance (2.0 st)

| Learners | Aligned against | Method | Correct flagged | Wrong caught | No verdict |
|---|---|---|---|---|---|
| women | 女声1 | single voice | 80/180 (44%) | 453/564 (80%) | 3/744 |
| women | 女声1 | range, other 5 female | 24/180 (13%) | 279/564 (49%) | 3/744 |
| men | 女声1 | single voice | 34/90 (38%) | 127/282 (45%) | 194/372 |
| men | a male voice | single voice | 46/90 (51%) | 219/282 (78%) | 1/372 |
| men | a male voice | range, other 2 male | 19/90 (21%) | 186/282 (66%) | 1/372 |

### What else the results showed

1. **Men must be aligned against a male voice.** Against 女声1, 52% of male
   takes got no verdict at all, because the MFCC DTW alignment was
   rejected. Against a male voice, only 1 of 372 did. The existing voice
   setting already gives a male learner a male voice, as long as they pick
   男性.
2. **A range over all 8 other voices is a little better for women.** At an
   equal false-alarm rate it caught more wrong accents: 13% flagged and 58%
   caught at 1.0 st, against 13% and 49% for the female-only range at
   2.0 st. Same-gender was chosen anyway, by product decision. For men the
   two methods tie.
3. **Smoothing adds nothing once the range is used.** It was left out.
4. **In the app the learner is not one of the voices,** so nothing is left
   out. Women get the full 6 voices and men all 3, one more than in the
   test. The range is slightly wider, so the false-alarm rate should come
   out a little under the figures above.


## Learner pitch smoothing (20 ms) on top of the same-gender range

The learner's F0 is now smoothed before each mora's pitch is read:
`analyze.smooth_f0`, used in `score._measure_mora`.

- **Method.** A Gaussian over sigma 20 ms, applied in semitones. Interior
  dropouts shorter than 80 ms are bridged.
- **Raw contour still decides voicing.** Whether a mora is voiced, and every
  devoicing call, still come from the raw contour. So bridging a gap cannot
  hide a whispered vowel. `test_smoothing_never_hides_a_devoiced_mora`
  pins this.

Measured through the app's own scorer: same-gender range, 30 held-out verbs,
leave-one-voice-out, tolerance 2.0 st.

| Smoothing | Women: correct flagged / wrong caught | Men: correct flagged / wrong caught |
|---|---|---|
| none | 13% / 49% | 21% / 66% |
| **20 ms (shipped)** | **12% / 49%** | **20% / 65%** |
| 40 ms | 10% / 45% | 29% / 68% |

The gain is small. Most of the cross-voice false alarms were already
removed by the range itself. 40 ms was rejected because it blurs a real
accentual drop across the mora boundary: a 4 st fall shrinks to about
3.4 st on a 140 ms mora. That raised men's false alarms.

The rejected male-character experiment is documented on branch
`feat/male-character-voices`, in
`docs/reports/2026-11-22-male-character-voices.md`.
