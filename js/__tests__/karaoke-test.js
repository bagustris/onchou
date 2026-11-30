// Tests for js/karaoke.js's pure timeline and scorer.
//
//   node js/__tests__/karaoke-test.js
//
// createView() is canvas/DOM and is browser-verified, matching how
// js/pitch-contour.js's renderSVG is treated.
const assert = require('assert');
const path = require('path');

const Karaoke = require(path.join(__dirname, '..', 'karaoke.js'));

let passed = 0;
function test(name, fn) {
  try {
    fn();
    passed++;
    console.log(`ok   ${name}`);
  } catch (err) {
    console.log(`FAIL ${name}: ${err.message}`);
    process.exitCode = 1;
  }
}

function near(got, expected, eps = 1e-9) {
  assert.ok(Math.abs(got - expected) <= eps, `${got} != ${expected}`);
}

// さくらです as /api/reference/detail returns it: times include the
// engine's leading silence (0.1 s), す is devoiced, and only さくら + で are
// scored (word plus one mora).
function reference(speed = 1.0) {
  const lengths = [0.15, 0.13, 0.12, 0.12, 0.14].map((d) => d / speed);
  const kana = ['さ', 'く', 'ら', 'で', 'す'];
  const rel = [-1.5, 2.0, 2.0, 1.0, null];
  let cursor = 0.1 / speed;
  const moras = kana.map((k, i) => {
    const start = cursor;
    cursor += lengths[i];
    return {
      kana: k,
      devoiced: i === 4,
      rel_semitones: rel[i],
      start_s: start,
      vowel_start_s: start + lengths[i] / 3,
      end_s: cursor,
      is_particle: i === 3,
      is_scored: i < 4,
    };
  });
  return { reading: 'さくら', carrier_text: 'さくらです', speed, moras, duration_s: cursor + 0.1 / speed };
}

// Synthesises capture frames on the RECORDING clock, every 10 ms across the
// whole window, from a pitch function of pitch-accent time (semitones re 100 Hz,
// or null for unvoiced).
function frames(timeline, stAt) {
  const out = [];
  for (let ms = 0; ms <= timeline.totalS * 1000; ms += 10) {
    const t = ms / 1000 - timeline.leadIn;
    const st = stAt(t);
    out.push({ tMs: ms, hz: st == null ? null : 100 * Math.pow(2, st / 12) });
  }
  return out;
}

// The reference's own contour, shifted into a different voice range, spoken
// `delay` seconds late and `stretch` times slower.
function imitation(timeline, { key = 7, delay = 0, stretch = 1, flat = false } = {}) {
  return (t) => {
    const local = (t - delay) / stretch;
    const mora = timeline.moras.find((m) => local >= m.start && local < m.end);
    if (!mora || mora.rel == null) return null;
    return key + (flat ? 1 : mora.rel);
  };
}

// The same timeline with the bar (and so the recording) widened by `margin`
// seconds either side of the speech, as it was before the bar was cut to the
// speech region. Keeps the margin-dependent timing rules covered.
function withMargin(timeline, margin) {
  return Object.assign({}, timeline, {
    leadIn: margin,
    barStart: -margin,
    barEnd: timeline.span + margin,
    totalS: timeline.span + 2 * margin,
  });
}

function score(timeline, stAt) {
  const scorer = Karaoke.createScorer(timeline);
  frames(timeline, stAt).forEach((f) => scorer.push(f));
  return { summary: scorer.summary(), frames: scorer.frames };
}

test('tolerances scale with 1/speed', () => {
  near(Karaoke.toleranceFor(1), Karaoke.BASE_TOLERANCE_S);
  near(Karaoke.toleranceFor(0.75), Karaoke.BASE_TOLERANCE_S / 0.75);
  near(Karaoke.toleranceFor(1.2), Karaoke.BASE_TOLERANCE_S / 1.2);
  near(Karaoke.slackFor(0.75), Karaoke.BASE_SLACK_S / 0.75);
  assert.ok(Karaoke.countInFor(0.75) > Karaoke.countInFor(1.2));
  // Garbage in falls back to 1.0 rather than dividing by zero.
  near(Karaoke.toleranceFor(0), Karaoke.BASE_TOLERANCE_S);
  near(Karaoke.toleranceFor('x'), Karaoke.BASE_TOLERANCE_S);
});

