// ============================================================
// wasmEngine.ts
//
// 高精度 Studio-Grade Offline Vocal Rendering Engine (Web Audio)
//
// 1. 各トラック・各ノートの音源サンプル(oto.ini設定含む)を並行取得
// 2. OfflineAudioContext (44.1kHz 2ch) 上で完全なUTAU音響パイプラインを構築:
//    - サンプルベース音高からのピッチシフト (AudioBufferSource playbackRate)
//    - USTピッチベンドカーブ (PBS/PBW/PBY) はビブラート等の微小補正として反映
//    - oto.ini タイムマッピング (Offset, Preutterance, Overlap, Fixed, Cutoff)
//    - 長音用イコールパワークロスフェードループ (クリック音完全防止)
//    - アタック/リリース マイクロフェードエンベロープ (音素衝突防止)
//    - 未解決ノートは合成オシレーターへフォールバックせず、無音として扱う
//    - マスタリングEQ & ダイナミクスリミッター
// 3. 進捗状況(0%〜100%)およびリアルタイムETAをスムーズにメインUIへ通知
// 4. 高音質 16-bit PCM WAV (RIFF) を生成してBlob URLを出力
//
// 注意: このエンジンは C++ コア(vose_core)やBigVGAN/ONNXパイプラインを
// 一切呼び出していない。純粋にブラウザのWeb Audio APIのみで完結する
// 簡易実装(oto.iniベースのサンプル再配置)。
// ============================================================

import {
  parsePitchBend,
  smoothPitchBendPoints,
  softClampSemitone,
  scheduleSafePitchRamp,
  generateUtauPortamentoPoints,
  makeSemitoneCurve,
  hasExplicitUstPortamento,
  appendNextNotePreBitePoints,
  type PitchPoint
} from './utils/pitchCurve';
import { bufferToWav } from './utils/audioEncoder';
import { cleanWavArrayBuffer } from './utils/wavCleaner';
import { psolaPitchShiftBuffer } from './psolaPitchShift';

export interface FetchedSample {
  buffer: AudioBuffer;
  left_blank: number;
  fixed_range: number;
  right_blank: number;
  preutterance: number;
  overlap: number;
  baseMidi: number;
  _loopXfadeCache?: Map<string, AudioBuffer>;
}

const REST_LYRICS_SET = new Set([
  'r', 'r_', 'r_0', '[r]', '息', 'br', 'pau', 'sil', '吸', '吸気', '息吸い', '', ' ', '　', '休', '休符', '・', '-', 'ー', '~', 'null',
  'っ', 'ッ', '_っ', '_ッ', 'っ_', 'ッ_'
]);

export function isRest(lyric?: string): boolean {
  if (!lyric) return true;
  const l = lyric.trim().toLowerCase();
  if (REST_LYRICS_SET.has(l)) return true;
  return /^br[0-9]*$/i.test(l) || /^息[0-9]*$/i.test(l) || /^吸[0-9]*$/i.test(l) || /^_?(br|息|吸)[0-9]*$/i.test(l) || /^[_]?[っッ]+[_]?$/.test(l);
}

const sampleCache = new Map<string, FetchedSample | null>();
const inFlightRequests = new Map<string, Promise<FetchedSample | null>>();

let sharedDecodeCtx: AudioContext | null = null;
function getSharedDecodeContext(): AudioContext {
  if (!sharedDecodeCtx || sharedDecodeCtx.state === 'closed') {
    const AudioCtx = window.AudioContext || (window as any).webkitAudioContext;
    sharedDecodeCtx = new AudioCtx();
  }
  return sharedDecodeCtx;
}

