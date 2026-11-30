# onchou (音調) — Japanese Pitch-Accent Trainer

A static, browser-only trainer for Japanese pitch accent: shows a word with
its target high/low pitch pattern (as a dot-and-line diagram, the same
convention [kotoba](https://github.com/bagustris/kotoba) and
[jlpt](https://github.com/bagustris/jlpt) already use to *display* pitch
accent), lets you hear a reference pronunciation via the browser's built-in
Japanese TTS voice, then records your own attempt via the microphone,
extracts its pitch contour client-side, and shows how your per-mora
high/low pattern compares to the target.

That remains true of the app itself, which still runs entirely in the
browser and still deploys to GitHub Pages unchanged.

Plain HTML/CSS/JS, no framework, no build step — designed to run as-is on
GitHub Pages, matching the shape of its sibling apps
([kanji-drill](https://github.com/bagustris/kanji-drill),
[kotoba](https://github.com/bagustris/kotoba),
[jlpt](https://github.com/bagustris/jlpt),
[jed](https://github.com/bagustris/jed),
[wanikanji](https://github.com/bagustris/wanikanji)).

Optionally, it also ships a **pronunciation coach**: a server that speaks the
reference with a natural VOICEVOX Nemo voice, aligns your recording against
it mora by mora, and explains what to fix. The static app is unchanged when
the coach is absent — see [The coach](#the-coach-optional) below.

Design specs:
[the static app](docs/superpowers/specs/2026-09-04-onchou-pitch-accent-trainer-design.md)
and [the coach](docs/superpowers/specs/2026-09-16-onchou-tts-coach-design.md).

## Status

Implemented: data vendoring and the `tools/build-words.js` build step, the
PWA shell and shared styling, the quiz UI, the pitch-detection pipeline, and
`js/app.js`'s wiring of all of it together (see the design spec for the full
plan, and `CLAUDE.md` for the module breakdown).

## Running locally

Data is loaded via `fetch()`, so opening `index.html` directly (`file://`)
will fail to load quiz data — always serve it:

```bash
python3 -m http.server 8000
```

Then open `http://localhost:8000/`. Recording requires microphone
permission and works best served over `localhost` or HTTPS (browsers
generally block `getUserMedia` on plain HTTP for any other origin).

There is no build, lint, or type-check command — there's no toolchain to
run. For using trained models, the user should check their permission 
to use the models and ensure they are compatible with their intended use case.  

## Data

`vendor/kanji-data/compounds/accents_kanjium.txt` is vendored pitch-accent
data from the [Kanjium](https://github.com/mifunetoshiro/kanjium) project
(via [kanji-data](https://github.com/bagustris/kanji-data) — see that
repo's `CREDITS.md` for the licensing/attribution caveat). `data/words.json`
— the flat `{word, reading, accentNum, pos, wordClass}` list the app actually reads at
runtime — is generated from it by the one-time build script
`tools/build-words.js` (re-run manually when source vocab changes, not part
of the runtime app); see the design spec's "Data" section for the exact
build steps.

`tools/annotate-pos.py` then adds two fields to every entry. It needs
`pip install fugashi unidic-lite`, runs once, and its output is committed.
Neither the browser nor the server ever runs a tagger.

```bash
python tools/annotate-pos.py
```

- **`wordClass`** is what the word is:

  | wordClass | Meaning | Examples | Carrier sentence |
  |---|---|---|---|
  | `noun` | nouns, pronouns, counters, お〜さん | 肉, 私, 一つ | 肉**です** |
  | `verb-u` | godan verbs | 書く, 違う | 書く**こと** |
  | `verb-ru` | ichidan verbs, incl. passive/causative forms | 食べる, 含まれる | 食べる**こと** |
  | `verb-irr` | する / 来る and compounds | 持って来る | 持って来る**こと** |
  | `adj-i` | い-adjectives | 安い, 欲しい | 安い**です** |
  | `adj-na` | な-adjectives | 静か, 安全 | 静か**です** |
  | `adj-pre` | prenominal adjectives | 大きな, 小さな | 大きな**こと** |
  | `adv` | adverbs and adverbial phrases | 少し, 先に | 少し**です** |
  | `expr` | set expressions | 初めまして | 初めまして**です** |

- **`pos`** is the key the server uses to pick the carrier sentence: `verb`,
  `prenominal` or `other`. It is derived from `wordClass`, so never edit it
  by hand.

**Adding words.** Add entries with `word`, `reading` and `accentNum`, then
re-run `python tools/annotate-pos.py`. Check what it printed for your words.
The tagger reads the kanji, so if it gets one wrong, add the word to
`OVERRIDES` in that script with the right class and a one-line reason,
rather than editing the JSON. `server/tests/test_accent.py` and
`js/__tests__/coach-test.js` fail if any entry lacks a valid `wordClass` or
its `pos` disagrees with it.

`expr` entries still get です, which is not natural for every expression
(初めましてです). There are only two, and a better frame for them is open.

## Natural voice with no server

The app can serve a natural VOICEVOX voice, the pitch-accent mode and the
same-gender pitch range as plain static files. This works on GitHub Pages
with no server: the voices are pre-generated once and committed under
`data/refs/`.

```bash
docker run -d -p 127.0.0.1:50121:50121 voicevox/voicevox_nemo_engine:cpu-latest
VOICEVOX_URL=http://127.0.0.1:50121 python tools/build-references.py
```

The build takes about half an hour for all 1,924 sentences and needs
`ffmpeg`. It resumes if it is interrupted. Re-run it whenever
`data/words.json`, the carrier frames or the engine change. It writes:

- an MP3 of every sentence in one female and one male voice, about 5 KB each;
- per-word timing, devoicing and the pitch plan of all nine voices;
- a manifest listing which words have a devoiced mora.

Other speech rates reuse the same clip. The browser speeds it up or slows it
down without changing the pitch, and the pitch-accent timeline scales with it.

When `data/refs/` is present, the pitch-accent mode runs entirely on your device. The
panel beside the card (below it on a phone) holds the quick choices:

- **あなたの声 / Your voice, ♀ or ♂.** The pitch range is built from all the
  voices of this type, six female or three male. You are judged against
  how those voices say the word, not against one voice.
- **お手本の声 / Model voice, ♀ or ♂.** The voice you hear. It is
  independent of your own, so a man can practise with the female model and
  still be judged against the male voices.
- **無声化 / Devoicing drill, 2, 3, 4 or 5+ morae.** Practise only words
  with a whispered vowel, at that length. Each button shows how many words
  it covers. The whispered kana are dotted in the reading. すべて returns to
  your practice level.

Turning pitch-accent mode off returns to the original bare-word mode with the
browser's own voice.

## The coach (optional)

The browser can extract a pitch contour, but it cannot know which morae
should devoice, cannot segment morae by anything better than equal time
slots, and cannot guarantee the reference voice is saying the accent you are
being scored against. The coach fixes all three, and is entirely optional:
with no server reachable, the app behaves exactly as it always has.

### Pitch-accent mode and speech rate

With the coach on, Record becomes a guided take. After a short count-in, the
sentence's hiragana lights up mora by mora at the model's own pace. Your
live pitch is drawn over the model's pitch bars, and each moment turns green
or red as you speak. A time bar runs from just before the model starts to
just after it ends, and the take stops by itself. The coach then scores it
as usual and adds whether you started early or late, or spoke too slowly or
too fast. Turn it off in Settings to record freely.

The speech-rate setting (0.25×–1.25×) slows down or speeds up the model
voice (rendered by VOICEVOX at that speed when the coach server is
reachable, else the 1.0× clip time-stretched by the browser), and every timing tolerance scales with it. See
`docs/superpowers/specs/2026-11-22-onchou-karaoke-design.md`.

### Using the pitch-accent mode, step by step

The screenshots below are from the real coach and VOICEVOX engine. The
"learner" was the engine's own voice saying 卵 (たまご, nakadaka), fed in as
the microphone. [Step 6](#6-a-mistake) shows a mistake: 猫 (ねこ, atamadaka)
said with a flat accent.

#### 1. Start the engine and the server

With Docker, `docker compose up app` runs everything (see
[Running it](#running-it)). To run the server directly instead, start only
the engine in Docker:

```bash
docker run -d -p 127.0.0.1:50121:50121 voicevox/voicevox_nemo_engine:cpu-latest
VOICEVOX_URL=http://127.0.0.1:50121 ENABLE_JUDGE=0   python -m uvicorn server.app:app --host 127.0.0.1 --port 7860
```

`ffmpeg` must be on `PATH`, because browsers record WebM, which the server
cannot read without it (Windows: `winget install Gyan.FFmpeg`).
`ENABLE_JUDGE=0` skips the language model and uses the built-in feedback
templates, which is faster to start.

Open `http://localhost:7860/`. Use `localhost`, not `127.0.0.1` or a LAN
address: browsers only allow the microphone on `localhost` or HTTPS.

#### 2. Turn on the coach

Open Settings (☰, top left) and turn on **発音コーチ (coach)**. It is off by
default because it sends your recording to the server.
**ピッチアクセントモード (pitch-accent mode)** is on by default and appears once the coach is
reachable. **話す速さ (speech rate)** slows the model down for practice, and
the pitch-accent mode's timing tolerances widen with it.

<img src="img/01-settings.png" alt="Settings panel with the coach, pitch-accent mode and speech-rate settings" width="320">

#### 3. Listen to the model

The target diagram shows the whole sentence you will say, with its kana:
- **Solid dots** are the word. They are judged and counted.
- **The hollow dot** is the syllable right after the word, here で. It is
  judged but not counted, because it is the only place heiban and odaka
  differ.
- **The faded dashed part**, here す, is never judged.

Press **▶ Play** to hear the model.

<img src="img/02-word-card.png" alt="Word card for 卵 with the target diagram たまごです" width="320">

#### 4. Record and read along

Press **Record**, or Space. A 3-2-1 count-in appears over the pitch-accent panel,
then the cursor starts moving.

<img src="img/03-countin.png" alt="Pitch-accent panel during the count-in" width="400">

Read the hiragana as each one lights up. The grey bars are the model's pitch
for each syllable, each as tall as the allowed tolerance. As you speak, your
pitch is drawn as dots, and the bar fills **green** where you are on target
and **red** where you are not. What is judged is the *step* from one
syllable to the next, so your voice range does not matter. The striped ends
of the time bar are the tolerance before and after the model's speech, and
the take stops by itself at the end.

<img src="img/04-live.png" alt="Pitch-accent panel mid-sentence, bars filling green" width="400">

#### 5. Read the result

The pitch-accent line gives how many of the word's syllables you got right, out of
all of them, and your timing. たまご is always out of 3. Two right reads 2/3,
never 2/2, and a syllable you never reached counts against you. A syllable
that should be whispered (devoiced), or the small っ, is right when you keep it
quiet.

The syllable after the word is still checked. If its pitch is wrong, it
turns red and the line adds 「で」の高さが違います ("the pitch on で is off"),
but the count stays out of 3. Below it, the coach gives the detailed verdict,
measured against the model after lining your recording up with it.
**⇄ Compare** plays the model and then your take.

<img src="img/05-result.png" alt="Result: 100%, 3 of 3 morae, with the coach's verdict" width="320">

#### 6. A mistake

猫 (ねこ) is atamadaka, so the pitch falls after ね. Said flat instead, the
fall into こ is missing. こ turns red on its bar and in the lyric line, the
pitch-accent mode reads 1 of 2, and the coach says the pitch stayed level where the
model falls. です stays green, because it is always treated as correct.

<img src="img/06-mistake.png" alt="Result for a flat reading of ねこ: こ red, 1 of 2 morae" width="320">

A mistake can also sit just after the word. 卵 (たまご) said flat keeps its
three syllables at the model's level, so the count reads 3/3. But the drop
should land on で, and it doesn't, so で turns red, the pitch-accent line adds
「で」の高さが違います, and the coach says the pitch stayed level where the
model falls. The syllable after the word is checked, but it is not part of
the count.

<img src="img/07-after-word.png" alt="たまご said flat: 3 of 3 morae, but で red and flagged" width="320">

**Pick the reference voice that matches your own voice type.** The 女性 /
男性 setting does two things. You hear that voice, and your attempt is lined
up against it. You are also judged against every voice of that type: each
rise or fall between syllables passes if it falls anywhere within what those
voices do, give or take 2 semitones. That is all six female voices, or all
three male ones. Two natural voices often shape the same accent differently,
so judging against one of them flagged correct speech far too often.
Your pitch is also lightly smoothed, over 20 ms, before it is measured.
This takes out the small frame-to-frame wobble every voice has.

**Not every wrong accent shows up.** This test used the engine's voices,
each one in turn playing the learner and left out of its own range. About 1
in 2 wrong accents were caught. Correct speech was flagged 13% of the time
for women and 21% for men. Against a single voice, those rates were 44% and
51%. Most misses are cases where the voices themselves say the two accents
almost the same way, mainly heiban against odaka. The design doc has the
details.

### What it adds

- **Practice in sentences, not bare words.** Each word is elicited inside a
  carrier frame chosen by its word class (`wordClass` in `data/words.json`:
  noun, verb-u, verb-ru, verb-irr, adj-i, adj-na, adj-pre, adv, expr). 肉 is
  practised as `にくです`, 食べる as `食べること` and 大きな as `大きなこと`,
  since `食べるです` and `大きなです` are not Japanese. Only the word is
  counted in the score. The syllable right after it is still judged, because
  it is the only place heiban and odaka differ, and the rest of the frame is
  spoken so the prosody is natural.
- **VOICEVOX Nemo reference audio**, male or female, synthesized at the
  accent from `data/words.json` rather than at whatever the voice would have
  guessed. You are judged against every voice of the type you pick, not
  just the one you hear.
- **Alignment-based scoring.** Your recording is matched against the
  reference with DTW over MFCCs, which transfers the reference's known mora
  boundaries onto your timeline. Because MFCCs describe vowel quality rather
  than pitch, this stays correct even when your accent is wrong, which is
  exactly when it matters.
- **Devoicing feedback**, using VOICEVOX's own ground truth (it upper-cases
  a devoiced vowel) plus a devoicing-aware recogniser on your attempt.
- **Speech recognition** that marks devoicing directly, so the coach can also
  tell you when you said the wrong sound, not only the wrong pitch.
- **Uploading a file** as well as recording, scored the same way.
- **Feedback in words**, from a small local language model. It phrases the
  result; it does not decide it. The verdict is measured, and the model is
  handed the conclusion and asked to express it, so it cannot talk itself
  into a wrong correction.

### What it deliberately does not say

It will not tell you which accent pattern *you* produced. Recovering that
from pitch is only about 58% reliable, because the synthesizer's own prosody
spreads the fall across several morae rather than placing it on one. Being
wrong two times in five about something stated confidently is worse than not
saying it.

Instead it compares your pitch against the reference mora by mora. That
catches roughly 74% of wrong accents and, in measurement, has never flagged a
correct attempt. The target pattern shown on the diagram still comes from
Kanjium, where it is authoritative.

### Running it

```bash
docker compose up app          # everything in one container
docker compose --profile split up   # engine as a separate service
```

Then open `http://localhost:7860/`. Turn the coach on in Settings; it is off
by default because it sends your recording off the device.

To deploy as a Hugging Face Space:

```bash
tools/deploy-space.sh <user>/<space-name>
```

The Space's front matter lives in `space/README.md` and is swapped in by
that script, so this README stays readable on GitHub.

### Tests

```bash
python server/tests/test_accent.py     # notation + cross-check vs the browser
python server/tests/test_pipeline.py   # alignment, scoring, feedback
python server/tests/test_reference.py  # accent override + orchestrator
python server/tests/test_api.py        # endpoint validation, no engine needed
for f in js/__tests__/*-test.js; do node "$f"; done

# Against a real engine (skips when none is running)
docker run -d -p 127.0.0.1:50121:50121 voicevox/voicevox_nemo_engine:cpu-latest
VOICEVOX_URL=http://127.0.0.1:50121 python server/tests/test_live_engine.py
```

No test framework, matching the rest of the repo.

### Devoicing-aware speech recognition

The coach uses
[ASR_JA_Vowel_Devoicing](https://github.com/Rudy-Ong/ASR_JA_Vowel_Devoicing),
a Conformer that emits devoicing directly as upper-case `I`/`U`. It is a
100 MB checkpoint, fetched at image build time.

The two systems share an alphabet, which is what makes this cheap: VOICEVOX
returns phonemes in the OpenJTalk inventory and marks a devoiced vowel by
upper-casing it, and the phone3 tokenizer uses the same inventory and the
same convention. Reference and hypothesis compare directly, with no kana
round-trip, and that repo's `scripts/devoicing_eval.py` aligner is reused
unchanged to map recognised phones back onto morae. Build with
`--build-arg WITH_ASR=0` to leave it out; the coach then falls back to an
acoustic devoicing test and says nothing about which sounds you made.

**Expect it to be weaker here than its headline number.** The published
2.61% phone error rate is on JSUT's own domain: read speech from a single
speaker. Fed the synthesizer's own audio, which is a perfect performance by
construction, it still differs from the expected phones by a median of 30%
of the utterance. Two consequences, both deliberate:

- Its devoicing opinion is used only where it agrees on which vowel it heard.
  A misheard vowel carries no information about voicing, and trusting it
  anyway reports a correctly devoiced す as voiced.
- It only claims you said the wrong thing when more than three quarters of the
  utterance differs. Tighter thresholds accused known-correct attempts: one
  third accused 8 of 25, one half accused 2 of 30. At that bar it catches
  grossly different speech, not a subtly mispronounced sound.

Fine-tuning a multi-speaker model such as kotoba-whisper against phone3-style
targets remains the longer-term fix.

## Credits

Reference audio is generated with **VOICEVOX Nemo**, whose voices are
character-free and whose terms permit commercial and non-commercial use with
credit. Crediting it is a licence condition, not a courtesy. The pre-generated
clips in `data/refs/` are VOICEVOX Nemo output, so the page credits it in
the side panel and in the About section.

Pitch-accent data comes from [Kanjium](https://github.com/mifunetoshiro/kanjium)
(see above for the attribution caveat). The feedback model is Qwen3-1.7B,
Apache-2.0. The VOICEVOX engine is LGPL-3.0 dual-licensed.

Real-time pitch in the pitch-accent mode uses [aubio](https://aubio.org/)
(GPL-3.0-or-later) through the [aubiojs](https://github.com/qiuxiang/aubiojs)
WebAssembly build (MIT), vendored in `third-party/aubiojs/`. Read its
`NOTICE.md` before distributing: removing that folder is supported and falls
back to onchou's own pitch estimator.

## Privacy

The static app sends nothing anywhere. With the coach enabled, your recording
is uploaded to whatever server you pointed it at, analysed, and not stored.

The language model runs in that same container and never receives your audio.
It does receive what the analysis derived from it: the word and its reading,
the carrier sentence, the kana of each mora, the measured high/low pattern,
and the recognised phonemes when speech recognition is on.