test('timeline puts t=0 at the first mora and the bar is the speech region plus 0.15 s', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  near(tl.moras[0].start, 0);
  near(tl.span, 0.66);
  near(tl.barStart, -0.15);
  near(tl.barEnd, tl.span + 0.15);
  // The count-in is a pre-roll, not part of the recording: recording time 0
  // is the bar's start, 0.15 s before speech is due.
  near(tl.leadIn, 0.15);
  near(tl.totalS, tl.span + 0.3);
  assert.ok(tl.countIn > 0);
  // The margin is a duration, so it scales with 1/speed.
  near(Karaoke.buildTimeline(reference(0.75), 0.75).leadIn, 0.15 / 0.75);
  // The timing tolerance is separate from the bar and still applies.
  assert.ok(tl.tolerance > 0);
  assert.strictEqual(tl.text, 'さくらです');
});

test('timeline keeps devoicing and the scored span', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  assert.strictEqual(tl.moras[4].rel, null, 'devoiced す has no pitch target');
  assert.strictEqual(tl.moras[4].devoiced, true);
  // さくら and で are judged; only さくら is counted; す is never judged.
  assert.deepStrictEqual(tl.moras.map((m) => m.scored), [true, true, true, true, false]);
  assert.deepStrictEqual(tl.moras.map((m) => m.counted), [true, true, true, false, false]);
  assert.ok(tl.range.min < -1.5 && tl.range.max > 2.0);
});

test('timeline uses the server-scaled times as given at other speeds', () => {
  const slow = Karaoke.buildTimeline(reference(0.75), 0.75);
  const normal = Karaoke.buildTimeline(reference(1.0), 1.0);
  near(slow.span, normal.span / 0.75, 1e-9);
  near(slow.tolerance, normal.tolerance / 0.75, 1e-9);
});

test('timeline refuses a reference with no morae', () => {
  assert.strictEqual(Karaoke.buildTimeline(null, 1), null);
  assert.strictEqual(Karaoke.buildTimeline({ moras: [] }, 1), null);
});

test('a faithful imitation in another key is all green and on time', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  const { summary } = score(tl, imitation(tl, { key: 9 }));
  assert.strictEqual(summary.score, 100);
  assert.strictEqual(summary.timing, 'none');
  assert.strictEqual(Karaoke.grade(summary), 'good');
  assert.deepStrictEqual(summary.moras.map((m) => m.status), ['hit', 'hit', 'hit', 'hit', 'given']);
  near(summary.onsetS, 0, 0.011);
});

test('a flat contour cannot be offset into a match', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  const { summary } = score(tl, imitation(tl, { flat: true }));
  assert.ok(summary.score < 100, `score ${summary.score}`);
  // The reference rises 3.5 st into く and is level after it. A flat reading
  // misses exactly that step -- and must not be rescued by comparing a hop
  // in く with its own level through the next mora's slack window.
  assert.deepStrictEqual(summary.moras.map((m) => m.status), ['hit', 'miss', 'hit', 'hit', 'given']);
  assert.strictEqual(summary.moraHits, 2);
  assert.strictEqual(summary.moraTotal, 3);
  // Not green, however many hops were right: the accent step was missed.
  assert.notStrictEqual(Karaoke.grade(summary), 'good');
  assert.ok(Karaoke.summaryText(summary).includes('2/3拍'), Karaoke.summaryText(summary));
});

test('an octave error from the tracker is folded, not scored as a miss', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  const base = imitation(tl, { key: 5 });
  // Every 7th voiced hop jumps an octave, as YIN does on a creaky voice.
  let n = 0;
  const { summary } = score(tl, (t) => {
    const st = base(t);
    if (st == null) return null;
    n += 1;
    return n % 7 === 0 ? st + 12 : st;
  });
  assert.strictEqual(summary.score, 100);
});