// サンプル取得 (oto.ini パラメータ付き)
async function fetchSampleWithMeta(
  voicebank: string,
  alias: string,
  prevLyric?: string,
  noteNum?: number
): Promise<FetchedSample | null> {
  if (isRest(alias)) return null;
  const key = `${voicebank}:${alias}:${prevLyric || ''}:${noteNum || 60}`;
  if (sampleCache.has(key)) return sampleCache.get(key)!;
  if (inFlightRequests.has(key)) return inFlightRequests.get(key)!;

  const promise = (async (): Promise<FetchedSample | null> => {
    try {
      let url = `/api/py/voicebank-sample?name=${encodeURIComponent(voicebank)}&alias=${encodeURIComponent(alias)}`;
      if (prevLyric) url += `&prevLyric=${encodeURIComponent(prevLyric)}`;
      if (noteNum !== undefined) url += `&noteNum=${encodeURIComponent(String(noteNum))}`;

      const res = await fetch(url);
      if (!res.ok) {
        sampleCache.set(key, null);
        return null;
      }

      const left_blank = parseFloat(res.headers.get('X-Oto-Left-Blank') || '0');
      const fixed_range = parseFloat(res.headers.get('X-Oto-Fixed-Range') || '0');
      const right_blank = parseFloat(res.headers.get('X-Oto-Right-Blank') || '0');
      const preutterance = parseFloat(res.headers.get('X-Oto-Preutterance') || '0');
      const overlap = parseFloat(res.headers.get('X-Oto-Overlap') || '0');
      const baseMidi = parseFloat(res.headers.get('X-Sample-Base-Midi') || '60');

      const arrayBuf = await res.arrayBuffer();
      const ctx = getSharedDecodeContext();
      const audioBuffer = await ctx.decodeAudioData(arrayBuf);

      const item: FetchedSample = {
        buffer: audioBuffer,
        left_blank,
        fixed_range,
        right_blank,
        preutterance,
        overlap,
        baseMidi
      };
      sampleCache.set(key, item);
      return item;
    } catch (err) {
      console.warn(`[wasmEngine] サンプル取得失敗 alias='${alias}':`, err);
      sampleCache.set(key, null);
      return null;
    } finally {
      inFlightRequests.delete(key);
    }
  })();

  inFlightRequests.set(key, promise);
  return promise;
}

// ループ境界のクリック音を除去するゼロクロス検出＆シームレス・クロスフェード
function findZeroCrossing(channelData: Float32Array, targetSample: number, searchRadius = 120): number {
  const maxIdx = channelData.length - 2;
  const minIdx = 1;
  const clampedTarget = Math.max(minIdx, Math.min(maxIdx, targetSample));
  let bestIdx = clampedTarget;
  let minVal = Math.abs(channelData[clampedTarget]);

  for (let r = 1; r <= searchRadius; r++) {
    const left = clampedTarget - r;
    if (left >= minIdx) {
      if (channelData[left] <= 0 && channelData[left + 1] > 0) {
        return left;
      }
      const v = Math.abs(channelData[left]);
      if (v < minVal) {
        minVal = v;
        bestIdx = left;
      }
    }
    const right = clampedTarget + r;
    if (right <= maxIdx) {
      if (channelData[right] <= 0 && channelData[right + 1] > 0) {
        return right;
      }
      const v = Math.abs(channelData[right]);
      if (v < minVal) {
        minVal = v;
        bestIdx = right;
      }
    }
  }
  return bestIdx;
}

// ループ境界のクリック音を除去するクロスフェードバッファ生成
function getLoopCrossfadedBuffer(
  ctx: BaseAudioContext,
  cached: FetchedSample,
  loopStartSec: number,
  loopEndSec: number
): AudioBuffer {
  const key = `${loopStartSec.toFixed(4)}_${loopEndSec.toFixed(4)}`;
  if (!cached._loopXfadeCache) {
    cached._loopXfadeCache = new Map<string, AudioBuffer>();
  }
  const existing = cached._loopXfadeCache.get(key);
  if (existing) return existing;

  const src = cached.buffer;
  const sr = src.sampleRate;
  const ch0 = src.getChannelData(0);

  const rawStart = Math.max(0, Math.floor(loopStartSec * sr));
  const rawEnd = Math.min(src.length, Math.floor(loopEndSec * sr));

  // 1. 正のゼロ交差点検出 (loopStartSample)
  let loopStartSample = rawStart;
  let minStartDist = 999999;
  const searchStartRad = Math.min(400, Math.floor(sr * 0.010));
  for (let i = Math.max(1, rawStart - searchStartRad); i < Math.min(src.length - 1, rawStart + searchStartRad); i++) {
    if (ch0[i - 1] <= 0 && ch0[i] > 0) {
      const dist = Math.abs(i - rawStart);
      if (dist < minStartDist) {
        minStartDist = dist;
        loopStartSample = i;
      }
    }
  }

  // 2. 位相・波形相関が最大となる正のゼロ交差点検出 (loopEndSample)
  const corrLen = Math.min(180, Math.floor(sr * 0.004));
  let loopEndSample = rawEnd;
  let bestCorr = -Infinity;
  const searchEndRad = Math.min(500, Math.floor(sr * 0.012));
  for (let i = Math.max(1, rawEnd - searchEndRad); i < Math.min(src.length - 1 - corrLen, rawEnd + searchEndRad); i++) {
    if (ch0[i - 1] <= 0 && ch0[i] > 0) {
      let corr = 0;
      for (let k = 0; k < corrLen; k++) {
        corr += ch0[loopStartSample + k] * ch0[i + k];
      }
      if (corr > bestCorr) {
        bestCorr = corr;
        loopEndSample = i;
      }
    }
  }

  const loopLenSamples = Math.max(100, loopEndSample - loopStartSample);
  const xfadeSec = Math.min(0.010, (loopLenSamples / sr) * 0.25);
  const xfadeSamples = Math.max(1, Math.floor(xfadeSec * sr));

  const newBuffer = ctx.createBuffer(src.numberOfChannels, src.length, sr);
  for (let ch = 0; ch < src.numberOfChannels; ch++) {
    const srcData = src.getChannelData(ch);
    const dstData = newBuffer.getChannelData(ch);
    dstData.set(srcData);

    // 位相連続クロスフェード: loopEnd の手前 xfadeSamples を loopStart の手前波形と滑らかにブレンド
    for (let i = 0; i < xfadeSamples; i++) {
      const tailIdx = loopEndSample - xfadeSamples + i;
      const headIdx = loopStartSample - xfadeSamples + i;
      if (tailIdx < 0 || tailIdx >= src.length || headIdx < 0 || headIdx >= src.length) continue;
      const t = i / xfadeSamples;
      const fadeOut = Math.cos((t * Math.PI) / 2);
      const fadeIn = Math.sin((t * Math.PI) / 2);
      dstData[tailIdx] = srcData[tailIdx] * fadeOut + srcData[headIdx] * fadeIn;
    }
  }

  cached._loopXfadeCache.set(key, newBuffer);
  return newBuffer;
}

