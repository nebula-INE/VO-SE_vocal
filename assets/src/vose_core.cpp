//vose_core.cpp
//合成メインエンジン

#include <vector>
#include <string>
#include <array>
#include <cstdlib>
#include <new>
#include <map>
#include <unordered_map>
#include <list>
#include <algorithm>
#include <cmath>
#include <sys/stat.h>
#include <fstream>
#include <iomanip>    
#include <random>
#include <sstream>
#include <cstring>
#include <cstdint>
#include <cstddef>
#include <limits>
#include <cstdio>
#include <cerrno>
#include <future>
#include <thread>
#include <mutex>
#include <condition_variable>
#include <memory>
#include <atomic>
#include <chrono>
#include <cctype>
#include <functional>

#if defined(__EMSCRIPTEN__)
struct VoseSharedMutex {
    void lock() {}
    void unlock() {}
    bool try_lock() { return true; }
    void lock_shared() {}
    void unlock_shared() {}
    bool try_lock_shared() { return true; }
};
template <typename T>
struct VoseSharedLock {
    explicit VoseSharedLock(T&) {}
};
#else
#include <shared_mutex>
using VoseSharedMutex = std::shared_mutex;
template <typename T>
using VoseSharedLock = std::shared_lock<T>;
#endif

// --- clamp polyfill (for C++14/macOS libc++) ---
// [修正] <algorithm> を読み込んだ「後」に判定する。
// __cpp_lib_clamp は <algorithm> が C++17 以降でのみ定義するフィーチャーテストマクロなので、
// これより前に判定すると常に「未定義」扱いになり、std::clamp が使える環境でも
// 独自 clamp() を定義してしまい、コード中で std::clamp と bare clamp が混在する
// 原因になっていた（名前解決の予期せぬ挙動の温床）。
// ここで一本化し、以降は常に無名前空間の clamp(...) を使う。
#if defined(__cpp_lib_clamp)
using std::clamp;
#else
template <typename T>
constexpr const T& clamp(const T& v, const T& lo, const T& hi) {
    return (v < lo) ? lo : (hi < v) ? hi : v;
}
#endif

// 先に型定義を完了させ、ONNXセッション側での未定義エラーを防ぐ
using VoseMutex = std::mutex;
using VoseUniqueLock = std::unique_lock<std::mutex>;

// --- Windows (MSVC) と POSIX (macOS/Linux) のクロスプラットフォーム吸収マクロ ---
#if defined(_WIN32) || defined(_WIN64)
#  define WIN32_LEAN_AND_MEAN  // windows.hによる余計なヘッダ巻き込みを抑制
#  ifndef NOMINMAX
#    define NOMINMAX           // std::min/std::maxとの衝突を防ぐ(このファイルで多用しているため必須)
#  endif
#  include <windows.h>         // MultiByteToWideChar (UTF-8→UTF-16変換) 用
#  include <io.h>
#  include <process.h>
#  include <direct.h>     // Windowsの_mkdir用
#  define access _access
#  define F_OK 0
#  define mkdir(path, mode) _mkdir(path) // 2引数版をWindows用に1引数ラップ
#  define unlink _unlink // save_cache() の破損.tmpファイル削除で使用
#else
#  include <unistd.h>
#endif

// _USE_MATH_DEFINES の再定義警告(C4005)および未定義対策
#ifndef _USE_MATH_DEFINES
#define _USE_MATH_DEFINES
#endif
#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

// BigVGAN ONNX Runtime
#ifdef VOSE_PRO
#include <onnxruntime_cxx_api.h>
static std::unique_ptr<Ort::Session> g_bigvgan_session;
static VoseSharedMutex               g_bigvgan_mutex; // 前方で定義済みのため安全
#endif

#include "vose_core.h"
#include "voice_data.h"
// ...existing code...

#include "world/synthesis.h"
#include "world/cheaptrick.h"
#include "world/d4c.h"
#include "world/harvest.h"
#include "world/stonemask.h"
#include "world/audioio.h"
#include "world/constantnumbers.h"

// fs::path などは std::string で代用


static std::vector<VoseFrame> g_vocal_timeline;
static VoseMutex g_timeline_mutex;

// Keep C++ failures inside the C ABI. Python reads this immediately after the
// synchronous native call, so thread-local storage is sufficient and race-free.
static thread_local char g_last_render_error[1024] = {};
static thread_local int g_last_render_worker_count = 0;
static thread_local int g_last_render_legato_run_count = 0;

static void record_render_error(const char* message) noexcept
{
    std::snprintf(
        g_last_render_error,
        sizeof(g_last_render_error),
        "%s",
        message ? message : "Unknown native render failure"
    );
}

// ============================================================
// FNV-1a ハッシュ
// ============================================================

static uint64_t fnv1a_hash(const std::string& str) {
    uint64_t hash = 0xcbf29ce484222325ULL;
    for (char c : str) {
        hash ^= static_cast<uint64_t>(c);
        hash *= 0x100000001b3ULL;
    }
    return hash;
}

static std::string generate_cache_hash(const std::string& wav_path, int source_fs = 0) {
    struct stat st;
    if (stat(wav_path.c_str(), &st) == 0) {
        // ファイルが存在する場合: パス + 更新時刻 + サイズでハッシュ
        auto last_time = static_cast<long long>(st.st_mtime);
        auto file_size = static_cast<unsigned long long>(st.st_size);
        std::string seed = wav_path + std::to_string(last_time) + std::to_string(file_size);
        // WAVs recorded at another rate are normalized to kFs before analysis.
        // Keep their old, pre-normalization analysis cache separate from the new data.
        if (source_fs > 0 && source_fs != 44100)
            seed += "|sr" + std::to_string(source_fs) + "->44100";
        uint64_t h = fnv1a_hash(seed);
        std::stringstream ss;
        ss << std::hex << std::setw(16) << std::setfill('0') << h;
        return ss.str();
    } else {
        // エンベッドボイス（ファイルシステム上に存在しない）:
        uint64_t h = fnv1a_hash(wav_path);
        std::stringstream ss;
        ss << "emb_" << std::hex << std::setw(16) << std::setfill('0') << h;
        return ss.str();
    }
}

// ============================================================
// oto.ini DB
// ============================================================

std::map<std::string, OtoEntry> g_oto_db;
VoseMutex g_oto_db_mutex;

// Look up oto.ini metadata by either its canonical alias or the WAV path
// carried by NoteEvent. Desktop UTAU rendering uses the real WAV path as
// the voice-cache key, while set_oto_data() is keyed by alias.
static bool find_oto_for_key_locked(const char* key, OtoEntry& out)
{
    if (!key || key[0] == '\0')
        return false;

    auto it = g_oto_db.find(key);
    if (it != g_oto_db.end()) {
        out = it->second;
        return true;
    }

    for (const auto& item : g_oto_db) {
        if (std::strncmp(item.second.wav_path, key, sizeof(item.second.wav_path)) == 0) {
            out = item.second;
            return true;
        }
    }

    return false;
}

bool find_oto_for_key(const char* key, OtoEntry& out)
{
    std::lock_guard<std::mutex> lock(g_oto_db_mutex);
    return find_oto_for_key_locked(key, out);
}

extern "C" void set_oto_data(const OtoEntry* entries, int count) {
    VoseUniqueLock lock(g_oto_db_mutex);
    g_oto_db.clear();
    if (!entries || count <= 0) return;
    for (int i = 0; i < count; ++i)
        g_oto_db[entries[i].alias] = entries[i];
}

// ============================================================
// データ構造
// ============================================================

struct EmbeddedVoice {
    std::string         path;
    std::vector<double> waveform;
    int                 fs = 0;
    int                 source_fs = 0; // Original file rate; 0 for embedded audio.
    bool                file_backed = false;
    int64_t             source_mtime = 0;
    int64_t             source_size = 0;
};

// File-backed analysis entries must track the exact source revision. The voice
// and analysis LRUs evict independently, so path-only keys can otherwise leave
// an old analysis alive after its waveform entry has been evicted.
static std::string make_analysis_cache_key(const EmbeddedVoice& voice)
{
    if (!voice.file_backed) return voice.path;
    return voice.path + "|mtime=" + std::to_string(voice.source_mtime)
         + "|size=" + std::to_string(voice.source_size)
         + "|sr=" + std::to_string(voice.source_fs);
}

// ============================================================
// AnalysisCache (解析結果)
// ※ バイト数見積りを行う ByteBoundedLru が完全型を必要とするため、
//   キャッシュストアより前に定義する。
// ============================================================
struct AnalysisCache {
    // Continuous contour used by CheapTrick/D4C and retained for legacy analysis paths.
    std::vector<double> f0;
    // Observed Harvest/StoneMask contour. Unvoiced and invalid frames remain zero.
    std::vector<double> measured_f0;
    // Robust source-pitch reference, computed once per analysis-cache entry.
    double              median_measured_f0 = 0.0;
    std::vector<double> time;
    int                 length    = 0;
    std::vector<double> flat_spec;
    std::vector<double> flat_ap;
    int                 spec_bins = 0;
};

// Estimate the reference pitch from actual voiced observations, not from the
// interpolated contour. The median resists brief octave errors and consonant
// transitions better than the previous all-frame arithmetic mean.
static double estimate_median_voiced_f0(const std::vector<double>& measured_f0)
{
    std::vector<double> voiced;
    voiced.reserve(measured_f0.size());
    for (double f0 : measured_f0) {
        if (std::isfinite(f0) && f0 > 50.0 && f0 < 800.0)
            voiced.push_back(f0);
    }
    if (voiced.empty()) return 220.0;

    const size_t mid = voiced.size() / 2;
    std::nth_element(voiced.begin(), voiced.begin() + mid, voiced.end());
    const double upper = voiced[mid];
    if (voiced.size() % 2 != 0) return upper;

    const double lower = *std::max_element(voiced.begin(), voiced.begin() + mid);
    return 0.5 * (lower + upper);
}

// ============================================================
// ByteBoundedLru — メモリ容量(バイト)上限付き LRU キャッシュ
//
// 問題: 以前の VoiceDbStore / CacheStore は「件数」だけを上限にしていた。
//   音源1件のサイズは波形長・解析フレーム数に依存して大きく変わるため、
//   件数上限では実メモリ使用量を制御できない。
//     VoiceDbStore: 4096件 × 500KB ≒ 2GB
//     CacheStore  : 1024件 × 約16MB(flat_spec+flat_ap) ≒ 16GB 級
//
// 解決: 各エントリの実バイト数を put() 時に見積もって合計を管理し、
//   合計が max_bytes を超えたら LRU 順に追い出す。件数上限も安全弁として併用。
//   ・直近に put したエントリ1件は、それ単体が上限を超えていても残す
//     （これを追い出すと「解析したのに即破棄」でレンダリングが破綻するため）。
//   ・追い出されても、利用中のスレッドが shared_ptr を保持している間は
//     メモリは解放されない（安全）。
//
// T ごとに `size_t lru_value_bytes(const T&)` をオーバーロードして
// サイズ見積りを与える。
// ============================================================
static size_t lru_value_bytes(const EmbeddedVoice& v) {
    return sizeof(EmbeddedVoice) + v.path.capacity() +
           v.waveform.capacity() * sizeof(double);
}
static size_t lru_value_bytes(const AnalysisCache& c) {
    return sizeof(AnalysisCache) +
           (c.f0.capacity() + c.measured_f0.capacity() + c.time.capacity() +
            c.flat_spec.capacity() + c.flat_ap.capacity()) * sizeof(double);
}

template <typename T>
class ByteBoundedLru {
    using Key   = std::string;
    using Value = std::shared_ptr<const T>;

    struct Entry {
        Key    key;
        Value  val;
        size_t bytes;
    };
    using List = std::list<Entry>;

    mutable VoseSharedMutex                  mtx;
    List                                     lru_list;
    std::unordered_map<Key, typename List::iterator> index;
    size_t                                   total_bytes = 0;
    const size_t                             max_bytes;
    const size_t                             max_entries;

    // mtx を保持した状態で呼ぶこと
    void evict_locked() {
        while (lru_list.size() > 1 &&
               (total_bytes > max_bytes || index.size() > max_entries)) {
            auto last = std::prev(lru_list.end());
            total_bytes -= last->bytes;
            index.erase(last->key);
            lru_list.pop_back();
        }
    }

public:
    ByteBoundedLru(size_t max_bytes_, size_t max_entries_)
        : max_bytes(max_bytes_), max_entries(max_entries_) {}

    Value get(const Key& key) {
        std::unique_lock<VoseSharedMutex> lock(mtx); // splice は変更操作のため排他ロック
        auto it = index.find(key);
        if (it == index.end()) return nullptr;
        lru_list.splice(lru_list.begin(), lru_list, it->second);
        return it->second->val;
    }

    void put(const Key& key, const Value& val) {
        if (!val) return;
        const size_t bytes = lru_value_bytes(*val);
        std::unique_lock<VoseSharedMutex> lock(mtx);
        auto it = index.find(key);
        if (it != index.end()) {
            total_bytes -= it->second->bytes;
            lru_list.erase(it->second);
            index.erase(it);
        }
        lru_list.push_front(Entry{key, val, bytes});
        index[key] = lru_list.begin();
        total_bytes += bytes;
        evict_locked();
    }

    void erase(const Key& key) {
        std::unique_lock<VoseSharedMutex> lock(mtx);
        auto it = index.find(key);
        if (it == index.end()) return;
        total_bytes -= it->second->bytes;
        lru_list.erase(it->second);
        index.erase(it);
    }

    size_t size() const {
        VoseSharedLock<VoseSharedMutex> lock(mtx);
        return index.size();
    }

    size_t bytes_used() const {
        VoseSharedLock<VoseSharedMutex> lock(mtx);
        return total_bytes;
    }

    void clear() {
        std::unique_lock<VoseSharedMutex> lock(mtx);
        lru_list.clear();
        index.clear();
        total_bytes = 0;
    }
};

// ------------------------------------------------------------
// キャッシュ容量の設定（必要に応じてビルド時に調整）
//   -DVOSE_VOICE_CACHE_MB=... / -DVOSE_ANALYSIS_CACHE_MB=...
// 解析キャッシュ1件は 1音素あたり十数MB になり得るため、
// 波形キャッシュより大きめの予算を割り当てている。
// ------------------------------------------------------------
#ifndef VOSE_VOICE_CACHE_MB
#define VOSE_VOICE_CACHE_MB 256
#endif
#ifndef VOSE_ANALYSIS_CACHE_MB
#define VOSE_ANALYSIS_CACHE_MB 768
#endif

static constexpr size_t kVoiceCacheMaxBytes    = static_cast<size_t>(VOSE_VOICE_CACHE_MB)    * 1024 * 1024;
static constexpr size_t kAnalysisCacheMaxBytes = static_cast<size_t>(VOSE_ANALYSIS_CACHE_MB) * 1024 * 1024;
static constexpr size_t kVoiceCacheMaxEntries    = 4096; // 安全弁（主制限はバイト数）
static constexpr size_t kAnalysisCacheMaxEntries = 1024; // 安全弁（主制限はバイト数）

using VoiceDbStore = ByteBoundedLru<EmbeddedVoice>;
using CacheStore   = ByteBoundedLru<AnalysisCache>;

static VoiceDbStore g_voice_db(kVoiceCacheMaxBytes, kVoiceCacheMaxEntries);
static CacheStore   g_analysis_cache(kAnalysisCacheMaxBytes, kAnalysisCacheMaxEntries);

// ============================================================
// KeyedLockRegistry — 同一キーに対する重複処理を防ぐための
// per-key ミューテックス。
//
// 問題(1): get_or_analyze() は「メモリキャッシュ確認 → ディスクキャッシュ
//   確認 → 新規解析(Harvest/CheapTrick/D4C) → 保存」を一切ロックせずに
//   実行していた。同一音源を使う複数ノートが並列ワーカーに割り当たると
//   重い解析の重複実行や、save_cache() の一時ファイル書き込み競合
//   (キャッシュ破損)が起こり得た。
//   → キーごとに個別の mutex を割り当て、同一キーだけ直列化する。
//
// 問題(2): 一度作った mutex を map から消さなかったため、読み込んだ音源数
//   だけ mutex が永久に残り続けた(長期運用でのリーク)。
//   → map は weak_ptr を保持する。利用中のスレッドが shared_ptr を持つ間
//     だけ mutex が生存し、誰も使わなくなれば自動で解放される。
//     期限切れエントリ(map の枠)は、要素数が閾値を超えたときに掃除する。
// ============================================================
class KeyedLockRegistry {
    std::mutex map_mutex;
    std::unordered_map<std::string, std::weak_ptr<std::mutex>> locks;
    size_t purge_threshold = 64;

    // map_mutex を保持した状態で呼ぶこと
    void purge_expired_locked() {
        for (auto it = locks.begin(); it != locks.end();) {
            if (it->second.expired()) it = locks.erase(it);
            else ++it;
        }
        purge_threshold = std::max<size_t>(64, locks.size() * 2);
    }

public:
    std::shared_ptr<std::mutex> get_lock(const std::string& key) {
        std::lock_guard<std::mutex> lg(map_mutex);
        auto it = locks.find(key);
        if (it != locks.end()) {
            if (auto existing = it->second.lock()) return existing;
            // 期限切れ: 同じ枠を使って作り直す
            auto m = std::make_shared<std::mutex>();
            it->second = m;
            return m;
        }
        if (locks.size() >= purge_threshold) purge_expired_locked();
        auto m = std::make_shared<std::mutex>();
        locks.emplace(key, m);
        return m;
    }
};

static KeyedLockRegistry g_analysis_lock_registry;

// ============================================================
// NoteState / NotePrepass
// ============================================================

enum class NoteState : uint8_t { INVALID, NO_VOICE, RENDERABLE };

struct NotePrepass {
    NoteState                            state        = NoteState::INVALID;
    int64_t                              note_samples = 0;
    std::shared_ptr<const EmbeddedVoice> ev;
    std::shared_ptr<const EmbeddedVoice> prev_ev;
    // raw pointer ではなく値コピー。
    // g_oto_db は set_oto_data() で再構築されうるため、
    // ポインタを長命なオブジェクトに保持すると UB になる。
    OtoEntry                             oto          = {};
    bool                                 has_oto      = false;

    // Absolute musical timeline. Legacy callers keep sequential behavior.
    bool                                 absolute_timing = false;
    double                               start_time_ms = -1.0;
    double                               preutterance_ms = 0.0;
    double                               overlap_ms = 0.0;
    int64_t                              preutterance_samples = 0;
    int64_t                              base_note_samples = 0;
    double                               orig_preutterance_ms = 0.0;

    // 直前に隣接する RENDERABLE ノートの index（なければ -1）。
    // オーバーラップ区間のパラメータモーフ(morph_head_toward_previous)が参照する。
    int                                  prev_idx = -1;

    // レガート連続合成(synthesize_legato_run)用。
    //   run_head   : 所属する連続合成グループの先頭 index（単独ノートは自分自身）
    //   run_member : 先頭以外のメンバー（単独では合成/書き込みされない）
    //   run_next   : 先頭〜メンバーを辿る連結リスト（なければ -1）
    //   run_last   : 先頭にのみ設定。グループ最後のノート
    //   run_samples: 先頭にのみ設定。グループ全体のサンプル数
    //                （先頭の render_start 〜 最後のノートの音楽的終端）
    //   run_frame_offset: グループ先頭の render_start を 0 とした、このノートの先頭フレーム
    int                                  run_head = -1;
    bool                                 run_member = false;
    int                                  run_next = -1;
    int                                  run_last = -1;
    int64_t                              run_samples = 0;
    int                                  run_frame_offset = 0;

    NotePrepass() = default;
    NotePrepass(NoteState s, int64_t ns,
                std::shared_ptr<const EmbeddedVoice> e,
                std::shared_ptr<const EmbeddedVoice> pe = nullptr,
                const OtoEntry* o = nullptr)
        : state(s), note_samples(ns), ev(std::move(e)),
          prev_ev(std::move(pe))
    {
        if (o) { oto = *o; has_oto = true; }
    }
};

// ============================================================
// SynthesisScratchPad
// ============================================================


struct SynthesisScratchPad {
    // 平坦化（1次元化）された動的バッファ
    std::vector<double>  flat_spec, flat_ap, spec_tmp;
    std::vector<double*> spec_ptrs, ap_ptrs;
    
    std::vector<double>  f0, time_axis;

    std::vector<double>  flat_spec_prev, flat_ap_prev;
    std::vector<double*> spec_ptrs_prev, ap_ptrs_prev;
    
    std::vector<double>  f0_prev, time_axis_prev;

    std::vector<double>  flat_mod_ap;
    std::vector<double*> mod_ap_ptrs;

    // 実際にバッファとして確保されている「最大サイズ」
    int reserved_f0 = 0;
    int reserved_bins = 0;

    // 【重要】今回の呼び出しにおける「実際の有効なストライド（列数）」を保持
    int current_bins = 0;

    /**
     * @brief スペクトログラム行列のメモリを安全に確保・更新する
     * @param f0_length 要求された時間フレーム数 (行数)
     * @param spec_bins 要求された周波数ビン数 (列数)
     */
    void ensure_spec(int f0_length, int spec_bins) {
        // 今回の有効な列数を記録（データアクセスの安全弁）
        current_bins = spec_bins;

        // 行数または列数が、過去に確保した最大サイズを超えている場合のみリサイズ
        const bool needs_resize = (f0_length > reserved_f0 || spec_bins > reserved_bins);
        
        if (needs_resize) {
            // キャパシティを最大値に更新
            reserved_f0   = std::max(f0_length,  reserved_f0);
            reserved_bins = std::max(spec_bins,  reserved_bins);
            const size_t total = static_cast<size_t>(reserved_f0) * reserved_bins;

            // 1次元バッファの一括リサイズ
            flat_spec     .resize(total); 
            flat_ap       .resize(total);
            spec_tmp      .resize(reserved_bins);
            flat_spec_prev.resize(total); 
            flat_ap_prev  .resize(total);
            flat_mod_ap   .resize(total);

            // ポインタ配列（行ポインタ）の領域確保
            spec_ptrs     .resize(reserved_f0); 
            ap_ptrs       .resize(reserved_f0);
            spec_ptrs_prev.resize(reserved_f0); 
            ap_ptrs_prev  .resize(reserved_f0);
            mod_ap_ptrs   .resize(reserved_f0);
        }

        // 【バグの根本治療】
        // needs_resize の成否に関わらず、呼び出しごとにポインタを毎回再構築する。
        // これにより、reserved_bins (現在のメモリの物理ストライド) に基づく正しい先頭アドレスが
        // 常にすべての行（0 〜 f0_length-1）に保証される。
        for (int i = 0; i < f0_length; ++i) {
            const size_t off = static_cast<size_t>(i) * reserved_bins;
            spec_ptrs     [i] = &flat_spec     [off];
            ap_ptrs       [i] = &flat_ap       [off];
            spec_ptrs_prev[i] = &flat_spec_prev[off];
            ap_ptrs_prev  [i] = &flat_ap_prev  [off];
            mod_ap_ptrs   [i] = &flat_mod_ap   [off];
        }
    }

    /**
     * @brief 2次元配列風に安全にアクセスするためのユーティリティ（デバッグ・安全用）
     * 外部で `spec_ptrs[i][j]` と書く代わりに `at_spec(i, j)` を使うことで、
     * 万が一ストライドが狂っても数値を破壊させない防壁となる。
     */
    inline double& at_spec(int frame, int bin) {
        return flat_spec[static_cast<size_t>(frame) * reserved_bins + bin];
    }

    void ensure_f0(int n) {
        if (n > static_cast<int>(f0.size())) {
            f0.resize(n); 
            time_axis.resize(n);
        }
    }

    void ensure_f0_prev(int n) {
        if (n > static_cast<int>(f0_prev.size())) {
            f0_prev.resize(n); 
            time_axis_prev.resize(n);
        }
    }
};

// スレッドローカルなインスタンス宣言
thread_local SynthesisScratchPad tl_scratch;

// ============================================================
// 定数
// ============================================================

static constexpr int    kFs               = 44100;
static constexpr double kFramePeriod      = 5.0;   // ms
static constexpr double kInv32768         = 1.0 / 32768.0;
static constexpr int    kCrossfadeSamples = static_cast<int>(kFs * 0.030);
static constexpr int    kMaxPitchLength   = 120000;
static constexpr int    kTransitionFrames = static_cast<int>(60.0 / kFramePeriod);

// レガート接続の最小オーバーラップ(ms)。oto/USTの値がこれより短い場合に底上げする
// （UST側で Overlap を明示した場合は尊重して底上げしない）。
// 0 にすると従来動作。
static constexpr double kMinLegatoOverlapMs = 20.0;
// オーバーラップ区間で前ノートのスペクトル/F0へモーフするか。false で従来動作。
static constexpr bool   kMorphOverlapToPrevious = true;