test('frames outside the bar are "out", and gaps are "idle"', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  const { frames: judged } = score(tl, () => 3);
  // The recording starts at the bar, so a normal take has nothing before it.
  assert.ok(judged.every((f) => f.rawT >= tl.barStart - 1e-9));
  // A frame that does land outside the bar (before or after) is 'out'.
  const scorer = Karaoke.createScorer(tl);
  assert.strictEqual(scorer.push({ tMs: -50, hz: 150 }).status, 'out');
  assert.strictEqual(scorer.push({ tMs: (tl.totalS + 0.05) * 1000, hz: 150 }).status, 'out');
  // Inside the devoiced す and the tolerance tail there is no bar to match.
  const inSu = judged.filter((f) => f.t >= tl.moras[4].start + tl.slack && f.t < tl.moras[4].end);
  assert.ok(inSu.length > 0 && inSu.every((f) => f.status === 'idle'), 'devoiced mora is idle');
});

test('starting later than the tolerance reads as late', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  const { summary } = score(tl, imitation(tl, { delay: tl.tolerance + 0.1 }));
  assert.strictEqual(summary.timing, 'late');
});

test('with a bar margin, voicing already there when the bar opens reads as early', () => {
  // Nothing before the bar is recorded, so an early start shows up as voice
  // present at the bar's first hop. Only meaningful when the bar opens
  // before speech is due; the shipped bar has no margin.
  const tl = withMargin(Karaoke.buildTimeline(reference(), 1.0), 0.5);
  const { summary } = score(tl, imitation(tl, { delay: -(0.5 + 0.15) }));
  assert.strictEqual(summary.timing, 'early');
  const onTime = score(tl, imitation(tl, { key: 6, delay: -0.35 })).summary;
  assert.strictEqual(onTime.timing, 'none');
});

test('voice at the start of a margin-less bar is on time, not early', () => {
  const tl = withMargin(Karaoke.buildTimeline(reference(), 1.0), 0);
  const { summary } = score(tl, imitation(tl, { key: 6 }));
  assert.strictEqual(summary.timing, 'none');
});

test('the shipped 0.15 s margin: a slightly early start is kept, an earlier one is early', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  // 0.1 s early: inside the margin, so recorded whole and on time.
  const slight = score(tl, imitation(tl, { key: 6, delay: -0.1 })).summary;
  assert.strictEqual(slight.score, 100);
  assert.strictEqual(slight.timing, 'none');
  // 0.3 s early: already speaking when the bar opens.
  const before = score(tl, imitation(tl, { key: 6, delay: -0.3 })).summary;
  assert.strictEqual(before.timing, 'early');
});

test('speaking far slower than the reference reads as too slow', () => {
  // 1.6x slower keeps the onset on time but ends ~0.4 s after the reference;
  // with a bar margin the end is still inside the bar.
  const stretched = withMargin(Karaoke.buildTimeline(reference(), 1.0), 0.5);
  stretched.tolerance = 0.2; // tighter than the default so 1.6x lands outside it
  const { summary } = score(stretched, imitation(stretched, { stretch: 1.6 }));
  assert.strictEqual(summary.timing, 'too_slow');
});

test('with the shipped margin, speaking far slower runs past the end', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  const { summary } = score(tl, imitation(tl, { stretch: 1.6 }));
  assert.strictEqual(summary.timing, 'cut_off');
});

test('speech still going at the end of the bar is cut off', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  const { summary } = score(tl, (t) => (t >= 0 ? 4 : null));
  assert.strictEqual(summary.ranPastEnd, true);
  assert.strictEqual(summary.timing, 'cut_off');
});