// ------------------------------------------------------------
// 生波形(未ピッチシフト)のセグメントを組み立てる。
// ------------------------------------------------------------
function buildRawSegment(
  ctx: BaseAudioContext,
  cached: FetchedSample,
  startOffsetInWav: number,
  requiredSampleSec: number,
  loopRange: { loopStartSec: number; loopEndSec: number } | null
): AudioBuffer {
  const src = cached.buffer;
  const sr = src.sampleRate;
  const outLen = Math.max(1, Math.round(requiredSampleSec * sr));
  const outBuffer = ctx.createBuffer(src.numberOfChannels, outLen, sr);
  const startSample = Math.max(0, Math.floor(startOffsetInWav * sr));

  if (!loopRange) {
    for (let ch = 0; ch < src.numberOfChannels; ch++) {
      const s = src.getChannelData(ch);
      const d = outBuffer.getChannelData(ch);
      for (let i = 0; i < outLen; i++) {
        const idx = startSample + i;
        d[i] = idx < s.length ? s[idx] : 0;
      }
    }
    return outBuffer;
  }

  // ループ区間のシームレス周回
  const xfaded = getLoopCrossfadedBuffer(ctx, cached, loopRange.loopStartSec, loopRange.loopEndSec);
  const loopStartSample = Math.max(0, Math.floor(loopRange.loopStartSec * sr));
  const loopEndSample = Math.min(xfaded.length, Math.floor(loopRange.loopEndSec * sr));
  const loopLenSec = Math.max(0.001, loopRange.loopEndSec - loopRange.loopStartSec);
  const xfadeSamples = Math.max(1, Math.min(Math.floor(0.020 * sr), Math.floor((loopEndSample - loopStartSample) * 0.25)));
  // クロスフェード完了後の実効ループ周回長
  const loopLen = Math.max(1, loopEndSample - loopStartSample);

  for (let ch = 0; ch < src.numberOfChannels; ch++) {
    const s = xfaded.getChannelData(ch % xfaded.numberOfChannels);
    const d = outBuffer.getChannelData(ch);
    for (let i = 0; i < outLen; i++) {
      const absIdx = startSample + i;
      let idx: number;
      if (absIdx < loopEndSample) {
        idx = absIdx;
      } else {
        const loopOffset = (absIdx - loopEndSample) % loopLen;
        idx = loopStartSample + loopOffset;
      }
      d[i] = idx < s.length ? s[idx] : 0;
    }
  }
  return outBuffer;
}