// ---- レガート連続合成 -------------------------------------------------------
// true: オーバーラップで繋がるノート列を 1 本の f0/スペクトル/非周期性の時系列に
//       まとめて WORLD を 1 回だけ回す（波形クロスフェードが不要になる）。
// false: 従来のノート単位合成＋波形クロスフェード。
// The shared-Synthesis path is not enabled in production until it passes the
// full-size ASan/UBSan render suite. It can be enabled explicitly for developer
// comparisons with VOSE_CONTINUOUS_LEGATO_RUNS=1.
// This keeps the established per-note WORLD renderer as the safe fallback.

// 1グループの最大長。長いほど滑らかだが、ワーカー1本あたりのメモリが増える
// （約 1025bin × 2 × 8B × 200フレーム/秒 ≒ 3.3MB/秒）。超えたら次のグループに分け、
// グループ間は従来の波形クロスフェードで繋ぐ。
static constexpr double kMaxLegatoRunMs = 4000.0;
// run 内の補間フレームのエネルギー補正（対数補間による中間の音量の凹みを補う）。
static constexpr bool   kLegatoEnergyCompensation = true;

// ---- フェード（書き込みフェーズ） ------------------------------------------
// 休符明け（直前に繋がるノートがない）の立ち上がりフェードイン。
static constexpr double kOnsetFadeVoicedMs   = 15.0;  // 母音・有声子音始まり
static constexpr double kOnsetFadeUnvoicedMs = 8.0;   // 無声子音始まり（8-15msオンセット保証でクリック防止）
// 休符前の終わりのリリースフェード（従来は固定 220 サンプル≒5ms）。
static constexpr double kReleaseFadeMs       = 35.0;
// 「隣接」とみなす許容誤差。
static constexpr double kAdjacentToleranceMs = 2.0;
// Overlapがある書き込み時に必ず確保する最小クロスフェード長(ms)
static constexpr double kMinOverlapXfadeMs   = 12.0;

// ---- 先行発声が無い(ほぼ0の)ボイスバンクの隣接ノート ------------------------
// 先行発声が 0 だと、次のノートは前ノートが終わる位置からちょうど始まり、
// 重なり(オーバーラップ)区間が作れない。そのため境界で音が一瞬切れて急に繋がる。
// 直前のノートに隙間なく隣接する場合に限り、仮の先行発声を与えて少し早く鳴らし始め、
// 前ノートの終わりと重ねる。
//   * 0 以下で無効（従来動作）。
//   * 副作用: そのノートの音全体が仮の先行発声の分だけ早くなる。
//     先行発声0の音源は「サンプルの頭が拍に合っている」前提のことが多く、
//     リズムの感触が変わる場合があるので、必要なら小さくする。
static constexpr double kLegatoPseudoPreutterMs = 20.0;
// この値未満の先行発声を「先行発声なし」とみなす（連続合成の最小オーバーラップと同じ 10ms）。
static constexpr double kLegatoPseudoPreutterThresholdMs = 10.0;
// 仮の先行発声のうち、オーバーラップ(クロスフェード)に使う割合。
// 1.0 だと立ち上がり全体がクロスフェードになり子音の頭が鈍る。
static constexpr double kLegatoPseudoOverlapRatio = 0.6;
// 直前ノートが短い場合、後続ノートの先行発声による侵食量 (pre_ms - ov_ms) が
// 前ノート公称長 (base_note_samples) のこの割合 + 休符ギャップを超えないよう縮小する。
static constexpr double kMaxPrevNotePreutterFraction = 0.5;
static constexpr double kShortPrevNoteThresholdMs    = 120.0;
static constexpr double kShortPrevNotePreutterFraction = 0.32;
// クロスフェード重み: 0=従来(線形和が1の raised-cosine)、1=等パワー(sin/cos)。
// 位相が揃わない2波形の和は等パワーのほうが音量が凹まず、
// 揃っている場合は線形和のほうが膨らまない。中間を既定にする。
static constexpr double kXfadePowerBlend     = 0.5;

static int64_t note_samples_safe(int p) {
    // pitch_length は 5ms フレーム数。N フレームなら N * 5ms を
    // 実際の出力長として扱い、Python側の note.duration と一致させる。
    return static_cast<int64_t>(
        std::llround(static_cast<double>(std::max(1, p)) *
                     kFramePeriod / 1000.0 * kFs)
    );
}

// ============================================================
// parse_pitch_tag_hz
//
// UTAU系音源のファイル名/エイリアスにはしばしば "あー_D4" "い_F#4_2" のように
// 録音時のピッチタグが付与されている。これはCheapTrick/Harvestの解析結果
// (フレーム平均)よりもはるかに信頼できる「そのサンプルの本来のピッチ」情報
// なので、apply_gender_shift の基準F0(base_f0)にはこちらを優先して使う。
// 見つからなければ 0.0 を返し、呼び出し側は従来の解析平均にフォールバックする。
// ============================================================
static double parse_pitch_tag_hz(const std::string& path)
{
    // ファイル名部分だけを見る（ディレクトリ名にたまたま数字が含まれる誤検出を避ける）
    std::string name = path;
    const size_t slash = name.find_last_of("/\\");
    if (slash != std::string::npos) name = name.substr(slash + 1);

    // 例: "あー_D4", "い_F#4_2", "do-dai_C#5.wav" のような末尾寄りのパターンを探す。
    // [A-Ga-g][#b]?[0-9] という並びを後ろから探し、直後に数字が続く場合は
    // それも含めて「オクターブ番号」として解釈する（例: "D10" のような2桁対応）。
    for (size_t i = 0; i + 1 < name.size(); ++i) {
        char c = name[i];
        char upper = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
        if (upper < 'A' || upper > 'G') continue;

        size_t j = i + 1;
        int accidental = 0; // 0=natural, 1=sharp, -1=flat
        if (j < name.size() && (name[j] == '#')) { accidental = 1; ++j; }
        else if (j < name.size() && (name[j] == 'b')) { accidental = -1; ++j; }

        if (j >= name.size() || !std::isdigit(static_cast<unsigned char>(name[j]))) continue;

        size_t k = j;
        while (k < name.size() && std::isdigit(static_cast<unsigned char>(name[k]))) ++k;
        int octave = std::atoi(name.substr(j, k - j).c_str());

        static const int kSemitoneFromC[7] = {9, 11, 0, 2, 4, 5, 7}; // A,B,C,D,E,F,G
        const int letterIdx = upper - 'A';
        const int semitone = kSemitoneFromC[letterIdx] + accidental;
        const int midi = (octave + 1) * 12 + semitone; // MIDI: C4=60 (オクターブ表記はC4基準)

        if (midi < 0 || midi > 127) continue; // 明らかに誤検出（無関係な英数字列）なら無視

        return 440.0 * std::pow(2.0, (midi - 69) / 12.0);
    }
    return 0.0;
}


// ============================================================
// resample_to_rate
//   Band-limited resampling (windowed sinc with a Blackman window).
//   The synthesis engine uses kFs throughout, so file-backed WAVs must be
//   normalized once at load time while preserving their original duration.
// ============================================================
static std::vector<double> resample_to_rate(const std::vector<double>& in,
                                            int src_fs, int dst_fs)
{
    if (in.empty() || src_fs <= 0 || dst_fs <= 0 || src_fs == dst_fs)
        return in;

    const double ratio = static_cast<double>(dst_fs) / static_cast<double>(src_fs);
    // Cut at 97% of the lower Nyquist frequency (relative to the input rate).
    const double scale = std::min(1.0, ratio) * 0.97;
    constexpr double kZeroCrossings = 32.0;
    const double half_width = kZeroCrossings / scale;

    // Cache the kernel at 1/256 input-sample intervals and linearly interpolate.
    constexpr int kRes = 256;
    const int table_len = static_cast<int>(std::ceil(half_width * kRes)) + 2;
    std::vector<double> kernel(static_cast<size_t>(table_len), 0.0);
    for (int i = 0; i < table_len; ++i) {
        const double x = static_cast<double>(i) / kRes;
        const double t = x / half_width;
        if (t >= 1.0) break;
        const double u = scale * x;
        const double sinc = (u < 1e-12) ? 1.0 : std::sin(M_PI * u) / (M_PI * u);
        const double window = 0.42 + 0.5 * std::cos(M_PI * t)
                                  + 0.08 * std::cos(2.0 * M_PI * t);
        kernel[static_cast<size_t>(i)] = scale * sinc * window;
    }

    const auto h = [&](double x) {
        const double a = std::fabs(x) * kRes;
        const int i = static_cast<int>(a);
        if (i + 1 >= table_len) return 0.0;
        const double fraction = a - i;
        return kernel[static_cast<size_t>(i)] * (1.0 - fraction)
             + kernel[static_cast<size_t>(i + 1)] * fraction;
    };

    const int64_t input_length = static_cast<int64_t>(in.size());
    const int64_t output_length = static_cast<int64_t>(
        std::llround(static_cast<double>(input_length) * ratio));
    std::vector<double> out(static_cast<size_t>(std::max<int64_t>(output_length, 1)), 0.0);

    for (int64_t n = 0; n < output_length; ++n) {
        const double position = static_cast<double>(n) / ratio;
        const int64_t first = std::max<int64_t>(
            0, static_cast<int64_t>(std::ceil(position - half_width)));
        const int64_t last = std::min<int64_t>(
            input_length - 1, static_cast<int64_t>(std::floor(position + half_width)));

        double accumulated = 0.0;
        double weight_sum = 0.0;
        for (int64_t k = first; k <= last; ++k) {
            const double weight = h(position - static_cast<double>(k));
            accumulated += in[static_cast<size_t>(k)] * weight;
            weight_sum += weight;
        }

        // Compensate for the truncated filter support at file boundaries so
        // constant/DC components do not fade simply because the kernel is clipped.
        out[static_cast<size_t>(n)] =
            (std::fabs(weight_sum) > 1e-12) ? accumulated / weight_sum : accumulated;
    }
    return out;
}

// ============================================================
// find_voice_ref
// ============================================================

std::shared_ptr<const EmbeddedVoice> find_voice_ref(const char* key)
{
    const std::string cache_key = key ? key : "";

    {
        auto cached = g_voice_db.get(cache_key);
        if (cached) {
            // 内蔵音源はファイルを持たないため、そのまま利用する。
            // 外部WAVは mtime/size が変わったら古い波形キャッシュを破棄する。
            if (!cached->file_backed) {
                return cached;
            }

            struct stat st {};
            if (stat(cache_key.c_str(), &st) == 0) {
                const int64_t mtime = static_cast<int64_t>(st.st_mtime);
                const int64_t size = static_cast<int64_t>(st.st_size);
                if (mtime == cached->source_mtime && size == cached->source_size) {
                    return cached;
                }
            }

            // 削除・置換・更新されたWAVは波形・解析の両キャッシュを破棄する。
            // 音源キャッシュと解析キャッシュは別々に管理されるため、
            // 置換前の解析エントリも旧ファイル署名で明示的に破棄する。
            g_voice_db.erase(cache_key);
            g_analysis_cache.erase(make_analysis_cache_key(*cached));
        }
    }

    // Fallback: load from disk (MEMFS / native filesystem)
    if (key) {
        struct stat st {};
        if (stat(cache_key.c_str(), &st) != 0) {
            return nullptr;
        }

        const int audio_len = GetAudioLength(key);
        if (audio_len > 0) {
            auto ev = std::make_shared<EmbeddedVoice>();
            ev->path = cache_key;
            ev->file_backed = true;
            ev->source_mtime = static_cast<int64_t>(st.st_mtime);
            ev->source_size = static_cast<int64_t>(st.st_size);

            int nbit = 0;
            ev->waveform.resize(audio_len);
            wavread(key, &ev->fs, &nbit, ev->waveform.data());
            if (ev->fs <= 0 || ev->waveform.empty()) {
                return nullptr;
            }

            // Normalize external WAVs to the synthesis core's fixed sample rate.
            ev->source_fs = ev->fs;
            if (ev->fs != kFs) {
                ev->waveform = resample_to_rate(ev->waveform, ev->fs, kFs);
                ev->fs = kFs;
            }

            g_voice_db.put(cache_key, ev);
            return ev;
        }
    }
    return nullptr;
}

// ============================================================
// ディスクキャッシュ
// ============================================================

static std::string get_cache_dir() {
    std::string p = "cache";
    struct stat st;
    if (stat(p.c_str(), &st) != 0) {
        mkdir(p.c_str(), 0755);
    }
    return p;
}

static void save_cache(const std::string& cache_path, const AnalysisCache& cache)
{
    // 書き途中でクラッシュしても破損キャッシュが残らないよう
    // 一時ファイルに書いてからアトミックにリネームする
    std::string tmp_path = cache_path + ".tmp";

    FILE* fp = fopen(tmp_path.c_str(), "wb");
    if (!fp) {
        fprintf(stderr, "[Cache] Failed to open temp cache file for writing: %s (errno=%d)\n",
                tmp_path.c_str(), errno);
        return;
    }

    bool ok = true;
    VoseCacheHeader header;
    header.magic     = 0x45534F56;
    header.length    = cache.length;
    header.spec_bins = cache.spec_bins;
    header.version   = 2;

    ok &= (fwrite(&header,                 sizeof(header),  1,            fp) == 1);
    ok &= (fwrite(cache.f0.data(),         sizeof(double),  cache.length, fp) == static_cast<size_t>(cache.length));
    ok &= (fwrite(cache.measured_f0.data(),sizeof(double),  cache.length, fp) == static_cast<size_t>(cache.length));
    ok &= (fwrite(cache.time.data(),       sizeof(double),  cache.length, fp) == static_cast<size_t>(cache.length));
    const size_t sc = static_cast<size_t>(cache.length) * cache.spec_bins;
    ok &= (fwrite(cache.flat_spec.data(), sizeof(double), sc, fp) == sc);
    ok &= (fwrite(cache.flat_ap.data(),   sizeof(double), sc, fp) == sc);
    fclose(fp);

    if (ok) {
        // [修正] 以前は std::error_code を宣言していたが、ここで使っている
        // rename() は C標準ライブラリ版（<cstdio>）であり std::error_code は
        // 一切渡されておらず死んだ変数だった。加えて rename() の戻り値も
        // 確認しておらず、失敗（例: 権限不足やディスクフル）しても気づかず
        // 中途半端な .tmp ファイルが残り続けていた。
        // ここで戻り値を確認し、失敗時はログを出した上で .tmp を掃除する。
        if (std::rename(tmp_path.c_str(), cache_path.c_str()) != 0) {
            fprintf(stderr, "[Cache] Failed to rename %s -> %s (errno=%d)\n",
                    tmp_path.c_str(), cache_path.c_str(), errno);
            unlink(tmp_path.c_str());
        }
    } else {
        fprintf(stderr, "[Cache] Failed to write cache data to %s\n", tmp_path.c_str());
        unlink(tmp_path.c_str());  // 書き込み失敗なら一時ファイルを削除
    }
}

static std::shared_ptr<AnalysisCache> load_cache(const std::string& path,
                                                 int expected_spec_bins = 0)
{
    struct stat st;
    if (stat(path.c_str(), &st) != 0) return nullptr;

    std::ifstream ifs(path, std::ios::binary);
    if (!ifs) return nullptr;

    VoseCacheHeader header{};
    if (!ifs.read(reinterpret_cast<char*>(&header), sizeof(header))) return nullptr;

    // マジックと形式バージョンを検証する。v1 には measured_f0 がないため
    // 読み込まず再解析し、v2 の完全なキャッシュだけを利用する。
    if (header.magic != 0x45534F56 || header.version != 2) return nullptr;

    // サニティチェック: 長さ・spec_bins が異常値ならキャッシュ破棄（OOM防止）
    if (header.length <= 0 || header.length > 1'000'000) return nullptr;
    if (header.spec_bins <= 0 || header.spec_bins > 65536) return nullptr;

    // spec_bins 互換チェック:
    // fft_size が変わると spec_bins が変わる。異なるサイズのキャッシュを
    // 読み込むと配列の境界外アクセスが起きるため、不一致なら再解析させる。
    if (expected_spec_bins > 0 && header.spec_bins != expected_spec_bins) {
        return nullptr;
    }

    auto cache = std::make_shared<AnalysisCache>();
    cache->length    = header.length;
    cache->spec_bins = header.spec_bins;
    
    // メモリ確保
    cache->f0         .resize(cache->length);
    cache->measured_f0.resize(cache->length);
    cache->time       .resize(cache->length);
    const size_t sc = static_cast<size_t>(cache->length) * cache->spec_bins;
    cache->flat_spec.resize(sc);
    cache->flat_ap  .resize(sc);

    // 各 read の成否を検証するラムダ
    auto read_check = [&](void* dst, size_t bytes) -> bool {
        return static_cast<bool>(
            ifs.read(reinterpret_cast<char*>(dst), static_cast<std::streamsize>(bytes)));
    };

    // 【最適化】sizeof(double) をコンテナの要素型（sizeof(cache->...[0])）に書き換え、
    // 将来的に float 等に型変更してもバグが出ないよう安全性を担保。
    if (!read_check(cache->f0.data(),         sizeof(cache->f0[0]) * cache->length))         return nullptr;
    if (!read_check(cache->measured_f0.data(),sizeof(cache->measured_f0[0]) * cache->length)) return nullptr;
    if (!read_check(cache->time.data(),       sizeof(cache->time[0]) * cache->length))        return nullptr;
    if (!read_check(cache->flat_spec.data(), sizeof(cache->flat_spec[0]) * sc))      return nullptr;
    if (!read_check(cache->flat_ap.data(),   sizeof(cache->flat_ap[0]) * sc))        return nullptr;

    // ストリームが正確に末尾に達しているか確認（余剰バイトがある = ファイル破損とみなす）
    if (ifs.peek() != std::ifstream::traits_type::eof()) return nullptr;

    cache->median_measured_f0 = estimate_median_voiced_f0(cache->measured_f0);
    return cache;
}
// ============================================================
// build_analysis_cache
// ============================================================

static std::shared_ptr<const AnalysisCache>
build_analysis_cache(const EmbeddedVoice& ev, int fft_size, int spec_bins)
{
    auto cache = std::make_shared<AnalysisCache>();
    cache->spec_bins = spec_bins;

    HarvestOption opt;
    InitializeHarvestOption(&opt);
    opt.frame_period = kFramePeriod;
    opt.f0_floor     = 50.0;
    opt.f0_ceil      = 800.0;

    const int wav_len     = static_cast<int>(ev.waveform.size());
    const int harvest_len = GetSamplesForHarvest(ev.fs, wav_len, kFramePeriod);
    cache->measured_f0.resize(harvest_len);
    cache->time.resize(harvest_len);
    cache->length = harvest_len;

    std::vector<double> raw_f0(harvest_len, 0.0);
    Harvest(ev.waveform.data(), wav_len, ev.fs, &opt,
            cache->time.data(), raw_f0.data());

    // StoneMask による瞬時周波数ベースの高精度 F0 精緻化。
    // この配列は実測結果として保持し、無声フレームや無効値を補間で埋めない。
    StoneMask(ev.waveform.data(), wav_len, ev.fs,
              cache->time.data(), raw_f0.data(), harvest_len, cache->measured_f0.data());
    for (double& f0 : cache->measured_f0) {
        if (!std::isfinite(f0) || f0 <= 50.0 || f0 >= 800.0)
            f0 = 0.0;
    }
    cache->median_measured_f0 = estimate_median_voiced_f0(cache->measured_f0);

    // CheapTrick と D4C は全区間で連続した F0 を必要とする。
    // 実測F0は別に保持し、解析専用コピーだけを補間・外挿する。
    std::vector<double> continuous_f0 = cache->measured_f0;

    // 孤立した1フレームのF0ドロップアウトだけを解析用コピーで救済する。
    for (int i = 1; i + 1 < harvest_len; ++i) {
        if (continuous_f0[i] == 0.0 &&
            continuous_f0[i - 1] > 50.0 && continuous_f0[i + 1] > 50.0) {
            continuous_f0[i] = 0.5 * (continuous_f0[i - 1] + continuous_f0[i + 1]);
        }
    }
    {
        std::vector<int> vi;
        vi.reserve(harvest_len);
        for (int i = 0; i < harvest_len; ++i) {
            if (continuous_f0[i] > 50.0 && continuous_f0[i] < 800.0) {
                vi.push_back(i);
            }
        }
        if (!vi.empty()) {
            for (int i = 0; i < vi.front(); ++i)
                continuous_f0[i] = continuous_f0[vi.front()];
            for (int i = vi.back() + 1; i < harvest_len; ++i)
                continuous_f0[i] = continuous_f0[vi.back()];
            for (size_t v = 0; v + 1 < vi.size(); ++v) {
                const int ia = vi[v], ib = vi[v + 1];
                if (ib - ia <= 1) continue;
                const double fa = continuous_f0[ia], fb = continuous_f0[ib];
                for (int i = ia + 1; i < ib; ++i) {
                    const double t = static_cast<double>(i - ia) / (ib - ia);
                    continuous_f0[i] = fa + t * (fb - fa);
                }
            }
        } else {
            std::fill(continuous_f0.begin(), continuous_f0.end(), 220.0);
        }
    }

    const size_t sc = static_cast<size_t>(harvest_len) * spec_bins;
    cache->flat_spec.resize(sc);
    cache->flat_ap  .resize(sc);

    std::vector<double*> sp(harvest_len), ap(harvest_len);
    for (int i = 0; i < harvest_len; ++i) {
        sp[i] = &cache->flat_spec[static_cast<size_t>(i)*spec_bins];
        ap[i] = &cache->flat_ap  [static_cast<size_t>(i)*spec_bins];
    }
    CheapTrickOption ct_opt;
    InitializeCheapTrickOption(ev.fs, &ct_opt);
    ct_opt.fft_size = fft_size;

    D4COption d4c_opt;
    InitializeD4COption(&d4c_opt);

    CheapTrick(ev.waveform.data(), wav_len, ev.fs,
               cache->time.data(), continuous_f0.data(), harvest_len, &ct_opt, sp.data());
    D4C(ev.waveform.data(), wav_len, ev.fs,
        cache->time.data(), continuous_f0.data(), harvest_len, fft_size, &d4c_opt, ap.data());

    // 平均ピッチおよびフォルマント計算の安定化のため、連続化されたF0を保持
    cache->f0 = std::move(continuous_f0);

    return cache;
}

// ============================================================
// get_or_analyze
// ============================================================

std::shared_ptr<const AnalysisCache>
get_or_analyze(std::shared_ptr<const EmbeddedVoice> ev_sp, int fft_size, int spec_bins)
{
    if (!ev_sp) return nullptr;
    const std::string& key = ev_sp->path;
    const std::string analysis_key = make_analysis_cache_key(*ev_sp);

    // 1. メモリキャッシュをチェック（ロック不要の高速パス。CacheStore内部でロック）
    {
        auto cached = g_analysis_cache.get(analysis_key);
        if (cached) return cached;
    }

    // 2. [修正] ここから先（ディスク読み込み〜新規解析〜保存）はキーごとに
    //    直列化する。以前はここが完全にロックフリーで、同一音源を使う
    //    複数ノートが並列ワーカーに割り当たると Harvest/CheapTrick/D4C の
    //    重複実行や、save_cache() の一時ファイル書き込み競合
    //    （ファイル破損の可能性）が起こり得た。per-keyロックで
    //    「他キーの処理は並列のまま、同一キーだけ直列化」する。
    auto key_lock = g_analysis_lock_registry.get_lock(analysis_key);
    std::lock_guard<std::mutex> lg(*key_lock);

    // ロック取得を待っている間に他スレッドが解析を完了させている
    // 可能性があるため、ロック取得後にもう一度メモリキャッシュを確認する。
    {
        auto cached = g_analysis_cache.get(analysis_key);
        if (cached) return cached;
    }

    // 3. ディスクキャッシュ読み込み（キーロック内、ネイティブ環境のみ）
#if !defined(__EMSCRIPTEN__)
    const std::string cache_file = get_cache_dir() + "/" + generate_cache_hash(key, ev_sp->source_fs) + ".vsc";
    auto disk_cache = load_cache(cache_file, spec_bins);
    if (disk_cache) {
        g_analysis_cache.put(analysis_key, disk_cache);
        return disk_cache;
    }
#endif

    // 4. 新規解析（キーロック内。ただし他キーの解析はブロックしない）
    auto cache = build_analysis_cache(*ev_sp, fft_size, spec_bins);

    // 5. メモリキャッシュに書き込み
    g_analysis_cache.put(analysis_key, cache);
#if !defined(__EMSCRIPTEN__)
    save_cache(cache_file, *cache);  // ディスク保存（同一キーでは直列化済み）
#endif
    return cache;
}
// ============================================================
// UTAUタイムマッピング
// ============================================================