test('the same lateness is forgiven at a slower speech rate', () => {
  // 0.6 s late is outside 1.0x's 0.5 s tolerance but inside 0.75x's 0.67 s.
  const fast = Karaoke.buildTimeline(reference(1.0), 1.0);
  const slow = Karaoke.buildTimeline(reference(0.75), 0.75);
  assert.strictEqual(score(fast, imitation(fast, { delay: 0.6 })).summary.timing, 'late');
  assert.notStrictEqual(score(slow, imitation(slow, { delay: 0.6 })).summary.timing, 'late');
});

test('every scored mora counts, including ones never reached', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  // Perfect, but stopped after the first syllable: the three unreached
  // scored morae are misses, not left out. This read "100% (1/1)" before.
  const base = imitation(tl, { key: 4 });
  const { summary } = score(tl, (t) => (t < tl.moras[0].end ? base(t) : null));
  assert.deepStrictEqual(summary.moras.map((m) => m.status), ['hit', 'miss', 'miss', 'miss', 'given']);
  assert.strictEqual(summary.moraTotal, 3);
  assert.strictEqual(summary.score, 33);
  assert.ok(Karaoke.summaryText(summary).includes('1/3拍'), 'never 1/1');
  assert.strictEqual(Karaoke.grade(summary), 'poor');
});

test('the rest of the frame is drawn but never judged', () => {
  // たべること: た べ る are the word (counted), こ is judged but not
  // counted, と is never judged.
  const lengths = [0.13, 0.13, 0.12, 0.12, 0.13];
  const kana = ['た', 'べ', 'る', 'こ', 'と'];
  const rel = [-1.0, 2.0, -1.0, -2.0, -2.5];
  let cursor = 0.1;
  const moras = kana.map((k, i) => {
    const start = cursor;
    cursor += lengths[i];
    return { kana: k, devoiced: false, rel_semitones: rel[i], start_s: start, end_s: cursor,
      is_particle: i === 3, is_scored: i < 4 };
  });
  const tl = Karaoke.buildTimeline({ moras }, 1.0);
  const base = imitation(tl, { key: 3 });
  // Correct everywhere except と, which is 8 semitones too high.
  const { summary, frames: judged } = score(tl, (t) => {
    const st = base(t);
    return st != null && t >= tl.moras[4].start ? st + 8 : st;
  });
  assert.strictEqual(summary.score, 100, 'と must not cost anything');
  assert.strictEqual(summary.moraTotal, 3, 'こ is judged but not counted');
  assert.strictEqual(summary.moras[3].status, 'hit');
  assert.strictEqual(summary.moras[4].status, 'given');
  const inTo = judged.filter((f) => f.t >= tl.moras[4].start + 0.05 && f.t < tl.moras[4].end && f.st != null);
  assert.ok(inTo.length > 0 && inTo.every((f) => f.status === 'context'), 'と hops are context');
  assert.ok(inTo.every((f) => f.mapped != null), 'と hops are still placed on the lane');
});

test('a correct reading started late (within tolerance) still scores 100%', () => {
  // Measured in Chrome: a 0.15 s offset, normal when reading along, put every
  // hop over the previous mora's bar and scored 1 of 4 before the take was
  // aligned to the reference.
  // Early starts need a bar margin to be recorded at all; late ones are
  // covered by the shipped, margin-less bar too.
  const tl = withMargin(Karaoke.buildTimeline(reference(), 1.0), 0.5);
  for (const delay of [-0.3, -0.15, 0.15, 0.3]) {
    const { summary } = score(tl, imitation(tl, { key: 6, delay }));
    assert.strictEqual(summary.score, 100, `delay ${delay}: ${summary.score}`);
    assert.strictEqual(summary.timing, 'none', `delay ${delay}`);
  }
  const shipped = Karaoke.buildTimeline(reference(), 1.0);
  for (const delay of [0.05, 0.15]) {
    const { summary } = score(shipped, imitation(shipped, { key: 6, delay }));
    assert.strictEqual(summary.score, 100, `shipped, delay ${delay}: ${summary.score}`);
  }
});