// ============================================================
// メインのレンダリング関数
// ============================================================
export async function renderStudioOffline(
  notes: any[],
  tempo: number,
  voicebank: string,
  onProgress?: (pct: number) => void
): Promise<string | null> {
  if (!notes || notes.length === 0) return null;

  const sortedNotes = [...notes].sort((a, b) => (a.tick || 0) - (b.tick || 0));

  onProgress?.(2);

  // 1. 曲のタイムラインとテンポ変更マーカーを構築
  const baseTempo = (typeof tempo === 'number' && tempo > 0) ? tempo : 120;
  interface TempoMarker {
    tick: number;
    bpm: number;
  }
  const tempoMarkers: TempoMarker[] = [{ tick: 0, bpm: baseTempo }];
  for (const n of sortedNotes) {
    if (typeof n.tempo === 'number' && n.tempo > 0) {
      const t = Math.max(0, n.tick || 0);
      if (t === 0) {
        tempoMarkers[0].bpm = n.tempo;
      } else {
        tempoMarkers.push({ tick: t, bpm: n.tempo });
      }
    }
  }
  tempoMarkers.sort((a, b) => a.tick - b.tick);
  const uniqueTempoMarkers: TempoMarker[] = [];
  for (const tm of tempoMarkers) {
    if (uniqueTempoMarkers.length > 0 && uniqueTempoMarkers[uniqueTempoMarkers.length - 1].tick === tm.tick) {
      uniqueTempoMarkers[uniqueTempoMarkers.length - 1].bpm = tm.bpm;
    } else {
      uniqueTempoMarkers.push(tm);
    }
  }

  function tickToTimeSec(targetTick: number): number {
    if (targetTick <= 0) return 0;
    let totalSec = 0;
    let prevTick = 0;
    let currentBpm = uniqueTempoMarkers[0]?.bpm || 120;
    for (let i = 0; i < uniqueTempoMarkers.length; i++) {
      const m = uniqueTempoMarkers[i];
      if (m.tick > targetTick) break;
      if (m.tick > prevTick) {
        const dtTicks = m.tick - prevTick;
        totalSec += dtTicks * (60 / (currentBpm * 480));
        prevTick = m.tick;
      }
      currentBpm = m.bpm;
    }
    if (targetTick > prevTick) {
      const dtTicks = targetTick - prevTick;
      totalSec += dtTicks * (60 / (currentBpm * 480));
    }
    return totalSec;
  }

  let maxTick = 0;
  for (const n of sortedNotes) {
    const endTick = (n.tick || 0) + (n.length || 480);
    if (endTick > maxTick) maxTick = endTick;
  }
  const totalDurationSec = Math.max(1.0, tickToTimeSec(maxTick) + 1.5);

  // 2. 必要なサンプルの一覧を収集
  interface NoteSchedulingInfo {
    note: any;
    startTimeSec: number;
    durationSec: number;
    cacheKey: string;
    prevLyric?: string;
  }

  const schedulingInfos: NoteSchedulingInfo[] = [];
  const uniqueSampleMap = new Map<string, { alias: string; prevLyric?: string; noteNum: number }>();

  for (let i = 0; i < sortedNotes.length; i++) {
    const n = sortedNotes[i];
    if (isRest(n.lyric)) continue;

    const lyric = n.lyric || 'あ';
    const prevNote = i > 0 ? sortedNotes[i - 1] : null;
    const isContinuous = Boolean(prevNote && !isRest(prevNote.lyric) && (n.tick - (prevNote.tick + (prevNote.length || 480)) <= 240));
    const prevLyric = isContinuous ? prevNote.lyric : undefined;
    const noteNum = n.noteNum || 60;
    const startTimeSec = tickToTimeSec(n.tick || 0);
    const endTimeSec = tickToTimeSec((n.tick || 0) + (n.length || 480));
    const durationSec = Math.max(0.01, endTimeSec - startTimeSec);
    const key = `${voicebank}:${lyric}:${prevLyric || ''}:${noteNum}`;

    if (!uniqueSampleMap.has(key)) {
      uniqueSampleMap.set(key, { alias: lyric, prevLyric, noteNum });
    }

    schedulingInfos.push({
      note: n,
      startTimeSec,
      durationSec,
      cacheKey: key,
      prevLyric
    });
  }

  onProgress?.(5);

  // 3. サンプルを並行バッチで取得 (進捗: 5% -> 30%)
  const sampleEntries = Array.from(uniqueSampleMap.entries());
  const BATCH_SIZE = 8;
  const sampleDataMap = new Map<string, FetchedSample | null>();

  for (let i = 0; i < sampleEntries.length; i += BATCH_SIZE) {
    const batch = sampleEntries.slice(i, i + BATCH_SIZE);
    await Promise.all(
      batch.map(async ([key, req]) => {
        const sample = await fetchSampleWithMeta(voicebank, req.alias, req.prevLyric, req.noteNum);
        sampleDataMap.set(key, sample);
      })
    );

    if (sampleEntries.length > 0) {
      const fetchPct = Math.round(5 + ((i + batch.length) / sampleEntries.length) * 25);
      onProgress?.(Math.min(30, fetchPct));
    }
  }

  onProgress?.(32);

  // 4. OfflineAudioContext (44.1kHz, 2チャンネル) のセットアップ
  const sampleRate = 44100;
  const totalFrames = Math.ceil(totalDurationSec * sampleRate);
  const offlineCtx = new OfflineAudioContext(2, totalFrames, sampleRate);

  // マスタリングエフェクトチェーン
  const masterGain = offlineCtx.createGain();
  masterGain.gain.setValueAtTime(0.95, 0);

  // スタジオ品質・クリアボーカルマスタリングチェーン (こもり感を一掃し、ヌケと滑舌の明瞭度を最大化)
  // 1. サブベースカット (60Hz HPF)
  const masterHpf = offlineCtx.createBiquadFilter();
  masterHpf.type = 'highpass';
  masterHpf.frequency.setValueAtTime(60, 0);
  masterHpf.Q.setValueAtTime(0.707, 0);

  // 2. [スタジオDe-Mud] 350Hz近傍の濁り・こもりをすっきりカット
  const masterDeMud = offlineCtx.createBiquadFilter();
  masterDeMud.type = 'peaking';
  masterDeMud.frequency.setValueAtTime(350, 0);
  masterDeMud.gain.setValueAtTime(-1.5, 0);
  masterDeMud.Q.setValueAtTime(1.2, 0);

  // 3. [スタジオPresence & Articulation] 3.8kHz 子音のアタック・発音の輪郭をクリアに強調
  const masterPresence = offlineCtx.createBiquadFilter();
  masterPresence.type = 'peaking';
  masterPresence.frequency.setValueAtTime(3800, 0);
  masterPresence.gain.setValueAtTime(0.0, 0);
  masterPresence.Q.setValueAtTime(1.0, 0);

  // 4. [スタジオAir & Brilliance] 9.0kHz ハイシェルフで抜けと透明感を付加
  const masterAir = offlineCtx.createBiquadFilter();
  masterAir.type = 'highshelf';
  masterAir.frequency.setValueAtTime(9000, 0);
  masterAir.gain.setValueAtTime(0.0, 0);

  // 5. [スタジオ超高域セーフティLPF] 17.5kHz以上の不要な折り返しノイズのみをカット
  const masterLpf = offlineCtx.createBiquadFilter();
  masterLpf.type = 'lowpass';
  masterLpf.frequency.setValueAtTime(17500, 0);
  masterLpf.Q.setValueAtTime(0.707, 0);

  // クリッピング防止コンプレッサー/リミッター
  const masterLimiter = offlineCtx.createDynamicsCompressor();
  masterLimiter.threshold.setValueAtTime(-1.0, 0);
  masterLimiter.knee.setValueAtTime(6.0, 0);
  masterLimiter.ratio.setValueAtTime(4.0, 0);
  masterLimiter.attack.setValueAtTime(0.003, 0);
  masterLimiter.release.setValueAtTime(0.05, 0);

  masterGain.connect(masterHpf);
  masterHpf.connect(masterDeMud);
  masterDeMud.connect(masterPresence);
  masterPresence.connect(masterAir);
  masterAir.connect(masterLpf);
  masterLpf.connect(masterLimiter);
  masterLimiter.connect(offlineCtx.destination);

  // 5. 各ノートの音響ノードをオフラインコンテキストにスケジュール (進捗: 32% -> 40%)
  // 音源が解決できないノートを人工的な sawtooth で埋めると、UTAU音源の欠落が
  // 「ノイズの多い正常レンダリング」に見えてしまうため、ここでは音源サンプルのみを使用する。
  // [修正] このループはノートごとに自己相関計算+PSOLA+デクリックという
  // 重いCPU処理を「同期的に」行っており、ノート数の多い曲では数秒〜十数秒
  // メインスレッドを占有し続けてタブが完全に固まって見えていた。
  // 数ノートごとに1回、明示的にイベントループへ制御を返す(yield)ことで、
  // 処理時間そのものは変わらないが、ブラウザが固まらず(UIが反応し続け、
  // 進捗表示も更新され続ける)ようにする。
  const YIELD_EVERY_N_NOTES = 2;
  let resolvedSampleCount = 0;
  let missingSampleCount = 0;
  let schedulingFailureCount = 0;
  for (let idx = 0; idx < schedulingInfos.length; idx++) {
    if (idx > 0 && idx % YIELD_EVERY_N_NOTES === 0) {
      await new Promise((resolve) => setTimeout(resolve, 8));
      onProgress?.(Math.round(32 + (idx / schedulingInfos.length) * 8));
    }
    const { note, startTimeSec, durationSec, cacheKey } = schedulingInfos[idx];
    const cached = sampleDataMap.get(cacheKey);

    if (cached && cached.buffer) {
      try {
        const sampleBase = cached.baseMidi || 60;
        const semitoneShift = softClampSemitone(note.noteNum - sampleBase);
        // PSOLA非適用時(フォールバック)のオーバーラップ補正用。通常の再生には使わない。
        const baseRate = Math.min(4.0, Math.max(0.18, Math.pow(2, semitoneShift / 12)));
        const pitchRatio = Math.pow(2, semitoneShift / 12);

        const offsetSec = Math.max(0, (cached.left_blank || 0) / 1000);
        const preuttSec = Math.max(0, (cached.preutterance || 0) / 1000);
        const fixedSec = Math.max(0, (cached.fixed_range || 0) / 1000);
        // 先行発音時間を基準にノート開始位置を補正する
        const effectivePreuttSec = preuttSec;
        const wavDuration = cached.buffer.duration;

        const rb = cached.right_blank || 0;
        let cutoffEndSec = wavDuration;
        if (rb > 0) {
          cutoffEndSec = Math.max(offsetSec + 0.05, wavDuration - (rb / 1000));
        } else if (rb < 0) {
          cutoffEndSec = Math.max(offsetSec + 0.05, Math.min(wavDuration, offsetSec + Math.abs(rb) / 1000));
        }
        const maxSampleDur = Math.max(0.04, cutoffEndSec - offsetSec);

        const actualStartTime = Math.max(0, startTimeSec - effectivePreuttSec);
        const timeDiff = actualStartTime - (startTimeSec - effectivePreuttSec);
        const startOffsetInWav = Math.min(offsetSec + timeDiff, cutoffEndSec - 0.02);
        const playLen = effectivePreuttSec + durationSec;

        const safePitchRatio = Math.min(4.0, Math.max(0.18, pitchRatio));

        // ピッチベンド解析（明示的な指定がない場合も、前のノートと接続していれば自動ポルタメントを適用）
        let bendPoints: PitchPoint[] | null = null;
        if (hasExplicitUstPortamento(note)) {
          try {
            const rawPoints = parsePitchBend(note.pbs || '', note.pbw || '', note.pby || '', note.pbm || '');
            const durMs = durationSec * 1000;
            if (rawPoints.length > 0 && durMs > rawPoints[rawPoints.length - 1].offsetMs) {
              const shapes = String(note.pbm || '').split(',').map((s: string) => s.trim().toLowerCase());
              const rawShape = shapes[Math.max(0, rawPoints.length - 1)];
              const shape: '' | 's' | 'r' | 'j' =
                rawShape === 's' || rawShape === 'r' || rawShape === 'j' ? rawShape : '';
              rawPoints.push({ offsetMs: durMs, semitone: 0, shape });
            }
            bendPoints = rawPoints;
          } catch (e) {
            bendPoints = null;
          }
        } else {
          // 前のノートが存在し連続している場合、自動でUTAU標準P2P3ポルタメントを付与して機械的階段ピッチを排除
          const prevInfo = idx > 0 ? schedulingInfos[idx - 1] : null;
          const isPrevConnected = prevInfo && (startTimeSec - (prevInfo.startTimeSec + prevInfo.durationSec) <= 0.05);
          if (isPrevConnected && prevInfo && prevInfo.note.noteNum !== note.noteNum) {
            const autoPoints = generateUtauPortamentoPoints(
              note.noteNum,
              prevInfo.note.noteNum,
              durationSec * 1000,
              { portamentoMs: 100, vibratoDepthSemitones: durationSec > 0.6 ? 0.18 : 0 }
            );
            bendPoints = smoothPitchBendPoints(autoPoints);
          }
        }

        const nextInfoForPitch = idx + 1 < schedulingInfos.length ? schedulingInfos[idx + 1] : null;
        const isNextConnectedForPitch = nextInfoForPitch && (nextInfoForPitch.startTimeSec - (startTimeSec + durationSec) <= 0.015);
        if (isNextConnectedForPitch && nextInfoForPitch) {
          bendPoints = appendNextNotePreBitePoints(
            bendPoints,
            note.noteNum,
            durationSec * 1000,
            nextInfoForPitch.note
          );
        }

        const computeLoopRange = (consumeSec: number): { loopStartSec: number; loopEndSec: number } | null => {
          if (consumeSec <= maxSampleDur + 0.02) return null;
          // 語尾の呼気・息漏れノイズがループに巻き込まれるのを防ぐため、末尾から十分手前(少なくとも40ms)でループ
          const safeEndSec = Math.min(wavDuration - 0.04, cutoffEndSec - 0.04);
          const safeStartSec = offsetSec + Math.max(0.04, fixedSec || preuttSec || 0.06);
          const loopStartSec = Math.min(safeEndSec - 0.05, safeStartSec);
          const loopEndSec = Math.max(loopStartSec + 0.04, safeEndSec);
          return loopEndSec > loopStartSec + 0.03 ? { loopStartSec, loopEndSec } : null;
        };

        const requiredSampleSec = Math.max(0.08, playLen + 0.12);
        const loopRange = computeLoopRange((startOffsetInWav - offsetSec) + playLen);
        const rawSegmentBuffer = buildRawSegment(
          offlineCtx,
          cached,
          startOffsetInWav,
          requiredSampleSec,
          loopRange
        );

        let finalBuffer = rawSegmentBuffer;
        let sourceRate = 1.0;

        // 音高差(semitoneShift)がある場合、TD-PSOLAリサンプラーで原音のフォルマント(声質)を
        // 100%保持したままピッチシフトを行い、ロボット的な不自然さや早回し感を解消
        // ベンド(ポルタメント/ビブラート)もPSOLA内部で適用する。playbackRateで後掛けすると
        // 声質(フォルマント)が動き、さらに再生速度変化でノートのタイミングもずれるため。
        let bendAppliedInPsola = false;
        if (Math.abs(semitoneShift) >= 0.08 || (bendPoints && bendPoints.length > 0)) {
          try {
            const curveFn = bendPoints && bendPoints.length > 0
              ? makeSemitoneCurve(bendPoints, startTimeSec - actualStartTime)
              : undefined;
            finalBuffer = await psolaPitchShiftBuffer(
              offlineCtx,
              rawSegmentBuffer,
              safePitchRatio,
              {
                minF0Hz: 75,
                maxF0Hz: 850,
                voicingThreshold: 0.6,
                pitchCurveSemitones: curveFn,
                onPitchCurveApplied: (applied) => { bendAppliedInPsola = applied; }
              }
            );
            sourceRate = 1.0;
          } catch (psolaErr) {
            console.warn('[wasmEngine] PSOLA processing fallback to resampling:', psolaErr);
            finalBuffer = rawSegmentBuffer;
            sourceRate = safePitchRatio;
          }
        } else {
          sourceRate = safePitchRatio;
        }

        const source = offlineCtx.createBufferSource();
        source.buffer = finalBuffer;
        source.playbackRate.setValueAtTime(sourceRate, Math.max(0, actualStartTime));

        // ピッチベンド（ポルタメントやビブラート）を基準レートに滑らかに適用
        if (bendPoints && !bendAppliedInPsola) {
          try {
            const isUsingPsola = finalBuffer !== rawSegmentBuffer;
            const bendBaseRate = isUsingPsola ? 1.0 : safePitchRatio;
            scheduleSafePitchRamp(
              source.playbackRate,
              bendBaseRate,
              bendPoints,
              startTimeSec,
              (st) => bendBaseRate * Math.max(0.5, Math.min(2.0, Math.pow(2, st / 12))),
              Math.max(0, actualStartTime),
              startTimeSec + durationSec
            );
          } catch (e) {
            // ベンド適用に失敗しても基準ピッチのまま続行
          }
        }

        const gain = offlineCtx.createGain();
        const volGain = Math.max(0.05, Math.min(1.5, (note.intensity || 120) / 120)) * 0.95;

        const tStart = actualStartTime;
        // UTAU標準: Overlapに基づくアタック時間
        const overlapSec = Math.max(0, (cached.overlap || 0) / 1000);
        const attackDur = Math.max(0.008, Math.min(0.045, overlapSec || 0.012));
        const tAttack = tStart + attackDur;

        // 次のノートがあるか確認し、次のノートの先行発声・オーバーラップに合わせてリリースを調整
        const nextInfo = idx + 1 < schedulingInfos.length ? schedulingInfos[idx + 1] : null;
        const isNextConnected = nextInfo && (nextInfo.startTimeSec - (startTimeSec + durationSec) <= 0.05);

        let releaseDur = 0.020;
        let noteEndTime = startTimeSec + durationSec;
        if (isNextConnected && nextInfo) {
          const nextCached = sampleDataMap.get(nextInfo.cacheKey);
          const nextOverlapSec = Math.max(0, (nextCached?.overlap || 0) / 1000);
          noteEndTime = Math.max(
            startTimeSec + durationSec,
            nextInfo.startTimeSec - Math.max(0, (nextCached?.preutterance || 0) / 1000) + nextOverlapSec
          );
          releaseDur = Math.max(0.015, nextOverlapSec || 0.020);
        }

        const tDecay = Math.max(tAttack + 0.003, noteEndTime - releaseDur);
        const tEnd = Math.max(tDecay + 0.003, noteEndTime);

        gain.gain.setValueAtTime(0.0, tStart);
        gain.gain.linearRampToValueAtTime(volGain, tAttack);
        if (tDecay > tAttack + 0.002) {
          gain.gain.setValueAtTime(volGain, tDecay);
        }
        gain.gain.linearRampToValueAtTime(0.0, tEnd);
        gain.gain.setValueAtTime(0.0, tEnd + 0.002);

        const hpf = offlineCtx.createBiquadFilter();
        hpf.type = 'highpass';
        hpf.frequency.setValueAtTime(80, tStart);
        hpf.Q.setValueAtTime(0.707, tStart);

        source.connect(hpf);
        hpf.connect(gain);
        gain.connect(masterGain);

        source.start(actualStartTime, 0);
        source.stop(tEnd + 0.01);
        resolvedSampleCount++;
      } catch (err) {
        schedulingFailureCount++;
        console.warn('[wasmEngine] Note scheduling failed; skipping unresolved note:', err);
      }
    } else {
      missingSampleCount++;
      console.warn(
        `[wasmEngine] Voice sample unresolved; skipping note lyric='${note.lyric || ''}' noteNum=${note.noteNum}`
      );
    }
  }

  if (schedulingInfos.length > 0 && resolvedSampleCount === 0) {
    throw new Error(
      `Web Audio fallback could not resolve any voice samples (missing=${missingSampleCount}, schedulingFailed=${schedulingFailureCount}).`
    );
  }

  if (missingSampleCount > 0 || schedulingFailureCount > 0) {
    console.warn(
      `[wasmEngine] Voice sample fallback skipped ${missingSampleCount + schedulingFailureCount} note(s); ` +
      'unresolved notes are left silent instead of synthesizing a sawtooth fallback.'
    );
  }

  onProgress?.(40);

  // 6. オフラインレンダリング実行 (進捗: 40% -> 90%)
  // PSOLA処理が加わった分、単純resampleより重いのでETA見積もりを底上げ
  let progressInterval: number | null = null;
  let currentRenderPct = 40;
  const estimatedRenderTimeMs = Math.min(15000, Math.max(600, totalDurationSec * 220));
  const startTime = performance.now();

  progressInterval = window.setInterval(() => {
    const elapsed = performance.now() - startTime;
    const ratio = Math.min(0.98, elapsed / estimatedRenderTimeMs);
    currentRenderPct = Math.round(40 + ratio * 50); // 40% ~ 90%
    onProgress?.(currentRenderPct);
  }, 100);

  let renderedBuffer: AudioBuffer;
  try {
    renderedBuffer = await offlineCtx.startRendering();
  } finally {
    if (progressInterval !== null) {
      clearInterval(progressInterval);
      progressInterval = null;
    }
  }

  onProgress?.(92);

  // 7. DCオフセットの除去、マスターノーマライズ(-0.3dBFS) & ソフトリミッター
  const nCh = renderedBuffer.numberOfChannels;
  const nFrames = renderedBuffer.length;

  let masterMaxAbs = 0;
  for (let ch = 0; ch < nCh; ch++) {
    const data = renderedBuffer.getChannelData(ch);
    // DCオフセット除去
    let sum = 0;
    for (let i = 0; i < nFrames; i++) sum += data[i];
    const dc = sum / Math.max(1, nFrames);
    if (Math.abs(dc) > 1e-5) {
      for (let i = 0; i < nFrames; i++) data[i] -= dc;
    }
    for (let i = 0; i < nFrames; i++) {
      const a = Math.abs(data[i]);
      if (a > masterMaxAbs) masterMaxAbs = a;
    }
  }

  // 0dBFSクリッピング防止: ピークが0.965(-0.3dBFS)を超える場合はリニアに安全ノーマライズ
  // 不自然なtanh歪み（高調波サチュレーション）を排除し、透明感のある原音波形を100%保持
  const targetPeak = 0.965;
  const scale = masterMaxAbs > targetPeak ? targetPeak / masterMaxAbs : 1.0;

  for (let ch = 0; ch < nCh; ch++) {
    const data = renderedBuffer.getChannelData(ch);
    for (let i = 0; i < nFrames; i++) {
      let x = data[i] * scale;
      const absX = Math.abs(x);
      if (absX > 0.98) {
        const sign = x < 0 ? -1 : 1;
        const excess = absX - 0.98;
        x = sign * (0.98 + 0.019 * Math.tanh(excess / 0.019));
      }
      data[i] = x;
    }
  }

  // 不要になった中間リソースを速やかに明示的解放
  sampleDataMap.clear();
  schedulingInfos.length = 0;

  // 8. AudioBuffer を高音質 16-bit PCM WAV Blob へエンコード (進捗: 96% -> 100%)
  await new Promise((r) => setTimeout(r, 50)); // UI更新用yield
  const wavBlob = bufferToWav(renderedBuffer);
  const ab = await wavBlob.arrayBuffer();
  cleanWavArrayBuffer(ab);
  const cleanBlob = new Blob([ab], { type: 'audio/wav' });

  onProgress?.(100);

  return URL.createObjectURL(cleanBlob);
}

export const renderWasm = renderStudioOffline;