double get_source_ms(const EmbeddedVoice& ev) {
    return static_cast<double>(ev.waveform.size()) / ev.fs * 1000.0;
}

// Forward declaration: the absolute-timeline wrapper below also supports the
// legacy map_time() path when no preutterance is present.
double map_time(double t_out_ms, const OtoEntry& oto,
                double source_wav_len_ms, double note_duration_ms);

// Absolute-timeline variant of map_time(). The rendered buffer includes
// preutterance samples before the musical note boundary. The source cursor moves
// through the OTO preutterance region first, then continues with the normal
// fixed/stretch mapping. This preserves start_time + duration at the output.
static double map_time_with_preutterance(double t_out_ms, const OtoEntry& oto,
                                         double source_wav_len_ms, double note_duration_ms,
                                         double preutterance_ms,
                                         double orig_preutterance_ms = -1.0)
{
    const double pre = std::max(0.0, preutterance_ms);
    if (pre <= 0.0) {
        return map_time(t_out_ms, oto, source_wav_len_ms, note_duration_ms);
    }
    const double orig_pre = (orig_preutterance_ms >= pre) ? orig_preutterance_ms : pre;

    const double offset = std::max(0.0, oto.offset);
    double fixed = std::max(0.0, oto.consonant);
    if (note_duration_ms > 0.0 && fixed >= note_duration_ms) {
        fixed = std::max(5.0, note_duration_ms * 0.45);
    }

    double cutoff_pos;
    if (oto.cutoff < 0.0) {
        cutoff_pos = offset - oto.cutoff;
    } else if (oto.cutoff > 0.0) {
        cutoff_pos = source_wav_len_ms - oto.cutoff;
    } else {
        cutoff_pos = source_wav_len_ms;
    }
    cutoff_pos = std::min(cutoff_pos, source_wav_len_ms);
    if (cutoff_pos <= offset + fixed) {
        cutoff_pos = std::min(source_wav_len_ms, offset + fixed + 50.0);
    }

    const double safe_cutoff_pos = std::max(offset + fixed + 10.0, cutoff_pos - 15.0);
    const double avail_src = std::max(0.0, safe_cutoff_pos - offset);
    const double safe_pre = std::min(pre, avail_src);
    const double safe_orig_pre = std::min(orig_pre, avail_src);

    if (t_out_ms < safe_pre) {
        const double pre_scale = (safe_pre > 0.0) ? (safe_orig_pre / safe_pre) : 1.0;
        return clamp(offset + t_out_ms * pre_scale, 0.0, std::max(0.0, safe_cutoff_pos));
    }

    const double musical_t = t_out_ms - safe_pre;
    const double fixed_after_pre = std::max(0.0, fixed - safe_orig_pre);
    if (musical_t < fixed_after_pre) {
        return clamp(offset + safe_orig_pre + musical_t, 0.0, std::max(0.0, safe_cutoff_pos));
    }

    const double stretch_src_start = offset + safe_orig_pre + fixed_after_pre;
    const double source_stretch = std::max(0.0, safe_cutoff_pos - stretch_src_start);
    const double output_stretch = std::max(1.0, note_duration_ms - fixed_after_pre);
    const double ratio = (source_stretch > 0.0) ? (source_stretch / output_stretch) : 1.0;
    const double mapped = stretch_src_start + (musical_t - fixed_after_pre) * ratio;
    return clamp(mapped, 0.0, std::max(0.0, safe_cutoff_pos));
}

double map_time(double t_out_ms, const OtoEntry& oto,
                double source_wav_len_ms, double note_duration_ms)
{
    const double offset = std::max(0.0, oto.offset);
    double fixed        = std::max(0.0, oto.consonant);

    // 短いノート(例: 16分音符や速いテンポ)で fixed >= note_duration_ms になると
    // 母音まで到達できず子音だけで終わってしまう。
    // その場合は固定子音区間を短縮し、ノート後半の少なくとも50%は母音が鳴るようにする。
    if (note_duration_ms > 0.0 && fixed >= note_duration_ms) {
        fixed = std::max(5.0, note_duration_ms * 0.45);
    }

    double cutoff_pos;
    if (oto.cutoff < 0) {
        cutoff_pos = offset - oto.cutoff;
    } else if (oto.cutoff > 0) {
        cutoff_pos = source_wav_len_ms - oto.cutoff;
    } else {
        cutoff_pos = source_wav_len_ms;
    }
    cutoff_pos = std::min(cutoff_pos, source_wav_len_ms);
    if (cutoff_pos <= offset + fixed) {
        cutoff_pos = std::min(source_wav_len_ms, offset + fixed + 50.0);
    }

    const double safe_cutoff_pos = std::max(offset + fixed + 10.0, cutoff_pos - 15.0);
    const double source_stretch = std::max(0.0, safe_cutoff_pos - (offset + fixed));
    const double output_stretch = std::max(1.0, note_duration_ms - fixed);

    double mapped_ms;
    if (t_out_ms < fixed) {
        mapped_ms = offset + t_out_ms;
    } else {
        const double ratio = (source_stretch > 0.0) ? (source_stretch / output_stretch) : 1.0;
        mapped_ms = (offset + fixed) + (t_out_ms - fixed) * ratio;
    }

    return clamp(mapped_ms, 0.0, std::max(0.0, safe_cutoff_pos));
}

// ============================================================
// copy_cache_to_scratch
// ============================================================

static void copy_cache_to_scratch_cur(const AnalysisCache& c)
{
    tl_scratch.ensure_spec(c.length, c.spec_bins);
    const size_t total = static_cast<size_t>(c.length) * c.spec_bins;
    std::copy(c.flat_spec.begin(), c.flat_spec.begin()+total, tl_scratch.flat_spec.begin());
    std::copy(c.flat_ap  .begin(), c.flat_ap  .begin()+total, tl_scratch.flat_ap  .begin());
    tl_scratch.ensure_f0(c.length);
    std::copy(c.f0  .begin(), c.f0  .begin()+c.length, tl_scratch.f0       .begin());
    std::copy(c.time.begin(), c.time.begin()+c.length, tl_scratch.time_axis.begin());
}

static void copy_cache_to_scratch_prev(const AnalysisCache& c)
{
    tl_scratch.ensure_spec(c.length, c.spec_bins);
    const size_t total = static_cast<size_t>(c.length) * c.spec_bins;
    std::copy(c.flat_spec.begin(), c.flat_spec.begin()+total, tl_scratch.flat_spec_prev.begin());
    std::copy(c.flat_ap  .begin(), c.flat_ap  .begin()+total, tl_scratch.flat_ap_prev  .begin());
    tl_scratch.ensure_f0_prev(c.length);
    std::copy(c.f0  .begin(), c.f0  .begin()+c.length, tl_scratch.f0_prev       .begin());
    std::copy(c.time.begin(), c.time.begin()+c.length, tl_scratch.time_axis_prev.begin());
}

// ============================================================
// resample_curve
// ============================================================

inline double resample_curve(const double* curve, int src_len,
                                     int dst_idx, int dst_len)
{
    if (!curve || src_len <= 0 || dst_len <= 0) return 0.0;
    if (dst_idx < 0) return curve[0];
    if (src_len == 1) return curve[0];
    const double t     = static_cast<double>(dst_idx) / std::max(dst_len-1, 1);
    const double src_f = t * (src_len-1);
    const int    j0    = static_cast<int>(src_f);
    const int    j1    = std::min(j0+1, src_len-1);
    return (1.0-(src_f-j0))*curve[j0] + (src_f-j0)*curve[j1];
}

// ============================================================
// apply_crossfade
//
// dst[offset..] に src を書き込む。先頭 xfade_len サンプルは
// dst と src を raised-cosine (0.5 * (1 - cos(pi*t))) でブレンドする。
// 子音の頭を絶対に削らず、src[0]から忠実に書き込む。
// ============================================================
static void apply_crossfade(std::vector<double>& dst, int64_t dst_size,
                             const std::vector<double>& src, int64_t src_size,
                             int64_t offset, int xfade_len)
{
    if (offset < 0 || offset >= dst_size || src.empty() || src_size <= 0) return;

    const int64_t write_len = std::min(src_size, dst_size - offset);
    if (write_len <= 0) return;

    const int safe_xfade = static_cast<int>(
        std::min<int64_t>(std::max(0, xfade_len), write_len));

    for (int s = 0; s < safe_xfade; ++s) {
        const double  t       = (safe_xfade > 1) ? (static_cast<double>(s) / safe_xfade) : 1.0;
        const double  fade_in = 0.5 * (1.0 - std::cos(M_PI * t));
        const int64_t di      = offset + s;
        dst[di] = dst[di] * (1.0 - fade_in) + src[s] * fade_in;
    }

    for (int64_t s = safe_xfade; s < write_len; ++s) {
        dst[offset + s] = src[s];
    }
}

// ============================================================
// apply_gender_shift  （フォルマント追従付き高音域補正）
//
// gender  ∈ [0.0, 1.0]  0.5=変更なし / <0.5=太い声 / >0.5=細い声
// f0_ratio: 現在フレームのF0 / 音源基準F0
//   高音域ほど > 1.0 → スペクトル包絡を引き伸ばしてフォルマントを追従させる
//   UTAUの標準resamplerは高音でスペクトルをそのまま使うため「こもる」。
//   ここでF0比に応じて引き伸ばすことで自然な声質を維持する。
// ============================================================

void apply_gender_shift(double* sr, int spec_bins, double gender, double formant,
                        double* tmp, double f0_ratio)
{
    if (!sr || !tmp || spec_bins <= 0) return;

    // Keep pitch-following conservative: one octave changes the formant envelope
    // by at most about 7.2%, rather than tracking the full F0 movement.
    // Invalid ratios must never inject NaNs into the spectrum.
    const double safe_f0_ratio = (std::isfinite(f0_ratio) && f0_ratio > 0.0)
        ? clamp(f0_ratio, 0.5, 2.0)
        : 1.0;
    const double pitch_octaves = clamp(std::log2(safe_f0_ratio), -1.0, 1.0);
    constexpr double kPitchFormantFollow = 0.10;
    const double pitch_shift_ratio = std::exp2(pitch_octaves * kPitchFormantFollow);

    // gender ∈ [0.0, 1.0] (0.5=無変更, <0.5=太い声, >0.5=細い声)
    const double gender_shift_ratio = std::exp((gender - 0.5) * 0.4 * std::log(2.0));
    const double safe_formant = std::isfinite(formant) ? clamp(formant, 0.0, 1.0) : 0.5;
    // Formant has its own neutral-centered range; ±0.5 changes the envelope by up to ~32%.
    const double formant_shift_ratio = std::exp((safe_formant - 0.5) * 0.8 * std::log(2.0));
    const double shift_ratio = gender_shift_ratio * formant_shift_ratio * pitch_shift_ratio;
    if (!std::isfinite(shift_ratio) || std::abs(shift_ratio - 1.0) < 1e-4) return;

    constexpr double kFloor = 1e-12;
    for (int k = 0; k < spec_bins; ++k)
        tmp[k] = std::log(std::max(sr[k], kFloor));

    for (int k = 0; k < spec_bins; ++k) {
        const double src_k = static_cast<double>(k) / shift_ratio;
        const int    k0    = static_cast<int>(src_k);
        if (k0 >= spec_bins - 1) {
            // 最上位ビン外は自然に減衰させて高周波ノイズを防ぐ
            const double decay = std::exp(-0.05 * (src_k - (spec_bins - 1)));
            sr[k] = std::exp(tmp[spec_bins - 1]) * decay;
        } else {
            const double frac = src_k - k0;
            sr[k] = std::exp((1.0 - frac) * tmp[k0] + frac * tmp[k0 + 1]);
        }
    }
}

// ============================================================
// apply_tension_breath
// ============================================================

void apply_tension_breath(double* sr, double* ar, int spec_bins,
                                  double tension, double breath)
{
    if (!sr || !ar || spec_bins <= 1) return;
    const double inv = 1.0 / (spec_bins-1);
    for (int k = 0; k < spec_bins; ++k) {
        const double fw = static_cast<double>(k) * inv;
        if (std::abs(tension-0.5) > 1e-4) {
            const double weight     = 1.0/(1.0+std::exp(-8.0*(fw-0.35)));
            const double gain_db    = (tension-0.5)*12.0*weight;
            const double clipped_db = 6.0*std::tanh(gain_db/6.0);
            sr[k] *= std::pow(10.0, clipped_db/20.0);
        }
        if (std::abs(breath-0.5) > 1e-4) {
            const double bw     = std::pow(fw, 0.7);
            const double amount = (breath-0.5)*bw;
            ar[k] = amount >= 0.0
                ? ar[k] + amount*(1.0-ar[k])
                : ar[k] + amount*ar[k];
            ar[k] = clamp(ar[k], 0.0, 1.0);
        }
    }
}

// ============================================================
// blend_transition_spectra
// ============================================================

void blend_transition_spectra(
    double** spec_cur, double** ap_cur, int cur_len,
    double** spec_prev, double** ap_prev, int prev_len,
    int spec_bins, int transition_frames)
{
    if (!spec_cur || !spec_prev || !ap_cur || !ap_prev) return;
    if (spec_bins <= 0 || cur_len <= 0 || prev_len <= 0) return;

    // ★修正: 以前は transition_frames(固定60ms=12フレーム)を
    // min(cur_len, prev_len) でしかクランプしておらず、短いノート
    // （速いテンポの16分音符など、88ms=17〜18フレーム程度）では
    // ノート全体の60%以上が前のノートのスペクトル包絡で塗りつぶされて
    // いた。子音の立ち上がり（摩擦音の高域ノイズ等、その音素を特徴づける
    // 最も重要な部分）がここで失われ、全く別の音素に聞こえる原因になって
    // いた（例:「し」が「み」に聞こえる）。
    // ここでノート自身の長さの35%を上限にも加え、短いノートほど
    // ブレンド幅自体を狭めることで、ノート本来の音色を守る。
    const int max_by_note_ratio = std::max(1, static_cast<int>(cur_len * 0.35));
    const int blend = std::min({transition_frames, cur_len, prev_len, max_by_note_ratio});

    for (int j = 0; j < blend; ++j) {
        const double t      = static_cast<double>(j) / blend;
        const double w_prev = 0.5*(1.0-std::cos(M_PI*(1.0-t)));
        const double w_cur  = 1.0 - w_prev;
        const int    prev_j = prev_len - blend + j;
        constexpr double kFloor = 1e-12;
        double* sc = spec_cur [j];
        double* sp = spec_prev[std::max(0, prev_j)];
        double* ac = ap_cur   [j];
        double* ap = ap_prev  [std::max(0, prev_j)];
        for (int k = 0; k < spec_bins; ++k) {
            sc[k] = std::exp(w_cur *std::log(std::max(sc[k],kFloor))
                           + w_prev*std::log(std::max(sp[k],kFloor)));
            ac[k] = clamp(w_cur*ac[k] + w_prev*ap[k], 0.0, 1.0);
        }
    }
}

// ============================================================
// apply_vibrato
//
// ノート後半50%からビブラートを自然に立ち上げる。
// global_time_offset_sec: 曲先頭からの絶対時間 → ノートをまたいで位相連続
// depth_curve/rate_curve: ノートごとの制御カーブ（nullptr = デフォルト）
// ============================================================
void apply_vibrato(double* f0, int f0_length, double frame_period_ms,
                   double global_time_offset_sec,
                   const double* depth_curve,
                   const double* rate_curve,
                   int curve_length,
                   int lead_frames)
{
    if (!f0 || f0_length <= 0) return;

    const int lead = std::max(0, std::min(lead_frames, f0_length));
    const int musical_len = f0_length - lead;
    if (musical_len <= 0) return;

    const double frame_sec = frame_period_ms / 1000.0;
    const double musical_dur_ms = static_cast<double>(musical_len) * frame_period_ms;

    if (depth_curve && curve_length > 0) {
        // Explicit vibrato curve path
        const int vib_start = lead + musical_len / 2;
        const int vib_len   = f0_length - vib_start;
        if (vib_len <= 0) return;

        constexpr double kVibDepthMax = 0.00868;  // 15 cent scale per 1.0 depth
        constexpr double kVibFreqDef  = 5.8;

        for (int j = vib_start; j < f0_length; ++j) {
            const double fade_progress =
                static_cast<double>(j - vib_start) / std::max(vib_len - 1, 1);
            const double eased = std::min(fade_progress * 2.2, 1.0);
            const double fade_in = eased * eased * (3.0 - 2.0 * eased);

            if (f0[j] <= 0.0) continue;

            const int musical_idx = j - lead;
            const double depth = resample_curve(depth_curve, curve_length, musical_idx, musical_len);
            if (depth <= 0.0) continue;

            const double rate = rate_curve
                ? std::max(1.0, resample_curve(rate_curve, curve_length, musical_idx, musical_len))
                : kVibFreqDef;

            const double t_global = global_time_offset_sec + static_cast<double>(musical_idx) * frame_sec;
            const double vib = std::sin(2.0 * M_PI * rate * t_global)
                               * kVibDepthMax * depth * f0[j] * fade_in;
            f0[j] = std::max(50.0, f0[j] + vib);
        }
        return;
    }

    // Natural baseline delayed vibrato (5-6 Hz, subtle amplitude) for all sustained notes.
    // Skip shorter notes (<280ms) so fast passages stay nimble, and skip if explicit
    // upstream pitch_curve already contains strong oscillatory vibrato.
    if (musical_dur_ms < 280.0) return;

    const double delay_ms = std::max(170.0, musical_dur_ms * 0.36);
    const int vib_delay_frames = static_cast<int>(std::round(delay_ms / frame_period_ms));
    const int vib_start = lead + vib_delay_frames;
    const int vib_len   = f0_length - vib_start;
    if (vib_len < 16) return;

    // Detect if upstream pitch curve already encodes strong oscillatory vibrato
    {
        int prev_dir = 0;
        int reversals = 0;
        double min_hz = f0[vib_start], max_hz = f0[vib_start];
        for (int j = vib_start + 1; j < f0_length; ++j) {
            if (f0[j] <= 50.0 || f0[j - 1] <= 50.0) continue;
            min_hz = std::min(min_hz, f0[j]);
            max_hz = std::max(max_hz, f0[j]);
            const double cents_step = 1200.0 * std::log2(f0[j] / f0[j - 1]);
            const int dir = (cents_step > 1.0) ? 1 : (cents_step < -1.0 ? -1 : 0);
            if (dir != 0 && prev_dir != 0 && dir != prev_dir) reversals++;
            if (dir != 0) prev_dir = dir;
        }
        const double span_cents = (min_hz > 50.0 && max_hz > min_hz)
            ? 1200.0 * std::log2(max_hz / min_hz) : 0.0;
        if (reversals >= 3 && span_cents >= 16.0) return;
    }

    const double vib_dur_ms = static_cast<double>(vib_len) * frame_period_ms;
    const double dur_scale = clamp((musical_dur_ms - 280.0) / 240.0, 0.35, 1.0);
    const double peak_cents = 22.0 * dur_scale; // subtle studio vibrato (±22 cents max)
    const double vib_rate_hz = 5.5;
    const double attack_ms = std::min(180.0, vib_dur_ms * 0.55);
    const double release_ms = std::min(45.0, vib_dur_ms * 0.18);

    for (int j = vib_start; j < f0_length; ++j) {
        if (f0[j] <= 50.0) continue;
        const int musical_idx = j - lead;
        const double elapsed_ms = static_cast<double>(j - vib_start) * frame_period_ms;
        const double remain_ms  = static_cast<double>(f0_length - 1 - j) * frame_period_ms;

        const double a_t = clamp(elapsed_ms / std::max(1.0, attack_ms), 0.0, 1.0);
        const double fade_in = a_t * a_t * (3.0 - 2.0 * a_t);
        const double r_t = clamp(remain_ms / std::max(1.0, release_ms), 0.0, 1.0);
        const double fade_out = r_t * r_t * (3.0 - 2.0 * r_t);

        const double t_global = global_time_offset_sec + static_cast<double>(musical_idx) * frame_sec;
        const double vib_cents = std::sin(2.0 * M_PI * vib_rate_hz * t_global)
                               * peak_cents * fade_in * fade_out;
        f0[j] = std::max(50.0, f0[j] * std::pow(2.0, vib_cents / 1200.0));
    }
}

// ============================================================
// [NEW ③] smooth_f0_gaussian
//
// F0配列の有声区間(f0 > 0.0)に対してガウシアンカーネルで平滑化する。
// 無声区間(0.0)はそのまま保持し、有声区間の立ち上がりでピッチが沈み込むのを防ぐ。
// ============================================================

void smooth_f0_gaussian(double* f0, int f0_length)
{
    if (!f0 || f0_length <= 0) return;

    static constexpr double kKernel[5] = {
        0.06136, 0.24477, 0.38774, 0.24477, 0.06136
    };
    static constexpr int kRadius = 2; // カーネル半径

    std::vector<double> tmp(f0, f0 + f0_length);
    for (int i = 0; i < f0_length; ++i) {
        if (f0[i] <= 0.0) continue; // 無声区間は0.0のまま維持

        double sum = 0.0;
        double weight_sum = 0.0;
        for (int k = -kRadius; k <= kRadius; ++k) {
            int idx = i + k;
            if (idx < 0) idx = 0;
            if (idx >= f0_length) idx = f0_length - 1;
            if (f0[idx] > 0.0) {
                const double w = kKernel[k + kRadius];
                sum += f0[idx] * w;
                weight_sum += w;
            }
        }
        if (weight_sum > 0.0) {
            tmp[i] = sum / weight_sum;
        }
    }
    std::copy(tmp.begin(), tmp.end(), f0);
}

// Band-limited natural vocal fold micro-jitter (±3–5 cents) on voiced frames.
static void apply_f0_jitter(
    double* f0, int f0_length, double frame_period_ms,
    double global_time_offset_sec, uint32_t voice_seed)
{
    if (!f0 || f0_length <= 0) return;
    const double frame_sec = frame_period_ms / 1000.0;

    // Seed phases deterministically per voice so adjacent/overlapping notes stay organic
    const double p1 = (voice_seed & 0xFFu) * (2.0 * M_PI / 256.0);
    const double p2 = ((voice_seed >> 8) & 0xFFu) * (2.0 * M_PI / 256.0);
    const double p3 = ((voice_seed >> 16) & 0xFFu) * (2.0 * M_PI / 256.0);

    uint32_t rng = voice_seed ^ 0x9E3779B9u;
    if (rng == 0) rng = 0x12345678u;
    double lp_noise = 0.0;

    for (int j = 0; j < f0_length; ++j) {
        if (f0[j] <= 50.0) {
            lp_noise = 0.0;
            continue;
        }
        // Deterministic LCG uniform in [-1, 1], low-pass smoothed (~14 Hz)
        rng = rng * 1664525u + 1013904223u;
        const double white = (static_cast<double>(rng >> 8) / 8388608.0) - 1.0;
        lp_noise = 0.62 * lp_noise + 0.38 * white;

        const double t = global_time_offset_sec + static_cast<double>(j) * frame_sec;
        const double slow_drift =
            1.2 * std::sin(2.0 * M_PI * 1.43 * t + p1) +
            1.1 * std::sin(2.0 * M_PI * 3.17 * t + p2) +
            1.0 * std::sin(2.0 * M_PI * 7.11 * t + p3);
        const double jitter_cents = clamp(slow_drift + 2.8 * lp_noise, -5.0, 5.0);
        f0[j] = std::max(50.0, f0[j] * std::pow(2.0, jitter_cents / 1200.0));
    }
}

