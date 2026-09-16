// Tests for js/coach.js's pure helpers, in the same framework-free style as
// the other files here:
//
//   node js/__tests__/coach-test.js
//
// Only the DOM-free/fetch-free logic is covered -- the network paths are
// browser-verified, matching how js/reference-audio.js's live
// speechSynthesis calls are treated.

const assert = require('assert');
const path = require('path');

// coach.js reads URLSearchParams off the global scope, which Node provides.
const Coach = require(path.join(__dirname, '..', 'coach.js'));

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

test('referenceUrl encodes a kana reading safely', () => {
  const url = Coach.referenceUrl({ reading: 'あのひと', accentNum: 2 }, 10005);
  assert.ok(url.startsWith('/api/reference?'), url);
  const query = new URLSearchParams(url.split('?')[1]);
  assert.strictEqual(query.get('reading'), 'あのひと');
  assert.strictEqual(query.get('accentNum'), '2');
  assert.strictEqual(query.get('styleId'), '10005');
  // Raw kana must not survive unencoded into the query string.
  assert.ok(!url.includes('あ'), 'reading should be percent-encoded');
});

test('referenceUrl refuses to build a request without a real voice', () => {
  // Nemo's talk styles start at 10000, so 0 and undefined are both "no voice
  // chosen yet". Building a URL anyway sent an invalid speaker and the
  // request failed at synthesis instead of simply waiting.
  assert.strictEqual(Coach.referenceUrl({ reading: 'ねこ', accentNum: 0 }), null);
  assert.strictEqual(Coach.referenceUrl({ reading: 'ねこ', accentNum: 0 }, 0), null);
  assert.strictEqual(Coach.referenceUrl(null, 10005), null);
  assert.strictEqual(Coach.referenceUrl({}, 10005), null);
});

test('accentNum 0 survives as a value rather than being dropped', () => {
  // A falsy-but-meaningful field: heiban is 0, and a truthiness check here
  // would silently turn every heiban word into a missing parameter.
  const query = new URLSearchParams(
    Coach.referenceUrl({ reading: 'ねこ', accentNum: 0 }, 10005).split('?')[1]
  );
  assert.strictEqual(query.get('accentNum'), '0');
  assert.strictEqual(query.get('styleId'), '10005');
});

test('isAvailable requires the engine, not merely a reachable server', () => {
  assert.strictEqual(Coach.isAvailable({ status: 'ok', coach_available: true }), true);
  // A server that is up but whose TTS engine failed to start cannot produce
  // a reference, so there is nothing to compare against.
  assert.strictEqual(Coach.isAvailable({ status: 'ok', coach_available: false }), false);
  assert.strictEqual(Coach.isAvailable(null), false);
  assert.strictEqual(Coach.isAvailable({}), false);
});

test('pickVoice prefers a gender match and degrades sensibly', () => {
  const voices = [
    { styleId: 1, gender: 'female' },
    { styleId: 2, gender: 'male' },
  ];
  assert.strictEqual(Coach.pickVoice(voices, 'male'), 2);
  assert.strictEqual(Coach.pickVoice(voices, 'female'), 1);
  // No match falls back to the first available rather than to nothing.
  assert.strictEqual(Coach.pickVoice(voices, 'unknown'), 1);
  assert.strictEqual(Coach.pickVoice([], 'male'), null);
  assert.strictEqual(Coach.pickVoice(null, 'male'), null);
});

test('summaryFor selects the requested language', () => {
  const verdict = { summary_ja: 'にほんご', summary_en: 'english' };
  assert.strictEqual(Coach.summaryFor(verdict, 'ja'), 'にほんご');
  assert.strictEqual(Coach.summaryFor(verdict, 'en'), 'english');
  assert.strictEqual(Coach.summaryFor(null, 'en'), '');
});

test('levelsFrom produces what pitch-diagram.js renders', () => {
  const evidence = {
    moras: [
      { level: 'L' }, { level: 'H' }, { level: 'unclear' },
    ],
  };
  const levels = Coach.levelsFrom(evidence);
  assert.deepStrictEqual(levels, ['L', 'H', 'unclear']);
  // The diagram renderer must accept every level the server can emit.
  const PitchDiagram = require(path.join(__dirname, '..', 'pitch-diagram.js'));
  const svg = PitchDiagram.renderSVG(levels, { variant: 'learner', trailing: false });
  assert.ok(svg.startsWith('<svg'), 'server levels must render');
  assert.strictEqual(Coach.levelsFrom(null).length, 0);
});

test('carrierText picks the frame by part of speech', () => {
  // Nouns and adjectives take です; a dictionary-form verb cannot, because
  // 「食べるです」 is not Japanese.
  assert.strictEqual(Coach.carrierText({ reading: 'さくら', pos: 'other' }), 'さくらです');
  assert.strictEqual(Coach.carrierText({ reading: 'きびしい', pos: 'other' }), 'きびしいです');
  assert.strictEqual(Coach.carrierText({ reading: 'たべる', pos: 'verb' }), 'たべるから');
  // An entry with no pos falls back to the noun frame rather than breaking.
  assert.strictEqual(Coach.carrierText({ reading: 'ねこ' }), 'ねこです');
  assert.strictEqual(Coach.carrierText(null), '');
  assert.strictEqual(Coach.carrierText({}), '');
});

test('the client frames match the server frames for every word', () => {
  // The client shows the prompt; the server synthesizes the reference. If the
  // two frame tables ever differ, the learner is asked to say one sentence
  // and scored against a different one.
  const path = require('path');
  const fs = require('fs');
  const wordsPath = path.join(__dirname, '..', '..', 'data', 'words.json');
  const accentPath = path.join(__dirname, '..', '..', 'server', 'accent.py');
  if (!fs.existsSync(wordsPath) || !fs.existsSync(accentPath)) {
    console.log('     (skipped: data or server/accent.py not found)');
    return;
  }

  // Read the table out of the server source rather than restating it, so
  // this fails loudly if one side is changed alone.
  const source = fs.readFileSync(accentPath, 'utf8');
  const match = source.match(/FRAMES\s*=\s*\{([^}]*)\}/);
  assert.ok(match, 'could not find FRAMES in server/accent.py');
  const serverFrames = {};
  for (const pair of match[1].split(',')) {
    const m = pair.match(/"([^"]+)"\s*:\s*"([^"]+)"/);
    if (m) serverFrames[m[1]] = m[2];
  }
  assert.deepStrictEqual(Coach.FRAMES, serverFrames, 'client and server frames differ');

  const words = JSON.parse(fs.readFileSync(wordsPath, 'utf8'));
  const counts = {};
  for (const w of words) {
    const pos = w.pos || 'other';
    counts[pos] = (counts[pos] || 0) + 1;
    assert.strictEqual(Coach.carrierText(w), w.reading + serverFrames[pos], w.reading);
  }
  const summary = Object.keys(counts).sort().map(k => `${k}=${counts[k]}`).join(' ');
  console.log(`     (checked ${words.length} words: ${summary})`);
});

test('every word carries a part of speech', () => {
  // Missing data silently falls back to です, which would be wrong for a
  // verb. Better to notice the annotation step was skipped.
  const path = require('path');
  const fs = require('fs');
  const wordsPath = path.join(__dirname, '..', '..', 'data', 'words.json');
  if (!fs.existsSync(wordsPath)) return;
  const words = JSON.parse(fs.readFileSync(wordsPath, 'utf8'));
  const missing = words.filter(w => !w.pos);
  assert.strictEqual(missing.length, 0,
    `${missing.length} entries have no pos; run tools/annotate-pos.py`);
});

console.log(`\n${passed} passed`);
