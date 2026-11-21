// Tests for js/live-pitch.js's streaming tracker, against synthetic voiced
// tones, with both backends: aubio (the vendored WebAssembly build) and the
// PitchDetect autocorrelation fallback.
//
//   node js/__tests__/live-pitch-test.js
const assert = require('assert');
const path = require('path');

const LivePitch = require(path.join(__dirname, '..', 'live-pitch.js'));
const PitchDetect = require(path.join(__dirname, '..', 'pitch-detect.js'));
const aubioFactory = require(path.join(__dirname, '..', '..', 'third-party', 'aubiojs', 'aubio.js'));

let passed = 0;
let failed = 0;
async function test(name, fn) {
  try {
    await fn();
    passed++;
    console.log(`ok   ${name}`);
  } catch (err) {
    failed++;
    console.log(`FAIL ${name}: ${err.message}`);
    process.exitCode = 1;
  }
}

const SR = 48000;

// A vowel-like tone: fundamental plus two harmonics and a little noise.
function voiced(f0, seconds, startSample = 0) {
  const n = Math.round(seconds * SR);
  const out = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    const t = (startSample + i) / SR;
    out[i] = 0.4 * Math.sin(2 * Math.PI * f0 * t)
      + 0.2 * Math.sin(2 * Math.PI * 2 * f0 * t)
      + 0.1 * Math.sin(2 * Math.PI * 3 * f0 * t)
      + 0.01 * (Math.random() - 0.5);
  }
  return out;
}

function concat(...parts) {
  const total = parts.reduce((sum, p) => sum + p.length, 0);
  const out = new Float32Array(total);
  let offset = 0;
  for (const p of parts) { out.set(p, offset); offset += p.length; }
  return out;
}

// Pushes in uneven chunk sizes, like the worklet (512) and ScriptProcessor
// (1024) paths do -- the tracker must not care.
function run(tracker, samples) {
  const frames = [];
  const sizes = [512, 128, 1024, 300];
  let offset = 0;
  let k = 0;
  while (offset < samples.length) {
    const size = sizes[k++ % sizes.length];
    frames.push(...tracker.push(samples.subarray(offset, offset + size)));
    offset += size;
  }
  return frames;
}

function medianHz(frames, fromMs, toMs) {
  const hz = frames.filter((f) => f.tMs >= fromMs && f.tMs < toMs && f.hz != null)
    .map((f) => f.hz).sort((a, b) => a - b);
  return hz.length ? hz[hz.length >> 1] : null;
}

function semitoneError(got, expected) {
  return Math.abs(12 * Math.log2(got / expected));
}

(async function main() {
  const aubio = await LivePitch.load(aubioFactory);

  await test('aubio loads from third-party/ and exposes Pitch', async () => {
    assert.ok(aubio, 'aubio module should load');
    assert.strictEqual(typeof aubio.Pitch, 'function');
  });

  await test('window and hop sizes follow the sample rate', async () => {
    assert.strictEqual(LivePitch.windowSizeFor(48000), 2048);
    assert.strictEqual(LivePitch.windowSizeFor(44100), 2048);
    assert.strictEqual(LivePitch.windowSizeFor(16000), 1024);
    assert.strictEqual(LivePitch.hopSizeFor(48000), 512);
  });

  for (const backend of ['aubio', 'fallback']) {
    const make = () => LivePitch.createTracker(SR, backend === 'aubio'
      ? { aubio }
      : { forceFallback: true, estimate: PitchDetect._estimatePitch });

    await test(`${backend}: reports its backend`, async () => {
      assert.strictEqual(make().backend, backend === 'aubio' ? 'aubio-yinfast' : 'autocorrelation');
    });

    await test(`${backend}: tracks a step from 150 Hz to 220 Hz within 0.5 st`, async () => {
      const a = voiced(150, 0.4);
      const b = voiced(220, 0.4, a.length);
      const frames = run(make(), concat(a, b));
      const low = medianHz(frames, 100, 350);
      const high = medianHz(frames, 500, 750);
      assert.ok(low && semitoneError(low, 150) < 0.5, `low ${low}`);
      assert.ok(high && semitoneError(high, 220) < 0.5, `high ${high}`);
    });

    await test(`${backend}: silence is unvoiced`, async () => {
      const frames = run(make(), new Float32Array(SR / 2));
      assert.ok(frames.length > 0);
      assert.ok(frames.every((f) => f.hz === null), 'every silent hop should be unvoiced');
    });

    await test(`${backend}: frame times come from the sample count`, async () => {
      const frames = run(make(), voiced(200, 1.0));
      const hopMs = LivePitch.hopSizeFor(SR) / SR * 1000;
      // One frame per hop, evenly spaced, regardless of chunking.
      const hop = LivePitch.hopSizeFor(SR);
      const windowSize = LivePitch.windowSizeFor(SR);
      assert.strictEqual(frames.length, Math.floor(SR / hop) - (windowSize / hop - 1));
      // The first frame is centred on the first full window.
      assert.ok(Math.abs(frames[0].tMs - (windowSize / 2) / SR * 1000) < 1e-6);
      for (let i = 1; i < frames.length; i++) {
        assert.ok(Math.abs(frames[i].tMs - frames[i - 1].tMs - hopMs) < 1e-6);
      }
    });
  }

  await test('aubio: white noise is mostly rejected by the confidence gate', async () => {
    const tracker = LivePitch.createTracker(SR, { aubio });
    const noise = new Float32Array(SR / 2);
    for (let i = 0; i < noise.length; i++) noise[i] = 0.2 * (Math.random() - 0.5);
    const frames = run(tracker, noise);
    const voicedShare = frames.filter((f) => f.hz !== null).length / frames.length;
    assert.ok(voicedShare < 0.1, `voiced share on noise ${voicedShare}`);
  });

  console.log(`\nlive-pitch-test: ${passed} passed, ${failed} failed`);
})();
