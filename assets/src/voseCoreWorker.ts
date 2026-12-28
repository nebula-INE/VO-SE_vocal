// ============================================================
// voseCoreWorker.ts
//
// execute_render() はWORLD解析(Harvest/CheapTrick/D4C)を含む重い同期処理で、
// メインスレッドのJSから ccall() で直接呼ぶとブラウザタブが完全にフリーズし、
// 進捗表示すら更新できなくなる（「一生終わらない」ように見える原因）。
// ここでWASMモジュールの実行そのものをWeb Workerへ移し、メインスレッドは
// 応答性を保ったまま結果を待てるようにする。
//
// ★重要: このWorkerは type:'module' で生成される前提。モジュールWorker内では
// importScripts() が使えない(仕様上非対応・例外になる)ため、vose_core.js は
// 動的 import() で読み込む。そのためビルド側も -s EXPORT_ES6=1 で
// 正式なESモジュール(`export default createVoseCoreModule`)として
// 出力する必要がある(build-wasm.yml参照)。
//
// 注意: Web WorkerにはDOM(document)もWeb Audio APIも無いため、
// サンプルのfetch/decode/リサンプリングは引き続きメインスレッド
// (voseCoreClient.ts)側で行い、ここには「登録キー＋Float32 PCM＋oto値」と
// 「NoteEvent構築に必要なプレーンな値」だけを渡す。
//
// [修正] 2点追加/修正:
//   1. set_oto_data() を呼ぶロジックが丸ごと欠けていたため追加。
//      (vose_core.h の OtoEntry は wasm32で632バイト、フィールドは
//       filename/cutoff/alias[64]/wav_path[512]/offset/consonant/blank/
//       preutterance/overlap。実際にレンダリングで参照されるのは
//       alias(map_time用のoffset/consonant/cutoff)・preutterance・overlap
//       のみで、filenameとwav_path[512]・blankは未使用。filenameは
//       ダングリングポインタを避けるため常に0(nullptr)を渡す)
//   2. 休符/ノート間の無音区間を NO_VOICE な NoteEvent (wav_path=0) として
//      明示的に渡せるようにした。execute_render_impl 側はノートを
//      絶対時刻ではなく pitch_length(5msフレーム数)の単純連結として
//      扱うため、無音区間を渡し忘れると曲全体のタイミングがズレる。
//   3. [バグ修正] 元の実装は allocatedPtrs (notesPtr/pitchCurvePtr/
//      wavPathPtr等)の解放処理が `if (progressFnPtr)` の中に入っており、
//      addFunction()呼び出し前に例外が起きた場合にメモリリークしていた。
//      解放処理をprogressFnPtrの有無から独立させた。
// ============================================================

// @ts-ignore
import createVoseCoreModule from './wasm/vose_core.js';

interface VoseCoreModule {
  ccall: (name: string, retType: string | null, argTypes: string[], args: unknown[]) => unknown;
  setValue: (ptr: number, value: number, type: string) => void;
  stringToUTF8: (str: string, outPtr: number, maxBytes: number) => void;
  lengthBytesUTF8: (str: string) => number;
  _malloc: (size: number) => number;
  _free: (ptr: number) => void;
  _load_embedded_resource?: (phonemePtr: number, rawData: number, sampleCount: number) => void;
  _load_embedded_resource_f32?: (phonemePtr: number, rawData: number, sampleCount: number) => void;
  addFunction: (fn: (...args: number[]) => number | void, signature: string) => number;
  removeFunction: (ptr: number) => void;
  HEAPU8: Uint8Array;
  HEAPF32: Float32Array;
  HEAPF64: Float64Array;
  FS: {
    readFile: (path: string, opts?: { encoding?: string }) => Uint8Array;
    unlink?: (path: string) => void;
  };
}

// @ts-ignore
declare const self: DedicatedWorkerGlobalScope;

self.onerror = (e) => {
  console.error('[Worker Error]', e);
  const resp: RenderResponseMsg = {
    type: 'error',
    requestId: 0,
    message: typeof e === 'string' ? e : ((e as any)?.message || 'Worker runtime error')
  };
  (self as unknown as Worker).postMessage(resp);
};