test('the snapshot exposes the mapping its hops are drawn with', () => {
  // The live cursor follows the newest hop through this mapping, so it sits
  // exactly where the current pitch is drawn.
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  const scorer = Karaoke.createScorer(tl);
  const all = frames(tl, imitation(tl, { key: 6, delay: 0.15 }));
  const half = all.slice(0, Math.floor(all.length * 0.7));
  half.forEach((f) => scorer.push(f));
  const snap = scorer.snapshot();
  assert.strictEqual(typeof snap.map, 'function');
  const newest = snap.frames[snap.frames.length - 1];
  near(snap.map(scorer.frames[scorer.frames.length - 1].rawT), newest.t);
  // A late start is drawn shifted back onto the reference.
  assert.ok(snap.map(0.3) < 0.3);
});

test('a correct reading at a clearly different pace still scores 100%', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  for (const stretch of [0.75, 1.3]) {
    const { summary } = score(tl, imitation(tl, { key: 2, stretch }));
    assert.strictEqual(summary.score, 100, `stretch ${stretch}: ${summary.score}`);
  }
});

test('an onset glitch does not turn a correct reading red, live or final', () => {
  // Measured in Chrome: five hops ~10 semitones low just before the vowel
  // set the detected start 0.1 s early, and the live colours showed two red
  // syllables on a correct reading.
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  const base = imitation(tl, { key: 8 });
  const glitchy = (t) => (t >= -0.06 && t < 0 ? 8 - 10 : base(t));
  const scorer = Karaoke.createScorer(tl);
  const all = frames(tl, glitchy);
  // Live, halfway through the sentence: everything already spoken is green.
  const half = all.filter((f) => f.tMs / 1000 - tl.leadIn < tl.moras[2].end);
  half.forEach((f) => scorer.push(f));
  const live = scorer.snapshot();
  assert.deepStrictEqual(live.moras.slice(0, 3).map((m) => m.status), ['hit', 'hit', 'hit']);
  // And at the end.
  all.slice(half.length).forEach((f) => scorer.push(f));
  assert.strictEqual(scorer.summary().score, 100);
});

test('alignment does not rescue a wrong contour', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  const { summary } = score(tl, imitation(tl, { flat: true, delay: 0.2 }));
  assert.strictEqual(summary.moras[1].status, 'miss', 'the missed rise into く stays red');
});

test('no hop is ever judged against, or painted on, a frame mora', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  const { summary } = score(tl, imitation(tl, { flat: true }));
  const onFrame = summary.frames.filter((f) => f.moraIndex != null && !tl.moras[f.moraIndex].scored
    && (f.status === 'hit' || f.status === 'miss'));
  assert.strictEqual(onFrame.length, 0, `${onFrame.length} judged hops on frame morae`);
});

test('a wrong pitch after the word is shown but does not change the count', () => {
  // さくらです said with a drop onto で (odaka for a heiban word).
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  const base = imitation(tl, { key: 5 });
  const { summary } = score(tl, (t) => {
    const st = base(t);
    return st != null && t >= tl.moras[3].start ? st - 6 : st;
  });
  assert.strictEqual(summary.moraHits, 3);
  assert.strictEqual(summary.moraTotal, 3, "still out of the word's 3");
  assert.deepStrictEqual(summary.afterWord, { kana: 'で', status: 'miss' });
  assert.notStrictEqual(Karaoke.grade(summary), 'good', 'not green with a wrong drop after the word');
  assert.ok(Karaoke.summaryText(summary).includes('「で」の高さが違います'), Karaoke.summaryText(summary));
});

test('two of three right reads 2/3, never 2/2', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  // さ and く right, ら never voiced at all.
  const base = imitation(tl, { key: 4 });
  const { summary } = score(tl, (t) => (t < tl.moras[1].end ? base(t) : null));
  assert.strictEqual(summary.moraHits, 2);
  assert.strictEqual(summary.moraTotal, 3);
  assert.ok(Karaoke.summaryText(summary).includes('2/3拍'), Karaoke.summaryText(summary));
});

