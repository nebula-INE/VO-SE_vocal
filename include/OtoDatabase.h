// OtoDatabase.h
//
// modules/data/oto_parser.py の C++ 移植。
// パース・alias解決ロジックは Python 版と1:1で対応させている
// (resolveAlias の VCV→CV→単独音→部分一致フォールバックの順序を含む)。
//
// 【重要な制約】 vose_core には「ディスク上のWAVを直接読む」経路が無い。
// find_voice_ref() は g_voice_db（load_embedded_resource でしか埋まらない）
// をキー検索するだけ。したがって:
//
//   1. oto.ini をパースして alias 一覧を得る (このファイルの役割)
//   2. alias が指す実WAVファイルを読み込み、int16 PCM に変換
//   3. load_embedded_resource(alias, pcm, count) でコア側メモリに事前登録
//   4. set_oto_data(entries) で offset/preutterance 等もコアへ転送
//
// をプラグイン起動時（または音源切り替え時）に一括して行う必要がある。
// loadVoiceDirectoryIntoCore() がこの4ステップをまとめて実行する。

#pragma once

#include <juce_audio_formats/juce_audio_formats.h>
#include <juce_core/juce_core.h>
#include "VoseBridge.h"
#include "TextEncoding.h"
#include <map>
#include <cstring>
#include <regex>
#include <string>
#include <algorithm>
#include <cstdlib>
#include <cctype>
#include <limits>

struct OtoEntryCpp
{
    juce::String alias;        // エイリアス名 (例: "a い", "- い", "い")
    juce::String filename;     // 対応 WAV ファイル名
    juce::String voiceDir;     // oto.ini が置かれているフォルダの絶対パス

    double leftBlank    = 0.0; // ms
    double fixedRange   = 0.0; // ms
    double rightBlank   = 0.0; // ms（負値可）
    double preutterance = 0.0; // ms
    double overlap      = 0.0; // ms

    juce::File getWavFile() const
    {
        // oto.ini may use Windows backslashes even when the application runs
        // on macOS/Linux. Normalize the relative WAV path before resolving it.
        auto normalizedFilename = filename.replaceCharacter ('\\', '/').trim();
        const auto directPath = juce::File (normalizedFilename);
        if (juce::File::isAbsolutePath (normalizedFilename))
            return directPath;

        const auto exactPath = juce::File (voiceDir).getChildFile (normalizedFilename);

        if (exactPath.existsAsFile())
            return exactPath;

        // Linux filesystems are case-sensitive, while many UTAU voicebanks
        // were authored on Windows/macOS and can contain case differences
        // between oto.ini and the actual WAV path. Resolve each path
        // component case-insensitively instead of recursively searching by
        // basename, which could select the wrong WAV when duplicate names
        // exist in different subfolders.
        auto current = juce::File (voiceDir);
        auto components = juce::StringArray::fromTokens (normalizedFilename, "/", "");
        for (const auto& component : components)
        {
            if (component.isEmpty() || component == ".")
                continue;

            if (component == "..")
            {
                current = current.getParentDirectory();
                continue;
            }

            juce::File matched;
            for (const auto& child : current.findChildFiles (
                     juce::File::findFilesAndDirectories, false, "*"))
            {
                if (child.getFileName().equalsIgnoreCase (component))
                {
                    matched = child;
                    break;
                }
            }

            if (! matched.exists())
                return exactPath;

            current = matched;
        }

        return current.existsAsFile() ? current : exactPath;
    }
};

class OtoDatabase
{
public:
    // oto.ini を1ファイル読み込んでデータベースに追加。追加件数を返す。
    int loadOtoFile (
        const juce::File& iniFile,
        const juce::File* voiceRoot = nullptr)
    {
        if (! iniFile.existsAsFile())
            return 0;

        const auto voiceDir = iniFile.getParentDirectory().getFullPathName();
        const auto content  = readSafe (iniFile);
        int count = 0;

        for (auto line : juce::StringArray::fromLines (content))
        {
            line = line.trim();
            if (line.isEmpty() || ! line.contains ("="))
                continue;

            OtoEntryCpp entry;
            if (parseLine (line, voiceDir, entry))
            {
                // Multiple oto.ini files can legally contain the same alias
                // (for example multi-pitch subfolders). Do not let traversal
                // order silently replace an already indexed WAV.
                const auto inserted = db.emplace (entry.alias, entry);
                if (! inserted.second)
                {
                    juce::Logger::writeToLog (
                        "OtoDatabase: duplicate alias skipped: " + entry.alias
                        + " (" + entry.getWavFile().getFullPathName() + ")");
                }

                // Preserve the folder-qualified key used by multi-pitch USTs
                // (for example "C4/あ" or "D4\\あ"). The unqualified
                // alias remains first-wins, while each pitch folder stays
                // explicitly addressable.
                if (voiceRoot != nullptr)
                {
                    const auto relativeDir = iniFile.getParentDirectory()
                        .getRelativePathFrom (*voiceRoot)
                        .replaceCharacter ('\\', '/')
                        .trim();

                    if (relativeDir.isNotEmpty() && relativeDir != ".")
                    {
                        const auto scopedAlias = relativeDir + "/" + entry.alias;
                        db.emplace (scopedAlias, entry);
                    }
                }

                ++count;
            }
        }
        return count;
    }

