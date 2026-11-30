#!/usr/bin/env python3
"""Pre-generate every word's VOICEVOX reference as static files in data/refs/.

The app runs entirely in the browser on a static host such as GitHub Pages.
Docker is needed only here, once, at build time; the output is committed,
in the same spirit as tools/build-words.js. Nothing runs a server when the
app is used.

    docker run -d -p 127.0.0.1:50121:50121 voicevox/voicevox_nemo_engine:cpu-latest
    VOICEVOX_URL=http://127.0.0.1:50121 python tools/build-references.py

Needs ffmpeg on PATH (mp3 encoding). Re-run it whenever data/words.json, the
carrier frames (server/accent.py) or the engine version change. Words whose
files already exist are skipped, so an interrupted run resumes; pass --force
to rebuild everything.

Output, per word key `<reading>.<accentNum>.<frame>` (frame `desu` or `koto`):

  data/refs/audio/f/<key>.mp3   the sentence in the female reference voice
  data/refs/audio/m/<key>.mp3   the sentence in the male reference voice
  data/refs/detail/<key>.json   per-mora timing, devoicing and pitch for both
                                reference voices, plus the pitch plan of every
                                voice of each gender -- the range each pitch
                                step is judged against (js/karaoke.js)
  data/refs/manifest.json       voices, engine version, and which words have
                                a devoiced mora (the devoicing shortcuts)

Only speed 1.0 is rendered. The browser plays other speeds with pitch-
preserving playbackRate and scales the timeline to match, which is what
VOICEVOX's speedScale does to the durations anyway.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.accent import frame_for, mora_count  # noqa: E402
from server.agents.reference import ReferenceAgent  # noqa: E402
from server.cache import ReferenceCache  # noqa: E402
from server.config import Config  # noqa: E402
from server.engine import VoicevoxEngine  # noqa: E402
from server.voices import describe_voices  # noqa: E402

WORDS = ROOT / "data" / "words.json"
OUT = ROOT / "data" / "refs"
# The two voices the learner can hear. Every other voice of the same gender
# contributes only its pitch plan to the range.
HEARD = {"female": 10005, "male": 10001}   # 女声1, 男声1
FRAME_KEYS = {"です": "desu", "こと": "koto"}
MORA_FIELDS = ("kana", "consonant", "vowel", "devoiced", "is_particle", "is_scored")
TIME_FIELDS = ("start_s", "vowel_start_s", "end_s")
CONCURRENCY = 4


def word_key(reading: str, accent_num: int, pos: str | None) -> str:
    """Same rule as StaticRefs.keyFor in js/static-refs.js."""
    return f"{reading}.{accent_num}.{FRAME_KEYS[frame_for(pos)]}"


def _round(value, places=3):
    return None if value is None else round(float(value), places)


def compact(reference) -> dict:
    """The fields js/karaoke.js and the target diagram read, rounded."""
    return {
        "reading": reference.reading,
        "carrier_text": reference.carrier_text,
        "accent_num": reference.accent_num,
        "accent_type": reference.accent_type,
        "style_id": reference.style_id,
        "scored_moras": reference.scored_moras,
        "duration_s": _round(reference.duration_s),
        "speed": 1.0,
        "moras": [
            {
                **{f: getattr(m, f) for f in MORA_FIELDS},
                **{f: _round(getattr(m, f)) for f in TIME_FIELDS},
                "rel_semitones": _round(m.rel_semitones, 2),
            }
            for m in reference.moras
        ],
    }


def encode_mp3(wav: bytes, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "wav", "-i", "pipe:0",
         "-ac", "1", "-ar", "24000", "-codec:a", "libmp3lame", "-b:a", "40k", str(path)],
        input=wav, check=True,
    )


async def build_word(agent, entry, groups, force) -> tuple[str, list[int]]:
    reading, accent, pos = entry["reading"], entry["accentNum"], entry["pos"]
    key = word_key(reading, accent, pos)
    detail_path = OUT / "detail" / f"{key}.json"
    audio = {g: OUT / "audio" / g[0] / f"{key}.mp3" for g in HEARD}
    if not force and detail_path.exists() and all(p.exists() for p in audio.values()):
        detail = json.loads(detail_path.read_text(encoding="utf-8"))
        return key, detail["devoiced"]

    voices, ranges = {}, {}
    for gender, heard in HEARD.items():
        built = await agent.build(reading, accent, heard, pos)
        await asyncio.to_thread(encode_mp3, built.wav, audio[gender])
        voices[gender] = compact(built.reference)
        rels = [[m.rel_semitones for m in built.reference.moras]]
        for style in groups[gender]:
            if style == heard:
                continue
            plan = await agent.plan(reading, accent, style, pos)
            rels.append([_round(m.rel_semitones, 2) for m in plan.moras])
        ranges[gender] = rels

    n_word = mora_count(reading)
    devoiced = [i for i, m in enumerate(voices["female"]["moras"][:n_word]) if m["devoiced"]]
    detail = {"key": key, "voices": voices, "range": ranges, "devoiced": devoiced}
    detail_path.parent.mkdir(parents=True, exist_ok=True)
    detail_path.write_text(json.dumps(detail, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return key, devoiced


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--force", action="store_true", help="rebuild words that already exist")
    parser.add_argument("--limit", type=int, default=0, help="only the first N words (testing)")
    args = parser.parse_args()

    if not shutil.which("ffmpeg"):
        print("ffmpeg is required on PATH", file=sys.stderr)
        return 1
    config = Config()
    if not config.voicevox_url:
        print("set VOICEVOX_URL to a running Nemo engine", file=sys.stderr)
        return 1

    engine = VoicevoxEngine(config)
    await engine.start()
    try:
        await engine.ensure_ready()
        voices = describe_voices(await engine.speakers())
        groups = {g: [v["styleId"] for v in voices if v["gender"] == g] for g in HEARD}
        for gender, heard in HEARD.items():
            assert heard in groups[gender], f"{heard} is not a {gender} voice on this engine"

        agent = ReferenceAgent(engine, ReferenceCache(Path(tempfile.gettempdir()) / "onchou-refs-build", 65536))
        entries, seen = [], set()
        for entry in json.loads(WORDS.read_text(encoding="utf-8")):
            key = word_key(entry["reading"], entry["accentNum"], entry["pos"])
            if key not in seen:
                seen.add(key)
                entries.append(entry)
        if args.limit:
            entries = entries[: args.limit]

        semaphore = asyncio.Semaphore(CONCURRENCY)
        done = 0

        async def one(entry):
            nonlocal done
            async with semaphore:
                result = await build_word(agent, entry, groups, args.force)
            done += 1
            if done % 50 == 0 or done == len(entries):
                print(f"  {done}/{len(entries)}", flush=True)
            return result

        results = await asyncio.gather(*(one(e) for e in entries))
        manifest = {
            "version": 1,
            "engine": engine.version,
            "heard": HEARD,
            "groups": groups,
            "count": len(results),
            # Word index of each devoiced mora, for words that have any.
            "devoiced": {key: idx for key, idx in sorted(results) if idx},
        }
        (OUT / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"wrote {len(results)} words, {len(manifest['devoiced'])} with devoicing, engine {engine.version}")
        return 0
    finally:
        await engine.stop()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