// Subtle vocal amplitude shimmer (±0.35 dB) updated at smooth control blocks (~0.7 ms).
static void apply_shimmer(
    std::vector<double>& note_buf, int fs,
    double global_time_offset_sec, uint32_t voice_seed)
{
    const size_t N = note_buf.size();
    if (N < 64 || fs <= 0) return;

    const double p1 = ((voice_seed >> 4) & 0xFFu) * (2.0 * M_PI / 256.0);
    const double p2 = ((voice_seed >> 12) & 0xFFu) * (2.0 * M_PI / 256.0);
    const double p3 = ((voice_seed >> 20) & 0xFFu) * (2.0 * M_PI / 256.0);

    uint32_t rng = (voice_seed * 2654435761u) ^ 0xA5A55A5Au;
    if (rng == 0) rng = 0x87654321u;
    double lp = 0.0;

    constexpr size_t kStep = 32;
    const size_t edge_ramp = std::min<size_t>(N / 4, static_cast<size_t>(std::max(1, fs / 200))); // ~5ms
    auto eval_gain = [&](size_t s) -> double {
        rng = rng * 1664525u + 1013904223u;
        const double w = (static_cast<double>(rng >> 8) / 8388608.0) - 1.0;
        lp = 0.85 * lp + 0.15 * w;
        const double t = global_time_offset_sec + static_cast<double>(s) / static_cast<double>(fs);
        const double db = clamp(
            0.14 * std::sin(2.0 * M_PI * 3.1 * t + p1) +
            0.12 * std::sin(2.0 * M_PI * 7.4 * t + p2) +
            0.09 * std::sin(2.0 * M_PI * 12.7 * t + p3) +
            0.18 * lp,
            -0.38, 0.38);
        return std::pow(10.0, db / 20.0);
    };

    double g0 = eval_gain(0);
    for (size_t s = 0; s < N; s += kStep) {
        const size_t end = std::min(N, s + kStep);
        const double g1 = eval_gain(end);
        const double inv = 1.0 / static_cast<double>(std::max<size_t>(1, end - s));
        for (size_t i = s; i < end; ++i) {
            const double alpha = static_cast<double>(i - s) * inv;
            double g = g0 + (g1 - g0) * alpha;
            if (i < edge_ramp) {
                const double e = static_cast<double>(i) / static_cast<double>(edge_ramp);
                g = 1.0 + (g - 1.0) * e;
            } else if (i > N - edge_ramp) {
                const double e = static_cast<double>(N - i) / static_cast<double>(edge_ramp);
                g = 1.0 + (g - 1.0) * e;
            }
            note_buf[i] *= g;
        }
        g0 = g1;
    }
}

static void VOSE_Synthesis(
    const double* f0, int f0_length,
    double** spectrogram, double** aperiodicity,
    int fft_size, double frame_period, int fs,
    int y_length, double* y)
{
    // WORLD extrapolates one F0 frame past the end using the previous two
    // frames. A one-frame note would therefore read before its F0 buffer.
    // Duplicate its frame so the extrapolation remains defined.
    if (f0_length < 2) {
        if (f0_length < 1 || !f0 || !spectrogram || !spectrogram[0] ||
            !aperiodicity || !aperiodicity[0] || !y || y_length <= 0) {
            if (y && y_length > 0)
                std::fill(y, y + y_length, 0.0);
            return;
        }
        const double f0_pair[2] = { f0[0], f0[0] };
        double* spec_pair[2] = { spectrogram[0], spectrogram[0] };
        double* ap_pair[2] = { aperiodicity[0], aperiodicity[0] };
        Synthesis(f0_pair, 2, spec_pair, ap_pair,
                  fft_size, frame_period, fs, y_length, y);
        return;
    }

    // WORLD 公式のピュア合成を実行 (ランダムノイズの混入や不自然なHPFは全廃)
    Synthesis(f0, f0_length, spectrogram, aperiodicity,
              fft_size, frame_period, fs, y_length, y);
}

// ============================================================
// apply_post_eq
//
// WORLD合成出力に対する Biquad IIR ポストEQフィルタ。
//
// 現在の実装（kPostEQ の係数と一致）:
//   80Hz   -1.5dB  低域の不要な直流・超低周波ノイズをカット
//   380Hz  -2.0dB  箱鳴り感・こもり感を解消しヌケを向上
//   3kHz   -1.0dB  金属的・機械的な耳につくピークを緩和（穏やかなピーキング）
//   6kHz   バイパス(フラット)  息漏れノイズの増幅を避けるため補正なし
//
// ※ 以前の 6kHz +1.5dB 補強、および 9kHz / 14kHz のハイシェルフブーストは、
//    息漏れや微小ノイズを過剰に増幅し「謎の吐息音」を引き起こす原因となって
//    いたため撤廃済み。係数テーブルの4段目は単位(b0=1, 他0)で何もしない。
// ============================================================

static const double kPostEQ[4][5] = {
    //  b0               b1               b2               a1               a2
    {  0.9991702401, -1.9799444128,  0.9808921526, -1.9799332931,  0.9800735124 }, // 80Hz  -1.5dB low shelf (sub-bass mud reduction)
    {  0.9959199627, -1.9574523909,  0.9644048069, -1.9574523909,  0.9603247695 }, // 380Hz -2.0dB peaking (boxiness reduction)
    {  0.9885000000, -1.6255368854,  0.8000000000, -1.6255368854,  0.7885000000 }, // 3kHz  -1.0dB gentle peaking (natural vocal core)
    {  1.0000000000,  0.0000000000,  0.0000000000,  0.0000000000,  0.0000000000 }, // 6kHz  Bypassed / Flat (prevents boosting breath noise)
};

static void apply_post_eq(double* y, int y_length)
{
    if (!y || y_length <= 0) return;

    for (int b = 0; b < 4; ++b) {
        const double b0 = kPostEQ[b][0];
        const double b1 = kPostEQ[b][1];
        const double b2 = kPostEQ[b][2];
        const double a1 = kPostEQ[b][3];
        const double a2 = kPostEQ[b][4];

        double s1 = 0.0;
        double s2 = 0.0;
        for (int i = 0; i < y_length; ++i) {
            const double in  = y[i];
            const double out = b0 * in + s1;
            s1 = b1 * in - a1 * out + s2;
            s2 = b2 * in - a2 * out;
            y[i] = out;
        }
    }
}

// execute_render の並列合成ラムダを自由関数に昇格。
// vose_streaming.cpp の synth_loop() からも呼べる。
// ============================================================

// ノートのフレーム単位パラメータ（f0/スペクトル/非周期性）をそのまま受け取るための出力先。
// SynthNoteParams::sink が非 null のとき、synthesize_note_impl は WORLD 合成を行わず
// ここへ書き出して返る（レガート連続合成用）。
struct NoteParamSink {
    int                 frames = 0;
    int                 bins   = 0;
    std::vector<double> f0;      // frames
    std::vector<double> spec;    // frames * bins
    std::vector<double> ap;      // frames * bins
    double              gain   = 1.0;   // UST Intensity / 100
};

struct SynthNoteParams {
    const NotePrepass& pp;
    NoteEvent&         n;
    int                fft_size;
    int                spec_bins;
    double             global_time_sec = 0.0;  // 曲先頭からのオフセット（ビブラート位相連続化）
    const NotePrepass* prev_pp = nullptr;      // 直前に隣接するノート（なければ nullptr）
    const NoteEvent*   prev_n  = nullptr;
    NoteParamSink*     sink    = nullptr;      // 非 null ならパラメータ出力モード
};

static const OtoEntry kDefaultOto = {};

static bool is_unvoiced_vc_alias(const std::string& str)
{
    // Japanese CVVC voicebanks store consonant-only transitions as aliases
    // such as "a k" / "i sh". These are not covered by the CV alias table
    // below, but they still need the same unvoiced-consonant attack treatment.
    if (str.size() < 3) return false;

    const char vowel = static_cast<char>(std::tolower(static_cast<unsigned char>(str[0])));
    if (vowel != 'a' && vowel != 'i' && vowel != 'u' &&
        vowel != 'e' && vowel != 'o' && vowel != 'n')
        return false;

    if (str[1] != ' ' && str[1] != '_')
        return false;

    std::string consonant = str.substr(2);
    while (!consonant.empty() && std::isspace(static_cast<unsigned char>(consonant.back())))
        consonant.pop_back();
    std::transform(consonant.begin(), consonant.end(), consonant.begin(),
                   [](unsigned char ch) { return static_cast<char>(std::tolower(ch)); });

    static const char* kUnvoicedConsonants[] = {
        "k", "ky", "s", "sh", "sy", "t", "ty", "ch", "ts",
        "h", "hy", "f", "p", "py"
    };
    for (const char* candidate : kUnvoicedConsonants) {
        if (consonant == candidate)
            return true;
    }
    return false;
}

static bool is_unvoiced_phoneme_name(const std::string& str)
{
    if (str.empty()) return false;
    static const char* kUnvoiced[] = {
        "か", "き", "く", "け", "こ", "きゃ", "きゅ", "きょ",
        "カ", "キ", "ク", "ケ", "コ", "キャ", "キュ", "キョ",
        "さ", "し", "す", "せ", "そ", "しゃ", "しゅ", "しょ",
        "サ", "シ", "ス", "セ", "ソ", "シャ", "シュ", "ショ",
        "た", "ち", "つ", "て", "と", "ちゃ", "ちゅ", "ちょ",
        "タ", "チ", "ツ", "テ", "ト", "チャ", "チュ", "チョ",
        "は", "ひ", "ふ", "へ", "ほ", "ひゃ", "ひゅ", "ひょ",
        "ハ", "ヒ", "フ", "ヘ", "ホ", "ヒャ", "ヒュ", "ヒョ",
        "ぱ", "ぴ", "ぷ", "ぺ", "ぽ", "ぴゃ", "ぴゅ", "ぴょ",
        "パ", "ピ", "プ", "ペ", "ポ", "ピャ", "ピュ", "ピョ",
        "ka", "ki", "ku", "ke", "ko", "kya", "kyu", "kyo",
        "sa", "si", "su", "se", "so", "shi", "sha", "shu", "sho",
        "ta", "ti", "tu", "te", "to", "chi", "tsu", "cha", "chu", "cho",
        "ha", "hi", "hu", "he", "ho", "fu", "hya", "hyu", "hyo",
        "pa", "pi", "pu", "pe", "po", "pya", "pyu", "pyo",
        "fa", "fi", "fe", "fo"
    };
    for (const char* u : kUnvoiced) {
        if (str.find(u) != std::string::npos) return true;
    }
    return false;
}

// ★追加: max_ap の帯域境界 (2200/4500/8000Hz) が階段状(ステップ関数)になっていると、
// その周波数ビンで ar[k] が強制的に折れ曲がり、非周期成分スペクトルに急激な段差が
// 生じる。この段差付きスペクトルを逆FFTすると各ピッチパルスの合間に高周波のリンギング
// ("トゲトゲしたノイズ")が発生する。境界の前後 kTransHz 幅を smoothstep で
// クロスフェードし、段差を無くすことでリンギングを解消する。
static double smooth_band_value(double freq, const double* bfreqs, const double* bvals, int n_bounds)
{
    constexpr double kTransHz = 400.0;
    auto smoothstep = [](double x) {
        x = clamp(x, 0.0, 1.0);
        return x * x * (3.0 - 2.0 * x);
    };
    for (int i = 0; i < n_bounds; ++i) {
        const double b = bfreqs[i];
        if (freq < b - kTransHz) return bvals[i];
        if (freq < b + kTransHz) {
            const double t = smoothstep((freq - (b - kTransHz)) / (2.0 * kTransHz));
            return bvals[i] + (bvals[i + 1] - bvals[i]) * t;
        }
    }
    return bvals[n_bounds];
}

// ============================================================
// morph_head_toward_previous
//
// レガート接続で、現ノートの「オーバーラップ区間」(先頭 overlap_ms)だけ
// スペクトル包絡・非周期性・F0 を、同じ絶対時刻に鳴っている前ノートの
// パラメータへ寄せる（寄せ具合は raised-cosine で 前ノート100% → 現ノート100%）。
//
// 旧 blend_transition_spectra(未使用) は「前ノート末尾 N フレーム」と
// 「現ノート先頭 N フレーム」を重ねており、(1) 時刻が合っていない、
// (2) 子音アタックまで潰して別音素に聞こえる、という問題があった。
// ここでは
//   * 前ノートのフレームを絶対時刻で引く（時刻が合う）
//   * 影響範囲は overlap 区間のみ（それ以降＝子音の本体・母音は一切触れない）
// ことで子音を壊さずに、波形クロスフェード前の2音のスペクトル/ピッチを近づける。
// 時間領域のクロスフェード(書き込みフェーズ)は従来どおり残る。
// ============================================================
// ============================================================
// AP naturalness（有声部の非周期性を絞りすぎない）
//
// 旧実装は有声部のAP上限を 0.025 (<3.5kHz) / 0.14 (<6.5kHz) / 0.28 (<11kHz) まで
// 絞っており、さらに breath 既定値 0.0 による一律抑制・高音時 pitch_noise_suppress
// (最小0.20) が重なって、倍音が10kHz近くまで整然と並ぶ「ブザー的な機械声」になっていた。
// 「ギザギザ」の原因は AP の量ではなく、フレーム間で AP が跳ねること（D4Cの高域の
// ばらつき）と帯域境界の段差なので、量は人の声に近づけ、跳ねは smooth_ap_temporal で取る。
// 
// 0.0 = 旧挙動, 1.0 = 新挙動。環境変数 VOSE_AP_NATURALNESS で実行時に上書きできる
// （再ビルド不要で A/B 試聴・指標比較が可能）。
// ============================================================
static constexpr double kApNaturalnessDefault = 1.0;

static double ap_naturalness()
{
    static const double v = []() {
        const char* e = std::getenv("VOSE_AP_NATURALNESS");
        if (!e || !*e) return kApNaturalnessDefault;
        char* end = nullptr;
        const double d = std::strtod(e, &end);
        if (end == e || !std::isfinite(d)) return kApNaturalnessDefault;
        return clamp(d, 0.0, 1.0);
    }();
    return v;
}

static inline double ap_lerp(double legacy, double natural)
{
    return legacy + (natural - legacy) * ap_naturalness();
}

// 共有する有声高域APの天井（Stage 1/2共通）
static inline double compute_voiced_ap_cap(double freq)
{
    static const double bfreqs[3] = {3500.0, 6500.0, 11000.0};
    //                         <3.5k            <6.5k            <11k             >=11k
    static const double bvals[4]  = {ap_lerp(0.025, 0.04), ap_lerp(0.14, 0.22),
                                     ap_lerp(0.28,  0.45), ap_lerp(0.42, 0.62)};
    return smooth_band_value(freq, bfreqs, bvals, 3);
}

// 有声部の下限AP。旧実装は 5kHz 未満が 0（完全周期可）だった。
static inline double compute_voiced_ap_floor(double freq)
{
    static const double ofreqs[3] = {5000.0, 8000.0, 12000.0};
    static const double ovals[4]  = {0.0, 0.11, 0.21, 0.26};
    static const double nfreqs[3] = {2500.0, 5000.0, 9000.0};
    static const double nvals[4]  = {0.0, 0.04, 0.16, 0.30};
    const double t = ap_naturalness();
    return (1.0 - t) * smooth_band_value(freq, ofreqs, ovals, 3)
         +        t  * smooth_band_value(freq, nfreqs, nvals, 3);
}

// AP を時間方向に 5 タップ (1,2,3,2,1)/9 で平滑化する。
// 量は保ったまま、フレーム間の跳ね（ギザギザの原因）だけを落とす。
// skip[j] != 0 のフレーム（無声子音の摩擦部）は子音の立ち上がりを鈍らせないため触らない。
// メモリ: 2 行分の履歴のみ（ノート全体のコピーは持たない）。
static void smooth_ap_temporal(double** ap, int frames, int bins,
                               const char* skip, double strength)
{
    if (!ap || frames < 3 || bins <= 0 || strength <= 0.0) return;
    const size_t nb = static_cast<size_t>(bins);
    std::vector<double> p1(nb), p2(nb), cur(nb);   // 元の j-1, j-2, j 行
    bool have1 = false, have2 = false;
    for (int j = 0; j < frames; ++j) {
        double* row = ap[j];
        std::copy(row, row + nb, cur.begin());
        if (!(skip && skip[j])) {
            const double* m1 = have1 ? p1.data() : cur.data();
            const double* m2 = have2 ? p2.data() : m1;
            const double* n1 = ap[std::min(j + 1, frames - 1)];
            const double* n2 = ap[std::min(j + 2, frames - 1)];
            for (size_t k = 0; k < nb; ++k) {
                const double sm = (m2[k] + 2.0 * m1[k] + 3.0 * cur[k]
                                   + 2.0 * n1[k] + n2[k]) / 9.0;
                row[k] = clamp(cur[k] + (sm - cur[k]) * strength, 0.0, 1.0);
            }
        }
        std::swap(p1, p2);
        std::copy(cur.begin(), cur.end(), p1.begin());
        have2 = have1;
        have1 = true;
    }
}

static void morph_head_toward_previous(
    const SynthNoteParams& p, int output_frames,
    double* f0, double** spec_ptrs, double** ap_ptrs)
{
    if (!kMorphOverlapToPrevious) return;
    const NotePrepass& pp = p.pp;
    if (!p.prev_pp || !p.prev_n) return;
    const NotePrepass& pv = *p.prev_pp;
    if (!pp.absolute_timing || !pv.absolute_timing) return;
    if (pv.state != NoteState::RENDERABLE || !pv.ev || !pp.ev) return;

    const double prev_render_start = pv.start_time_ms - pv.preutterance_ms;
    const double prev_out_ms       = 1000.0 * static_cast<double>(pv.note_samples) / kFs;
    const double prev_musical_end  = prev_render_start + prev_out_ms;
    const double cur_render_start  = pp.start_time_ms - pp.preutterance_ms;
    const double gap_ms            = cur_render_start - prev_musical_end;

    // オーバーラップまたは厳密タイムライン上で近接(<=25ms以内)の隣接ノートでは、
    // 10〜30msの範囲でログスペクトル・ログF0・非周期性を前ノート終端へ滑らかに補間する。
    // （25ms以上の音楽的休符を跨ぐ場合は無音境界を優先して補間しない）
    if (gap_ms > 25.0) return;

    const double requested_ovl = std::min(pp.overlap_ms, pp.preutterance_ms);
    double target_morph_ms = (requested_ovl > 0.0)
        ? clamp(requested_ovl, 12.0, 30.0)
        : 18.0;
    const double note_total_ms = static_cast<double>(output_frames) * kFramePeriod;
    target_morph_ms = std::min(target_morph_ms, note_total_ms * 0.35);
    const int morph_frames = std::min(
        output_frames, static_cast<int>(std::ceil(target_morph_ms / kFramePeriod)));
    if (morph_frames < 2) return;

    const int fft_size  = p.fft_size;
    const int spec_bins = p.spec_bins;
    auto cache_prev = get_or_analyze(pv.ev, fft_size, spec_bins);
    if (!cache_prev || cache_prev->length <= 0) return;

    const OtoEntry& prev_oto = pv.has_oto ? pv.oto : kDefaultOto;
    const NoteEvent& pn = *p.prev_n;
    const double prev_note_ms = static_cast<double>(pn.pitch_length) * kFramePeriod;
    const double prev_src_ms  = get_source_ms(*pv.ev);
    const int prev_lead = static_cast<int>(std::ceil(
        static_cast<double>(std::max<int64_t>(0, pv.preutterance_samples)) /
        (kFramePeriod * kFs / 1000.0)));
    const int prev_out_frames   = std::max(1, pn.pitch_length + prev_lead);
    const int prev_curve_frames = std::max(1, prev_out_frames - prev_lead);

    const double offset_ms = cur_render_start - prev_render_start;

    constexpr double kFloor = 1e-12;
    std::vector<double> ap_cap(static_cast<size_t>(spec_bins));
    for (int k = 0; k < spec_bins; ++k) {
        const double freq = static_cast<double>(k) * pp.ev->fs / fft_size;
        ap_cap[k] = compute_voiced_ap_cap(freq);
    }

    for (int j = 0; j < morph_frames; ++j) {
        // 重なり区間では同時刻を、重なり後の隣接区間では前ノート末尾フレームを引く
        const double raw_t_prev = offset_ms + j * kFramePeriod;
        if (raw_t_prev < 0.0) continue;
        const double t_prev = std::min(raw_t_prev, std::max(0.0, prev_out_ms - kFramePeriod));

        const double u      = (j + 0.5) / morph_frames;
        const double w_cur  = 0.5 * (1.0 - std::cos(M_PI * u));
        const double w_prev = 1.0 - w_cur;

        const int src_frame = clamp(static_cast<int>(
            map_time_with_preutterance(t_prev, prev_oto, prev_src_ms,
                                       prev_note_ms, pv.preutterance_ms,
                                       pv.orig_preutterance_ms)
            / kFramePeriod), 0, cache_prev->length - 1);
        const double* sp = &cache_prev->flat_spec[static_cast<size_t>(src_frame) * spec_bins];
        const double* ap = &cache_prev->flat_ap  [static_cast<size_t>(src_frame) * spec_bins];
        double* sc = spec_ptrs[j];
        double* ac = ap_ptrs[j];
        for (int k = 0; k < spec_bins; ++k) {
            sc[k] = std::exp(w_cur  * std::log(std::max(sc[k], kFloor))
                           + w_prev * std::log(std::max(sp[k], kFloor)));
            ac[k] = clamp(w_cur * ac[k] + w_prev * std::min(ap[k], ap_cap[k]), 0.0, 1.0);
        }

        // F0: 前ノートの同時刻/末尾のピッチ（ピッチカーブ＋ポルタメント）へ対数補間
        const int jp = static_cast<int>(t_prev / kFramePeriod);
        double prev_f0 = 0.0;
        if (pn.pitch_curve) {
            const int ci = std::min(std::max(0, jp - prev_lead), prev_curve_frames - 1);
            prev_f0 = resample_curve(pn.pitch_curve, pn.pitch_length, ci, prev_curve_frames);
            if (pn.portamento_offsets && pn.portamento_length > 0) {
                double cents = 0.0;
                if (pn.portamento_length > pn.pitch_length) {
                    const int orig_lead = pn.portamento_length - pn.pitch_length;
                    const int pidx_p = clamp((jp - prev_lead) + orig_lead, 0, pn.portamento_length - 1);
                    cents = pn.portamento_offsets[pidx_p];
                } else {
                    cents = resample_curve(pn.portamento_offsets, pn.portamento_length, ci, prev_curve_frames);
                }
                prev_f0 *= std::pow(2.0, cents / 1200.0);
            }
        }
        if (prev_f0 > 50.0 && f0[j] > 50.0)
            f0[j] = std::max(50.0, std::exp(w_cur * std::log(f0[j]) + w_prev * std::log(prev_f0)));
    }
}