// @ts-ignore
self.onunhandledrejection = (e: PromiseRejectionEvent) => {
  console.error('[Worker UnhandledRejection]', e);
  const resp: RenderResponseMsg = {
    type: 'error',
    requestId: 0,
    message: `Worker unhandled rejection: ${e?.reason?.message || e?.reason || e}`
  };
  (self as unknown as Worker).postMessage(resp);
};

// ------------------------------------------------------------
// NoteEvent構造体レイアウト (vose_core.wasm / wasm32環境 / #pragma pack(push, 8))
//   wav_path:               offset 0   (4B, const char*)
//   pitch_curve:            offset 4   (4B, double*)
//   pitch_length:           offset 8   (4B, int)
//   gender_curve:           offset 12  (4B, double*)
//   tension_curve:          offset 16  (4B, double*)
//   breath_curve:           offset 20  (4B, double*)
//   vibrato_depth_curve:    offset 24  (4B, double*)
//   vibrato_rate_curve:     offset 28  (4B, double*)
//   vibrato_curve_length:   offset 32  (4B, int)
//   portamento_offsets:     offset 36  (4B, double*)
//   portamento_length:      offset 40  (4B, int)
//   (44-47: 4バイトパディング - doubleの8バイトアライメントのため)
//   intensity:              offset 48  (8B, double)
//   modulation:             offset 56  (8B, double)
//   start_time_ms:          offset 64  (8B, double)
//   preutterance_ms:        offset 72  (8B, double)
//   overlap_ms:             offset 80  (8B, double)
//   formant_curve:          offset 88  (4B, double*)
//   合計96バイト (sizeof(NoteEvent) = 96)
// ------------------------------------------------------------
const NOTE_EVENT_SIZE = 96;
const OFF_WAV_PATH = 0;
const OFF_PITCH_CURVE = 4;
const OFF_PITCH_LENGTH = 8;
const OFF_GENDER_CURVE = 12;
const OFF_TENSION_CURVE = 16;
const OFF_BREATH_CURVE = 20;
const OFF_VIBRATO_DEPTH_CURVE = 24;
const OFF_VIBRATO_RATE_CURVE = 28;
const OFF_VIBRATO_CURVE_LENGTH = 32;
const OFF_PORTAMENTO_OFFSETS = 36;
const OFF_PORTAMENTO_LENGTH = 40;
const OFF_INTENSITY = 48;
const OFF_MODULATION = 56;
const OFF_START_TIME_MS = 64;
const OFF_PREUTTERANCE_MS = 72;
const OFF_OVERLAP_MS = 80;
const OFF_FORMANT_CURVE = 88;

// ------------------------------------------------------------
// OtoEntry構造体レイアウト (vose_core.h より。wasm32前提)
//   struct OtoEntry {
//     const char* filename;   // 4B  (offset 0)
//     double      cutoff;     // 8B  (4Bパディング後、offset 8)
//     char        alias[64];  //     (offset 16)
//     char        wav_path[512]; //  (offset 80)
//     double      offset;     //     (offset 592, 592は8の倍数なのでパディング無し)
//     double      consonant;  //     (offset 600)
//     double      blank;      //     (offset 608, ※未使用フィールド)
//     double      preutterance; //   (offset 616)
//     double      overlap;    //     (offset 624)
//   };                        // 合計632バイト
//
// レンダリング側(map_time/execute_render_impl)が実際に参照するのは
// alias(mapキー)・offset・consonant・cutoff・preutterance・overlapのみ。
// filenameとwav_path[512]は未使用、blankも未使用(cutoffが実際の
// 右ブランク/カットオフとして使われる)。filenameはダングリング
// ポインタを避けるため常に0(nullptr)を渡す。
// ------------------------------------------------------------
const OTO_ENTRY_SIZE = 632;
const OFF_OTO_FILENAME = 0;
const OFF_OTO_CUTOFF = 8;
const OFF_OTO_ALIAS = 16;
const OTO_ALIAS_MAX_BYTES = 64;
const OFF_OTO_WAV_PATH = 80;
const OTO_WAV_PATH_MAX_BYTES = 512;
const OFF_OTO_OFFSET = 592;
const OFF_OTO_CONSONANT = 600;
const OFF_OTO_BLANK = 608;
const OFF_OTO_PREUTTERANCE = 616;
const OFF_OTO_OVERLAP = 624;