    // フォルダ以下を再帰的に走査し、見つかった oto.ini を全部ロード
    int loadVoiceDir (const juce::File& voiceDir)
    {
        int total = 0;
        if (! voiceDir.isDirectory())
            return 0;

        // A selected nested layer can sit below the actual UTAU root
        // (character.txt/readme.txt). Scan that root so sibling Extra layers
        // and a root-level prefix.map are visible to the native editor too.
        auto scanRoot = voiceDir;
        auto ancestor = voiceDir;
        for (int depth = 0; depth < 6; ++depth)
        {
            if (ancestor.getChildFile ("character.txt").existsAsFile()
                || ancestor.getChildFile ("readme.txt").existsAsFile())
            {
                scanRoot = ancestor;
                break;
            }

            const auto parent = ancestor.getParentDirectory();
            if (parent == ancestor || ! parent.isDirectory())
                break;
            ancestor = parent;
        }

        loadPrefixMap (scanRoot);

        auto otoFiles = scanRoot.findChildFiles (juce::File::findFiles, true, "oto.ini");
        // Make first-wins duplicate handling deterministic across filesystems.
        std::sort (
            otoFiles.begin(),
            otoFiles.end(),
            [] (const juce::File& a, const juce::File& b)
            {
                return a.getFullPathName() < b.getFullPathName();
            });

        for (const auto& f : otoFiles)
            total += loadOtoFile (f, &scanRoot);

        return total;
    }

    const OtoEntryCpp* get (const juce::String& alias) const
    {
        auto it = db.find (alias);
        return it != db.end() ? &it->second : nullptr;
    }