void synthesize_note_impl(const SynthNoteParams& p, std::vector<double>& note_buf)
{
    const NotePrepass& pp    = p.pp;
    NoteEvent&         n     = p.n;
    const int   fft_size     = p.fft_size;
    const int   spec_bins    = p.spec_bins;

    if (pp.state != NoteState::RENDERABLE) return;

    // [防御的チェック] ASanで確認された null-pointer-dereference 対策。
    // パス1(NotePrepass構築)の時点では pp.ev は非null・有効だったはずだが、
    // このノートの合成が実行される時点で null になっているケースが実際に
    // 観測された(原因はまだ特定できていないメモリ破壊)。根本原因が
    // 特定できるまでの間、このノート1つだけを例外として扱い(このノートは
    // 無音として諦める)、曲全体のレンダリングが巻き込まれて中断される事態
    // を防ぐ。
    if (!pp.ev) {
        char buf[256];
        snprintf(buf, sizeof(buf),
                 "pp.ev is null despite RENDERABLE state: wav_path=%s "
                 "note_samples=%lld pitch_length=%d",
                 n.wav_path ? n.wav_path : "(null)",
                 static_cast<long long>(pp.note_samples), n.pitch_length);
        throw std::runtime_error(buf);
    }

    // 入力音源が無音ならWORLD解析が成功しても当然ながら出力は無音になる。
    // ここで明示的に検出して、Web/デスクトップの「正常完了だが無音」を防ぐ。
    double source_peak = 0.0;
    for (const double sample : pp.ev->waveform)
        source_peak = std::max(source_peak, std::abs(sample));
    if (!(source_peak > 1.0e-8)) {
        char buf[256];
        snprintf(buf, sizeof(buf),
                 "source waveform is silent: wav_path=%s samples=%lld peak=%.9g",
                 n.wav_path ? n.wav_path : "(null)",
                 static_cast<long long>(pp.ev->waveform.size()), source_peak);
        throw std::runtime_error(buf);
    }

    const int64_t note_samples  = pp.note_samples;
    const int     lead_frames = static_cast<int>(
        std::ceil(static_cast<double>(std::max<int64_t>(0, pp.preutterance_samples)) /
                  (kFramePeriod * kFs / 1000.0)));
    const int     output_frames = std::max(1, p.n.pitch_length + lead_frames);
    // note_ms is the musical duration; preutterance is an output-side lead-in.
    const double  note_ms       = static_cast<double>(p.n.pitch_length) * kFramePeriod;
    const double  src_ms        = get_source_ms(*pp.ev);
    const OtoEntry& current_oto = pp.has_oto ? pp.oto : kDefaultOto;

    // [デバッグ] どの段階で例外が発生しているか特定するため、
    // VOSE_Synthesis より手前の各段階を個別に try/catch で囲む。
    decltype(get_or_analyze(pp.ev, fft_size, spec_bins)) cache_cur;
    try {
        cache_cur = get_or_analyze(pp.ev, fft_size, spec_bins);
    } catch (const std::exception& e) {
        char buf[256];
        snprintf(buf, sizeof(buf),
                 "get_or_analyze(cur) failed: fft_size=%d spec_bins=%d "
                 "src_ms=%.2f pitch_length=%d : %s",
                 fft_size, spec_bins, src_ms, n.pitch_length, e.what());
        throw std::runtime_error(buf);
    }

    // フォルマント追従用: 音源の基準F0を求める。
    // ★修正: 以前は解析(CheapTrick/Harvest)の有声フレーム単純平均のみを
    // 使っており、子音部や語尾の不安定なピッチも均等に混ざるため基準自体が
    // ブレやすかった。ファイル名に "あー_D4" のようなピッチタグが付いている
    // 場合はそちらの方がはるかに信頼できるので優先し、見つからない場合のみ
    // 従来の解析平均にフォールバックする。
    double base_f0 = parse_pitch_tag_hz(pp.ev->path);
    if (!std::isfinite(base_f0) || base_f0 < 50.0)
        base_f0 = cache_cur->median_measured_f0;
    if (!std::isfinite(base_f0) || base_f0 < 50.0)
        base_f0 = 220.0;

    try {
        tl_scratch.ensure_f0(output_frames);
        tl_scratch.ensure_spec(output_frames, spec_bins);
    } catch (const std::exception& e) {
        char buf[256];
        snprintf(buf, sizeof(buf),
                 "ensure_f0/ensure_spec failed: output_frames=%d spec_bins=%d "
                 "note_samples=%lld note_ms=%.2f : %s",
                 output_frames, spec_bins, static_cast<long long>(note_samples),
                 note_ms, e.what());
        throw std::runtime_error(buf);
    }

    // apply_post_eq の高域シェルフ減衰量を決めるための、ノート全体の
    // 代表的なフォルマント補正量(f0_ratio平均)を集計する
    double f0_ratio_sum = 0.0;
    // 無声子音の摩擦部フレーム（AP時間平滑化の対象外にする）
    std::vector<char> ap_skip_smooth(static_cast<size_t>(output_frames), 0);

    // ----------------------------------------------------------------
    // ステップ1: cur スペクトルを DSP 込みで書き込む
    // (blend_transition_spectra より先に実行する必要がある)
    // ----------------------------------------------------------------
    try {
    for (int j = 0; j < output_frames; ++j) {
        const double t_out_ms = j * kFramePeriod;
        const double t_src_ms = map_time_with_preutterance(
            t_out_ms, current_oto, src_ms, note_ms, pp.preutterance_ms,
            pp.orig_preutterance_ms);
        const int src_frame   = clamp(
            static_cast<int>(t_src_ms / kFramePeriod), 0, cache_cur->length - 1);

        double* sr = tl_scratch.spec_ptrs[j];
        double* ar = tl_scratch.ap_ptrs[j];
        std::copy_n(&cache_cur->flat_spec[static_cast<size_t>(src_frame) * spec_bins],
                    spec_bins, sr);
        std::copy_n(&cache_cur->flat_ap[static_cast<size_t>(src_frame) * spec_bins],
                    spec_bins, ar);

        // ---- 1. ベースF0を計算 ----
        const int curve_idx = std::max(0, j - lead_frames);
        const int curve_frames = std::max(1, output_frames - lead_frames);
        double base_f0_val = n.pitch_curve
            ? resample_curve(n.pitch_curve, n.pitch_length,
                             std::min(curve_idx, curve_frames - 1), curve_frames)
            : 440.0;

        // ---- 2. UST Modulation: 原音解析F0の揺れを指定割合だけ残す ----
        const double modulation = clamp(n.modulation, 0.0, 100.0) / 100.0;
        if (modulation > 0.0 && src_frame >= 0 && src_frame < cache_cur->length) {
            // UST modulation follows only a real voiced observation. The
            // interpolated analysis contour is intentionally not used here:
            // doing so would invent pitch movement inside unvoiced consonants.
            const double source_f0 = cache_cur->measured_f0[src_frame];
            if (std::isfinite(source_f0) && source_f0 > 50.0 &&
                source_f0 < 800.0 && base_f0 > 50.0) {
                const double source_ratio = source_f0 / base_f0;
                base_f0_val *= std::pow(source_ratio, modulation);
            }
        }

        // ---- 3. ★★★ ポルタメントオフセットを適用（セント → Hz） ★★★ ----
        if (n.portamento_offsets && n.portamento_length > 0) {
            // portamento_length > pitch_length の場合は先頭 (portamento_length - pitch_length) フレームを
            // 負時間域パディング（beat 0 = orig_lead）として扱い、PreUtterance が縮小された場合でも
            // ポルタメントの音楽的拍位置がずれないよう beat 相対位置 (j - lead_frames) で参照する。
            double cents = 0.0;
            if (n.portamento_length > n.pitch_length) {
                const int orig_lead = n.portamento_length - n.pitch_length;
                const int pidx_p = clamp((j - lead_frames) + orig_lead, 0, n.portamento_length - 1);
                cents = n.portamento_offsets[pidx_p];
            } else {
                cents = resample_curve(n.portamento_offsets, n.portamento_length,
                                       std::min(curve_idx, curve_frames - 1), curve_frames);
            }
            base_f0_val *= std::pow(2.0, cents / 1200.0);
        }

        // 歌唱合成では、各ノートは常に指定のピッチ(base_f0_val)で発音する。
        // 原音の無声判定などでF0を0.0に落とすと、WORLDが「100%ホワイトノイズ」を励起し、
        // 歌唱の途中に突然「突発的な吐息音・息漏れバースト」が発生してしまう。
        // 上流(UI/UST/レガシー経路)から 0 / 負値 / NaN / Inf のピッチカーブが
        // 渡された場合も、WORLDへ無効F0を渡さず、音源の基準F0へフォールバックする。
        if (!std::isfinite(base_f0_val) || base_f0_val < 50.0) {
            base_f0_val = base_f0;
        }
        tl_scratch.f0[j] = base_f0_val;

        // ---- 3. その他のパラメータ ----
        const double gender  = n.gender_curve
            ? resample_curve(n.gender_curve, n.pitch_length,
                             std::min(curve_idx, curve_frames - 1), curve_frames) : 0.5;
        const double formant = n.formant_curve
            ? resample_curve(n.formant_curve, n.pitch_length,
                             std::min(curve_idx, curve_frames - 1), curve_frames) : 0.5;
        const double tension = n.tension_curve
            ? resample_curve(n.tension_curve, n.pitch_length,
                             std::min(curve_idx, curve_frames - 1), curve_frames) : 0.5;
        // Keep the preutterance lead-in at the first note expression value.
        double breath  = n.breath_curve
            ? resample_curve(n.breath_curve, n.pitch_length,
                             std::min(curve_idx, curve_frames - 1), curve_frames) : 0.0;
        // ★修正: breath は本来 0.0〜1.0 (0.5=無変化) の規約だが、上流 (UI/UST/レガシー
        // パス) が 0〜100 スケールのままのカーブを渡してくるケースがあり、その場合
        // breath_allowance が桁違いに膨張して下の max_ap クランプが事実上無効化され、
        // 全ノートで高域ノイズ(「吐息みたいなノイズ」)が漏れる原因になっていた。
        // どんな上流の値が来ても安全な範囲に丸める。
        breath = clamp(breath, 0.0, 1.0);
        // 0.5 が中立。上流(Python)の既定値は 0.0 だが、これを「最大抑制」と解釈すると
        // 全ノート・全帯域でAPが最大50%削られ、息成分の床(breath_scale)も 0.25 倍になる。
        // 0.5 未満は抑制幅を縮める（新: 既定 0.0 でも抑制は 12.5% 止まり）。
        // breath > 0.5 の挙動は変えない。
        if (breath < 0.5) {
            breath = 0.5 - (0.5 - breath) * ap_lerp(1.0, 0.25);
        }

        // ---- 4. フォルマント追従とテンション・ブレス ----
        const double f0_ratio = (base_f0 > 0.0) ? base_f0_val / base_f0 : 1.0;
        f0_ratio_sum += f0_ratio;
        apply_gender_shift(sr, spec_bins, gender, formant, tl_scratch.spec_tmp.data(), f0_ratio);
        apply_tension_breath(sr, ar, spec_bins, tension, breath);

        // ---- 5. 非周期性(ar)の最適クランプ（ピッチシフト時の高域ノイズ・ヒスノイズを徹底除去） ----
        // ユーザーが明示的に息パラメータ (breath > 0.5) を上げた場合のみ意図的な息漏れを許容
        // 高音シフト時 (f0_ratio > 1.0) は原音波形が引き伸ばされ非周期成分が目立ちやすくなるため、
        // f0_ratio に応じて動的に非周期性を抑制（最大クランプ値を引き下げ）し、チャタリング・かすれノイズを防ぐ。
        // 高音シフト時の抑制。旧: 下限0.20/傾き0.8（高音ほど極端に周期的＝ブザー化）。
        const double ns_floor = ap_lerp(0.20, 0.50);
        const double ns_slope = ap_lerp(0.80, 0.40);
        const double pitch_noise_suppress = (f0_ratio > 1.0)
            ? std::max(ns_floor, 1.0 / (1.0 + (f0_ratio - 1.0) * ns_slope))
            : (f0_ratio < 0.7 ? 0.70 : 1.0); // 極端な低音化時の濁りも緩和
        const double breath_allowance = (breath > 0.5) ? (breath - 0.5) * 0.2 * pitch_noise_suppress : 0.0;
        const bool has_unvoiced = is_unvoiced_phoneme_name(pp.ev->path) ||
                                  (pp.has_oto && is_unvoiced_phoneme_name(current_oto.wav_path)) ||
                                  (pp.has_oto && is_unvoiced_phoneme_name(current_oto.alias)) ||
                                  (pp.has_oto && is_unvoiced_vc_alias(current_oto.alias));
        const double fixed_ms = std::max(0.0, current_oto.consonant);
        const double unvoiced_attack_ms = has_unvoiced ? std::min(40.0, fixed_ms) : 0.0;
        const double src_offset_ms = t_src_ms - std::max(0.0, current_oto.offset);
        const bool in_consonant_friction = has_unvoiced && (src_offset_ms < unvoiced_attack_ms);
        double friction_blend = 0.0;
        if (in_consonant_friction && unvoiced_attack_ms > 0.0) {
            const double taper_ms = std::min(10.0, unvoiced_attack_ms * 0.5);
            const double fade_start = unvoiced_attack_ms - taper_ms;
            friction_blend = (src_offset_ms <= fade_start || taper_ms <= 0.0)
                ? 1.0
                : clamp((unvoiced_attack_ms - src_offset_ms) / taper_ms, 0.0, 1.0);
        }

        ap_skip_smooth[static_cast<size_t>(j)] = (friction_blend > 0.0) ? 1 : 0;

        const double breath_scale = clamp(breath / 0.5, 0.25, 1.25);
        const double friction_tilt_scale = 1.0 - 0.45 * friction_blend;

        for (int k = 0; k < spec_bins; ++k) {
            const double freq = static_cast<double>(k) * pp.ev->fs / fft_size;

            // Single-stage 6kHz+ natural spectral tilt on WORLD power spectrum (sr[k] is |H|^2).
            // Keeps 1-5.8kHz untouched and 4-8kHz consonant clarity healthy while rolling off
            // 16kHz by ~-17 dB extra (reaching -36..-41 dB total relative to 1-3kHz).
            if (freq > 5800.0) {
                double tilt_db = 0.0;
                if (freq <= 8000.0) {
                    const double u = (freq - 5800.0) / 2200.0;
                    const double s = 0.5 * (1.0 - std::cos(M_PI * u));
                    tilt_db = -2.5 * s;
                } else {
                    const double u = clamp((freq - 8000.0) / 8000.0, 0.0, 1.7);
                    tilt_db = -2.5 - 21.0 * std::pow(u, 1.15);
                }
                sr[k] *= std::pow(10.0, (tilt_db * friction_tilt_scale) / 10.0);
            }

            const double voiced_max_ap = compute_voiced_ap_cap(freq) * pitch_noise_suppress;
            const double voiced_floor_ap = compute_voiced_ap_floor(freq)
                                         * pitch_noise_suppress * breath_scale;

            double max_ap = voiced_max_ap;
            double floor_ap = voiced_floor_ap;
            if (friction_blend > 0.0) {
                // 無声子音アタック (k, s, t, h, p など): 子音の破裂・摩擦に必要な自然な高域非周期性を維持しつつ
                // 子音末尾10msは有声上限へ滑らかに接続してフレーム境界の段差を抑える
                static const double bfreqs[2] = {2000.0, 4000.0};
                static const double bvals[3]  = {0.05, 0.35, 0.70};
                const double fric_max_ap = smooth_band_value(freq, bfreqs, bvals, 2);
                max_ap = (1.0 - friction_blend) * voiced_max_ap + friction_blend * fric_max_ap;
                floor_ap = (1.0 - friction_blend) * voiced_floor_ap;
            }
            max_ap = std::min(1.0, max_ap + breath_allowance);
            floor_ap = std::min(floor_ap, max_ap);
            ar[k] = clamp(ar[k], floor_ap, max_ap);
        }
    }
    } catch (const std::exception& e) {
        char buf[256];
        snprintf(buf, sizeof(buf),
                 "step1 loop failed: output_frames=%d pitch_length=%d "
                 "cache_cur->length=%d spec_bins=%d : %s",
                 output_frames, n.pitch_length, cache_cur->length, spec_bins, e.what());
        throw std::runtime_error(buf);
    }
    // ----------------------------------------------------------------
    // ステップ1.5: AP のフレーム間の跳ねを平滑化（量は保つ）
    // ----------------------------------------------------------------
    smooth_ap_temporal(tl_scratch.ap_ptrs.data(), output_frames, spec_bins,
                       ap_skip_smooth.data(), ap_naturalness());

    // ----------------------------------------------------------------
    // ステップ2: オーバーラップ区間だけ、同時刻の前ノートのスペクトル/F0へ寄せる。
    // 子音の本体(オーバーラップ区間より後)は一切触れないので、
    // かつての blend_transition_spectra で起きた「別音素に聞こえる」問題は避けられる。
    // 失敗しても従来動作(何もしない)にフォールバックする。
    // ----------------------------------------------------------------
    try {
        morph_head_toward_previous(p, output_frames, tl_scratch.f0.data(),
                                   tl_scratch.spec_ptrs.data(), tl_scratch.ap_ptrs.data());
    } catch (const std::exception& e) {
        fprintf(stderr, "[Render] morph_head_toward_previous skipped: %s\n", e.what());
    }

    smooth_f0_gaussian(tl_scratch.f0.data(), output_frames);

    // ビブラートカーブが NoteEvent にあれば使用、なければデフォルト (depth=1.0, rate=6Hz)
    // NoteEvent 側に vibrato_depth_curve / vibrato_rate_curve / vibrato_curve_length
    // フィールドを追加した場合はそのまま渡せる。未定義なら nullptr で問題ない。
    const double* vib_depth = (n.vibrato_depth_curve && n.vibrato_curve_length > 0)
                              ? n.vibrato_depth_curve : nullptr;
    const double* vib_rate  = (n.vibrato_rate_curve  && n.vibrato_curve_length > 0)
                              ? n.vibrato_rate_curve  : nullptr;
    const int     vib_clen  = n.vibrato_curve_length > 0 ? n.vibrato_curve_length : 0;

    apply_vibrato(tl_scratch.f0.data(), output_frames, kFramePeriod,
                  p.global_time_sec, vib_depth, vib_rate, vib_clen,
                  lead_frames);

    // voice_seed: 音源キー(エイリアス文字列)のハッシュ。ノートごとに
    // ジッター/シマーの位相をずらし、複数ノートが完全に同期して
    // 揺れる不自然さを避ける。
    const uint32_t voice_seed = static_cast<uint32_t>(
        std::hash<std::string>{}(pp.ev->path));

    // ★F0ジッターは必ず VOSE_Synthesis の前に適用する（後からf0配列を
    // いじっても、既に合成済みの波形には反映されないため）
    apply_f0_jitter(tl_scratch.f0.data(), output_frames, kFramePeriod,
                     p.global_time_sec, voice_seed);

    if (p.sink) {
        // パラメータ出力モード: ここまでで f0（ビブラート・ジッター適用済み）、
        // スペクトル・非周期性（gender/tension/breath/ap上限適用済み）が確定している。
        NoteParamSink& sk = *p.sink;
        sk.frames = output_frames;
        sk.bins   = spec_bins;
        sk.f0.assign(tl_scratch.f0.begin(), tl_scratch.f0.begin() + output_frames);
        sk.spec.resize(static_cast<size_t>(output_frames) * spec_bins);
        sk.ap  .resize(static_cast<size_t>(output_frames) * spec_bins);
        for (int j = 0; j < output_frames; ++j) {
            std::copy(tl_scratch.spec_ptrs[j], tl_scratch.spec_ptrs[j] + spec_bins,
                      sk.spec.begin() + static_cast<size_t>(j) * spec_bins);
            std::copy(tl_scratch.ap_ptrs[j], tl_scratch.ap_ptrs[j] + spec_bins,
                      sk.ap.begin() + static_cast<size_t>(j) * spec_bins);
        }
        sk.gain = clamp(n.intensity, 0.0, 200.0) / 100.0;
        note_buf.clear();
        return;
    }

    note_buf.assign(static_cast<size_t>(note_samples), 0.0);
    try {
        VOSE_Synthesis(tl_scratch.f0.data(), output_frames,
                       tl_scratch.spec_ptrs.data(), tl_scratch.ap_ptrs.data(),
                       fft_size, kFramePeriod, pp.ev->fs,
                       static_cast<int>(note_samples), note_buf.data());
    } catch (const std::exception& e) {
        char buf[256];
        snprintf(buf, sizeof(buf),
                 "VOSE_Synthesis failed: note_samples=%lld note_ms=%.2f "
                 "output_frames=%d fft_size=%d src_ms=%.2f fixed=%.2f : %s",
                 static_cast<long long>(note_samples), note_ms, output_frames,
                 fft_size, src_ms, current_oto.consonant, e.what());
        throw std::runtime_error(buf);
    }

    // WORLD合成が例外なく完了しても、入力解析やパラメータ異常で
    // 全サンプルが0になる可能性がある。無音を成功扱いにしない。
    double synth_peak = 0.0;
    for (const double sample : note_buf)
        synth_peak = std::max(synth_peak, std::abs(sample));
    if (!(synth_peak > 1.0e-8)) {
        char buf[256];
        snprintf(buf, sizeof(buf),
                 "WORLD synthesis produced silence: wav_path=%s note_samples=%lld "
                 "pitch_length=%d source_peak=%.9g output_peak=%.9g",
                 n.wav_path ? n.wav_path : "(null)",
                 static_cast<long long>(note_samples), n.pitch_length,
                 source_peak, synth_peak);
        throw std::runtime_error(buf);
    }

    // ポストEQ: WORLD出力の金属的倍音・箱鳴り補正、ヌケの向上
    apply_post_eq(note_buf.data(), static_cast<int>(note_samples));

    // シマー(振幅ゆらぎ)は出力波形に対して適用する
    try {
        apply_shimmer(note_buf, pp.ev->fs, p.global_time_sec, voice_seed);

    // UST Intensity: 200 ≒ 0 dB、100 ≒ -6 dB。
    // UST Intensity は 100 が基準値。0 は無音、200 は +6.02 dB とする。
    // 旧実装は Intensity=100 を -6 dB にしており、既定値の音量を不必要に下げていた。
    const double intensity = clamp(n.intensity, 0.0, 200.0);
    const double gain = intensity / 100.0;
    for (double& sample : note_buf)
        sample *= gain;
    } catch (const std::exception& e) {
        char buf[256];
        snprintf(buf, sizeof(buf), "apply_shimmer failed: note_samples=%lld : %s",
                 static_cast<long long>(note_samples), e.what());
        throw std::runtime_error(buf);
    }
}