test('a devoiced word mora counts, and is right when kept quiet', () => {
  // あした-like: あ し(devoiced) た + です. し has no pitch target.
  const lengths = [0.13, 0.12, 0.13, 0.12, 0.14];
  const kana = ['あ', 'し', 'た', 'で', 'す'];
  const rel = [-1.0, null, 2.0, -2.0, null];
  let cursor = 0.1;
  const moras = kana.map((k, i) => {
    const start = cursor;
    cursor += lengths[i];
    return { kana: k, devoiced: rel[i] === null, rel_semitones: rel[i], start_s: start, end_s: cursor,
      is_particle: i === 3, is_scored: i < 4 };
  });
  const tl = Karaoke.buildTimeline({ moras }, 1.0);
  const base = imitation(tl, { key: 2 });
  const quiet = score(tl, base).summary;
  assert.strictEqual(quiet.moraTotal, 3, "し is one of the word's morae");
  assert.deepStrictEqual(quiet.moras.slice(0, 3).map((m) => m.status), ['hit', 'hit', 'hit']);
  // Voicing し (at any pitch) where it should be whispered is a miss.
  const sung = score(tl, (t) => (t >= tl.moras[1].start && t < tl.moras[1].end ? 5 : base(t))).summary;
  assert.strictEqual(sung.moras[1].status, 'miss');
  assert.strictEqual(sung.moraHits, 2);
  // ...and that voice is drawn, red, on し's dashed outline (the level of
  // the pitched mora before it), not left as an invisible gap.
  const drawn = score(tl, (t) => (t >= tl.moras[1].start && t < tl.moras[1].end ? 5 : base(t))).frames
    .filter((f) => f.status === 'voiced');
  assert.ok(drawn.length > 0, 'voice on the devoiced mora is drawn');
  assert.ok(drawn.every((f) => f.moraIndex === 1 && f.mapped === tl.moras[1].outlineLevel));
  near(tl.moras[1].outlineLevel, -1.0);
});

test('a devoiced first mora is outlined at the next pitched mora', () => {
  // しけん-like: し(devoiced) け ん + です.
  const lengths = [0.14, 0.15, 0.09, 0.1, 0.1];
  const kana = ['し', 'け', 'ん', 'で', 'す'];
  const rel = [null, 1.7, 0.0, -5.1, null];
  let cursor = 0.1;
  const moras = kana.map((k, i) => {
    const start = cursor;
    cursor += lengths[i];
    return { kana: k, devoiced: rel[i] === null, rel_semitones: rel[i], start_s: start, end_s: cursor,
      is_particle: i === 3, is_scored: i < 4 };
  });
  const tl = Karaoke.buildTimeline({ moras }, 1.0);
  near(tl.moras[0].outlineLevel, 1.7);

  // Whispered し (only け onward voiced): all three word morae are right.
  const base = imitation(tl, { key: 4 });
  const quiet = score(tl, base);
  assert.deepStrictEqual(quiet.summary.moras.slice(0, 3).map((m) => m.status), ['hit', 'hit', 'hit']);
  assert.ok(!quiet.frames.some((f) => f.status === 'voiced'));

  // し said aloud: its onset is aligned to し, not slid onto け, so し is a
  // miss drawn as red dots while け and ん stay right.
  const inShi = (t) => t >= tl.moras[0].start && t < tl.moras[0].end;
  const sung = score(tl, (t) => (inShi(t) ? 4 + 2 : base(t)));
  assert.deepStrictEqual(sung.summary.moras.slice(0, 3).map((m) => m.status), ['miss', 'hit', 'hit']);
  assert.ok(sung.frames.filter((f) => f.status === 'voiced').length >= 5, 'voiced し is drawn');
});

test('silence scores nothing rather than zero', () => {
  const tl = Karaoke.buildTimeline(reference(), 1.0);
  const { summary } = score(tl, () => null);
  assert.strictEqual(summary.score, null);
  assert.strictEqual(summary.onsetS, null);
  assert.strictEqual(summary.timing, 'none');
  assert.ok(Karaoke.summaryText(summary).includes('no voice'));
});