    // VCV ("a い") → CV+無音 ("- い") → 単独音 ("い") → 部分一致 の順で解決。
    // prevVowel が空文字/nullなら VCV 候補はスキップ（Python版と同じ挙動）。
    const OtoEntryCpp* resolveAlias (const juce::String& lyric, const juce::String& prevVowel,
                                      int noteNum = 60, bool isConnected = false) const
    {
        // Python版と同じ候補順で解決する。音源によって
        // "a い" / "a_い" / "aい" のように区切り方が異なるため、
        // VCV候補を複数表記で確認する。
        if (lyric.isEmpty())
            return nullptr;

        // Rest markers must never resolve to an audio alias. Keep this
        // consistent with the Python and Web/WASM resolvers.
        const auto restLyric = lyric.trim().toLowerCase();
        const juce::StringArray restMarkers {
            "r", "r_", "r_0", "[r]", "息", "br", "pau", "sil",
            "吸", "吸気", "息吸い", "休", "休符", "・", "-", "ー", "~", "null"
        };
        if (restMarkers.contains (restLyric))
            return nullptr;

        // UST/音源側に付く VCV/CV プレフィックスとピッチサフィックスを
        // Python版と同じ考え方で正規化してから候補を生成する。
        auto cleanLyric = lyric.trim();

        // Multi-pitch USTs may address a sample as "D4/あ" or "D4\\あ".
        // Resolve that exact qualified key before stripping prefixes.
        const auto scopedLyric = cleanLyric.replaceCharacter ('\\', '/');
        if (scopedLyric.containsChar ('/'))
            if (auto* e = get (scopedLyric))
                return e;

        // An explicitly qualified/suffixed lyric must win over automatic mapping.
        if (auto* e = get (cleanLyric))
            return e;

        // Apply prefix.map to the complete phoneme alias. In VCV,
        // the prefix belongs before the whole alias (e.g. C4/a い), not
        // between the previous vowel and the current lyric.
        const auto mapAlias = [this, noteNum] (const juce::String& candidate) -> const OtoEntryCpp*
        {
            const auto mapped = applyPrefixMap (candidate, noteNum);
            if (mapped == candidate)
                return nullptr;
            return get (mapped);
        };

        // Normalize common pitch suffixes used by UST/voicebanks.
        // Keep this aligned with the Python/Web resolvers:
        //   あ_C4 / あC4 / あ_1 / あ↑
        {
            const auto text = cleanLyric.toStdString();
            std::smatch match;
            const std::regex pitchSuffix (R"((_?[A-Ga-g][#b]?[0-9]|_[0-9]|[↑↓強弱SP])$)");
            if (std::regex_search (text, match, pitchSuffix) && match.position() >= 0)
                cleanLyric = cleanLyric.substring (0, static_cast<int> (match.position())).trim();
        }

        // Normalize initial CV/VCV markers such as "-あ", "- あ", "_あ".
        while (cleanLyric.startsWithChar ('_'))
            cleanLyric = cleanLyric.substring (1).trimStart();
        if (cleanLyric.startsWithChar ('-'))
            cleanLyric = cleanLyric.substring (1).trimStart();

        if (prevVowel.isNotEmpty() && hasVcv())
        {
            if (auto* e = mapAlias (prevVowel + " " + cleanLyric)) return e;
            if (auto* e = mapAlias (prevVowel + "_" + cleanLyric)) return e;
            if (auto* e = mapAlias (prevVowel + cleanLyric)) return e;
            if (auto* e = get (prevVowel + " " + cleanLyric)) return e;
            if (auto* e = get (prevVowel + "_" + cleanLyric)) return e;
            if (auto* e = get (prevVowel + cleanLyric)) return e;
        }

        // Single-note CV banks use '* CV' in connected positions. Prefer
        // that alias and then plain CV before falling back to the phrase-start
        // '- CV' form. VCV banks have already tried their exact vowel context.
        if (isConnected)
        {
            if (auto* e = mapAlias ("* " + cleanLyric)) return e;
            if (auto* e = get ("* " + cleanLyric)) return e;
            if (auto* e = mapAlias ("*" + cleanLyric)) return e;
            if (auto* e = get ("*" + cleanLyric)) return e;
            if (auto* e = mapAlias (cleanLyric)) return e;
            if (auto* e = get (cleanLyric)) return e;
        }

        // 語頭/CV候補も Python版と同じく複数表記を扱う。
        if (auto* e = mapAlias ("- " + cleanLyric)) return e;
        if (auto* e = mapAlias ("_" + cleanLyric)) return e;
        if (auto* e = mapAlias ("-" + cleanLyric)) return e;
        if (auto* e = mapAlias (cleanLyric)) return e;
        if (auto* e = get ("- " + cleanLyric)) return e;
        if (auto* e = get ("_" + cleanLyric)) return e;
        if (auto* e = get ("-" + cleanLyric)) return e;

        if (auto* e = get (lyric))
            return e;
        if (cleanLyric != lyric)
            if (auto* e = get (cleanLyric))
                return e;

        // Without prefix.map, UTAU banks may still expose pitch layers
        // through suffix-tagged aliases (e.g. あ_C4 / あ_F4). Select the
        // closest explicit MIDI tag, but never pick an arbitrary first match.
        if (prefixMap.empty())
        {
            const auto midiFromTag = [] (const juce::String& value) -> int
            {
                const auto text = value.toStdString();
                const std::regex pitchTag (
                    R"((?:^|[_\s/\\.-])([A-Ga-g])([#b]?)(-?\d+)(?=$|[_\s/\\.-]))");
                std::smatch match;
                if (! std::regex_search (text, match, pitchTag))
                    return -1;

                int semitone = -1;
                switch (std::toupper (match[1].str()[0]))
                {
                    case 'C': semitone = 0; break;
                    case 'D': semitone = 2; break;
                    case 'E': semitone = 4; break;
                    case 'F': semitone = 5; break;
                    case 'G': semitone = 7; break;
                    case 'A': semitone = 9; break;
                    case 'B': semitone = 11; break;
                    default: return -1;
                }

                const auto accidental = match[2].str();
                if (accidental == "#") ++semitone;
                else if (accidental == "b") --semitone;

                try
                {
                    const int octave = std::stoi (match[3].str());
                    return (octave + 1) * 12 + semitone;
                }
                catch (...)
                {
                    return -1;
                }
            };

            juce::StringArray pitchBases;
            if (prevVowel.isNotEmpty() && hasVcv())
            {
                pitchBases.add (prevVowel + " " + cleanLyric);
                pitchBases.add (prevVowel + "_" + cleanLyric);
                pitchBases.add (prevVowel + cleanLyric);
            }
            if (isConnected)
            {
                pitchBases.add ("* " + cleanLyric);
                pitchBases.add ("*" + cleanLyric);
                pitchBases.add (cleanLyric);
                pitchBases.add ("- " + cleanLyric);
                pitchBases.add ("_" + cleanLyric);
                pitchBases.add ("-" + cleanLyric);
            }
            else
            {
                pitchBases.add ("- " + cleanLyric);
                pitchBases.add ("_" + cleanLyric);
                pitchBases.add ("-" + cleanLyric);
                pitchBases.add (cleanLyric);
                pitchBases.add ("* " + cleanLyric);
                pitchBases.add ("*" + cleanLyric);
            }

            const OtoEntryCpp* bestEntry = nullptr;
            int bestDistance = (std::numeric_limits<int>::max)();
            bool ambiguousBest = false;
            for (const auto& base : pitchBases)
            {
                const auto underscored = base + "_";
                const auto spaced = base + " ";
                for (const auto& [alias, entry] : db)
                {
                    if (! alias.startsWith (underscored) && ! alias.startsWith (spaced))
                        continue;

                    int taggedMidi = midiFromTag (alias);
                    if (taggedMidi < 0) taggedMidi = midiFromTag (entry.filename);
                    if (taggedMidi < 0) taggedMidi = midiFromTag (entry.voiceDir);
                    if (taggedMidi < 0)
                        continue;

                    const int distance = std::abs (noteNum - taggedMidi);
                    if (distance < bestDistance)
                    {
                        bestDistance = distance;
                        bestEntry = &entry;
                        ambiguousBest = false;
                    }
                    else if (distance == bestDistance && bestEntry != &entry)
                    {
                        ambiguousBest = true;
                    }
                }
                if (bestEntry != nullptr && ! ambiguousBest && bestDistance == 0)
                    break;
            }

            if (bestEntry != nullptr && ! ambiguousBest)
                return bestEntry;
        }

        // Do not guess a VCV context when no previous vowel was supplied.
        // Exact CV/default candidates above are safe; selecting an arbitrary
        // suffix match (for example "a い" instead of "u い") is not.
        return nullptr;
    }