// ============================================================
// synthesize_legato_run
//
// オーバーラップで繋がるノート列(run)を 1 本の時系列にまとめて WORLD 合成する。
//
//   各ノートのパラメータを synthesize_note_impl の「パラメータ出力モード」で作り、
//   run 共通のフレーム格子に並べる。ノートの先頭 overlap 区間では、
//   前ノートのパラメータとの間で raised-cosine 補間を行う
//     * スペクトル包絡 … 対数領域
//     * F0            … 対数領域（ピッチが段差にならず滑らかにつながる）
//     * 非周期性/gain … 線形
//   overlap より後ろ（子音の本体・母音）は現ノートのパラメータをそのまま使う。
//   こうして作った 1 本の時系列から WORLD を 1 回だけ回すので、
//   ノート境界で声帯パルスの位相が切れず、波形クロスフェードによる
//   音量の凹み・櫛形フィルタ・音色の段差が出ない。
//
//   ノートの先頭位置は 5ms フレーム格子に丸める（最大 ±2.5ms）。
//   ポストEQ・ゲイン(UST Intensity)は run 全体に 1 回だけ掛ける。
// ============================================================
static void synthesize_legato_run(
    int head, const std::vector<NotePrepass>& prepass, NoteEvent* notes,
    const std::vector<double>& note_global_time,
    int fft_size, int spec_bins, std::vector<double>& out_buf)
{
    if (head < 0 || static_cast<size_t>(head) >= prepass.size() ||
        !notes || note_global_time.size() < prepass.size())
        throw std::runtime_error("legato run head or input arrays are outside their valid range");
    const NotePrepass& hp = prepass[static_cast<size_t>(head)];
    if (!hp.ev) throw std::runtime_error("legato run head has no voice");
    const int fs = hp.ev->fs;
    const double frame_samples = static_cast<double>(fs) * kFramePeriod / 1000.0;
    const int64_t run_samples = hp.run_samples;
    if (run_samples <= 0 || run_samples > std::numeric_limits<int>::max())
        throw std::runtime_error("legato run sample count is outside WORLD's supported range");
    if (fs <= 0 || spec_bins <= 0 || !std::isfinite(frame_samples) || frame_samples <= 0.0)
        throw std::runtime_error("legato run has invalid audio format dimensions");

    // The linked list is built from sorted note indices, but validate it before
    // following pointers/indices so a corrupted run cannot read outside prepass
    // or loop forever.
    std::vector<int> members;
    std::vector<uint8_t> visited(prepass.size(), 0);
    int member_index = head;
    while (member_index >= 0) {
        if (static_cast<size_t>(member_index) >= prepass.size() ||
            visited[static_cast<size_t>(member_index)] != 0)
            throw std::runtime_error("legato run contains an invalid or cyclic note index");
        visited[static_cast<size_t>(member_index)] = 1;
        const NotePrepass& member = prepass[static_cast<size_t>(member_index)];
        if (member.state != NoteState::RENDERABLE || !member.ev)
            throw std::runtime_error("legato run member is not renderable or has no voice");
        members.push_back(member_index);
        const int next = member.run_next;
        if (next >= 0 && (next <= member_index || static_cast<size_t>(next) >= prepass.size()))
            throw std::runtime_error("legato run next index is outside the forward note range");
        member_index = next;
    }
    if (members.empty()) throw std::runtime_error("legato run has no members");

    const double requested_run_frames = std::ceil(
        static_cast<double>(run_samples) / frame_samples) + 1.0;
    if (!std::isfinite(requested_run_frames) || requested_run_frames < 1.0 ||
        requested_run_frames > static_cast<double>(std::numeric_limits<int>::max()))
        throw std::runtime_error("legato run frame count is outside the supported range");
    int run_frames = static_cast<int>(requested_run_frames);
    for (int idx : members) {
        const NotePrepass& pp = prepass[idx];
        const int lead = static_cast<int>(std::ceil(
            static_cast<double>(std::max<int64_t>(0, pp.preutterance_samples)) / frame_samples));
        const int frames = std::max(1, notes[idx].pitch_length + lead);
        run_frames = std::max(run_frames, pp.run_frame_offset + frames);
    }

    const size_t bins = static_cast<size_t>(spec_bins);
    if (static_cast<size_t>(run_frames) > std::numeric_limits<size_t>::max() / bins)
        throw std::runtime_error("legato run spectrum allocation would overflow size_t");
    std::vector<double> f0_run(run_frames, 0.0);
    std::vector<double> gain_run(run_frames, 1.0);
    std::vector<double> spec_run(static_cast<size_t>(run_frames) * bins, 0.0);
    std::vector<double> ap_run  (static_cast<size_t>(run_frames) * bins, 0.0);

    constexpr double kFloor = 1e-12;
    int written_upto = 0;
    std::vector<double> dummy;

    for (size_t m = 0; m < members.size(); ++m) {
        const int idx = members[m];
        const NotePrepass& pp = prepass[idx];

        NoteParamSink sink;
        // 先頭だけは、直前の run（長さ上限で分割された場合）の末尾ノートへの
        // スペクトル/F0 モーフを従来どおり有効にする。2番目以降は run 内補間が担当する。
        const int pidx = (m == 0) ? pp.prev_idx : -1;
        SynthNoteParams p{ pp, notes[idx], fft_size, spec_bins, note_global_time[idx],
                           pidx >= 0 ? &prepass[pidx] : nullptr,
                           pidx >= 0 ? &notes[pidx]   : nullptr,
                           &sink };
        synthesize_note_impl(p, dummy);
        if (sink.frames <= 0 || sink.bins != spec_bins ||
            static_cast<size_t>(sink.frames) > std::numeric_limits<size_t>::max() / bins ||
            sink.f0.size() != static_cast<size_t>(sink.frames) ||
            sink.spec.size() != static_cast<size_t>(sink.frames) * bins ||
            sink.ap.size() != static_cast<size_t>(sink.frames) * bins)
            throw std::runtime_error("legato parameter sink has inconsistent frame/buffer dimensions");

        const int off = pp.run_frame_offset;
        if (off < 0 || off > run_frames || sink.frames > run_frames - off)
            throw std::runtime_error("legato note frame range exceeds the shared run buffer");
        // Guard: if off > written_upto (frame rounding gap), bridge the gap from the last
        // written frame so f0_run/spec_run never contain 0.0 holes that trigger WORLD bursts.
        if (m > 0 && written_upto > 0 && off > written_upto) {
            const int src_rf = written_upto - 1;
            const double* last_s = &spec_run[static_cast<size_t>(src_rf) * bins];
            const double* last_a = &ap_run  [static_cast<size_t>(src_rf) * bins];
            for (int rf = written_upto; rf < std::min(off, run_frames); ++rf) {
                std::copy(last_s, last_s + bins, &spec_run[static_cast<size_t>(rf) * bins]);
                std::copy(last_a, last_a + bins, &ap_run  [static_cast<size_t>(rf) * bins]);
                f0_run[rf]   = std::max(50.0, f0_run[src_rf]);
                gain_run[rf] = gain_run[src_rf];
            }
            written_upto = std::min(off, run_frames);
        }

        const int ovl_frames = (m == 0) ? 0 : std::min(sink.frames,
            std::max(2, static_cast<int>(std::ceil(
                std::min(pp.overlap_ms, pp.preutterance_ms) / kFramePeriod))));

        for (int f = 0; f < sink.frames; ++f) {
            const int rf = off + f;
            if (rf < 0 || rf >= run_frames) break;
            const double* cs = &sink.spec[static_cast<size_t>(f) * bins];
            const double* ca = &sink.ap  [static_cast<size_t>(f) * bins];
            double* rs = &spec_run[static_cast<size_t>(rf) * bins];
            double* ra = &ap_run  [static_cast<size_t>(rf) * bins];

            if (f < ovl_frames && rf < written_upto) {
                const double u     = (f + 0.5) / ovl_frames;
                const double w_cur = 0.5 * (1.0 - std::cos(M_PI * u));
                const double w_prv = 1.0 - w_cur;
                double e_cur = 0.0, e_prv = 0.0, e_mix = 0.0;
                for (size_t k = 0; k < bins; ++k) {
                    e_cur += cs[k];
                    e_prv += rs[k];
                    rs[k] = std::exp(w_cur * std::log(std::max(cs[k], kFloor))
                                   + w_prv * std::log(std::max(rs[k], kFloor)));
                    e_mix += rs[k];
                    ra[k] = clamp(w_cur * ca[k] + w_prv * ra[k], 0.0, 1.0);
                }
                if (kLegatoEnergyCompensation && e_mix > 0.0) {
                    const double target = w_cur * e_cur + w_prv * e_prv;
                    const double ratio = target / e_mix;
                    // 母音→無声子音（し/ち/つ）のようにスペクトル帯域が大きく食い違う場合、
                    // 対数補間のエネルギー比(ratio>2.2)を最大4倍まで持ち上げると
                    // 子音頭10msの摩擦音が+6dB跳ねてクリックになるため上限を1.35倍に抑え、
                    // 境界の両端へ向かって1.0へ滑らかにテーパーする。
                    const double raw_comp = clamp(ratio, 1.0, (ratio > 2.2) ? 1.25 : 1.50);
                    const double taper = std::sin(M_PI * w_cur);
                    const double comp = 1.0 + (raw_comp - 1.0) * taper;
                    for (size_t k = 0; k < bins; ++k) rs[k] *= comp;
                }
                const double pf = f0_run[rf];
                const double cf = sink.f0[f];
                f0_run[rf] = (pf > 50.0 && cf > 50.0)
                    ? std::exp(w_cur * std::log(cf) + w_prv * std::log(pf)) : std::max(50.0, cf);
                gain_run[rf] = w_cur * sink.gain + w_prv * gain_run[rf];
            } else {
                std::copy(cs, cs + bins, rs);
                std::copy(ca, ca + bins, ra);
                f0_run[rf]   = std::max(50.0, sink.f0[f]);
                gain_run[rf] = sink.gain;
            }
        }
        written_upto = std::max(written_upto, std::min(run_frames, off + sink.frames));
    }

    // 末尾の未充填フレーム（フレーム格子とサンプル数の端数）は最後のフレームを延長する。
    if (written_upto <= 0) throw std::runtime_error("legato run produced no frames");
    for (int rf = written_upto; rf < run_frames; ++rf) {
        std::copy(&spec_run[static_cast<size_t>(written_upto - 1) * bins],
                  &spec_run[static_cast<size_t>(written_upto) * bins],
                  &spec_run[static_cast<size_t>(rf) * bins]);
        std::copy(&ap_run[static_cast<size_t>(written_upto - 1) * bins],
                  &ap_run[static_cast<size_t>(written_upto) * bins],
                  &ap_run[static_cast<size_t>(rf) * bins]);
        f0_run[rf]   = f0_run[written_upto - 1];
        gain_run[rf] = gain_run[written_upto - 1];
    }

    std::vector<double*> spec_rows(run_frames), ap_rows(run_frames);
    for (int rf = 0; rf < run_frames; ++rf) {
        spec_rows[rf] = &spec_run[static_cast<size_t>(rf) * bins];
        ap_rows[rf]   = &ap_run  [static_cast<size_t>(rf) * bins];
    }

    out_buf.assign(static_cast<size_t>(run_samples), 0.0);
    VOSE_Synthesis(f0_run.data(), run_frames, spec_rows.data(), ap_rows.data(),
                   fft_size, kFramePeriod, fs,
                   static_cast<int>(run_samples), out_buf.data());

    double peak = 0.0;
    for (const double v : out_buf) peak = std::max(peak, std::abs(v));
    if (!(peak > 1.0e-8)) {
        char buf[256];
        snprintf(buf, sizeof(buf),
                 "WORLD synthesis produced silence for legato run: head=%d members=%zu samples=%lld",
                 head, members.size(), static_cast<long long>(run_samples));
        throw std::runtime_error(buf);
    }

    apply_post_eq(out_buf.data(), static_cast<int>(run_samples));

    const uint32_t seed = static_cast<uint32_t>(std::hash<std::string>{}(hp.ev->path));
    apply_shimmer(out_buf, fs, note_global_time[head], seed);

    // UST Intensity: フレーム単位のゲインをサンプル単位に線形補間して掛ける。
    for (int64_t s = 0; s < run_samples; ++s) {
        const double pos = static_cast<double>(s) / frame_samples;
        const int    fi  = std::min(static_cast<int>(pos), run_frames - 1);
        const int    fj  = std::min(fi + 1, run_frames - 1);
        const double fr  = pos - fi;
        out_buf[static_cast<size_t>(s)] *= gain_run[fi] * (1.0 - fr) + gain_run[fj] * fr;
    }
}

// ============================================================
// レンダリング進捗・キャンセル用コールバック
//
// Python(ctypes)側からは CFUNCTYPE(None, c_int) / CFUNCTYPE(c_int) として
// 渡す想定。呼び出し規約はプラットフォームデフォルト（ctypes標準）。
//   ProgressCallback:   進捗率(0-100)を通知する。nullptr可（呼ばれない）。
//   CancelCheckCallback: 非0を返すとレンダリングを中断する。nullptr可。
// ============================================================
using ProgressCallback = VoseProgressCallback;
using CancelCheckCallback = VoseCancelCheckCallback;

// ============================================================
// extern "C" API
// ============================================================