let modPromise: Promise<VoseCoreModule> | null = null;

// C++側の fprintf(stderr/stdout, ...) をここで横取りして直近N行を保持する。
// Safari等でWeb Workerのコンソール出力を追うのが難しい環境でも、
// レンダリング失敗時にこのログをエラーメッセージへ含めて
// メインスレッド(アプリの通常のログ表示)へ届けるため。
const MAX_CAPTURED_LINES = 30;
const capturedLog: string[] = [];
function captureLine(line: string): void {
  capturedLog.push(line);
  if (capturedLog.length > MAX_CAPTURED_LINES) capturedLog.shift();
}
function getCapturedLogText(): string {
  return capturedLog.join('\n');
}

function validateWavIsAudible(wavBytes: Uint8Array): void {
  if (wavBytes.length < 44) {
    throw new Error('WASMレンダリング結果のWAVが短すぎます。');
  }
  const view = new DataView(wavBytes.buffer, wavBytes.byteOffset, wavBytes.byteLength);
  const ascii = (offset: number, length: number) => {
    let out = '';
    for (let i = 0; i < length; i++) out += String.fromCharCode(view.getUint8(offset + i));
    return out;
  };
  if (ascii(0, 4) !== 'RIFF' || ascii(8, 4) !== 'WAVE') {
    throw new Error('WASMレンダリング結果が有効なWAVではありません。');
  }

  let offset = 12;
  let channels = 0;
  let bitsPerSample = 0;
  let dataOffset = -1;
  let dataSize = 0;
  while (offset + 8 <= wavBytes.length) {
    const chunkId = ascii(offset, 4);
    const size = view.getUint32(offset + 4, true);
    const body = offset + 8;
    if (chunkId === 'fmt ' && size >= 16 && body + size <= wavBytes.length) {
      channels = view.getUint16(body + 2, true);
      bitsPerSample = view.getUint16(body + 14, true);
    } else if (chunkId === 'data' && body <= wavBytes.length) {
      dataOffset = body;
      dataSize = Math.min(size, wavBytes.length - body);
      break;
    }
    offset = body + size + (size & 1);
  }

  if (dataOffset < 0 || channels <= 0 || bitsPerSample <= 0) {
    throw new Error('WASMレンダリング結果のWAVデータチャンクを確認できません。');
  }

  let peak = 0;
  if (bitsPerSample === 16) {
    const end = dataOffset + (dataSize - (dataSize % 2));
    for (let p = dataOffset; p + 2 <= end; p += 2) {
      peak = Math.max(peak, Math.abs(view.getInt16(p, true)) / 32768);
    }
  } else if (bitsPerSample === 32) {
    const end = dataOffset + (dataSize - (dataSize % 4));
    for (let p = dataOffset; p + 4 <= end; p += 4) {
      peak = Math.max(peak, Math.abs(view.getFloat32(p, true)));
    }
  } else {
    throw new Error(`未対応のWAV bit depthです: ${bitsPerSample}bit`);
  }

  if (!(peak > 1.0e-7)) {
    const log = getCapturedLogText();
    throw new Error(
      'WASMレンダリング結果のWAVが完全な無音です。' +
      (log ? `\\n--- vose_core ログ ---\\n${log}` : '')
    );
  }
}

