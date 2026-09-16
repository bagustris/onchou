# onchou (音調) — Japanese Pitch-Accent Trainer

A static, browser-only trainer for Japanese pitch accent: shows a word with
its target high/low pitch pattern (as a dot-and-line diagram, the same
convention [kotoba](https://github.com/bagustris/kotoba) and
[jlpt](https://github.com/bagustris/jlpt) already use to *display* pitch
accent), lets you hear a reference pronunciation via the browser's built-in
Japanese TTS voice, then records your own attempt via the microphone,
extracts its pitch contour client-side, and shows how your per-mora
high/low pattern compares to the target — no server, no ML model.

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
run.

## Data

`vendor/kanji-data/compounds/accents_kanjium.txt` is vendored pitch-accent
data from the [Kanjium](https://github.com/mifunetoshiro/kanjium) project
(via [kanji-data](https://github.com/bagustris/kanji-data) — see that
repo's `CREDITS.md` for the licensing/attribution caveat). `data/words.json`
— the flat `{word, reading, accentNum, pos}` list the app actually reads at
runtime — is generated from it by the one-time build script
`tools/build-words.js` (re-run manually when source vocab changes, not part
of the runtime app); see the design spec's "Data" section for the exact
build steps.

The `pos` field is added afterwards by `tools/annotate-pos.py`, which tags
each entry as `verb` or `other` so the coach can pick a grammatical carrier
sentence. It needs `pip install fugashi unidic-lite`, runs once, and its
output is committed — neither the browser nor the server ever runs a tagger:

```bash
python tools/annotate-pos.py
```

## The coach (optional)

The browser can extract a pitch contour, but it cannot know which morae
should devoice, cannot segment morae by anything better than equal time
slots, and cannot guarantee the reference voice is saying the accent you are
being scored against. The coach fixes all three, and is entirely optional:
with no server reachable, the app behaves exactly as it always has.

### What it adds

- **Practice in sentences, not bare words.** Each word is elicited inside a
  carrier frame chosen by its part of speech: 肉 is practised as `にくです`,
  食べる as `食べるから`, since `食べるです` is not Japanese. The word plus the
  following mora is scored; the rest is spoken so the prosody is natural.
  That mora is what separates heiban from odaka, and what gives an accent
  whose drop lands on a devoiced mora somewhere to fall.
- **VOICEVOX Nemo reference audio**, male or female, synthesized at the
  accent from `data/words.json` rather than at whatever the voice would have
  guessed.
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
credit. Crediting it is a licence condition, not a courtesy.

Pitch-accent data comes from [Kanjium](https://github.com/mifunetoshiro/kanjium)
(see above for the attribution caveat). The feedback model is Qwen3-1.7B,
Apache-2.0. The VOICEVOX engine is LGPL-3.0 dual-licensed.

## Privacy

The static app sends nothing anywhere. With the coach enabled, your recording
is uploaded to whatever server you pointed it at, analysed, and not stored.

The language model runs in that same container and never receives your audio.
It does receive what the analysis derived from it: the word and its reading,
the carrier sentence, the kana of each mora, the measured high/low pattern,
and the recognised phonemes when speech recognition is on.