extern "C" {

void init_official_engine() { register_all_embedded_voices(); }

DLLEXPORT void load_embedded_resource(const char* phoneme,
                                      const int16_t* raw_data, int sample_count)
{
    if (!phoneme || !raw_data || sample_count <= 0) return;

    auto ev = std::make_shared<EmbeddedVoice>();
    ev->fs = kFs;
    ev->waveform.resize(sample_count);
    for (int i = 0; i < sample_count; ++i)
        ev->waveform[i] = static_cast<double>(raw_data[i]) * kInv32768;

    // CacheStore / VoiceDbStore は内部で排他制御するため外側のロックは不要。
    // パス文字列キーでキャッシュを無効化（再ロード時も確実にヒット）
    g_analysis_cache.erase(phoneme);
    ev->path = phoneme;
    g_voice_db.put(phoneme, std::move(ev));
}
DLLEXPORT void load_embedded_resource_f32(const char* phoneme,
                                          const float* raw_data, int sample_count)
{
    if (!phoneme || !raw_data || sample_count <= 0) return;

    auto ev = std::make_shared<EmbeddedVoice>();
    ev->fs = kFs;
    ev->waveform.resize(sample_count);
    for (int i = 0; i < sample_count; ++i) {
        // Web Audio APIのFloat32 PCMは通常[-1, 1]だが、壊れた入力で
        // WORLD解析に不正値を渡さないよう範囲だけを保証する。
        const double sample = static_cast<double>(raw_data[i]);
        ev->waveform[i] = std::isfinite(sample) ? clamp(sample, -1.0, 1.0) : 0.0;
    }

    // CacheStore / VoiceDbStore は内部で排他制御するため外側のロックは不要。
    // パス文字列キーでキャッシュを無効化（再ロード時も確実にヒット）
    g_analysis_cache.erase(phoneme);
    ev->path = phoneme;
    g_voice_db.put(phoneme, std::move(ev));
}

// ============================================================
// execute_render  (並列合成版)
//
// 並列化の設計:
//   パス2を「合成フェーズ」と「書き込みフェーズ」に分離する。
//
//   [合成フェーズ・並列]
//     各ノートの note_buf を永続ワーカースレッドで独立して合成する。
//     ノード間の依存関係（current_offset, full_song_buffer）には
//     一切触れないので安全に並列化できる。
//     tl_scratch は thread_local なのでスレッドごとに独立している。
//
//   [書き込みフェーズ・順次]
//     future.get() で合成完了を待ち、apply_crossfade でシングルスレッドで書き込む。
//     full_song_buffer への書き込みはここだけなのでデータ競合なし。
//
// スレッド数:
//   std::thread::hardware_concurrency() を上限とするが、
//   音源の解析（get_or_analyze）は同一キー(同一音源)に限り KeyedLockRegistry で
//   直列化される。異なる音源の解析は並列に進む。通常はキャッシュヒットするので問題なし。
// ============================================================
 

static void execute_render_impl(NoteEvent* notes, int note_count, const char* output_path,
                                 int mode_flag,
                                 ProgressCallback progress_cb,
                                 CancelCheckCallback cancel_cb)
{
    auto report_progress = [&](int pct) {
        if (progress_cb) progress_cb(pct);
    };
    auto is_cancelled = [&]() -> bool {
        return cancel_cb && cancel_cb() != 0;
    };

    if (!notes || note_count <= 0 || !output_path) return;
    if (is_cancelled()) return;

    // ================================================================
    // Pro版（Studio Master）の判定とパラメータ設定
    // ================================================================
    bool is_pro = (mode_flag == 1);
    
    // Pro版は 32bit float (または32bit PCM)、無料版は 16bit CD音質
    int out_bit_depth = is_pro ? 32 : 16;
    
    // ※将来的に96kHz出力を行う場合は、ここの out_fs を切り替えて、
    // 最後の wavwrite 前にリサンプリング処理を挟みます。
    int out_fs = kFs; 

    CheapTrickOption ct_opt;
    InitializeCheapTrickOption(kFs, &ct_opt);
    const int fft_size  = ct_opt.fft_size;
    const int spec_bins = fft_size / 2 + 1;

    // ----------------------------------------------------------------
    // パス1: NotePrepass 構築（変更なし）
    // ----------------------------------------------------------------
    std::vector<NotePrepass> prepass(note_count);
    int     max_harvest_len  = 0;
    int64_t total_samples    = 0;
    int     xfade_count      = 0;
    bool    prev_renderable  = false;
    std::shared_ptr<const EmbeddedVoice> last_ev;
    int     last_idx         = -1;

    for (int i = 0; i < note_count; ++i) {
        const int pitch_len = notes[i].pitch_length;
        if (pitch_len <= 0 || pitch_len > kMaxPitchLength) {
            prepass[i] = NotePrepass(NoteState::INVALID, 0, nullptr);
            prev_renderable = false;
            last_ev = nullptr;
            continue;
        }

        const int64_t base_note_samples = note_samples_safe(pitch_len);
        const bool absolute_timing =
            std::isfinite(notes[i].start_time_ms) && notes[i].start_time_ms >= 0.0;

        if (!notes[i].wav_path) {
            prepass[i] = NotePrepass(NoteState::NO_VOICE, base_note_samples, nullptr);
            prepass[i].absolute_timing = absolute_timing;
            prepass[i].start_time_ms = absolute_timing ? notes[i].start_time_ms : -1.0;
            prev_renderable = false;
            last_ev = nullptr;

            if (absolute_timing) {
                const int64_t end_sample = static_cast<int64_t>(std::llround(
                    notes[i].start_time_ms * kFs / 1000.0)) + base_note_samples;
                total_samples = std::max(total_samples, end_sample);
            } else {
                total_samples += base_note_samples;
            }
            continue;
        }

        auto ev = find_voice_ref(notes[i].wav_path);

        // Copy OTO metadata while holding the DB lock. This also supplies the
        // fallback for per-note timing fields when the UST did not override them.
        OtoEntry found_oto{};
        bool has_found_oto = false;
        {
            VoseUniqueLock lock(g_oto_db_mutex);
            has_found_oto = find_oto_for_key_locked(notes[i].wav_path, found_oto);
        }

        if (ev) {
            prepass[i] = NotePrepass(
                NoteState::RENDERABLE,
                base_note_samples,
                ev,
                prev_renderable ? last_ev : nullptr,
                has_found_oto ? &found_oto : nullptr);

            const double oto_pre = has_found_oto ? std::max(0.0, found_oto.preutterance) : 0.0;
            const double oto_ov  = has_found_oto ? std::max(0.0, found_oto.overlap) : 0.0;
            double pre_ms = (notes[i].preutterance_ms >= 0.0)
                ? std::max(0.0, notes[i].preutterance_ms) : oto_pre;
            double ov_ms = (notes[i].overlap_ms >= 0.0)
                ? std::max(0.0, notes[i].overlap_ms) : oto_ov;

            // 先行発声なしのボイスバンクで、直前ノートにぴったり隣接している場合のみ
            // 仮の先行発声を与える（UST 等で正の値が明示されている場合は尊重する）。
            bool pseudo_pre = false;
            if (kLegatoPseudoPreutterMs > 0.0 && absolute_timing && prev_renderable &&
                last_idx >= 0 && pre_ms < kLegatoPseudoPreutterThresholdMs &&
                !(notes[i].preutterance_ms > 0.0)) {
                const NotePrepass& pv = prepass[last_idx];
                const double prev_end_ms = pv.start_time_ms + 1000.0 *
                    static_cast<double>(pv.base_note_samples) / kFs;
                if (std::abs(prev_end_ms - notes[i].start_time_ms) <= kAdjacentToleranceMs) {
                    const double base_ms = 1000.0 * static_cast<double>(base_note_samples) / kFs;
                    pre_ms = std::min(kLegatoPseudoPreutterMs, 0.4 * base_ms);
                    if (!(notes[i].overlap_ms > 0.0))
                        ov_ms = pre_ms * kLegatoPseudoOverlapRatio;
                    pseudo_pre = true;
                }
            }

            const double orig_pre_ms = pseudo_pre ? 0.0 : pre_ms;

            // 前ノートの公称長に対して先行発声の侵食量 (pre_ms - ov_ms) が大きすぎる場合、
            // 短い前ノートが次の子音に食われないよう pre_ms と ov_ms を同率で縮小する。
            // 休符・隙間(gap_ms)がある場合はその分を余裕として加算する。
            bool capped_pre = false;
            if (absolute_timing && last_idx >= 0 &&
                prepass[last_idx].state == NoteState::RENDERABLE &&
                prepass[last_idx].absolute_timing) {
                const NotePrepass& pv = prepass[last_idx];
                const double prev_len_ms = 1000.0 * static_cast<double>(pv.base_note_samples) / kFs;
                const double prev_end_ms = pv.start_time_ms + prev_len_ms;
                const double gap_ms = std::max(0.0, notes[i].start_time_ms - prev_end_ms);
                const double prev_fraction = (prev_len_ms < kShortPrevNoteThresholdMs)
                    ? kShortPrevNotePreutterFraction
                    : kMaxPrevNotePreutterFraction;
                const double limit = prev_fraction * prev_len_ms + gap_ms;
                const double eff_ov_ms = std::min(ov_ms, pre_ms);
                const double need = pre_ms - eff_ov_ms;
                if (need > limit && need > 0.0) {
                    const double r = limit / need;
                    pre_ms *= r;
                    ov_ms = eff_ov_ms * r;
                    capped_pre = true;
                }
            }

            prepass[i].absolute_timing = absolute_timing;
            prepass[i].start_time_ms = absolute_timing ? notes[i].start_time_ms : -1.0;
            prepass[i].base_note_samples = base_note_samples;
            prepass[i].preutterance_ms = pre_ms;
            prepass[i].orig_preutterance_ms = pseudo_pre ? pre_ms : orig_pre_ms;
            // レガート接続(直前が隣接ノート)で UST が Overlap を明示していない場合のみ、
            // 短すぎるオーバーラップを kMinLegatoOverlapMs まで底上げする。
            // 前ノート長制限で縮小したノートは子音がクロスフェードで潰れないよう底上げしない。
            const bool floor_overlap = prev_renderable && notes[i].overlap_ms < 0.0 && !pseudo_pre && !capped_pre;
            prepass[i].overlap_ms = std::min(
                floor_overlap ? std::max(ov_ms, kMinLegatoOverlapMs) : ov_ms, pre_ms);
            prepass[i].prev_idx = prev_renderable ? last_idx : -1;
            prepass[i].preutterance_samples = static_cast<int64_t>(std::llround(
                pre_ms * kFs / 1000.0));
            prepass[i].note_samples = base_note_samples + prepass[i].preutterance_samples;

            if (prev_renderable) ++xfade_count;
            prev_renderable = true;
            last_ev = ev;
            last_idx = i;

            const int wav_len = static_cast<int>(ev->waveform.size());
            const int harvest_len = GetSamplesForHarvest(ev->fs, wav_len, kFramePeriod);
            if (harvest_len > max_harvest_len) max_harvest_len = harvest_len;

            if (absolute_timing) {
                const int64_t start_sample = static_cast<int64_t>(std::llround(
                    notes[i].start_time_ms * kFs / 1000.0));
                const int64_t end_sample = start_sample + base_note_samples;
                total_samples = std::max(total_samples, end_sample);
            } else {
                total_samples += prepass[i].note_samples;
            }
        } else {
            prepass[i] = NotePrepass(NoteState::NO_VOICE, base_note_samples, nullptr);
            prepass[i].absolute_timing = absolute_timing;
            prepass[i].start_time_ms = absolute_timing ? notes[i].start_time_ms : -1.0;
            prev_renderable = false;
            last_ev = nullptr;

            if (absolute_timing) {
                const int64_t end_sample = static_cast<int64_t>(std::llround(
                    notes[i].start_time_ms * kFs / 1000.0)) + base_note_samples;
                total_samples = std::max(total_samples, end_sample);
            } else {
                total_samples += base_note_samples;
            }
        }
    }


    // ----------------------------------------------------------------
    // レガート連続合成のグループ分け
    //   オーバーラップで実際に重なる隣接ノート列を 1 グループ(run)にする。
    //   単独のノートは従来どおり。
    // ----------------------------------------------------------------
    for (int i = 0; i < note_count; ++i)
        if (prepass[i].state == NoteState::RENDERABLE) prepass[i].run_head = i;

    double active_max_legato_run_ms = kMaxLegatoRunMs;
    if (const char* env_max_leg = std::getenv("VOSE_MAX_LEGATO_RUN_MS")) {
        char* endp = nullptr;
        const double parsed = std::strtod(env_max_leg, &endp);
        if (endp != env_max_leg && std::isfinite(parsed))
            active_max_legato_run_ms = std::max(0.0, parsed);
    }
    const bool debug_boundaries = []() {
        const char* env = std::getenv("VOSE_DEBUG_BOUNDARIES");
        return env && env[0] == '1';
    }();

    const bool continuous_legato_enabled = []() {
        const char* value = std::getenv("VOSE_CONTINUOUS_LEGATO_RUNS");
        return value && value[0] == '1' && value[1] == '\0';
    }();
    if (continuous_legato_enabled && active_max_legato_run_ms > 0.0) {
        const double frame_samples = kFs * kFramePeriod / 1000.0;
        auto nominal_of = [&](int i) {
            return static_cast<int64_t>(std::llround(prepass[i].start_time_ms * kFs / 1000.0));
        };
        auto musical_end_of = [&](int i) {
            return nominal_of(i) + std::max<int64_t>(
                0, prepass[i].note_samples - prepass[i].preutterance_samples);
        };

        int head = -1, last = -1;
        for (int i = 0; i < note_count; ++i) {
            NotePrepass& pi = prepass[i];
            if (pi.state != NoteState::RENDERABLE || !pi.absolute_timing) {
                head = last = -1;
                continue;
            }
            bool join = false;
            if (head >= 0 && pi.prev_idx == last && prepass[last].absolute_timing) {
                const int64_t render_i = nominal_of(i) - pi.preutterance_samples;
                const int64_t R0 = nominal_of(head) - prepass[head].preutterance_samples;
                const double  ovl_ms = std::min(pi.overlap_ms, pi.preutterance_ms);
                join = render_i >= 0
                    && render_i < musical_end_of(last)
                    && nominal_of(i) > nominal_of(last)
                    && ovl_ms >= 2.0 * kFramePeriod
                    && static_cast<double>(musical_end_of(i) - R0) * 1000.0 / kFs
                           <= active_max_legato_run_ms;
            }
            if (join) {
                prepass[last].run_next = i;
                pi.run_head   = head;
                pi.run_member = true;
                last = i;
            } else {
                head = last = i;
            }
        }

        int runs = 0, merged = 0;
        for (int i = 0; i < note_count; ++i) {
            NotePrepass& hp = prepass[i];
            if (hp.state != NoteState::RENDERABLE || hp.run_member || hp.run_next < 0)
                continue;
            const int64_t R0 = nominal_of(i) - hp.preutterance_samples;
            int tail = i;
            int prev_off = 0;
            for (int j = hp.run_next; j >= 0; j = prepass[j].run_next) {
                const int64_t render_j = nominal_of(j) - prepass[j].preutterance_samples;
                prepass[j].run_frame_offset = std::max(prev_off + 1,
                    static_cast<int>(std::llround(
                        static_cast<double>(render_j - R0) / frame_samples)));
                prev_off = prepass[j].run_frame_offset;
                tail = j;
                ++merged;
            }
            hp.run_last    = tail;
            hp.run_samples = musical_end_of(tail) - R0;
            ++runs;
        }
        if (runs > 0)
            fprintf(stderr, "[Render] legato runs: %d (%d notes merged into runs)\n",
                    runs, merged + runs);
        g_last_render_legato_run_count = runs;
    } else {
        g_last_render_legato_run_count = 0;
        if (active_max_legato_run_ms > 0.0)
            fprintf(stderr, "[Render] Continuous legato runs disabled; using per-note WORLD synthesis.\n");
    }

    if (total_samples <= 0) return;

    report_progress(2);
    if (is_cancelled()) return;

    (void)max_harvest_len;
    std::vector<double> full_song_buffer(total_samples, 0.0);

    // ----------------------------------------------------------------
    // パス2-A: 各ノートの note_buf を並列合成
    //
    // [修正] 以前の実装はバッチ単位（max_threads件ずつ）で std::thread を
    //   毎回新規生成しては join していた。tl_scratch は thread_local だが、
    //   スレッド自体がバッチごとに使い捨てられるため、各ノートは常に
    //   「reserved_f0=0 / reserved_bins=0」の状態から scratch を確保し直す
    //   ことになり、SynthesisScratchPad::ensure_spec() が意図していた
    //   「一度確保したら使い回す」という最適化がほぼ機能していなかった。
    //
    //   ここでは hardware_concurrency 個のワーカースレッドを合成フェーズの
    //   開始時に1回だけ生成し、全ノートの処理が終わるまで生存させる
    //   「永続ワーカープール」方式に変更する。各ワーカーは共有カウンタ
    //   (next_task) から次に処理すべきノート番号を取り出して処理する。
    //   これにより同一スレッドが複数ノートを連続して処理するようになり、
    //   tl_scratch のバッファ再利用が実際に効くようになる。
    //
    //   full_song_bufferへは誰も書き込まず、note_bufs[idx] への書き込みは
    //   ノートごとに一意なので、これまで通りデータ競合はない。
    // ----------------------------------------------------------------
    const unsigned int hardware_threads = std::max(
        1u, std::thread::hardware_concurrency());

    // WORLD analysis/synthesis uses sizeable per-thread scratch buffers and
    // the native renderer has had intermittent memory-corruption reports under
    // parallel desktop workloads. Prefer deterministic single-worker rendering
    // by default; power users can opt in to 2..4 workers explicitly.
    int configured_worker_limit = 1;
    if (const char* configured = std::getenv("VOSE_RENDER_WORKERS")) {
        char* end = nullptr;
        errno = 0;
        const long parsed = std::strtol(configured, &end, 10);
        if (errno == 0 && end != configured && *end == '\0') {
            configured_worker_limit = static_cast<int>(
                std::max(1L, std::min(4L, parsed))
            );
        }
    }
    const int max_threads = std::max(
        1,
        std::min(static_cast<int>(hardware_threads), configured_worker_limit)
    );

    std::vector<std::vector<double>> note_bufs(note_count);

    // RENDERABLE なノートのインデックスだけ集める
    std::vector<int> renderable_indices;
    renderable_indices.reserve(note_count);
    for (int i = 0; i < note_count; ++i)
        if (prepass[i].state == NoteState::RENDERABLE && !prepass[i].run_member)
            renderable_indices.push_back(i);

    // ノートごとのグローバル時間オフセット（ビブラート位相連続化用）
    std::vector<double> note_global_time(note_count, 0.0);
    {
        double acc_sec = 0.0;
        for (int i = 0; i < note_count; ++i) {
            if (prepass[i].absolute_timing) {
                note_global_time[i] = std::max(0.0, prepass[i].start_time_ms / 1000.0);
            } else {
                note_global_time[i] = acc_sec;
                if (prepass[i].note_samples > 0)
                    acc_sec += static_cast<double>(prepass[i].note_samples) / kFs;
            }
        }
    }

    // 進捗・キャンセルについて:
    //   合成フェーズが全体の処理時間の大半を占めるため、
    //   完了済みノート数をポーリングして進捗を通知し、キャンセル要求も
    //   ここでチェックする。コールバックは常にこのメインスレッド側からのみ
    //   呼び出す（ワーカースレッドからは直接呼ばない）ことで、
    //   Python(ctypes) 側に渡されたコールバックがスレッドセーフでなくても
    //   安全に扱えるようにする。
    //   進捗レンジは 2%〜80% を合成フェーズに割り当てる
    //   （0-2%: 準備, 80-95%: 書き込み/後処理, 95-100%: wavwrite）。
    const int total_renderable = static_cast<int>(renderable_indices.size());
    bool cancelled_during_synth = false;

    bool failed_during_synth = false;

    g_last_render_worker_count = 0;
    if (total_renderable > 0) {
        std::atomic<int>  next_task{0};
        std::atomic<int>  completed{0};
        std::atomic<bool> cancel_flag{false};

        // [修正] 以前は synthesize_note_impl() が投げうる例外
        // （std::bad_alloc、WORLDライブラリ内部の例外等）をワーカー
        // スレッド内で一切捕捉していなかった。スレッド関数から例外が
        // 漏れると std::terminate() が呼ばれ、プロセス全体が即座に
        // 落ちてしまう。ここで try/catch し、失敗を worker_failed で
        // 記録した上で他のワーカーにも早期終了させ、メインスレッド側で
        // 安全にレンダリングを打ち切れるようにする。
        std::atomic<bool> worker_failed{false};
        // Fixed-size storage must not allocate while handling std::bad_alloc.
        std::array<char, 512> first_worker_error{};
        std::mutex            worker_error_mutex;
        std::atomic<int>      failed_note_count{0};

        auto worker_fn = [&]() {
            for (;;) {
                if (cancel_flag.load(std::memory_order_relaxed)) return;
                if (worker_failed.load(std::memory_order_relaxed)) return;

                const int bi = next_task.fetch_add(1, std::memory_order_relaxed);
                if (bi >= total_renderable) return;

                const int idx = renderable_indices[bi];
                try {
                    if (prepass[idx].run_next >= 0) {
                        synthesize_legato_run(idx, prepass, notes, note_global_time,
                                              fft_size, spec_bins, note_bufs[idx]);
                    } else {
                        const int pidx = prepass[idx].prev_idx;
                        SynthNoteParams p{ prepass[idx], notes[idx], fft_size, spec_bins,
                                           note_global_time[idx],
                                           pidx >= 0 ? &prepass[pidx] : nullptr,
                                           pidx >= 0 ? &notes[pidx]   : nullptr };
                        synthesize_note_impl(p, note_bufs[idx]);
                    }
                } catch (const std::exception& e) {
                    char buf[512];
                    snprintf(buf, sizeof(buf),
                             "note idx=%d wav_path=%s pitch_length=%d : %s",
                             idx,
                             notes[idx].wav_path ? notes[idx].wav_path : "(null)",
                             notes[idx].pitch_length,
                             e.what());
                    {
                        std::lock_guard<std::mutex> lock(worker_error_mutex);
                        if (first_worker_error[0] == '\0')
                            std::snprintf(first_worker_error.data(),
                                          first_worker_error.size(), "%s", buf);
                    }
                    fprintf(stderr, "[Render] %s\n", buf);
                    failed_note_count.fetch_add(1, std::memory_order_relaxed);
                    worker_failed.store(true, std::memory_order_relaxed);
                    cancel_flag.store(true, std::memory_order_relaxed);
                    return;
                } catch (...) {
                    const char* wav = notes[idx].wav_path ? notes[idx].wav_path : "(null)";
                    char buf[512];
                    snprintf(buf, sizeof(buf),
                             "note idx=%d wav_path=%s pitch_length=%d : unknown exception",
                             idx, wav, notes[idx].pitch_length);
                    {
                        std::lock_guard<std::mutex> lock(worker_error_mutex);
                        if (first_worker_error[0] == '\0')
                            std::snprintf(first_worker_error.data(),
                                          first_worker_error.size(), "%s", buf);
                    }
                    fprintf(stderr, "[Render] %s\n", buf);
                    failed_note_count.fetch_add(1, std::memory_order_relaxed);
                    worker_failed.store(true, std::memory_order_relaxed);
                    cancel_flag.store(true, std::memory_order_relaxed);
                    return;
                }

                const int done = completed.fetch_add(1, std::memory_order_relaxed) + 1;
#if defined(__EMSCRIPTEN__) && !defined(__EMSCRIPTEN_PTHREADS__)
                if (is_cancelled()) {
                    cancel_flag.store(true, std::memory_order_relaxed);
                    cancelled_during_synth = true;
                    return;
                }
                const int pct = 2 + static_cast<int>(
                    (static_cast<double>(done) / total_renderable) * 78.0);
                report_progress(std::min(pct, 80));
                if (done == 1 || done % 5 == 0 || done == total_renderable) {
                    fprintf(stdout, "[Render] Note %d/%d completed (progress=%d%%)\n", done, total_renderable, pct);
                }
#endif
            }
        };

        const int worker_count = std::min(max_threads, total_renderable);
        g_last_render_worker_count = worker_count;
        fprintf(stderr,
                "[Render] Worker pool: %d (hardware=%u configured_limit=%d)\n",
                worker_count, hardware_threads, configured_worker_limit);

#if defined(__EMSCRIPTEN__) && !defined(__EMSCRIPTEN_PTHREADS__)
        worker_fn();
        if (is_cancelled()) {
            cancel_flag.store(true, std::memory_order_relaxed);
            cancelled_during_synth = true;
        }
#else
        std::vector<std::thread> workers;
        workers.reserve(worker_count);
        try {
            for (int i = 0; i < worker_count; ++i)
                workers.emplace_back(worker_fn);
        } catch (...) {
            // A partially-created vector of joinable std::thread objects would
            // terminate the process during stack unwinding. Stop and join every
            // worker before allowing the C ABI guard to report the failure.
            cancel_flag.store(true, std::memory_order_relaxed);
            for (auto& worker : workers) {
                if (worker.joinable())
                    worker.join();
            }
            throw;
        }

        // メインスレッドは進捗通知とキャンセル監視に専念する。
        // worker_failed も終了条件に含めないと、例外発生時に completed が
        // total_renderable に到達しないままこのループが回り続けてしまう。
        while (completed.load(std::memory_order_relaxed) < total_renderable) {
            if (worker_failed.load(std::memory_order_relaxed)) {
                cancelled_during_synth = true; // 以降のパス2-Bをスキップさせる
                break;
            }
            if (is_cancelled()) {
                cancel_flag.store(true, std::memory_order_relaxed);
                cancelled_during_synth = true;
                break;
            }
            const int done = completed.load(std::memory_order_relaxed);
            const int pct  = 2 + static_cast<int>(
                (static_cast<double>(done) / total_renderable) * 78.0);
            report_progress(std::min(pct, 80));
            std::this_thread::sleep_for(std::chrono::milliseconds(30));
        }

        for (auto& t : workers) t.join();
#endif

        if (worker_failed.load(std::memory_order_relaxed)) {
            failed_during_synth = true;
            fprintf(stderr,
                    "[Render] Worker thread failed (%d note error(s) recorded): %s\n",
                    failed_note_count.load(std::memory_order_relaxed),
                    first_worker_error[0] ? first_worker_error.data() : "unknown worker failure");
            record_render_error(first_worker_error[0]
                ? first_worker_error.data()
                : "Native synthesis worker failed; see the VO-SE render log.");
        } else {
            const int nfail = failed_note_count.load(std::memory_order_relaxed);
            if (nfail > 0) {
                fprintf(stderr,
                        "[Render] %d note(s) failed and were skipped as silence "
                        "(see individual [Render] logs above for detail)\n", nfail);
            }
            if (!cancelled_during_synth) {
                report_progress(80);
            }
        }
    }

    if (failed_during_synth) return; // 例外発生時はレンダリングを中断（wavwriteしない）
    if (cancelled_during_synth || is_cancelled()) return;

    // ----------------------------------------------------------------
    // パス2-B: 書き込みフェーズ
    // ----------------------------------------------------------------
    // [境界アクセス対策] 書き込みフェーズは note_bufs[idx][0..note_samples) を
    // 無条件に参照する。合成が(例外やスキップで)バッファを埋めなかった、
    // あるいはサイズが食い違った RENDERABLE ノートがあっても範囲外アクセスに
    // ならないよう、ここで必ず note_samples 長のバッファに正規化する。
    // 不足分は無音(0.0)として扱い、タイムライン計算(note_samples)は変えない。
    for (int i = 0; i < note_count; ++i) {
        if (prepass[i].state != NoteState::RENDERABLE || prepass[i].run_member) continue;
        const size_t want = static_cast<size_t>(std::max<int64_t>(0,
            prepass[i].run_next >= 0 ? prepass[i].run_samples : prepass[i].note_samples));
        if (note_bufs[i].size() != want) {
            fprintf(stderr,
                    "[Render] note idx=%d buffer size mismatch (have=%zu want=%zu); "
                    "padding/truncating with silence\n",
                    i, note_bufs[i].size(), want);
            note_bufs[i].resize(want, 0.0);
        }
    }

    int64_t timeline_offset = 0;
    // Absolute-timeline overlap/release decisions must use actual musical
    // positions, not merely the neighboring array element. A rest, missing
    // voice, or an out-of-order note must not be treated as an overlapping
    // predecessor/successor.
    auto get_prior_overlap_tail_samples = [&](int current_idx,
                                              int64_t render_start,
                                              int64_t nominal_start) -> int64_t {
        int64_t max_tail = 0;
        for (int j = 0; j < note_count; ++j) {
            if (j == current_idx ||
                prepass[j].state != NoteState::RENDERABLE ||
                !prepass[j].absolute_timing) {
                continue;
            }

            const int64_t other_start = static_cast<int64_t>(std::llround(
                prepass[j].start_time_ms * kFs / 1000.0));
            const int64_t other_end = other_start +
                std::max<int64_t>(0, prepass[j].note_samples -
                                     prepass[j].preutterance_samples);

            if (other_start < nominal_start && other_end > render_start) {
                max_tail = std::max<int64_t>(max_tail, other_end - render_start);
            }
        }
        return max_tail;
    };

    auto following_absolute_overlap_samples = [&](int current_idx,
                                                  int64_t musical_end) -> int64_t {
        const int64_t current_start = static_cast<int64_t>(std::llround(
            prepass[current_idx].start_time_ms * kFs / 1000.0));
        int64_t max_overlap = 0;

        for (int j = 0; j < note_count; ++j) {
            if (j == current_idx ||
                prepass[j].state != NoteState::RENDERABLE ||
                !prepass[j].absolute_timing) {
                continue;
            }

            const int64_t other_start = static_cast<int64_t>(std::llround(
                prepass[j].start_time_ms * kFs / 1000.0));
            if (other_start < current_start)
                continue;

            const int64_t other_render_start = other_start -
                prepass[j].preutterance_samples;

            if (other_render_start < musical_end)
                max_overlap = std::max<int64_t>(max_overlap, musical_end - other_render_start);
        }
        return max_overlap;
    };

    auto has_adjacent_prior_audio = [&](int current_idx, int64_t render_start) -> bool {
        const int64_t tol = static_cast<int64_t>(std::llround(kAdjacentToleranceMs * kFs / 1000.0));
        const int64_t current_start = static_cast<int64_t>(std::llround(
            prepass[current_idx].start_time_ms * kFs / 1000.0));
        for (int j = 0; j < note_count; ++j) {
            if (j == current_idx || prepass[j].state != NoteState::RENDERABLE ||
                !prepass[j].absolute_timing) continue;
            const int64_t other_start = static_cast<int64_t>(std::llround(
                prepass[j].start_time_ms * kFs / 1000.0));
            if (other_start >= current_start) continue;
            const int64_t other_end = other_start +
                std::max<int64_t>(0, prepass[j].note_samples - prepass[j].preutterance_samples);
            if (other_end <= render_start && other_end >= render_start - tol) return true;
        }
        return false;
    };

    auto has_following_adjacent = [&](int current_idx, int64_t musical_end) -> bool {
        const int64_t tol = static_cast<int64_t>(std::llround(kAdjacentToleranceMs * kFs / 1000.0));
        const int64_t current_start = static_cast<int64_t>(std::llround(
            prepass[current_idx].start_time_ms * kFs / 1000.0));
        for (int j = 0; j < note_count; ++j) {
            if (j == current_idx || prepass[j].state != NoteState::RENDERABLE ||
                !prepass[j].absolute_timing) continue;
            const int64_t other_start = static_cast<int64_t>(std::llround(
                prepass[j].start_time_ms * kFs / 1000.0));
            if (other_start < current_start) continue;
            const int64_t other_render_start = other_start - prepass[j].preutterance_samples;
            if (other_render_start >= musical_end && other_render_start <= musical_end + tol)
                return true;
        }
        return false;
    };

    // クロスフェード重み。kXfadePowerBlend で線形和(raised-cosine)と等パワーを混ぜる。
    auto xfade_weights = [](double t, double& w_in, double& w_out) {
        const double g  = 0.5 * (1.0 - std::cos(M_PI * t));
        const double ei = std::sin(0.5 * M_PI * t);
        const double eo = std::cos(0.5 * M_PI * t);
        w_in  = (1.0 - kXfadePowerBlend) * g         + kXfadePowerBlend * ei;
        w_out = (1.0 - kXfadePowerBlend) * (1.0 - g) + kXfadePowerBlend * eo;
    };

    bool last_note_rendered = false;

    for (int idx = 0; idx < note_count; ++idx) {
        const NotePrepass& pp = prepass[idx];
        if (debug_boundaries && pp.state == NoteState::RENDERABLE && pp.absolute_timing) {
            const int64_t ns = static_cast<int64_t>(std::llround(pp.start_time_ms * kFs / 1000.0));
            const int64_t rs = std::max<int64_t>(0, ns - pp.preutterance_samples);
            const int64_t pt = (ns - pp.preutterance_samples >= 0)
                ? get_prior_overlap_tail_samples(idx, rs, ns) : 0;
            const int64_t min_xf = static_cast<int64_t>(std::llround(kMinOverlapXfadeMs * kFs / 1000.0));
            const int64_t req_ov = std::min<int64_t>(
                pp.preutterance_samples,
                static_cast<int64_t>(std::llround(pp.overlap_ms * kFs / 1000.0)));
            const int64_t ov_smp = (pt > 0) ? std::max<int64_t>(req_ov, min_xf) : 0;
            fprintf(stderr,
                    "[BoundaryDebug] idx=%d key=%s render_start=%lld (%.4fs) prior_tail=%lld "
                    "overlap_samples=%lld joined=%d run_frame_offset=%d pre_ms=%.2f ov_ms=%.2f\n",
                    idx, pp.ev ? pp.ev->path.c_str() : "(null)",
                    static_cast<long long>(rs), static_cast<double>(rs) / kFs,
                    static_cast<long long>(pt), static_cast<long long>(ov_smp),
                    pp.run_member ? 1 : 0, pp.run_frame_offset,
                    pp.preutterance_ms, pp.overlap_ms);
        }
        // レガート連続合成のメンバーは先頭ノートのバッファに含まれている。
        if (pp.run_member) continue;
        // 先頭ノートは run 全体（先頭の render_start 〜 最後のノートの終端）を 1 ノートとして扱う。
        const int64_t note_samples = pp.run_next >= 0 ? pp.run_samples : pp.note_samples;

        if (pp.state != NoteState::RENDERABLE) {
            if (!pp.absolute_timing) {
                last_note_rendered = false;
                timeline_offset += note_samples;
            }
            continue;
        }

        if (pp.absolute_timing) {
            const int64_t nominal_start = static_cast<int64_t>(std::llround(
                pp.start_time_ms * kFs / 1000.0));
            const int64_t unclamped_start = nominal_start - pp.preutterance_samples;
            const int64_t render_start = std::max<int64_t>(0, unclamped_start);
            const int64_t source_skip = std::max<int64_t>(0, -unclamped_start);
            const int64_t prior_tail = (source_skip == 0)
                ? get_prior_overlap_tail_samples(idx, render_start, nominal_start)
                : 0;
            const bool prior_audio_overlaps = (prior_tail > 0);
            const int64_t available_note_samples =
                std::max<int64_t>(0, note_samples - source_skip);
            const int64_t write_len = std::min<int64_t>(
                available_note_samples,
                total_samples - render_start);

            // Never overwrite active prior audio with 0 crossfade even when overlap_ms == 0
            // (e.g. CV after VC in CVVC, or preutterance>0 / overlap=0 oto entries).
            const int64_t requested_ovl = std::min<int64_t>(
                pp.preutterance_samples,
                static_cast<int64_t>(std::llround(pp.overlap_ms * kFs / 1000.0)));
            const int64_t min_safe_xfade = static_cast<int64_t>(
                std::llround(kMinOverlapXfadeMs * kFs / 1000.0));
            const int64_t overlap_samples = prior_audio_overlaps
                ? std::min<int64_t>(write_len / 2, std::max<int64_t>(requested_ovl, min_safe_xfade))
                : 0;

            if (write_len > 0) {
                if (overlap_samples > 0) {
                    const int64_t safe_xfade = std::min(overlap_samples, write_len);
                    const int64_t prior_fade_len = std::min(safe_xfade, prior_tail);
                    for (int64_t s = 0; s < safe_xfade; ++s) {
                        const double t_in = (safe_xfade > 1)
                            ? static_cast<double>(s) / static_cast<double>(safe_xfade)
                            : 1.0;
                        double fade_in, fade_out;
                        xfade_weights(t_in, fade_in, fade_out);
                        if (prior_tail < safe_xfade) {
                            // 前のノートの余韻(prior_tail)が safe_xfade より短い場合、
                            // prior_tail 到達前に前音量を 0 へ落とし切ることで途中切断段差を防ぐ。
                            if (s < prior_fade_len) {
                                const double t_out = (prior_fade_len > 1)
                                    ? static_cast<double>(s) / static_cast<double>(prior_fade_len)
                                    : 1.0;
                                double unused_in;
                                xfade_weights(t_out, unused_in, fade_out);
                            } else {
                                fade_out = 0.0;
                            }
                        }
                        full_song_buffer[render_start + s] =
                            full_song_buffer[render_start + s] * fade_out +
                            note_bufs[idx][static_cast<size_t>(source_skip + s)] * fade_in;
                    }
                    for (int64_t s = safe_xfade; s < write_len; ++s) {
                        full_song_buffer[render_start + s] =
                            note_bufs[idx][static_cast<size_t>(source_skip + s)];
                    }
                } else {
                    // Always apply a smooth onset ramp when not crossfaded against active
                    // prior audio (never set onset=0 on adjacent boundaries or after rests).
                    const bool adjacent_prior = has_adjacent_prior_audio(idx, render_start);
                    const bool head_unvoiced =
                        is_unvoiced_phoneme_name(pp.ev->path) ||
                        (pp.has_oto && (is_unvoiced_phoneme_name(pp.oto.wav_path) ||
                                        is_unvoiced_phoneme_name(pp.oto.alias) ||
                                        is_unvoiced_vc_alias(pp.oto.alias)));
                    const double onset_ms = adjacent_prior
                        ? kOnsetFadeUnvoicedMs
                        : (head_unvoiced ? kOnsetFadeUnvoicedMs : kOnsetFadeVoicedMs);
                    const int64_t onset = std::min<int64_t>(
                        write_len / 2,
                        std::max<int64_t>(1, static_cast<int64_t>(std::llround(onset_ms * kFs / 1000.0))));
                    for (int64_t s = 0; s < write_len; ++s) {
                        double v = note_bufs[idx][static_cast<size_t>(source_skip + s)];
                        if (s < onset) {
                            const double t = (onset > 1) ? static_cast<double>(s) / onset : 1.0;
                            v *= 0.5 * (1.0 - std::cos(M_PI * t));
                        }
                        full_song_buffer[render_start + s] = v;
                    }
                }
            }

            // If the next musical note does not overlap this one (or overlaps less than
            // min_safe_xfade), apply a smooth release fade at musical_end so it never cuts off mid-wave.
            const int64_t musical_end = nominal_start +
                std::max<int64_t>(0, note_samples - pp.preutterance_samples);
            // run の場合は最後のメンバーを基準に「後続ノートとの重なり」を判定する。
            const int tail_idx = pp.run_last >= 0 ? pp.run_last : idx;
            const int64_t following_ovl_samples =
                following_absolute_overlap_samples(tail_idx, musical_end);
            const int64_t min_safe_xfade_rel = static_cast<int64_t>(
                std::llround(kMinOverlapXfadeMs * kFs / 1000.0));
            const bool next_full_overlap = (following_ovl_samples >= min_safe_xfade_rel);
            if (!next_full_overlap) {
                // 後続が隣接または短重なり(12ms未満)の場合は隙間を作らないよう短いフェード(5ms)、
                // 休符前など後続が離れている場合は kReleaseFadeMs の自然なリリースにする。
                const bool next_adjacent = (following_ovl_samples > 0) ||
                    has_following_adjacent(tail_idx, musical_end);
                const int64_t end_sample = std::min<int64_t>(
                    total_samples, nominal_start +
                    note_samples - pp.preutterance_samples);
                const int64_t body = std::max<int64_t>(0, end_sample - render_start);
                const int64_t release_target = next_adjacent
                    ? 220
                    : static_cast<int64_t>(std::llround(kReleaseFadeMs * kFs / 1000.0));
                const int fade_out_samples = static_cast<int>(std::min<int64_t>(
                    release_target, body / (next_adjacent ? 4 : 3)));
                for (int s = 0; s < fade_out_samples; ++s) {
                    const double t = (fade_out_samples > 1)
                        ? static_cast<double>(s) / fade_out_samples : 1.0;
                    const double fade_out = 0.5 * (1.0 + std::cos(M_PI * t));
                    const int64_t di = end_sample - fade_out_samples + s;
                    if (di >= 0 && di < total_samples)
                        full_song_buffer[di] *= fade_out;
                }
            }
            continue;
        }

        // Legacy sequential placement for callers that do not provide
        // start_time_ms. This keeps older ctypes clients backward compatible.
        if (last_note_rendered) {
            const int declick = static_cast<int>(std::min<int64_t>(88, note_samples / 8));
            for (int s = 0; s < declick; ++s) {
                const double t = (declick > 1) ? static_cast<double>(s) / declick : 0.5;
                const double fade_in  = 0.5 * (1.0 - std::cos(M_PI * t));
                const double fade_out = 0.5 * (1.0 + std::cos(M_PI * t));
                const int64_t di = timeline_offset - declick + s;
                if (di >= 0 && di < total_samples && s < note_samples) {
                    full_song_buffer[di] =
                        full_song_buffer[di] * fade_out + note_bufs[idx][s] * fade_in;
                }
            }
            for (int64_t s = declick; s < note_samples; ++s) {
                const int64_t di = timeline_offset - declick + s;
                if (di >= 0 && di < total_samples)
                    full_song_buffer[di] = note_bufs[idx][s];
            }
            timeline_offset += (note_samples - declick);
        } else {
            const int fade_in_samples = static_cast<int>(
                std::min<int64_t>(132, note_samples / 4));
            for (int s = 0; s < fade_in_samples; ++s) {
                const double t = (fade_in_samples > 1)
                    ? static_cast<double>(s) / fade_in_samples : 1.0;
                const double fade_in = 0.5 * (1.0 - std::cos(M_PI * t));
                const int64_t di = timeline_offset + s;
                if (di < total_samples && s < note_samples)
                    full_song_buffer[di] = note_bufs[idx][s] * fade_in;
            }
            for (int64_t s = fade_in_samples; s < note_samples; ++s) {
                const int64_t di = timeline_offset + s;
                if (di < total_samples)
                    full_song_buffer[di] = note_bufs[idx][s];
            }
            timeline_offset += note_samples;
        }

        const bool next_rendered =
            (idx + 1 < note_count && prepass[idx + 1].state == NoteState::RENDERABLE);
        if (!next_rendered) {
            const int fade_out_samples = static_cast<int>(
                std::min<int64_t>(220, note_samples / 4));
            for (int s = 0; s < fade_out_samples; ++s) {
                const double t = (fade_out_samples > 1)
                    ? static_cast<double>(s) / fade_out_samples : 1.0;
                const double fade_out = 0.5 * (1.0 + std::cos(M_PI * t));
                const int64_t di = timeline_offset - fade_out_samples + s;
                if (di >= 0 && di < total_samples)
                    full_song_buffer[di] *= fade_out;
            }
        }

        last_note_rendered = true;
    }
    report_progress(85);
    if (is_cancelled()) return;

    // ----------------------------------------------------------------
    // BigVGAN ボコーダー処理
    //
    // WORLD合成の出力PCM（double[]）をメルスペクトログラムに変換し、
    // BigVGAN ONNX モデルで高品質PCMに再合成する。
    //
    // パイプライン:
    //   full_song_buffer (WORLD出力, double[])
    //     → pcm_float (float[], [-1,1] 正規化)
    //     → mel_filterbank (128bin, win=2048, hop=512, 44100Hz)
    //     → BigVGAN推論 (128フレームchunk, 25msオーバーラップ)
    //     → overlap-add → wavwrite
    //
    // ※ models/bigvgan/bigvgan_generator.onnx / bigvgan/config.json の
    //   実仕様に合わせたパラメータ（旧: 80bin/1024fft/256hopから変更）。
    //   入出力テンソル名も実モデルに合わせて "mel" / "audio"。
    //
    // BigVGANが無効なら従来通り WORLD出力をそのまま wavwrite する。
    // ----------------------------------------------------------------
{
        const double* src   = full_song_buffer.data();
        const int     n_src = static_cast<int>(total_samples);

#ifdef VOSE_PRO
        // [修正] set_bigvgan_model() によるセッション差し替え（reset/再生成）と
        // ここでの読み取り・Run() 呼び出しが無保護で競合していた（UAFの危険）。
        // 共有ロックを取ることで、差し替え中はここに進めないようにする。
        // ロックは Run() を含むブロック全体にかける（差し替えが完了するまで
        // 古いセッションの生存を保証する必要があるため）。
        std::shared_lock<VoseSharedMutex> bigvgan_read_lock(g_bigvgan_mutex);
        if (g_bigvgan_session && n_src > 0) {
            // ----------------------------------------------------------
            // ステップ1: double → float 正規化
            // ----------------------------------------------------------
            std::vector<float> pcm(n_src);
            for (int i = 0; i < n_src; ++i)
                pcm[i] = static_cast<float>(clamp(src[i], -1.0, 1.0));

            // ----------------------------------------------------------
            // ステップ2: メルスペクトログラム変換
            //
            // パラメータ (bigvgan/config.json の実値に一致させる):
            //   sample_rate = 44100
            //   n_fft       = 2048
            //   win_size    = 2048
            //   hop_size    = 512
            //   n_mels      = 128
            //   fmin        = 0 Hz
            //   fmax        = 22050 Hz (Nyquist, config.json では null)
            //
            // 振幅(magnitude)スペクトルを使用（torch.stft → sqrt(re²+im²)相当）。
            // パワースペクトル(re²+im²のみ)ではBigVGAN学習時の分布とズレるため誤り。
            // フレーム境界は reflect-padding（torch.stft(center=True)と同じ挙動）。
            // ----------------------------------------------------------
            constexpr int   kNFft    = 2048;
            constexpr int   kHop     = 512;
            constexpr int   kNMels   = 128;
            constexpr float kFMin    = 0.0f;
            constexpr float kFMax    = 22050.0f;
            constexpr float kSR      = 44100.0f;
            constexpr float kLogFloor = 1e-5f;  // log(mel) のフロア

            const int n_frames = (n_src + kHop - 1) / kHop;

            // Hann窓
            std::vector<float> window(kNFft);
            for (int i = 0; i < kNFft; ++i)
                window[i] = 0.5f * (1.0f - std::cos(2.0f * static_cast<float>(M_PI) * i / kNFft));

            // メルフィルタバンク行列を構築（n_mels × (n_fft/2+1)）
            // 正規化: 各フィルタをその帯域幅で割る slaney 正規化
            // （librosa.filters.mel のデフォルトと同じ。BigVGAN学習側と一致させる）
            const int spec_bins_fft = kNFft / 2 + 1;
            auto hz_to_mel = [](float hz) { return 2595.0f * std::log10(1.0f + hz / 700.0f); };
            auto mel_to_hz = [](float mel) { return 700.0f * (std::pow(10.0f, mel / 2595.0f) - 1.0f); };

            std::vector<std::vector<float>> mel_fb(kNMels, std::vector<float>(spec_bins_fft, 0.0f));
            {
                const float mel_min = hz_to_mel(kFMin);
                const float mel_max = hz_to_mel(kFMax);
                std::vector<float> mel_pts(kNMels + 2);
                for (int m = 0; m < kNMels + 2; ++m)
                    mel_pts[m] = mel_to_hz(mel_min + (mel_max - mel_min) * m / (kNMels + 1));

                for (int m = 0; m < kNMels; ++m) {
                    const float norm = 2.0f / (mel_pts[m+2] - mel_pts[m]); // 面積正規化
                    for (int k = 0; k < spec_bins_fft; ++k) {
                        const float hz = k * kSR / kNFft;
                        if (hz >= mel_pts[m] && hz <= mel_pts[m+1])
                            mel_fb[m][k] = norm * (hz - mel_pts[m]) / (mel_pts[m+1] - mel_pts[m]);
                        else if (hz > mel_pts[m+1] && hz <= mel_pts[m+2])
                            mel_fb[m][k] = norm * (mel_pts[m+2] - hz) / (mel_pts[m+2] - mel_pts[m+1]);
                    }
                }
            }

            // [高速化] FFT で毎フレーム繰り返していた処理を前計算する。
            //   - ビット反転の入れ替え対象テーブル (swap_pairs)
            //   - 回転因子 (twiddle) テーブル: tw[k] = exp(-2πi·k/N), k=0..N/2-1
            //     旧実装は内側ループ(約11,000回/フレーム)で毎回 cos/sin を計算していた。
            //   - メルフィルタの非零区間 [first,last]: 三角フィルタは狭い帯域にしか
            //     値を持たないため、全1025ビンを走査せず非零区間だけ積和する。
            std::vector<std::pair<int,int>> swap_pairs;
            {
                int j = 0;
                for (int i = 1; i < kNFft; ++i) {
                    int bit = kNFft >> 1;
                    for (; j & bit; bit >>= 1) j ^= bit;
                    j ^= bit;
                    if (i < j) swap_pairs.emplace_back(i, j);
                }
            }
            std::vector<float> tw_re(kNFft / 2), tw_im(kNFft / 2);
            for (int k = 0; k < kNFft / 2; ++k) {
                const double a = -2.0 * M_PI * static_cast<double>(k) / kNFft;
                tw_re[k] = static_cast<float>(std::cos(a));
                tw_im[k] = static_cast<float>(std::sin(a));
            }
            std::vector<int> mel_first(kNMels, 0), mel_last(kNMels, -1);
            for (int m = 0; m < kNMels; ++m) {
                for (int k = 0; k < spec_bins_fft; ++k) {
                    if (mel_fb[m][k] != 0.0f) {
                        if (mel_last[m] < 0) mel_first[m] = k;
                        mel_last[m] = k;
                    }
                }
            }

            // メルスペクトログラム [n_frames][n_mels]
            std::vector<std::vector<float>> mel_spec(n_frames, std::vector<float>(kNMels, kLogFloor));
            {
                std::vector<float> frame_buf(kNFft, 0.0f);
                std::vector<float> mag(spec_bins_fft);
                std::vector<float> re(kNFft), im(kNFft);

                // reflect-pad で参照するためのヘルパー（torch.stft(center=True, pad_mode="reflect")と同じ）
                auto reflect_sample = [&](int s) -> float {
                    if (n_src <= 1) return (n_src == 1) ? pcm[0] : 0.0f;
                    while (s < 0 || s >= n_src) {
                        if (s < 0)        s = -s;
                        if (s >= n_src)   s = 2 * (n_src - 1) - s;
                    }
                    return pcm[s];
                };

                for (int t = 0; t < n_frames; ++t) {
                    const int center = t * kHop;
                    for (int i = 0; i < kNFft; ++i) {
                        const int s = center - kNFft/2 + i;
                        frame_buf[i] = reflect_sample(s) * window[i];
                    }

                    // Cooley-Tukey 基数2 DIT FFT（前計算テーブル使用）
                    // ステップ1: ビット反転並べ替え（入力は実数なので im は 0 のまま）
                    std::copy(frame_buf.begin(), frame_buf.end(), re.begin());
                    std::fill(im.begin(), im.end(), 0.0f);
                    for (const auto& pr : swap_pairs)
                        std::swap(re[pr.first], re[pr.second]);
                    // ステップ2: バタフライ演算。
                    // 旧: ang = -π·j/step → 新: テーブル index = j·(N/2/step)（同じ回転因子）
                    for (int step = 1; step < kNFft; step <<= 1) {
                        const int tw_stride = (kNFft / 2) / step;
                        for (int i = 0; i < kNFft; i += step * 2) {
                            for (int j = 0; j < step; ++j) {
                                const float wr = tw_re[j * tw_stride];
                                const float wi = tw_im[j * tw_stride];
                                const int   p0 = i + j, p1 = i + j + step;
                                const float tr = wr * re[p1] - wi * im[p1];
                                const float ti = wr * im[p1] + wi * re[p1];
                                re[p1] = re[p0] - tr;
                                im[p1] = im[p0] - ti;
                                re[p0] += tr;
                                im[p0] += ti;
                            }
                        }
                    }

                    // 振幅（magnitude）スペクトル：sqrt(re²+im²)。パワーではない。
                    for (int k = 0; k < spec_bins_fft; ++k)
                        mag[k] = std::sqrt(re[k]*re[k] + im[k]*im[k] + 1e-9f);

                    for (int m = 0; m < kNMels; ++m) {
                        float val = 0.0f;
                        const float* fb = mel_fb[m].data();
                        for (int k = mel_first[m]; k <= mel_last[m]; ++k)
                            val += fb[k] * mag[k];
                        mel_spec[t][m] = std::log(std::max(val, kLogFloor));
                    }
                }
            }

            // ----------------------------------------------------------
            // ステップ3: BigVGAN推論
            //
            // chunk_frames = 128  → 65536サンプル出力 (hop=512換算)
            // overlap_frames = 25ms @ hop=512 → ceil(25ms*44100/512) = 3フレーム
            // オーバーラップ部は raised-cosine でブレンド
            // ----------------------------------------------------------
            constexpr int kChunkFrames   = 128;
            constexpr int kOverlapFrames = 3;   // 25ms相当（実測で十分な連続性）
            constexpr int kChunkSamples  = kChunkFrames * kHop;  // 65536
            constexpr int kOverlapSamples = kOverlapFrames * kHop;

            std::vector<float> out_pcm(n_frames * kHop, 0.0f);

            Ort::MemoryInfo mem_info =
                Ort::MemoryInfo::CreateCpu(OrtArenaAllocator, OrtMemTypeDefault);

            // 実ONNXモデルの入出力テンソル名（"input_mel"/"output_audio"ではない）
            const char* input_name  = "mel";
            const char* output_name = "audio";

            std::vector<float> chunk_mel(kNMels * kChunkFrames);

            for (int t_start = 0; t_start < n_frames; t_start += kChunkFrames - kOverlapFrames) {
                if (is_cancelled()) return;

                // メルchunkを [1, 128, 128] に充填（足りない部分は末尾フレームで埋める）
                for (int t = 0; t < kChunkFrames; ++t) {
                    const int src_t = std::min(t_start + t, n_frames - 1);
                    for (int m = 0; m < kNMels; ++m)
                        chunk_mel[m * kChunkFrames + t] = mel_spec[src_t][m];
                }

                // ONNX推論
                std::array<int64_t, 3> input_shape  = {1, kNMels, kChunkFrames};
                std::array<int64_t, 3> output_shape = {1, 1, kChunkSamples};

                auto input_tensor = Ort::Value::CreateTensor<float>(
                    mem_info, chunk_mel.data(), chunk_mel.size(),
                    input_shape.data(), input_shape.size());

                auto outputs = g_bigvgan_session->Run(
                    Ort::RunOptions{nullptr},
                    &input_name, &input_tensor, 1,
                    &output_name, 1);

                const float* chunk_out = outputs[0].GetTensorData<float>();

                // オーバーラップアド（raised-cosine ブレンド）
                const int write_sample = t_start * kHop;
                for (int s = 0; s < kChunkSamples; ++s) {
                    const int out_s = write_sample + s;
                    if (out_s >= static_cast<int>(out_pcm.size())) break;

                    if (s < kOverlapSamples && t_start > 0) {
                        // オーバーラップ領域: 前chunkと raised-cosine ブレンド
                        const float fade_in = 0.5f * (1.0f -
                            std::cos(static_cast<float>(M_PI) * s / kOverlapSamples));
                        out_pcm[out_s] = out_pcm[out_s] * (1.0f - fade_in)
                                       + chunk_out[s]   * fade_in;
                    } else {
                        out_pcm[out_s] = chunk_out[s];
                    }
                }

                // 曲末に達したら終了
                if (t_start + kChunkFrames >= n_frames) break;
            }

            // ----------------------------------------------------------
            // ステップ4: BigVGAN出力を double[] に変換して wavwrite
            // ----------------------------------------------------------
            std::vector<double> bigvgan_out(n_src);
            for (int i = 0; i < n_src; ++i)
                bigvgan_out[i] = clamp(static_cast<double>(out_pcm[i]), -1.0, 1.0);

            report_progress(95);
            if (is_cancelled()) return;
            wavwrite(bigvgan_out.data(), n_src, out_fs, out_bit_depth, output_path);

        } else {
            // BigVGAN無効時（Pro版としてビルドされているがモデル未ロード時）: WORLD出力をそのまま書き出す
            report_progress(95);
            if (is_cancelled()) return;
            wavwrite(src, n_src, out_fs, out_bit_depth, output_path);
        }
#else
        // 無印版ビルド時: ONNX関連をすべて無視してWORLD出力をそのまま書き出す
        report_progress(95);
        if (is_cancelled()) return;
        wavwrite(src, n_src, out_fs, out_bit_depth, output_path);
#endif
    }

    report_progress(100);
}

// ============================================================
// execute_render / execute_render_cancelable
//   公開APIの2種類:
//     - execute_render: 従来通りのシグネチャ（後方互換用）。
//     - execute_render_cancelable: 進捗コールバックとキャンセルチェックを
//       追加した新API。GUI側（Python）はこちらを使うことでプログレスバーと
//       キャンセルボタンを実装できる。
// ============================================================

static void execute_render_guarded(
    NoteEvent* notes,
    int note_count,
    const char* output_path,
    int mode_flag,
    ProgressCallback progress_cb,
    CancelCheckCallback cancel_cb) noexcept
{
    g_last_render_error[0] = '\0';
    g_last_render_worker_count = 0;
    g_last_render_legato_run_count = 0;
    try {
        execute_render_impl(
            notes, note_count, output_path, mode_flag, progress_cb, cancel_cb);
    } catch (const std::bad_alloc&) {
        record_render_error(
            "Native render ran out of memory. Reduce VOSE_RENDER_WORKERS or render a shorter section.");
        fprintf(stderr, "[Render] %s\n", g_last_render_error);
    } catch (const std::exception& e) {
        record_render_error(e.what());
        fprintf(stderr, "[Render] Native render exception: %s\n", g_last_render_error);
    } catch (...) {
        record_render_error("Unknown native render exception.");
        fprintf(stderr, "[Render] %s\n", g_last_render_error);
    }
}

DLLEXPORT void execute_render(NoteEvent* notes, int note_count, const char* output_path, int mode_flag)
{
    execute_render_guarded(
        notes, note_count, output_path, mode_flag, nullptr, nullptr);
}

DLLEXPORT void execute_render_cancelable(NoteEvent* notes, int note_count, const char* output_path,
                                          int mode_flag,
                                          ProgressCallback progress_cb,
                                          CancelCheckCallback cancel_cb)
{
    execute_render_guarded(
        notes, note_count, output_path, mode_flag, progress_cb, cancel_cb);
}

DLLEXPORT const char* get_last_render_error(void)
{
    return g_last_render_error;
}

DLLEXPORT int get_last_render_worker_count(void)
{
    return g_last_render_worker_count;
}

DLLEXPORT int get_last_render_legato_run_count(void)
{
    return g_last_render_legato_run_count;
}

// 🚀 【新規追加】PipelineBridgeから転送された構造体配列をC++のベクタにコピーする
DLLEXPORT void set_vocal_timeline(const VoseFrame* frames, int frame_count) {
    VoseUniqueLock lock(g_timeline_mutex);
    g_vocal_timeline.clear();
    
    if (frames != nullptr && frame_count > 0) {
        // O(N)の高速コピー。これでC++側のWORLDやVITS推論器は、
        // いつでも g_vocal_timeline にアクセスして1サンプル単位のウェイトや音素を取得できます。
        g_vocal_timeline.assign(frames, frames + frame_count);
    }
}

// エンジンのバージョン番号を返す
DLLEXPORT float get_engine_version(void)
{
    return 1.0f; // 実際のバージョン番号に置き換えてください
}

DLLEXPORT uint64_t get_note_event_abi(void)
{
    return (static_cast<uint64_t>(sizeof(NoteEvent)) << 48)
        | (static_cast<uint64_t>(offsetof(NoteEvent, start_time_ms)) << 32)
        | (static_cast<uint64_t>(offsetof(NoteEvent, preutterance_ms)) << 16)
        | static_cast<uint64_t>(offsetof(NoteEvent, overlap_ms));
}

DLLEXPORT uint64_t get_oto_entry_abi(void)
{
    return (static_cast<uint64_t>(sizeof(OtoEntry)) << 48)
        | (static_cast<uint64_t>(offsetof(OtoEntry, wav_path)) << 32)
        | (static_cast<uint64_t>(offsetof(OtoEntry, offset)) << 16)
        | static_cast<uint64_t>(offsetof(OtoEntry, overlap));
}

// 音声データベース／解析キャッシュをクリアする
DLLEXPORT void clear_engine_cache(void)
{
    // 各ストアが内部でロックするため、外側の mutex は不要。
    g_voice_db.clear();
    g_analysis_cache.clear();
}

} // extern "C"