async function getModule(): Promise<VoseCoreModule> {
  if (modPromise) return modPromise;
  modPromise = (async () => {
    const mod = await createVoseCoreModule({
      locateFile: (path: string) => (path.endsWith('.wasm') ? '/wasm/vose_core.wasm' : path),
      instantiateWasm: (imports: WebAssembly.Imports, successCallback: (inst: WebAssembly.Instance) => void) => {
        (async () => {
          try {
            let instance: WebAssembly.Instance | null = null;
            try {
              const res = await fetch('/wasm/vose_core.wasm');
              if (res.ok) {
                const streamRes = await WebAssembly.instantiateStreaming(res, imports);
                instance = streamRes.instance;
              }
            } catch (streamErr) {
              console.warn('[voseCoreWorker] instantiateStreaming failed, falling back to ArrayBuffer:', streamErr);
            }
            if (!instance) {
              const bufRes = await fetch('/wasm/vose_core.wasm');
              if (!bufRes.ok) throw new Error(`HTTP ${bufRes.status} on /wasm/vose_core.wasm`);
              const bytes = await bufRes.arrayBuffer();
              const compiled = await WebAssembly.instantiate(bytes, imports);
              instance = compiled.instance;
            }
            successCallback(instance);
          } catch (err: any) {
            console.error('[voseCoreWorker] Failed to instantiate WASM via instantiateWasm:', err);
            const resp: RenderResponseMsg = {
              type: 'error',
              requestId: 0,
              message: `WASMモジュールの読み込みに失敗しました: ${err?.message || err}`
            };
            (self as unknown as Worker).postMessage(resp);
          }
        })();
        return {};
      },
      print: (text: string) => {
        captureLine(text);
        console.log('[vose_core stdout]', text);
      },
      printErr: (text: string) => {
        captureLine(text);
        console.error('[vose_core stderr]', text);
      }
    });
    if (!mod.HEAPF32 && mod.HEAPU8) {
      try {
        (mod as any).HEAPF32 = new Float32Array(mod.HEAPU8.buffer);
      } catch (_) {}
    }
    return mod;
  })();
  return modPromise;
}

function allocDoubleArray(mod: VoseCoreModule, values: number[] | Float64Array | null): number {
  if (!values || values.length === 0) return 0;
  const ptr = mod._malloc(values.length * 8);
  if (values instanceof Float64Array) {
    mod.HEAPF64.set(values, ptr / 8);
  } else {
    const heap = mod.HEAPF64;
    const base = ptr / 8;
    for (let i = 0; i < values.length; i++) {
      heap[base + i] = values[i];
    }
  }
  return ptr;
}

function allocZeroDoubleArray(mod: VoseCoreModule, length: number): number {
  if (length <= 0) return 0;
  const ptr = mod._malloc(length * 8);
  mod.HEAPU8.fill(0, ptr, ptr + length * 8);
  return ptr;
}

function allocConstantDoubleArray(mod: VoseCoreModule, length: number, val: number): number {
  if (length <= 0) return 0;
  const ptr = mod._malloc(length * 8);
  const heap = mod.HEAPF64;
  const base = ptr / 8;
  for (let i = 0; i < length; i++) {
    heap[base + i] = val;
  }
  return ptr;
}

function allocCString(mod: VoseCoreModule, str: string): number {
  const bytes = mod.lengthBytesUTF8(str) + 1;
  const ptr = mod._malloc(bytes);
  mod.stringToUTF8(str, ptr, bytes);
  return ptr;
}

// 固定長バッファ(alias[64]/wav_path[512]等)へ書き込む。
// maxBytes(null終端込み)を超える場合はstringToUTF8側で自動的に
// 末尾が切り詰められる(uto側の実装がmaxBytesWriteで打ち切るため安全)。
function writeFixedString(mod: VoseCoreModule, str: string, outPtr: number, maxBytes: number): void {
  mod.stringToUTF8(str, outPtr, maxBytes);
}

export interface OtoData {
  offsetMs: number; // 左ブランク
  consonantMs: number; // 子音固定範囲
  cutoffMs: number; // 右ブランク/カットオフ (負なら末尾からの距離。oto.ini生値をそのまま渡す)
  preutteranceMs: number;
  overlapMs: number;
}

export interface WorkerSampleEntry {
  key: string; // load_embedded_resourceのphoneme = oto.aliasとして使う
  pcmF32: ArrayBuffer; // Float32Array の実体をTransferableで受け取る
  oto: OtoData;
  origAlias?: string; // C++側で子音・母音判定に使う元の音素名
}