test('summaryText names the score and the timing in both languages', () => {
  const text = Karaoke.summaryText({ score: 82, timing: 'late' });
  assert.ok(text.includes('82%'));
  assert.ok(text.includes('遅い') && text.includes('late'), text);
});

// A contour that follows `rels` (one value per mora, null = unvoiced) in a
// key `key` semitones up.
function following(timeline, rels, key = 7) {
  return (t) => {
    const mora = timeline.moras.find((m) => t >= m.start && t < m.end);
    if (!mora || rels[mora.index] == null) return null;
    return key + rels[mora.index];
  };
}

test('a step another reference voice makes is green, not red', () => {
  // The heard voice rises on く; a second voice of the same gender rises a
  // mora later, on ら. A learner who rises late is inside the range.
  const lateRise = [-1.5, -1.5, 2.0, 1.0, null];
  const single = Karaoke.buildTimeline(reference(), 1.0);
  assert.strictEqual(single.voiceRels, null);
  const alone = score(single, following(single, lateRise)).summary;
  assert.strictEqual(alone.moras[1].status, 'miss', 'judged against one voice, the late rise is wrong');

  const withRange = Object.assign(reference(), { range_rels: [[-1.5, 2.0, 2.0, 1.0, null], lateRise] });
  const ranged = Karaoke.buildTimeline(withRange, 1.0);
  assert.deepStrictEqual(Karaoke.stepRange(ranged, 0, 1), [0, 3.5]);
  const { summary } = score(ranged, following(ranged, lateRise));
  assert.strictEqual(summary.moras[1].status, 'hit', JSON.stringify(summary.moras[1]));
  assert.strictEqual(summary.score, 100);
});

test('a step no reference voice makes stays red', () => {
  const withRange = Object.assign(reference(), { range_rels: [[-1.5, -1.5, 2.0, 1.0, null]] });
  const tl = Karaoke.buildTimeline(withRange, 1.0);
  // Falls on く where every voice stays level or rises.
  const { summary } = score(tl, following(tl, [-1.5, -6.0, -6.0, -7.0, null]));
  assert.strictEqual(summary.moras[1].status, 'miss');
});

test('the range is masked to the morae the timeline gives a pitch', () => {
  const withRange = Object.assign(reference(), { range_rels: [[-1.0, 2.5, 2.0, 0.5, -3.0]] });
  const tl = Karaoke.buildTimeline(withRange, 1.0);
  // す is devoiced in the heard voice, so no voice may give it a step.
  assert.strictEqual(tl.voiceRels[0][4], null);
  assert.strictEqual(Karaoke.stepRange(tl, 3, 4), null);
  // A voice array that is too short is ignored rather than misaligned.
  const short = Karaoke.buildTimeline(Object.assign(reference(), { range_rels: [[1, 2]] }), 1.0);
  assert.strictEqual(short.voiceRels, null);
});

test('smoothing evens out jitter and never changes voicing', () => {
  const input = [];
  for (let i = 0; i < 40; i++) {
    const voiced = i < 15 || i >= 25;
    const st = 10 + (i % 2 ? 0.6 : -0.6);
    input.push({ tMs: i * 10, hz: voiced ? 100 * Math.pow(2, st / 12) : null });
  }
  const out = Karaoke.smoothFrames(input);
  assert.strictEqual(out.length, input.length);
  out.forEach((f, i) => assert.strictEqual(f.hz == null, input[i].hz == null, `voicing changed at ${i}`));
  const st = (f) => 12 * Math.log2(f.hz / 100);
  const jitterIn = Math.abs(st(input[6]) - st(input[7]));
  const jitterOut = Math.abs(st(out[6]) - st(out[7]));
  assert.ok(jitterOut < jitterIn / 2, `${jitterOut} vs ${jitterIn}`);
  near(st(out[6]), 10, 0.5);
  assert.strictEqual(Karaoke.smoothFrames(input, 0), input, 'sigma 0 is a no-op');
});

console.log(`\nkaraoke-test: ${passed} passed`);
