---
title: onchou
emoji: 音
colorFrom: indigo
colorTo: pink
sdk: docker
app_port: 7860
pinned: false
short_description: Japanese pitch-accent trainer with VOICEVOX Nemo feedback
---

# onchou 音調

A Japanese pitch-accent trainer. Say a word, and it tells you where your
pitch actually dropped compared with where it should have.

This Space runs the whole app: the trainer interface, a VOICEVOX Nemo voice
for the reference pronunciation, the acoustic comparison, and a small local
language model that writes the feedback.

## How it works

1. You get a word and its correct accent pattern, drawn as a dot diagram.
2. Press play to hear it in a natural male or female voice.
3. Record yourself, or upload an audio file.
4. Your recording is aligned against the reference so each mora can be
   compared individually, and you get per-mora feedback.

You are asked to say a short sentence rather than the bare word: 肉 becomes
にくです, 食べる becomes 食べるから. Say the whole thing. Only the word and the
mora right after it are scored, and that extra mora is the point: heiban and
odaka words are identical across the word itself and differ only in what
follows, so without it there is nothing to measure.

## First load

This Space sleeps when idle. The first request after a nap takes 30-60
seconds to wake the container and load the voice models, and the app shows a
waking state until it is ready. If the engine never comes up, the app falls
back to your browser's own Japanese voice and its offline scoring, so it
still works.

## Privacy

Your recording is sent to this Space to be analysed and is not stored.

The language model that writes the feedback runs inside this container and
never receives your audio. It does receive what the analysis derived from it:
the word and its reading, the sentence you were asked to say, the kana of each
mora, the high/low pattern measured against the model, and, when speech
recognition is on, the phonemes it heard.

## Credits

Reference audio is generated with **VOICEVOX Nemo**, whose voices are
character-free and whose terms permit this use with credit.

Pitch-accent data comes from the
[Kanjium](https://github.com/mifunetoshiro/kanjium) project.

The feedback model is Qwen3-1.7B (Apache-2.0).

Source: <https://github.com/bagustris/onchou>