export interface WorkerNoteEntry {
  // nullの場合は無声区間(休符/ノート間ギャップ)として扱う。
  // その場合 wav_path=0(nullptr) を渡し、pitch_curveの値は無視される
  // (pitchCurveHz.lengthだけがpitch_length=フレーム数として使われる)。
  key: string | null;
  pitchCurveHz: number[];
  /** C++ NoteEvent.portamento_offsets (セント単位)。pitch_length + lead_frames の時は負時間パディング済みとして扱う */
  portamentoOffsets?: number[];
  intensity?: number;
  modulation?: number;
  // Absolute musical position in milliseconds. Negative = legacy sequential mode.
  startTimeMs?: number;
  // Negative = resolve from oto.ini. Explicit 0 is preserved as 0.
  preutteranceMs?: number;
  overlapMs?: number;
  // 息成分 (0.0=純パルス/硬い 〜 0.5=原音の自然な非周期性・息成分 〜 1.0=強い息漏れ)
  breath?: number;
  // 声の張り・倍音 (0.0=軟らかい 〜 0.5=原音そのまま 〜 1.0=強い張り)
  tension?: number;
}

export interface RenderRequestMsg {
  type: 'render';
  requestId: number;
  samples: WorkerSampleEntry[];
  notes: WorkerNoteEntry[];
  modeFlag: number;
}

export type RenderResponseMsg =
  | { type: 'progress'; requestId: number; percent: number }
  | { type: 'done'; requestId: number; wav: ArrayBuffer; log?: string }
  | { type: 'error'; requestId: number; message: string };

