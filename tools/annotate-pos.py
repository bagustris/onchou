#!/usr/bin/env python3
"""Add `wordClass` and `pos` fields to data/words.json.

One-time build step, re-run manually when the vocabulary changes, and its
output is committed -- the same convention `tools/build-words.js` follows.
Runtime code reads only the committed `data/words.json`; neither the browser
nor the server ever runs a tagger.

    pip install fugashi unidic-lite
    python tools/annotate-pos.py

Two fields, for two different readers:

- `wordClass` is what the word *is*, for learners and for whoever adds words:

    noun      名詞, 代名詞, counters and noun-like suffixes (お客さん, 一つ)
    verb-u    五段 (godan) verbs: 書く, 違う, 回る
    verb-ru   一段 (ichidan) verbs: 食べる, 起きる -- including passive and
              causative forms such as 含まれる, which conjugate as ichidan
    verb-irr  する / 来る and their compounds: 持って来る
    adj-i     い-adjectives: 安い, 欲しい, つまらない
    adj-na    な-adjectives: 静か, 安全, 積極的
    adj-pre   連体詞, prenominal only: 大きな, 小さな
    adv       副詞, and adverbial phrases ending in a particle: 少し, 先に
    expr      set expressions: 初めまして

- `pos` is the carrier-frame key the server validates and the client sends
  (server/accent.py FRAMES, js/coach.js FRAMES). It is derived from
  `wordClass` and only distinguishes what the frames need:

    verb        (verb-u, verb-ru, verb-irr)  ->  〜こと   食べること
    prenominal  (adj-pre)                    ->  〜こと   大きなこと
    other       (everything else)            ->  〜です   肉です, 静かです

  〜です after a dictionary-form verb or after 大きな is not Japanese, which
  is why those classes need a different frame.

The tagger reads the kanji surface, so a few entries need help, all of it
written down here rather than hand-edited into the JSON:

- A dictionary-form verb always ends in an u-row kana. Requiring the
  *reading* to end in one rejects nouns built on verb stems, which the tagger
  calls verbs (お守り, 受取り, 通行止め).
- Passive and causative forms (含まれる, 知らせる) tag as verb + 助動詞. They are
  ichidan verbs in their own right, and the old two-way annotation framed
  them with です -- 「ふくまれるです」.
- OVERRIDES lists the handful the tagger simply misreads.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORDS = ROOT / "data" / "words.json"

U_ROW = set("うくぐすずつづぬふぶぷむゆる")

WORD_CLASSES = (
    "noun", "verb-u", "verb-ru", "verb-irr",
    "adj-i", "adj-na", "adj-pre", "adv", "expr",
)

# Entries the tagger gets wrong, keyed by surface form. Each one was checked
# by hand; keep the reason next to it.
OVERRIDES = {
    "処方せん": "noun",       # せん is read as the negative auxiliary ん
    "急に": "adv",            # tags as 急 + だ's continuative に
    "詰まらない": "adj-i",    # verb + ない, but used and conjugated as an い-adjective
    "初めまして": "expr",     # a greeting, not a verb form
    "合わせて": "expr",       # te-form used as a conjunction ("in total")
    "ご存じ": "noun",         # honorific noun (ご存じです), not a サ変 verb
}

# UniDic conjugation types (cType prefix) -> verb class.
VERB_TYPES = {
    "五段": "verb-u",
    "上一段": "verb-ru",
    "下一段": "verb-ru",
    "カ行変格": "verb-irr",
    "サ行変格": "verb-irr",
}

# Noun subtypes UniDic marks as usable as な-adjectives (安全, 下手, 失礼).
NA_CAPABLE = {"形状詞可能", "サ変形状詞可能"}


def word_class(tagger, word: str, reading: str) -> str:
    if word in OVERRIDES:
        return OVERRIDES[word]
    tokens = list(tagger(word))
    if not tokens:
        return "noun"
    last = tokens[-1].feature
    ctype = (last.cType or "").split("-")[0]
    verb_shaped = bool(reading) and reading[-1] in U_ROW

    if last.pos1 == "動詞":
        if verb_shaped and ctype in VERB_TYPES:
            return VERB_TYPES[ctype]
        return "noun"   # a noun built on a verb stem: お守り, 係り
    if last.pos1 == "助動詞":
        # 含まれる / 知らせる: a verb plus passive or causative れる/せる, which
        # conjugate as ichidan.
        has_verb = any(t.feature.pos1 == "動詞" for t in tokens[:-1])
        if has_verb and verb_shaped and reading.endswith("る"):
            return "verb-ru"
        return "noun"
    if last.pos1 == "形容詞":
        return "adj-i"
    if last.pos1 == "形状詞":
        return "adj-na"
    if last.pos1 == "接尾辞" and last.pos2 == "形状詞的":
        return "adj-na"   # 積極的, 伝統的
    if last.pos1 == "連体詞":
        return "adj-pre"
    if last.pos1 == "副詞":
        return "adv"
    if last.pos1 == "助詞":
        # 先に, 一度も, 心から: adverbial phrases. 何か / 誰か are pronouns.
        return "noun" if last.pos2 == "副助詞" else "adv"
    if last.pos1 == "感動詞":
        return "expr"
    if last.pos1 == "名詞" and last.pos3 in NA_CAPABLE:
        return "adj-na"
    # 名詞, 代名詞, counters, noun-like suffixes (さん, 様), prefixes.
    return "noun"


def frame_key(cls: str) -> str:
    """The `pos` value server/accent.py's FRAMES is keyed by."""
    if cls.startswith("verb-"):
        return "verb"
    if cls == "adj-pre":
        return "prenominal"
    return "other"


def main() -> int:
    try:
        import fugashi
    except ImportError:
        print("fugashi is required: pip install fugashi unidic-lite", file=sys.stderr)
        return 1

    entries = json.loads(WORDS.read_text(encoding="utf-8"))
    tagger = fugashi.Tagger()

    classes: Counter[str] = Counter()
    for entry in entries:
        cls = word_class(tagger, entry["word"], entry["reading"])
        assert cls in WORD_CLASSES, cls
        entry["wordClass"] = cls
        entry["pos"] = frame_key(cls)
        classes[cls] += 1

    # Compact separators keep the file close to the size build-words.js
    # produced; it is precached by the service worker, so it should not grow
    # for no reason.
    WORDS.write_text(
        json.dumps(entries, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print(f"annotated {len(entries)} entries:")
    for cls in WORD_CLASSES:
        print(f"  {cls:<9} {classes[cls]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
