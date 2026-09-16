#!/usr/bin/env python3
"""Add a `pos` field to data/words.json, so each word gets a grammatical frame.

One-time build step, re-run manually when the vocabulary changes, and its
output is committed -- the same convention `tools/build-words.js` follows.
Runtime code reads only the committed `data/words.json`; neither the browser
nor the server ever runs a tagger.

    pip install fugashi unidic-lite
    python tools/annotate-pos.py

Why this exists: every word is practised inside a carrier frame, and the
frame has to be grammatical. `<noun>です` is fine, and so is
`<i-adjective>です`, but `<dictionary-form verb>です` is not Japanese. Verbs
need their own frame, so the build has to know which entries are verbs.

Only two classes are distinguished, because only two frames exist. Anything
finer would be unused precision.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORDS = ROOT / "data" / "words.json"

# A dictionary-form Japanese verb always ends in an u-row kana. This guards
# against the tagger, which reads the kanji surface and mislabels compounds
# built on verb stems -- お守り (a charm, a noun) tags as 動詞 because 守り is
# one. Requiring the *reading* to end in an u-row kana rejects those without
# needing the tagger to be smarter.
U_ROW = set("うくぐすずつづぬふぶぷむゆる")


def classify(tagger, word: str, reading: str) -> str:
    """"verb" or "other" -- the only distinction any frame depends on."""
    if not reading or reading[-1] not in U_ROW:
        return "other"
    tokens = list(tagger(word))
    if not tokens:
        return "other"
    return "verb" if tokens[-1].feature.pos1 == "動詞" else "other"


def main() -> int:
    try:
        import fugashi
    except ImportError:
        print("fugashi is required: pip install fugashi unidic-lite", file=sys.stderr)
        return 1

    entries = json.loads(WORDS.read_text(encoding="utf-8"))
    tagger = fugashi.Tagger()

    counts = {"verb": 0, "other": 0}
    for entry in entries:
        pos = classify(tagger, entry["word"], entry["reading"])
        entry["pos"] = pos
        counts[pos] += 1

    # Compact separators keep the file close to the size build-words.js
    # produced; it is precached by the service worker, so it should not grow
    # for no reason.
    WORDS.write_text(
        json.dumps(entries, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    total = len(entries)
    print(f"annotated {total} entries: "
          f"{counts['verb']} verb, {counts['other']} other "
          f"({counts['verb'] / total * 100:.1f}% verbs)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