self.onmessage = async (ev: MessageEvent<RenderRequestMsg>) => {
  console.log('[Worker] received message:', ev.data.type);
  const msg = ev.data;
  if (msg?.type === 'render') {
    // 35%はメインスレッド側のサンプル準備完了を表す。
    // ここから先がWorker/WASM処理なので、段階的に進捗を通知する。
    (self as unknown as Worker).postMessage({
      type: 'progress',
      requestId: msg.requestId,
      percent: 3
    } satisfies RenderResponseMsg);
  }
  if (!msg || msg.type !== 'render') return;
  const { requestId, samples, notes, modeFlag } = msg;

  // ログはリクエスト単位で扱う。Worker自体は再利用されるため、
  // 前回レンダリングの警告を次回の成功結果へ持ち越さない。
  capturedLog.length = 0;

  let progressFnPtr = 0;
  const allocatedPtrs: number[] = [];

  try {
    console.log('[Worker] waiting for getModule()...');
    const mod = await Promise.race([
      getModule(),
      new Promise<never>((_, reject) =>
        setTimeout(() => reject(new Error('WASMモジュール初期化がタイムアウトしました')), 60000)
      )
    ]);
    console.log('[Worker] getModule() resolved');
    (self as unknown as Worker).postMessage({
      type: 'progress',
      requestId,
      percent: 5
    } satisfies RenderResponseMsg);

    // 1. サンプルをWASM側へ登録する。Web AudioのFloat32 PCMをそのまま
    //    使い、Int16量子化でD4C解析前に微小成分を失わないようにする。
    for (const s of samples) {
      const view = new Float32Array(s.pcmF32);
      const keyPtr = allocCString(mod, s.key);
      if (mod._load_embedded_resource_f32) {
        const pcmPtr = mod._malloc(view.length * 4);
        mod.HEAPF32.set(view, pcmPtr / 4);
        mod._load_embedded_resource_f32(keyPtr, pcmPtr, view.length);
        mod._free(pcmPtr);
      } else {
        // 新しいWASM成果物が配信されるまでの後方互換。通常経路では
        // この分岐には入らず、Float32をそのまま解析する。
        console.warn('[voseCoreWorker] Float32 loader is unavailable; falling back to legacy Int16 sample upload.');
        const legacy = new Int16Array(view.length);
        for (let i = 0; i < view.length; i++) {
          const sample = Math.max(-1, Math.min(1, view[i]));
          legacy[i] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
        }
        const pcmPtr = mod._malloc(legacy.byteLength);
        mod.HEAPU8.set(new Uint8Array(legacy.buffer), pcmPtr);
        if (mod._load_embedded_resource) {
          mod._load_embedded_resource(keyPtr, pcmPtr, view.length);
        } else {
          mod.ccall('load_embedded_resource', null, ['number', 'number', 'number'], [keyPtr, pcmPtr, view.length]);
        }
        mod._free(pcmPtr);
      }
      mod._free(keyPtr);
    }

    (self as unknown as Worker).postMessage({
      type: 'progress',
      requestId,
      percent: 7
    } satisfies RenderResponseMsg);

    // 2. oto.iniデータをWASM側へ登録する(set_oto_data)
    //    ※これが無いと execute_render_impl は kDefaultOto (全フィールド0)
    //      でレンダリングしてしまい、preutterance/overlap/consonant/cutoffが
    //      一切効かなくなる。
    if (samples.length > 0) {
      const otoPtr = mod._malloc(samples.length * OTO_ENTRY_SIZE);
      allocatedPtrs.push(otoPtr);

      for (let i = 0; i < samples.length; i++) {
        const { key, oto, origAlias } = samples[i];
        const base = otoPtr + i * OTO_ENTRY_SIZE;

        // filenameは未使用フィールド。ダングリングポインタを避けるため0固定。
        mod.setValue(base + OFF_OTO_FILENAME, 0, 'i32');
        mod.setValue(base + OFF_OTO_CUTOFF, oto.cutoffMs, 'double');
        writeFixedString(mod, key, base + OFF_OTO_ALIAS, OTO_ALIAS_MAX_BYTES);
        writeFixedString(mod, origAlias || key, base + OFF_OTO_WAV_PATH, OTO_WAV_PATH_MAX_BYTES);
        mod.setValue(base + OFF_OTO_OFFSET, oto.offsetMs, 'double');
        mod.setValue(base + OFF_OTO_CONSONANT, oto.consonantMs, 'double');
        mod.setValue(base + OFF_OTO_BLANK, 0, 'double'); // 未使用フィールド
        mod.setValue(base + OFF_OTO_PREUTTERANCE, oto.preutteranceMs, 'double');
        mod.setValue(base + OFF_OTO_OVERLAP, oto.overlapMs, 'double');
      }

      mod.ccall('set_oto_data', null, ['number', 'number'], [otoPtr, samples.length]);
      // set_oto_data内部は g_oto_db[entries[i].alias] = entries[i] と値コピー
      // するため、呼び出し後すぐ解放してよい。
      mod._free(otoPtr);
      allocatedPtrs.pop(); // 上で解放済みなのでfinallyでの二重freeを防ぐ
    }

    // 3. NoteEvent配列を構築する(休符/ギャップは key=null で無声ノートとして渡す)
    const notesPtr = mod._malloc(notes.length * NOTE_EVENT_SIZE);
    allocatedPtrs.push(notesPtr);
    // 未設定ポインタ・フィールドを確実にゼロクリアして予期せぬメモリアクセスを防止
    mod.HEAPU8.fill(0, notesPtr, notesPtr + notes.length * NOTE_EVENT_SIZE);

    for (let i = 0; i < notes.length; i++) {
      const {
        key,
        pitchCurveHz,
        portamentoOffsets,
        intensity,
        modulation,
        startTimeMs,
        preutteranceMs,
        overlapMs,
        breath,
        tension
      } = notes[i];
      const base = notesPtr + i * NOTE_EVENT_SIZE;

      const isVoiced = key !== null;
      // 安全検証: NaNや0Hz、異常周波数を排除してWORLDボコーダー内部のバーストを防止
      const safePitchCurveHz = isVoiced
        ? pitchCurveHz.map((hz) => Number.isFinite(hz) && hz >= 50.0 && hz <= 2200.0 ? hz : 440.0)
        : pitchCurveHz;
      const pitchCurvePtr = isVoiced ? allocDoubleArray(mod, safePitchCurveHz) : 0;
      if (pitchCurvePtr) allocatedPtrs.push(pitchCurvePtr);
      const wavPathPtr = isVoiced ? allocCString(mod, key as string) : 0;
      if (wavPathPtr) allocatedPtrs.push(wavPathPtr);

      // ポルタメントオフセット配列 (セント単位)
      const safePortamentoOffsets =
        isVoiced && Array.isArray(portamentoOffsets) && portamentoOffsets.length > 0
          ? portamentoOffsets.map((c) => (Number.isFinite(c) ? Math.max(-2400, Math.min(2400, c)) : 0))
          : null;
      const portamentoPtr = safePortamentoOffsets ? allocDoubleArray(mod, safePortamentoOffsets) : 0;
      if (portamentoPtr) allocatedPtrs.push(portamentoPtr);

      // 息・テンションパラメータ（0.50 = 完全中立・原音そのままの倍音と空気感を100%保持）:
      const effBreath = typeof breath === 'number' && Number.isFinite(breath) ? breath : 0.50;
      const effTension = typeof tension === 'number' && Number.isFinite(tension) ? tension : 0.50;

      const breathCurvePtr = isVoiced ? allocConstantDoubleArray(mod, pitchCurveHz.length, effBreath) : 0;
      if (breathCurvePtr) allocatedPtrs.push(breathCurvePtr);

      const tensionCurvePtr = isVoiced ? allocConstantDoubleArray(mod, pitchCurveHz.length, effTension) : 0;
      if (tensionCurvePtr) allocatedPtrs.push(tensionCurvePtr);

      mod.setValue(base + OFF_WAV_PATH, wavPathPtr, 'i32');
      mod.setValue(base + OFF_PITCH_CURVE, pitchCurvePtr, 'i32');
      mod.setValue(base + OFF_PITCH_LENGTH, pitchCurveHz.length, 'i32');
      mod.setValue(base + OFF_GENDER_CURVE, 0, 'i32');
      mod.setValue(base + OFF_TENSION_CURVE, tensionCurvePtr, 'i32');
      mod.setValue(base + OFF_BREATH_CURVE, breathCurvePtr, 'i32');
      mod.setValue(base + OFF_VIBRATO_DEPTH_CURVE, 0, 'i32');
      mod.setValue(base + OFF_VIBRATO_RATE_CURVE, 0, 'i32');
      mod.setValue(base + OFF_VIBRATO_CURVE_LENGTH, 0, 'i32');
      mod.setValue(base + OFF_PORTAMENTO_OFFSETS, portamentoPtr, 'i32');
      mod.setValue(base + OFF_PORTAMENTO_LENGTH, safePortamentoOffsets ? safePortamentoOffsets.length : 0, 'i32');

      const effIntensity = typeof intensity === 'number' && Number.isFinite(intensity) ? intensity : 100.0;
      const effModulation = typeof modulation === 'number' && Number.isFinite(modulation) ? modulation : 0.0;
      const effStartTimeMs = typeof startTimeMs === 'number' && Number.isFinite(startTimeMs) ? startTimeMs : -1.0;
      const effPreutteranceMs = typeof preutteranceMs === 'number' && Number.isFinite(preutteranceMs) ? preutteranceMs : -1.0;
      const effOverlapMs = typeof overlapMs === 'number' && Number.isFinite(overlapMs) ? overlapMs : -1.0;

      mod.setValue(base + OFF_INTENSITY, effIntensity, 'double');
      mod.setValue(base + OFF_MODULATION, effModulation, 'double');
      mod.setValue(base + OFF_START_TIME_MS, effStartTimeMs, 'double');
      mod.setValue(base + OFF_PREUTTERANCE_MS, effPreutteranceMs, 'double');
      mod.setValue(base + OFF_OVERLAP_MS, effOverlapMs, 'double');
      mod.setValue(base + OFF_FORMANT_CURVE, 0, 'i32');
    }

    (self as unknown as Worker).postMessage({
      type: 'progress',
      requestId,
      percent: 9
    } satisfies RenderResponseMsg);

    // 4. レンダリング実行 (execute_render_cancelable で進捗をメインスレッドへ
    //    中継する。ProgressCallback = void(*)(int) をJS関数から生成する)
    const outputPath = '/vose_output.wav';

    // C++ execute_render_cancelable() は失敗時にWAVを書かずにreturnする。
    // ここで前回のWAVを残したままだと、失敗してもその古いWAVをreadFile()
    // して「成功」と誤認するため、必ず実行前に削除する。
    try { mod.FS.unlink?.(outputPath); } catch (e) { /* not present */ }

    progressFnPtr = mod.addFunction((percent: number) => {
      const resp: RenderResponseMsg = { type: 'progress', requestId, percent };
      (self as unknown as Worker).postMessage(resp);
    }, 'vi');

    mod.ccall(
      'execute_render_cancelable',
      null,
      ['number', 'number', 'string', 'number', 'number', 'number'],
      [notesPtr, notes.length, outputPath, modeFlag, progressFnPtr, 0] // cancel_cb=0(nullptr)=キャンセル無し
    );

    let wavBytes: Uint8Array;
    try {
      wavBytes = mod.FS.readFile(outputPath, { encoding: 'binary' }) as Uint8Array;
    } catch (readErr) {
      // vose_core.cpp側の設計: 1ノートでも例外が出たら
      // failed_during_synth=true でWAVを書き出さずreturnする
      // (「例外発生時はレンダリングを中断（wavwriteしない）」)。
      // そのため出力ファイルが存在しない=中断されたケースがほとんど。
      // 実際の失敗理由は fprintf(stderr, "[Render] Worker thread failed: %s") で
      // 出力されているはずなので、捕まえたログを添えてエラーにする。
      const log = getCapturedLogText();
      throw new Error(
        `WAV出力が見つかりません(レンダリングが中断された可能性が高いです)。` +
        (log ? `\n--- vose_core ログ ---\n${log}` : '(vose_coreからのログ出力なし)')
      );
    }
    validateWavIsAudible(wavBytes);
    const wavCopy = new Uint8Array(wavBytes); // WASMヒープ外へコピー
    try { mod.FS.unlink?.(outputPath); } catch (e) { /* ignore */ }

    // [修正] 以前は成功時(=無音スキップで最後まで書き出せた場合含む)は
    // ログを一切送っていなかった。今は「1ノートでも失敗したら曲全体を
    // 中断」ではなく「そのノートだけ無音にして続行」する設計なので、
    // 見た目は成功していても実は大量のノートがスキップされている
    // (=ほぼ無音になっている)ことがあり得る。捕まえたログを常に
    // 添付し、アプリ側で気づけるようにする。
    const log = getCapturedLogText();
    const resp: RenderResponseMsg = { type: 'done', requestId, wav: wavCopy.buffer, log: log || undefined };
    (self as unknown as Worker).postMessage(resp, [wavCopy.buffer]);
  } catch (err: any) {
    console.error('[Worker] Error caught:', err);
    const baseMsg = err?.message || String(err);
    // 既に上でログを埋め込んだメッセージ(WAV出力が見つかりません...)は
    // 二重に付与しない。それ以外の一般的な例外(WASM側のAbort等)には
    // 捕まえたログをここで添える。
    const alreadyHasLog = typeof baseMsg === 'string' && baseMsg.includes('--- vose_core ログ ---');
    const log = alreadyHasLog ? '' : getCapturedLogText();
    const message = log ? `${baseMsg}\n--- vose_core ログ ---\n${log}` : baseMsg;
    const resp: RenderResponseMsg = { type: 'error', requestId, message };
    (self as unknown as Worker).postMessage(resp);
  } finally {
    // [修正] 以前はこのブロック全体が `if (progressFnPtr)` の中にあり、
    // addFunction()呼び出し前に例外が発生するとNoteEvent/oto用に確保した
    // メモリが一切解放されずリークしていた。解放処理は常に実行する。
    try {
      const mod = await getModule();
      if (progressFnPtr) {
        try { mod.removeFunction(progressFnPtr); } catch (e) { /* ignore */ }
      }
      for (const ptr of allocatedPtrs) {
        try { mod._free(ptr); } catch (e) { /* ignore */ }
      }
    } catch (e) { /* ignore */ }
  }
};