    juce::StringArray allAliases() const
    {
        juce::StringArray result;
        for (const auto& [alias, entry] : db)
            result.add (alias);
        return result;
    }

    bool hasVcv() const
    {
        const juce::StringArray nonVcvSuffixes {
            "r", "br", "pau", "sil", "-", "~", "息", "吸", "吸気", "・"
        };
        for (const auto& [alias, entry] : db)
        {
            auto normalized = alias.replaceCharacter ('\\', '/').trim().toLowerCase();
            const int slash = normalized.lastIndexOfChar ('/');
            if (slash >= 0)
                normalized = normalized.substring (slash + 1).trim();

            for (const auto* vowel : { "a", "i", "u", "e", "o" })
            {
                for (const auto* separator : { " ", "_" })
                {
                    const juce::String prefix = juce::String (vowel) + separator;
                    if (! normalized.startsWith (prefix))
                        continue;

                    const auto target = normalized.substring (prefix.length()).trim();
                    if (target.isNotEmpty() && ! nonVcvSuffixes.contains (target))
                        return true;
                }
            }
        }
        return false;
    }

    void clear() { db.clear(); prefixMap.clear(); }
    int size() const { return (int) db.size(); }

    // --------------------------------------------------------------
    // vose_core への一括転送: WAV先読み込み(load_embedded_resource) +
    // oto情報転送(set_oto_data)。戻り値は正常に登録できたエントリ数。
    // --------------------------------------------------------------
    int pushAllToCore (VoseCoreLibrary& core, bool clearOtoWhenEmpty = true) const
    {
        if (! core.isLoaded() || core.load_embedded_resource == nullptr)
            return 0;

        juce::AudioFormatManager fm;
        fm.registerBasicFormats();

        std::vector<OtoEntry> cEntries;
        cEntries.reserve (db.size());
        int loadedCount = 0;

        for (const auto& [alias, entry] : db)
        {
            // ---- ステップ1: 実WAVをint16 PCMへ変換して事前登録 ----
            std::unique_ptr<juce::AudioFormatReader> reader (
                fm.createReaderFor (entry.getWavFile()));

            if (reader != nullptr && reader->numChannels > 0 && reader->lengthInSamples > 0)
            {
                juce::AudioBuffer<float> floatBuf ((int) reader->numChannels,
                                                    (int) reader->lengthInSamples);
                reader->read (&floatBuf, 0, (int) reader->lengthInSamples, 0, true, true);

                // モノラルにダウンミックス（vose_coreはモノラル前提）
                std::vector<int16_t> pcm ((size_t) reader->lengthInSamples);
                const int numCh = (int) reader->numChannels;
                for (int i = 0; i < (int) reader->lengthInSamples; ++i)
                {
                    float sum = 0.0f;
                    for (int ch = 0; ch < numCh; ++ch)
                        sum += floatBuf.getSample (ch, i);
                    sum /= (float) numCh;
                    pcm[(size_t) i] = (int16_t) juce::jlimit (-32768.0f, 32767.0f, sum * 32768.0f);
                }

                core.load_embedded_resource (alias.toRawUTF8(), pcm.data(), (int) pcm.size());
                ++loadedCount;
            }
            else
            {
                juce::Logger::writeToLog ("OtoDatabase: WAV読み込み失敗 (" + alias + "): "
                                           + entry.getWavFile().getFullPathName());
                continue; // WAVが読めないエントリは oto_data にも入れない
            }

            // ---- ステップ2: OtoEntry (C ABI) へ変換してバッチ転送用に蓄積 ----
            OtoEntry c {};
            c.filename = nullptr; // vose_core側では未使用のためnullptrで安全
            c.cutoff   = entry.rightBlank; // execute_render の map_time が cutoff<0 を「末尾からの距離」として扱う
            copyTruncated (alias,          c.alias,    sizeof (c.alias));
            copyTruncated (entry.getWavFile().getFullPathName(), c.wav_path, sizeof (c.wav_path));
            c.offset       = entry.leftBlank;
            c.consonant    = entry.fixedRange;
            c.blank        = entry.rightBlank;
            c.preutterance = entry.preutterance;
            c.overlap      = entry.overlap;
            cEntries.push_back (c);
        }

        if (core.set_oto_data != nullptr)
        {
            if (! cEntries.empty())
                core.set_oto_data (cEntries.data(), (int) cEntries.size());
            else if (clearOtoWhenEmpty)
                core.set_oto_data (nullptr, 0);
        }

        return loadedCount;
    }

private:
    void loadPrefixMap (const juce::File& voiceDir)
    {
        prefixMap.clear();

        // Voicebanks are often authored on Windows and moved to a
        // case-sensitive filesystem. Find the root-level prefix.map without
        // assuming its filename casing.
        auto children = voiceDir.findChildFiles (
            juce::File::findFiles, false, "*");
        std::sort (
            children.begin(),
            children.end(),
            [] (const juce::File& a, const juce::File& b)
            {
                return a.getFileName() < b.getFileName();
            });

        juce::File mapFile;
        for (const auto& child : children)
        {
            if (child.getFileName().equalsIgnoreCase ("prefix.map"))
            {
                mapFile = child;
                break;
            }
        }
        if (! mapFile.existsAsFile())
            return;

        const auto content = readSafe (mapFile);
        for (auto rawLine : juce::StringArray::fromLines (content))
        {
            const auto line = rawLine.trim();
            if (line.isEmpty() || line.startsWithChar ('#') || line.startsWithChar (';'))
                continue;

            juce::String boundaryText;
            juce::String prefix;
            juce::String suffix;

            // Keep empty tab-separated fields. A classic row such as
            // C1<TAB><TAB>_C4 means an empty prefix and the suffix "_C4".
            const int firstTab = rawLine.indexOf ("\t");
            if (firstTab >= 0)
            {
                boundaryText = rawLine.substring (0, firstTab).trim();
                const int secondTab = rawLine.indexOfChar (firstTab + 1, '\t');
                if (secondTab < 0)
                {
                    // Legacy two-column format: note + suffix.
                    suffix = rawLine.substring (firstTab + 1).trim();
                }
                else
                {
                    prefix = rawLine.substring (firstTab + 1, secondTab).trim();
                    suffix = rawLine.substring (secondTab + 1).trim();
                }
            }
            else
            {
                // Whitespace-delimited fallback for nonstandard files.
                auto columns = juce::StringArray::fromTokens (line, " ", "");
                if (columns.size() < 2)
                    continue;

                boundaryText = columns[0].trim();
                if (columns.size() >= 3)
                {
                    prefix = columns[1].trim();
                    suffix = columns[2].trim();
                }
                else
                {
                    // Match the Python resolver's legacy two-column rule.
                    suffix = columns[1].trim();
                }
            }

            const auto midiForNote = [] (juce::String value) -> int
            {
                value = value.trim().toUpperCase();
                if (value.length() < 2)
                    return -1;
                const auto note = value[0];
                int semitone = -1;
                switch (note)
                {
                    case 'C': semitone = 0; break; case 'D': semitone = 2; break;
                    case 'E': semitone = 4; break; case 'F': semitone = 5; break;
                    case 'G': semitone = 7; break; case 'A': semitone = 9; break;
                    case 'B': semitone = 11; break; default: return -1;
                }
                int pos = 1;
                if (pos < value.length() && (value[pos] == '#' || value[pos] == 'B'))
                {
                    semitone += value[pos] == '#' ? 1 : -1;
                    ++pos;
                }
                const auto octave = value.substring (pos).getIntValue();
                if (octave < -2 || octave > 10)
                    return -1;
                return (octave + 1) * 12 + semitone;
            };

            const int boundary = midiForNote (boundaryText);
            if (boundary < 0)
                continue;

            prefixMap[boundary] = { prefix == "-" ? juce::String() : prefix,
                                    suffix == "-" ? juce::String() : suffix };
        }

        juce::Logger::writeToLog ("OtoDatabase: prefix.map loaded: "
                                  + juce::String ((int) prefixMap.size()) + " rows");
    }

