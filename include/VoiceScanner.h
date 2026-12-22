// VoiceScanner.h
//
// modules/audio/voice_manager.py の VoiceManager.scan_voices() の移植。
// OS標準のUTAU/OpenUTAU音源フォルダと、実行ファイル脇の voice_banks フォルダを
// 再帰的に検索して oto.ini を持つフォルダを音源として列挙する。
// Python版と同じく、内蔵音源（コアDLLに焼き込み済み）を表す特別なエントリ
// （directory不使用、isEmbedded=true）を末尾に追加する。

#pragma once

#include <juce_core/juce_core.h>
#include "VoiceInfo.h"
#include <vector>

namespace VoiceScanner
{
    inline juce::File getInternalVoiceBanksDir()
    {
        auto exeDir = juce::File::getSpecialLocation (juce::File::currentApplicationFile).getParentDirectory();
        return exeDir.getChildFile ("voice_banks");
    }

    inline std::vector<juce::File> standardSearchRoots()
    {
        std::vector<juce::File> roots;

       #if JUCE_MAC
        roots.push_back (juce::File::getSpecialLocation (juce::File::userHomeDirectory)
                              .getChildFile ("Library/Application Support/OpenUTAU/Content/Voices"));
        roots.push_back (juce::File::getSpecialLocation (juce::File::userHomeDirectory)
                              .getChildFile ("Library/Application Support/Vocaloid/Voices")); // 互換用（Python版踏襲）
       #elif JUCE_WINDOWS
        roots.push_back (juce::File ("C:\\Program Files (x86)\\UTAU\\voice"));
        roots.push_back (juce::File::getSpecialLocation (juce::File::userApplicationDataDirectory)
                              .getChildFile ("OpenUTAU/Content/Voices")); // %APPDATA%相当
       #endif

        roots.push_back (getInternalVoiceBanksDir());
        return roots;
    }

    inline juce::File topLevelVoicebankRoot (const juce::File& root, juce::File voiceDir)
    {
        if (voiceDir == root)
            return {};

        while (voiceDir.exists() && voiceDir.getParentDirectory() != root)
        {
            const auto parent = voiceDir.getParentDirectory();
            if (parent == voiceDir)
                return {};
            voiceDir = parent;
        }
        return voiceDir.getParentDirectory() == root ? voiceDir : juce::File {};
    }

    inline bool containsOtoIni (const juce::File& directory)
    {
        if (! directory.isDirectory())
            return false;
        for (const auto& entry : juce::RangedDirectoryIterator (
                 directory, true, "oto.ini", juce::File::findFiles))
            return entry.getFile().existsAsFile();
        return false;
    }

    inline juce::String stripExtraSuffix (juce::String name)
    {
        const auto lowered = name.toLowerCase();
        const juce::String suffixes[] = { "エクストラ", "extra", "append" };
        for (const auto& suffix : suffixes)
        {
            if (! lowered.endsWith (suffix))
                continue;

            auto base = name.substring (0, name.length() - suffix.length()).trim();
            while (base.endsWithChar (' ') || base.endsWithChar ('.')
                   || base.endsWithChar ('_') || base.endsWithChar ('-'))
                base = base.dropLastCharacters (1);
            return base.isEmpty() ? name : base;
        }
        return name;
    }

    inline bool isExplicitExtraVoicebank (const juce::File& bankRoot)
    {
        const auto manifest = bankRoot.getChildFile (".vose-bank.json");
        if (! manifest.existsAsFile() || manifest.getSize() > 16 * 1024)
            return false;

        const auto parsed = juce::JSON::parse (manifest.loadFileAsString());
        if (auto* object = parsed.getDynamicObject())
        {
            const auto type = object->getProperty ("type").toString();
            return type.equalsIgnoreCase ("extra") || type.equalsIgnoreCase ("supplement");
        }
        return false;
    }

    // Do not classify a suffix-only name as Extra. Match the same exact sibling
    // relationship used by OtoParser, so ordinary banks named "Extra" survive.
    inline bool isExtraCompanionDirectory (const juce::File& searchRoot,
                                           const juce::File& otoDirectory)
    {
        const auto bankRoot = topLevelVoicebankRoot (searchRoot, otoDirectory);
        if (bankRoot == juce::File {})
            return false;
        if (isExplicitExtraVoicebank (bankRoot))
            return true;

        const auto bankName = bankRoot.getFileName();
        const auto baseName = stripExtraSuffix (bankName);
        if (baseName.equalsIgnoreCase (bankName))
            return false;

        juce::Array<juce::File> siblings;
        searchRoot.findChildFiles (siblings, juce::File::findDirectories, false);
        for (const auto& sibling : siblings)
        {
            if (sibling.getFileName().equalsIgnoreCase (baseName)
                && containsOtoIni (sibling))
                return true;
        }
        return false;
    }

    // 標準パス + 内蔵voice_banksフォルダを再帰的に検索し、oto.iniを持つフォルダを
    // すべて列挙する。最後に内蔵音源（Embedded）のエントリを1つ追加する。
    inline std::vector<VoiceInfo> scanInstalledVoices()
    {
        std::vector<VoiceInfo> result;
        juce::StringArray seenNames;

        for (auto& root : standardSearchRoots())
        {
            if (! root.isDirectory())
                continue;

            const bool isExternalAutoRoot = root != getInternalVoiceBanksDir();

            for (const auto& entry : juce::RangedDirectoryIterator (root, true, "oto.ini", juce::File::findFiles))
            {
                auto voiceDir = entry.getFile().getParentDirectory();
                if (isExternalAutoRoot && isExtraCompanionDirectory (root, voiceDir))
                    continue;

                auto name = voiceDir.getFileName();

                const int existingIdx = seenNames.indexOf (name);
                if (existingIdx >= 0)
                {
                    // Python版と同じく、同名が複数見つかった場合は後から見つかった方を優先する
                    result[(size_t) existingIdx].directory = voiceDir;
                }
                else
                {
                    VoiceInfo info;
                    info.name = name;
                    info.directory = voiceDir;
                    info.isEmbedded = false;
                    result.push_back (info);
                    seenNames.add (name);
                }
            }
        }

        VoiceInfo embedded;
        embedded.name = "VO-SE Official (Embedded)";
        embedded.isEmbedded = true;
        result.push_back (embedded);

        return result;
    }
}