// ============================================================
// BigVGAN セッション管理
// ============================================================
#ifdef VOSE_PRO
namespace {
    static Ort::Env            g_ort_env{ORT_LOGGING_LEVEL_WARNING, "vose_bigvgan"};
    static Ort::SessionOptions g_ort_opts;
}
#endif

#if defined(_WIN32) || defined(_WIN64)
// UTF-8(char*)をWindows API(Ort::Sessionのwchar_tコンストラクタ等)が要求する
// UTF-16(wstring)へ正しく変換する。
//
// [修正前のバグ] 旧実装は
//     std::wstring wpath(onnx_path, onnx_path + strlen(onnx_path));
// のように char を1バイトずつ wchar_t へ広げているだけだった。これは
// UTF-8→UTF-16変換ではなくLatin-1相当の単純拡張でしかないため、
// 日本語を含むパス(例: C:\Users\田中\models\bigvgan.onnx)を渡すと
// 文字化けし、ファイルが見つからずモデルロードに失敗していた。
//
// MB_ERR_INVALID_CHARS: 不正なUTF-8シーケンスがあった場合、黙って
// 文字を落とす/置換するのではなく変換自体を失敗(戻り値0)させる。
// ファイルパスの変換では「化けたパスで開こうとして原因不明のエラーになる」
// より「変換失敗を早期に検知する」方が診断しやすいため、あえて厳格にしている。
static std::wstring utf8_to_wstring(const char* utf8_str) {
    if (!utf8_str || utf8_str[0] == '\0') return std::wstring();

    const int required_len = MultiByteToWideChar(
        CP_UTF8, MB_ERR_INVALID_CHARS, utf8_str, -1, nullptr, 0);
    if (required_len <= 1) {
        // 0: 変換失敗(不正なUTF-8)。1: NUL終端のみ(=元が空文字列、既に上でreturn済のはずだが念のため)。
        return std::wstring();
    }

    // required_lenはNUL終端を含む長さなので、wstring自体の長さは-1する。
    std::wstring wide_str(static_cast<size_t>(required_len) - 1, L'\0');
    MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, utf8_str, -1, &wide_str[0], required_len);
    return wide_str;
}
#endif

// BigVGAN ONNXモデルのパスを設定する（init_official_engine から呼ぶ）
// path が nullptr または空なら BigVGAN を無効化する
extern "C" DLLEXPORT void set_bigvgan_model(const char* onnx_path) {
#ifdef VOSE_PRO
    // 排他ロック: モデル差し替え中は推論側（execute_render_impl）の
    // 共有ロック取得をブロックし、差し替え完了後の一貫した状態のみを読ませる。
    std::unique_lock<VoseSharedMutex> lk(g_bigvgan_mutex);
    if (!onnx_path || onnx_path[0] == '\0') {
        g_bigvgan_session.reset();
        return;
    }
    try {
        g_ort_opts.SetIntraOpNumThreads(
            static_cast<int>(std::max(1u, std::thread::hardware_concurrency())));
        g_ort_opts.SetGraphOptimizationLevel(ORT_ENABLE_ALL);
#ifdef _WIN32
        const std::wstring wpath = utf8_to_wstring(onnx_path);
        if (wpath.empty()) {
            // onnx_pathは上のチェックで非空と分かっているので、ここに来るのは
            // 不正なUTF-8シーケンスによる変換失敗のみ。
            fprintf(stderr, "[BigVGAN] Failed to convert path to UTF-16 (invalid UTF-8?): %s\n", onnx_path);
            g_bigvgan_session.reset();
            return;
        }
        g_bigvgan_session = std::make_unique<Ort::Session>(g_ort_env, wpath.c_str(), g_ort_opts);
#else
        g_bigvgan_session = std::make_unique<Ort::Session>(g_ort_env, onnx_path, g_ort_opts);
#endif
    } catch (const std::exception& e) {
        // モデルロード失敗時はWORLD直接出力にフォールバック。
        // Git LFSポインタ未取得（.onnx.data が実バイナリでない）等が典型的な原因。
        fprintf(stderr, "[BigVGAN] Failed to load model '%s': %s\n", onnx_path, e.what());
        g_bigvgan_session.reset();
    } catch (...) {
        fprintf(stderr, "[BigVGAN] Failed to load model '%s': unknown error\n", onnx_path);
        g_bigvgan_session.reset();
    }
#else
    (void)onnx_path; // 未使用変数警告の抑制
#endif
}