    juce::String applyPrefixMap (juce::String alias, int noteNum) const
    {
        if (prefixMap.empty())
            return alias;

        const int tone = juce::jlimit (0, 127, noteNum);
        auto it = prefixMap.upper_bound (tone);
        if (it == prefixMap.begin())
            return alias;
        --it;

        const auto& mapping = it->second;
        if (mapping.first.isNotEmpty() && ! alias.startsWith (mapping.first))
            alias = mapping.first + alias;
        if (mapping.second.isNotEmpty() && ! alias.endsWith (mapping.second))
            alias += mapping.second;
        return alias;
    }

    static void copyTruncated (const juce::String& src, char* dst, size_t dstSize)
    {
        const auto utf8 = src.toRawUTF8();
        std::memset (dst, 0, dstSize);
        std::strncpy (dst, utf8, dstSize - 1);
    }

    static bool parseLine (const juce::String& line, const juce::String& voiceDir, OtoEntryCpp& outEntry)
    {
        const int eq = line.indexOfChar ('=');
        if (eq < 0)
            return false;

        const auto filenamePart = line.substring (0, eq).trim();
        const auto paramsPart   = line.substring (eq + 1);
        auto parts = juce::StringArray::fromTokens (paramsPart, ",", "");
        for (auto& p : parts) p = p.trim();

        auto fAt = [&] (int idx, double fallback = 0.0) -> double
        {
            if (idx < 0 || idx >= parts.size() || parts[idx].isEmpty())
                return fallback;
            return parts[idx].getDoubleValue();
        };

        const auto alias = (parts.size() > 0 && parts[0].isNotEmpty())
                                ? parts[0]
                                : filenamePart.upToLastOccurrenceOf (".", false, false);

        outEntry.alias        = alias;
        outEntry.filename     = filenamePart;
        outEntry.voiceDir     = voiceDir;
        outEntry.leftBlank    = fAt (1);
        outEntry.fixedRange   = fAt (2);
        outEntry.rightBlank   = fAt (3);
        outEntry.preutterance = fAt (4);
        outEntry.overlap      = fAt (5);
        return true;
    }

    // Shift-JIS(cp932) / UTF-8(BOM) / UTF-8 / latin-1 の順で試す Python版 (_read_safe)
    // と同じ方針。実体は TextEncoding.h の decodeAutoEncoding に委譲する
    // (UTF-8として厳密に妥当か検証 → だめならOS標準APIでCP932変換 → 最終手段でLatin-1素通し)。
    static juce::String readSafe (const juce::File& file)
    {
        juce::MemoryBlock raw;
        if (! file.loadFileAsData (raw))
            return {};

        return vose_text::decodeAutoEncoding (raw.getData(), raw.getSize());
    }

    std::map<juce::String, OtoEntryCpp> db;
    std::map<int, std::pair<juce::String, juce::String>> prefixMap;
};
