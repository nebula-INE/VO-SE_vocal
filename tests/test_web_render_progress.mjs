import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

const client = fs.readFileSync('assets/src/voseCoreClient.ts', 'utf8');
const worker = fs.readFileSync('assets/src/voseCoreWorker.ts', 'utf8');
const engine = fs.readFileSync('assets/src/wasmEngine.ts', 'utf8');

test('Web render client does not use the old 25s core timeout', () => {
  assert.match(client, /const timeoutMs = 180000;/);
  assert.doesNotMatch(client, /const timeoutMs = 25000;/);
});

test('Web render client rejects Worker postMessage failures', () => {
  assert.match(client, /w\.postMessage\(msg, transferables\)/);
  assert.match(client, /pending\.delete\(requestId\)/);
  assert.match(client, /WASM Workerへのレンダリング要求送信に失敗しました/);
});

test('Web render progress is monotonic across Worker and C++ phases', () => {
  assert.match(client, /lastReportedPct = Math\.max\(lastReportedPct, mapped\)/);
  assert.match(client, /onProgress\?\.\(lastReportedPct\)/);
});

test('Web render Worker reports startup stages and has a WASM init watchdog', () => {
  assert.match(worker, /percent: 3/);
  assert.match(worker, /percent: 5/);
  assert.match(worker, /percent: 7/);
  assert.match(worker, /percent: 9/);
  assert.match(worker, /WASMモジュール初期化がタイムアウトしました/);
  assert.match(worker, /60000/);
});


test('Web render removes stale WASM output before rendering', () => {
  assert.match(worker, /mod\.FS\.unlink\?\.\(outputPath\)/);
  assert.match(worker, /前回のWAVを残したままだと/);
});

test('Web render rejects a completely silent WAV instead of reporting success', () => {
  assert.match(worker, /validateWavIsAudible\(wavBytes\)/);
  assert.match(worker, /WAVが完全な無音です/);
  assert.match(worker, /bitsPerSample === 16/);
  assert.match(worker, /bitsPerSample === 32/);
});

test('Web Audio fallback never synthesizes unresolved notes with a sawtooth oscillator', () => {
  const engine = fs.readFileSync('assets/src/wasmEngine.ts', 'utf8');
  assert.doesNotMatch(engine, /osc\.type\s*=\s*['"]sawtooth['"]/);
  assert.doesNotMatch(engine, /offlineCtx\.createOscillator\(\)/);
  assert.doesNotMatch(engine, /psolaPitchAndTimeShiftBuffer\(/);
  assert.match(engine, /source\.playbackRate\.setValueAtTime\(/);
  assert.match(engine, /resolvedSampleCount\+\+/);
  assert.match(engine, /resolvedSampleCount === 0/);
  assert.match(engine, /unresolved notes are left silent/);
});

test('Web pitch bends use PSOLA semitone curves and keep playback-rate fallback relative to the base pitch', () => {
  const engine = fs.readFileSync('assets/src/wasmEngine.ts', 'utf8');
  const curve = fs.readFileSync('assets/src/utils/pitchCurve.ts', 'utf8');

  // When PSOLA succeeds, pitch bends are applied inside the pitch shifter,
  // not a second time through playbackRate.
  assert.match(engine, /makeSemitoneCurve\(bendPoints, startTimeSec - actualStartTime\)/);
  assert.match(engine, /pitchCurveSemitones:\s*curveFn/);
  assert.match(engine, /onPitchCurveApplied:\s*\(applied\) => \{ bendAppliedInPsola = applied; \}/);
  assert.match(engine, /if \(bendPoints && !bendAppliedInPsola\)/);
  assert.match(curve, /export function makeSemitoneCurve\(/);
  assert.match(curve, /p\.offsetMs \/ 1000/);
  const psola = fs.readFileSync('assets/src/psolaPitchShift.ts', 'utf8');
  assert.match(psola, /onPitchCurveApplied\?: \(applied: boolean\) => void/);
  assert.match(psola, /opts\.onPitchCurveApplied\?\.\(false\)/);
  assert.match(psola, /opts\.onPitchCurveApplied\?\.\(!!curve\)/);

  // If PSOLA is unavailable, the playback-rate fallback remains relative to
  // the note's base pitch ratio.
  const start = engine.indexOf('scheduleSafePitchRamp(');
  assert.notEqual(start, -1);
  const block = engine.slice(start, start + 900);
  assert.match(block, /source\.playbackRate/);
  assert.match(block, /bendBaseRate/);
  assert.match(block, /bendBaseRate \* Math\.max\(0\.5, Math\.min\(2\.0, Math\.pow\(2, st \/ 12\)\)\)/);
});



test('PSOLA pitch analysis yields between bounded frame batches', () => {
  const psola = fs.readFileSync('assets/src/psolaPitchShift.ts', 'utf8');
  assert.ok(psola.includes('async function estimatePeriods('));
  assert.ok(psola.includes('if (f > 0 && f % 8 === 0) await yieldToEventLoop();'));
  assert.ok(psola.includes('async function buildPitchMarks('));
  assert.ok(psola.includes('await estimatePeriods(mono, sr, o)'));
});

test('TD-PSOLA synthesis and loudness matching yield during long buffers', () => {
  const psola = fs.readFileSync('assets/src/psolaPitchShift.ts', 'utf8');
  assert.ok(psola.includes('async function tdPsolaSynthesize('));
  assert.ok(psola.includes('guard % 128 === 0) await yieldToEventLoop();'));
  assert.ok(psola.includes('async function matchLoudness('));
  assert.ok(psola.includes('await yieldToEventLoop();\n      const fp = i / block'));
});

test('all PSOLA renderer call sites await the asynchronous DSP path', () => {
  const psola = fs.readFileSync('assets/src/psolaPitchShift.ts', 'utf8');
  const webEngine = fs.readFileSync('assets/src/wasmEngine.ts', 'utf8');
  const psolaEngine = fs.readFileSync('assets/src/psolaEngine.ts', 'utf8');
  assert.ok(psola.includes('export async function psolaPitchAndTimeShiftBuffer('));
  assert.ok(psola.includes('await tdPsolaSynthesize('));
  assert.ok(psola.includes('await matchLoudness('));
  assert.ok(webEngine.includes('finalBuffer = await psolaPitchShiftBuffer('));
  assert.ok(psolaEngine.includes('finalBuffer = await psolaPitchAndTimeShiftBuffer('));
});
