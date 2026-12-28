#GUI/voice_manager.py

import os
import platform
import sys
import logging
import json
import tempfile
from typing import Optional


def get_resource_path(relative_path: str) -> str:
    """
    リソースファイルの絶対パスを取得する。
    PyInstallerの _MEIPASS 属性へのアクセスを getattr で安全に行い、
    Actions の reportAttributeAccessIssue を完全に回避します。
    """
    import sys
    import os

    # 1. getattr を使用して sys._MEIPASS を安全に取得
    # 第2引数に os.path.abspath(".") を指定することで、通常実行時もカバーします
    base_path: str = str(getattr(sys, '_MEIPASS', os.path.abspath(".")))

    # 2. 相対パスと結合してフルパスを生成
    full_path: str = os.path.join(base_path, relative_path)

    # 3. 代表の設計通り、パスを正規化して返却
    return os.path.normpath(full_path)

class VoiceManager:
    # Ownership metadata is kept outside voicebank folders so the installed UTAU
    # payload remains byte-for-byte/structure compatible with the source bank.
    MANAGED_VOICE_REGISTRY = ".vose-managed-voicebanks.json"
    MANAGED_VOICE_REGISTRY_VERSION = 1

    def __init__(self):
        self.system = platform.system()
        # 実行環境(PyInstaller)と開発環境のパス解決を統一
        if getattr(sys, 'frozen', False):
            # 代表、ここが修正の核心です。
            # 外部関数を呼ばず、直接 getattr で sys._MEIPASS を安全に取得します。
            # これにより F821 Undefined name エラーを 100% 回避します。
            self.base_path = str(getattr(sys, '_MEIPASS', os.path.abspath(".")))
        else:
            # modules/audio/ から見たプロジェクトルート (代表の設計通り)
            self.base_path = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        
        # ボイスディレクトリの確定
        self.voices_dir = os.path.join(self.base_path, "assets", "voices")
        self.internal_voice_dir = os.path.join(self.base_path, "voice_banks")
        self.voices = {}  # { "キャラ名": "絶対パス" }
        self.current_voice_name = None

    def _repair_garbled_names(self, cancel_event=None) -> None:
        """アプリの保存先(voice_banks 等)内の、文字化けしたフォルダ名・ファイル名を直す。"""
        from modules.utils.text_encoding import repair_mojibake_tree
        seen = set()
        for root in (self.internal_voice_dir, self.user_voice_dir):
            key = os.path.normpath(root)
            if key in seen:
                continue
            seen.add(key)
            try:
                for old, new in repair_mojibake_tree(
                    root,
                    cancel_event=cancel_event,
                ):
                    self._sync_managed_voice_registry_rename(old, new)
                    print(f"[VoiceManager] 文字化けを修復: {os.path.basename(old)} -> {os.path.basename(new)}")
            except OSError as e:
                print(f"[VoiceManager] 文字化けの修復をスキップ: {e}")

    def _sync_managed_voice_registry_rename(self, old_path, new_path):
        """Keep ownership records aligned when a managed bank's top-level name is repaired."""
        managed_root = os.path.normcase(os.path.realpath(os.path.abspath(self.user_voice_dir)))
        old_abs = os.path.abspath(old_path)
        new_abs = os.path.abspath(new_path)
        old_parent = os.path.normcase(os.path.realpath(os.path.dirname(old_abs)))
        new_parent = os.path.normcase(os.path.realpath(os.path.dirname(new_abs)))
        if old_parent != managed_root or new_parent != managed_root:
            return

        old_name = os.path.basename(old_abs)
        new_name = os.path.basename(new_abs)
        if not old_name or not new_name or old_name == new_name:
            return

        names = self._read_managed_voice_registry()
        if old_name not in names:
            return
        names.discard(old_name)
        names.add(new_name)
        self._write_managed_voice_registry(names)

    @property
    def user_voice_dir(self) -> str:
        """「音源を追加」で取り込んだ音源の保存先（書き込み可能な場所）。

        通常実行では <プロジェクト>/voice_banks。PyInstaller 等で固めた場合は
        展開先(_MEIPASS)が読み取り専用の一時フォルダになるため、ユーザーデータ領域を使う。
        """
        if not getattr(sys, 'frozen', False):
            return self.internal_voice_dir
        if self.system == "Windows":
            root = os.getenv("APPDATA") or os.path.expanduser("~")
        elif self.system == "Darwin":
            root = os.path.expanduser("~/Library/Application Support")
        else:
            root = os.getenv("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        return os.path.join(root, "VO-SE", "voices")

    def scan_voices(self, cancel_event=None, progress_callback=None):
        """Scan all configured voicebank roots incrementally with cancellation/progress."""
        self._repair_garbled_names(cancel_event=cancel_event)

        # Only OS-discovered UTAU/OpenUTAU folders are subject to automatic
        # Extra filtering. VO-SE's own folders are explicit imports and remain
        # visible even when their names match an Extra convention.
        automatic_search_paths = []
        if self.system == "Darwin":
            automatic_search_paths.append(os.path.expanduser("~/Library/Application Support/OpenUTAU/Content/Voices/"))
            automatic_search_paths.append(os.path.expanduser("~/Library/Application Support/OpenUTAU/Singers"))
            automatic_search_paths.append(os.path.expanduser("~/Library/Application Support/Vocaloid/Voices/"))
        elif self.system == "Windows":
            automatic_search_paths.append(r"C:\Program Files (x86)\UTAU\voice")
            appdata_roaming = os.getenv("APPDATA")
            if appdata_roaming:
                automatic_search_paths.append(os.path.join(appdata_roaming, "OpenUTAU", "Content", "Voices"))
                automatic_search_paths.append(os.path.join(appdata_roaming, "OpenUTAU", "Singers"))
        else:
            data_home = os.getenv("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
            automatic_search_paths.append(os.path.join(data_home, "OpenUTAU", "Singers"))
            automatic_search_paths.append(os.path.join(data_home, "OpenUTAU", "Content", "Voices"))

        automatic_roots = {
            os.path.normcase(os.path.realpath(path))
            for path in automatic_search_paths
        }
        search_paths = list(automatic_search_paths)
        search_paths.append(self.internal_voice_dir)
        if os.path.normpath(self.user_voice_dir) != os.path.normpath(self.internal_voice_dir):
            search_paths.append(self.user_voice_dir)

        self.voices.clear()
        scanned_directories = 0
        cancelled = False

        for search_root in search_paths:
            if cancelled or (cancel_event is not None and cancel_event.is_set()):
                cancelled = True
                break
            if not os.path.isdir(search_root) or os.path.islink(search_root):
                continue
            is_automatic_root = (
                os.path.normcase(os.path.realpath(search_root)) in automatic_roots
            )

            def _walk_error(error):
                logging.warning("音源フォルダを走査できません (%s): %s", search_root, error)

            for current, directories, files in os.walk(
                search_root,
                topdown=True,
                followlinks=False,
                onerror=_walk_error,
            ):
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break
                scanned_directories += 1
                directories[:] = sorted(
                    name for name in directories
                    if not os.path.islink(os.path.join(current, name))
                )
                if any(name.casefold() == "oto.ini" for name in files):
                    if is_automatic_root:
                        bank_root = self._top_level_voicebank_root(search_root, current)
                        if bank_root and self._is_extra_voicebank(bank_root, search_root):
                            continue
                    voice_name = os.path.basename(current)
                    try:
                        managed_root = os.path.realpath(self.user_voice_dir)
                        current_real = os.path.realpath(current)
                        if os.path.commonpath([managed_root, current_real]) == managed_root:
                            bank_root = current_real
                            while os.path.dirname(bank_root) != managed_root:
                                parent = os.path.dirname(bank_root)
                                if parent == bank_root:
                                    break
                                bank_root = parent
                            if os.path.dirname(bank_root) == managed_root:
                                detected_root = self._find_zip_voice_root(bank_root, current_real)
                                voice_name = os.path.basename(detected_root)
                                relative_layer = os.path.relpath(current_real, detected_root)
                                if relative_layer != "." and voice_name in self.voices:
                                    voice_name = f"{voice_name} ({relative_layer.replace(os.sep, '/')})"
                    except (OSError, ValueError):
                        logging.debug("音源ルート名の判定をスキップ: %s", current, exc_info=True)
                    self.voices[voice_name] = current

                if progress_callback is not None and scanned_directories % 128 == 0:
                    try:
                        progress_callback(scanned_directories)
                    except Exception:
                        logging.debug("音源スキャンの進捗通知をスキップ", exc_info=True)
            if cancelled:
                break

        self.voices["VO-SE Official (Embedded)"] = "__INTERNAL__"
        if progress_callback is not None:
            try:
                progress_callback(scanned_directories)
            except Exception:
                logging.debug("音源スキャンの最終進捗通知をスキップ", exc_info=True)
        logging.info(
            "VO-SE: %d 件の音源を検出しました (%d directories scanned, cancelled=%s).",
            len(self.voices),
            scanned_directories,
            cancelled,
        )
        return self.voices

    def is_internal(self, voice_name):
        """選択された音源が内蔵（公式）かどうかを判定"""
        return self.voices.get(voice_name) == "__INTERNAL__"

    @staticmethod
    def _strip_extra_suffix(name):
        """Return the base voicebank name for a conventional Extra/Append suffix."""
        import re
        import unicodedata

        normalized = unicodedata.normalize("NFKC", str(name)).strip()
        return re.sub(
            r"[ ._-]*(?:エクストラ|extra|append)$",
            "",
            normalized,
            flags=re.IGNORECASE,
        ).strip() or normalized

    @staticmethod
    def _top_level_voicebank_root(search_root, oto_dir):
        """Resolve an oto.ini directory to its direct-child bank under search_root."""
        root = os.path.realpath(search_root)
        current = os.path.realpath(oto_dir)
        try:
            if os.path.commonpath([root, current]) != root or current == root:
                return None
        except ValueError:
            return None

        relative = os.path.relpath(current, root)
        first_component = relative.split(os.sep, 1)[0]
        if first_component in ("", ".", os.pardir):
            return None
        candidate = os.path.join(root, first_component)
        return candidate if os.path.isdir(candidate) and not os.path.islink(candidate) else None

    @staticmethod
    def _contains_oto_ini(directory):
        """Check for oto.ini below a sibling without following symlinks."""
        for current, dirs, files in os.walk(directory, topdown=True, followlinks=False):
            dirs[:] = [
                name for name in dirs
                if not os.path.islink(os.path.join(current, name))
            ]
            if any(name.casefold() == "oto.ini" for name in files):
                return True
        return False

    @classmethod
    def _is_extra_voicebank(cls, bank_root, search_root):
        """Identify only explicit Extras or name-linked Extra siblings.

        UTAU has no standard Extra flag. A suffix by itself is deliberately not
        enough: legacy folders are filtered only when an exact base-name sibling
        also contains an oto.ini. A VO-SE manifest can mark an Extra explicitly.
        """
        root = os.path.realpath(search_root)
        bank = os.path.realpath(bank_root)
        try:
            if os.path.commonpath([root, bank]) != root or bank == root:
                return False
        except ValueError:
            return False

        manifest_path = os.path.join(bank, ".vose-bank.json")
        try:
            if (
                not os.path.islink(manifest_path)
                and os.path.isfile(manifest_path)
                and os.path.getsize(manifest_path) <= 16 * 1024
            ):
                with open(manifest_path, "r", encoding="utf-8-sig") as manifest_file:
                    manifest = json.load(manifest_file)
                if isinstance(manifest, dict):
                    bank_type = str(manifest.get("type", "")).strip().casefold()
                    if bank_type in {"extra", "supplement"}:
                        return True
        except (OSError, UnicodeError, ValueError, TypeError):
            logging.debug("音源メタデータを読み取れません: %s", manifest_path)

        import unicodedata

        bank_name = os.path.basename(bank)
        base_name = cls._strip_extra_suffix(bank_name)
        def normalize(value):
            return unicodedata.normalize("NFKC", value).casefold()

        if normalize(base_name) == normalize(bank_name):
            return False

        parent = os.path.dirname(bank)
        try:
            siblings = os.scandir(parent)
        except OSError:
            return False
        with siblings:
            for sibling in siblings:
                try:
                    if (
                        sibling.is_dir(follow_symlinks=False)
                        and normalize(sibling.name) == normalize(base_name)
                        and cls._contains_oto_ini(sibling.path)
                    ):
                        return True
                except OSError:
                    continue
        return False

    
    @staticmethod
    def _case_insensitive_child(directory: str, name: str) -> Optional[str]:
        """Find one direct child without assuming the bank filename casing."""
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.name.casefold() == name.casefold():
                        return entry.path
        except OSError:
            return None
        return None

    @classmethod
    def find_voicebank_icon(cls, voicebank_dir: str) -> str:
        """Resolve UTAU artwork from character.txt, then common icon filenames.

        Voice scanning indexes the directory containing oto.ini, which may be
        nested below the actual bank root. UTAU character.txt image paths are
        relative to that bank root. Resolved images must stay inside the bank.
        """
        raw_path = str(voicebank_dir or "").strip()
        if not raw_path or raw_path.startswith("__INTERNAL__"):
            return ""

        lexical_path = os.path.abspath(os.path.expanduser(raw_path))
        voice_dir = os.path.realpath(lexical_path)
        if not os.path.isdir(voice_dir) or os.path.islink(lexical_path):
            return ""

        ancestors = [voice_dir]
        current = voice_dir
        for _ in range(4):
            parent = os.path.dirname(current)
            if parent == current:
                break
            ancestors.append(parent)
            current = parent

        def resolve_relative_image(root: str, relative: str) -> str:
            normalized = relative.strip().strip(chr(34)).strip(chr(39)).replace(chr(92), "/")
            if (
                not normalized
                or normalized.startswith("/")
                or (len(normalized) >= 2 and normalized[1] == ":")
            ):
                return ""
            parts = [part for part in normalized.split("/") if part not in ("", ".")]
            if not parts or any(part == ".." for part in parts):
                return ""

            candidate = root
            for part in parts:
                child = cls._case_insensitive_child(candidate, part)
                if child is None or os.path.islink(child):
                    return ""
                candidate = child

            resolved = os.path.realpath(candidate)
            try:
                inside_root = os.path.commonpath([root, resolved]) == root
            except ValueError:
                inside_root = False
            return resolved if inside_root and os.path.isfile(resolved) else ""

        metadata_root = ""
        character_file = ""
        for directory in ancestors:
            candidate = cls._case_insensitive_child(directory, "character.txt")
            if candidate and os.path.isfile(candidate) and not os.path.islink(candidate):
                metadata_root = directory
                character_file = candidate
                break

        if character_file:
            try:
                with open(character_file, "rb") as metadata_file:
                    raw = metadata_file.read()
                character_text = None
                for encoding in ("utf-8-sig", "cp932", "utf-8"):
                    try:
                        character_text = raw.decode(encoding, errors="strict")
                        break
                    except UnicodeDecodeError:
                        continue
                if character_text is None:
                    character_text = raw.decode("cp932", errors="replace")
                for line in character_text.splitlines():
                    stripped = line.strip()
                    if not stripped or stripped.startswith((";", "#")) or "=" not in stripped:
                        continue
                    key, value = stripped.split("=", 1)
                    if key.strip().casefold() == "image":
                        image_path = resolve_relative_image(metadata_root, value)
                        if image_path:
                            return image_path
                        break
            except OSError:
                logging.debug("UTAU character.txt image metadata could not be read: %s", character_file)

        common_names = (
            "icon.png", "character.png", "portrait.png", "image.png",
            "icon.jpg", "icon.jpeg", "character.jpg", "character.jpeg",
            "portrait.jpg", "icon.webp", "character.webp", "icon.bmp",
        )
        search_roots = ([metadata_root] if metadata_root else []) + ancestors[:3]
        seen_roots = set()
        for root in search_roots:
            if root in seen_roots:
                continue
            seen_roots.add(root)
            for filename in common_names:
                candidate = cls._case_insensitive_child(root, filename)
                if not candidate or os.path.islink(candidate) or not os.path.isfile(candidate):
                    continue
                resolved = os.path.realpath(candidate)
                try:
                    inside_root = os.path.commonpath([root, resolved]) == root
                except ValueError:
                    inside_root = False
                if inside_root:
                    return resolved
        return ""
    def parse_oto_ini(self, voice_dir):
        """
        指定された音源フォルダの oto.ini を解析。
        戻り値: { "あ": {"filename": "a.wav", "pre_utterance": 10.0, ...} }
        """
        config = {}
        ini_path = os.path.join(voice_dir, "oto.ini")
        if not os.path.exists(ini_path):
            return config

        try:
            # UTAU音源は伝統的に Shift-JIS (cp932)
            with open(ini_path, 'r', encoding='cp932', errors='ignore') as f:
                for line in f:
                    line = line.strip()
                    if not line or '=' not in line:
                        continue
                    
                    # フォーマット: ファイル名.wav=エイリアス,左ブランク,固定範囲,右ブランク,先行発声,オーバーラップ
                    fname, params = line.split('=', 1)
                    p = params.split(',')
                    
                    alias = p[0] if p[0] else fname.replace(".wav", "")
                    
                    # 単位はミリ秒(ms)としてパース（エンジン側で秒に変換することを想定）
                    config[alias] = {
                        "filename": fname,
                        "left_blank": float(p[1]) if len(p) > 1 and p[1] else 0.0,
                        "fixed_range": float(p[2]) if len(p) > 2 and p[2] else 0.0,
                        "right_blank": float(p[3]) if len(p) > 3 and p[3] else 0.0,
                        "pre_utterance": float(p[4]) if len(p) > 4 and p[4] else 0.0,
                        "overlap": float(p[5]) if len(p) > 5 and p[5] else 0.0
                    }
        except Exception as e:
            logging.error(f"oto.ini の解析中にエラー: {e}")
            
        return config

    @staticmethod
    def _find_zip_voice_root(extract_root, oto_dir):
        """Find the bank root around a deeply nested oto.ini without losing WAV siblings.

        Prefer the nearest UTAU root marker. If no marker exists, include enclosing
        directories needed by real sample paths referenced from oto.ini.
        """
        root = os.path.realpath(extract_root)
        voice_dir = os.path.realpath(oto_dir)
        try:
            if os.path.commonpath([root, voice_dir]) != root:
                return voice_dir
        except ValueError:
            return voice_dir

        # UTAU's UAR/installer ZIP stores the real voicebank below the
        # package root and declares it with contentsdir= in install.txt.
        install_path = os.path.join(root, "install.txt")
        if os.path.isfile(install_path) and not os.path.islink(install_path):
            try:
                with open(install_path, "rb") as install_file:
                    install_bytes = install_file.read()
                install_text = ""
                for encoding in ("utf-8-sig", "cp932", "utf-8"):
                    try:
                        install_text = install_bytes.decode(encoding, errors="strict")
                        break
                    except UnicodeDecodeError:
                        continue
                install_values = {}
                for line in install_text.splitlines():
                    if "=" not in line:
                        continue
                    key, value = line.split("=", 1)
                    install_values[key.strip().casefold()] = value.strip().strip('"').strip("'")
                contents_dir = install_values.get("contentsdir") or install_values.get("folder")
                if contents_dir:
                    relative_contents = contents_dir.replace(chr(92), os.sep).replace("/", os.sep)
                    candidate = os.path.realpath(os.path.join(root, relative_contents))
                    try:
                        inside_root = os.path.commonpath([root, candidate]) == root
                    except ValueError:
                        inside_root = False
                    if (
                        inside_root
                        and candidate != root
                        and os.path.isdir(candidate)
                        and not os.path.islink(candidate)
                        and VoiceManager._contains_oto_ini(candidate)
                    ):
                        return candidate
            except OSError:
                logging.debug("install.txt のcontentsdirを読めません: %s", install_path)

        current = voice_dir
        while True:
            try:
                names = {
                    entry.name.casefold()
                    for entry in os.scandir(current)
                }
            except OSError:
                names = set()
            if "character.txt" in names or "readme.txt" in names:
                return current
            if current == root:
                break
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent

        dependency_directories = [voice_dir]
        try:
            oto_name = next(
                name for name in os.listdir(voice_dir)
                if name.casefold() == "oto.ini"
            )
            with open(
                os.path.join(voice_dir, oto_name),
                "r",
                encoding="cp932",
                errors="ignore",
            ) as oto_file:
                for line in oto_file:
                    if "=" not in line:
                        continue
                    filename = line.split("=", 1)[0].strip()
                    if (
                        not filename
                        or filename.startswith(("/", chr(92)))
                        or (len(filename) > 1 and filename[1] == ":")
                    ):
                        continue
                    relative_name = filename.replace(chr(92), os.sep).replace("/", os.sep)
                    sample_path = os.path.realpath(os.path.join(voice_dir, relative_name))
                    try:
                        inside = os.path.commonpath([root, sample_path]) == root
                    except ValueError:
                        inside = False
                    if inside and os.path.isfile(sample_path):
                        dependency_directories.append(os.path.dirname(sample_path))
        except (OSError, StopIteration):
            pass

        try:
            common_root = os.path.commonpath(dependency_directories)
            if os.path.commonpath([root, common_root]) == root:
                return common_root
        except ValueError:
            pass
        return voice_dir

    def install_voice_from_zip(self, zip_path):
        """Import a ZIP voicebank using same-volume staging and an atomic directory move."""
        import zipfile
        from modules.utils.text_encoding import safe_extract_zip

        if not os.path.exists(zip_path):
            raise FileNotFoundError(f"ZIP not found: {zip_path}")

        voice_root = self.user_voice_dir
        root_existed = os.path.isdir(voice_root)
        os.makedirs(voice_root, exist_ok=True)
        dest_dir: str
        try:
            # Staging under the final voice root keeps extraction and installation
            # on one filesystem. Moving the completed bank is atomic and avoids
            # temporarily requiring twice the archive's uncompressed disk space.
            with tempfile.TemporaryDirectory(
                prefix=".vose-import-",
                dir=voice_root,
            ) as tmp_dir:
                extract_root = os.path.join(tmp_dir, "extracted")
                os.makedirs(extract_root, exist_ok=True)
                with zipfile.ZipFile(zip_path, "r") as zf:
                    # No fixed archive-size/member-count ceiling: safe_extract_zip
                    # checks real destination free space and validates every path.
                    safe_extract_zip(zf, extract_root, collect_paths=False)

                candidates = self.find_oto_dirs(extract_root)
                if not candidates:
                    raise ValueError("oto.ini が見つからないため、UTAU音源として認識できません。")

                # A bank may keep oto.ini several folders below its actual root.
                # Move the enclosing bank so root metadata and ../ WAV references
                # are retained instead of importing only the oto.ini directory.
                bank_root = self._find_zip_voice_root(extract_root, candidates[0])
                preferred_name = (
                    os.path.splitext(os.path.basename(zip_path))[0]
                    if os.path.realpath(bank_root) == os.path.realpath(extract_root)
                    else None
                )
                dest_dir = self._move_voice_dir(bank_root, preferred_name=preferred_name)
        except Exception:
            if not root_existed:
                try:
                    if os.path.isdir(voice_root) and not os.listdir(voice_root):
                        os.rmdir(voice_root)
                except OSError:
                    pass
            raise

        self.scan_voices()
        relative_voice_dir = os.path.relpath(candidates[0], bank_root)
        installed_voice_dir = (
            dest_dir
            if relative_voice_dir == "."
            else os.path.join(dest_dir, relative_voice_dir)
        )
        installed_name = os.path.basename(dest_dir)
        # Keep the friendly bank name while pointing the entry at the actual
        # directory containing oto.ini, which may be nested inside the bank.
        if os.path.isdir(installed_voice_dir):
            self.voices[installed_name] = installed_voice_dir
        return installed_name

    # ------------------------------------------------------------------
    # フォルダからの取り込み
    # ------------------------------------------------------------------
    @staticmethod
    def find_oto_dirs(root_dir, max_depth=None):
        """root_dir 以下から oto.ini を探す。既定では深さの固定上限を設けない。"""
        found = []
        root_dir = os.path.normpath(root_dir)
        base_depth = root_dir.count(os.sep)
        for cur, dirs, files in os.walk(root_dir, topdown=True, followlinks=False):
            depth = cur.count(os.sep) - base_depth
            if max_depth is not None and depth >= max_depth:
                dirs[:] = []
            else:
                dirs[:] = sorted(
                    name for name in dirs
                    if not os.path.islink(os.path.join(cur, name))
                )
            if any(f.casefold() == "oto.ini" for f in files):
                found.append(cur)
        def layer_order(path):
            import unicodedata

            relative = os.path.relpath(path, root_dir)
            components = relative.split(os.sep)
            is_supplement = any(
                VoiceManager._strip_extra_suffix(component).casefold()
                != unicodedata.normalize("NFKC", component).casefold()
                for component in components
            )
            # Prefer the primary layer over an alphabetically earlier Extra
            # directory, then keep the existing shallow-first deterministic order.
            return (is_supplement, path.count(os.sep), path.casefold(), path)

        return sorted(found, key=layer_order)

    def install_voice_from_folder(self, folder_path):
        """UTAU音源フォルダを保存先(user_voice_dir)へコピーして追加する。

        選んだフォルダ自体、またはその下の浅い階層に oto.ini があればよい
        （「音源フォルダの1つ上」を選んでしまった場合にも対応）。
        すでに保存先の中にある音源を選んだ場合はコピーせず、そのまま使う。
        戻り値: 追加された音源の表示名（フォルダ名）
        """
        if not folder_path or not os.path.isdir(folder_path):
            raise FileNotFoundError(f"フォルダが見つかりません: {folder_path}")

        candidates = self.find_oto_dirs(folder_path)
        if not candidates:
            raise ValueError('oto.ini が見つからないため、UTAU音源として認識できません。')
        src_dir = candidates[0]

        root = os.path.realpath(self.user_voice_dir)
        real_src = os.path.realpath(src_dir)
        try:
            inside = os.path.commonpath([root, real_src]) == root
        except ValueError:      # 別ドライブなど
            inside = False
        if inside:
            self.scan_voices()
            return os.path.basename(real_src)

        managed_before = self._read_managed_voice_registry()
        dest_dir = self._copy_voice_dir(src_dir)
        self.scan_voices()

        installed_name = os.path.basename(dest_dir)
        managed_after = self._read_managed_voice_registry()
        if installed_name not in managed_after:
            added_names = managed_after - managed_before
            if len(added_names) == 1:
                installed_name = next(iter(added_names))
        return installed_name

    def _unique_voice_destination(self, src_dir, preferred_name=None):
        voice_name = preferred_name or os.path.basename(src_dir.rstrip(os.sep)) or "ImportedVoice"
        safe_name = "".join(
            ch for ch in voice_name if ch not in '<>:"/\\\\|?*'
        ).strip() or "ImportedVoice"

        os.makedirs(self.user_voice_dir, exist_ok=True)
        base = os.path.join(self.user_voice_dir, safe_name)
        dest_dir = base
        idx = 1
        while os.path.lexists(dest_dir):
            dest_dir = f"{base}_{idx}"
            idx += 1
        return dest_dir

    def _move_voice_dir(self, src_dir, preferred_name=None):
        """Move a staged same-volume voicebank into place without duplicating its data."""
        import shutil

        dest_dir = self._unique_voice_destination(src_dir, preferred_name=preferred_name)
        try:
            os.replace(src_dir, dest_dir)
            self._register_managed_voice(dest_dir)
        except Exception:
            shutil.rmtree(dest_dir, ignore_errors=True)
            try:
                self._unregister_managed_voice(dest_dir)
            except OSError:
                logging.exception("Failed to clean up Voicebank ownership registry")
            raise
        return dest_dir

    def _copy_voice_dir(self, src_dir):
        """src_dir を user_voice_dir 配下へコピーし、コピー先パスを返す。"""
        import shutil

        dest_dir = self._unique_voice_destination(src_dir)
        try:
            shutil.copytree(src_dir, dest_dir)
            # Register only folders that VO-SE itself copied. Keep this index
            # outside the voicebank so its original file list is not modified.
            self._register_managed_voice(dest_dir)
        except Exception:
            shutil.rmtree(dest_dir, ignore_errors=True)
            try:
                self._unregister_managed_voice(dest_dir)
            except OSError:
                logging.exception("Failed to clean up Voicebank ownership registry")
            raise
        return dest_dir

    def _managed_voice_registry_path(self):
        return os.path.join(self.user_voice_dir, self.MANAGED_VOICE_REGISTRY)

    def _read_managed_voice_registry(self):
        """Read the app-owned list of copied bank directory names."""
        registry_path = self._managed_voice_registry_path()
        if os.path.islink(registry_path) or not os.path.isfile(registry_path):
            return set()
        try:
            with open(registry_path, "r", encoding="utf-8") as registry_file:
                data = json.load(registry_file)
        except (OSError, UnicodeError, ValueError):
            logging.warning("Voicebank ownership registry is unreadable: %s", registry_path)
            return set()

        if not isinstance(data, dict) or data.get("version") != self.MANAGED_VOICE_REGISTRY_VERSION:
            return set()
        names = data.get("managed_voicebanks", [])
        if not isinstance(names, list):
            return set()
        return {
            name for name in names
            if isinstance(name, str)
            and name not in ("", ".", "..")
            and "/" not in name
            and "\\" not in name
        }

    def _write_managed_voice_registry(self, names):
        """Atomically persist the set of managed voicebank directory names."""
        root = self.user_voice_dir
        os.makedirs(root, exist_ok=True)
        registry_path = self._managed_voice_registry_path()
        fd, temp_path = tempfile.mkstemp(
            prefix=".vose-managed-voicebanks-",
            suffix=".tmp",
            dir=root,
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as registry_file:
                json.dump(
                    {
                        "version": self.MANAGED_VOICE_REGISTRY_VERSION,
                        "managed_voicebanks": sorted(names),
                    },
                    registry_file,
                    ensure_ascii=False,
                    indent=2,
                )
                registry_file.write("\n")
            os.replace(temp_path, registry_path)
        finally:
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except OSError:
                logging.warning("Could not remove temporary Voicebank registry file: %s", temp_path)

    def _managed_voice_directory_name(self, voice_path):
        if not isinstance(voice_path, str):
            return None
        raw_path = os.path.expanduser(voice_path.strip())
        if not raw_path or raw_path.startswith("__INTERNAL__") or os.path.islink(raw_path):
            return None
        root = os.path.realpath(self.user_voice_dir)
        target = os.path.realpath(os.path.abspath(raw_path))
        if not root or target == root:
            return None
        try:
            if os.path.commonpath([root, target]) != root:
                return None
        except ValueError:
            return None

        # Resolve either the managed bank root or its nested oto.ini directory.
        bank_root = target
        while os.path.dirname(bank_root) != root:
            parent = os.path.dirname(bank_root)
            if parent == bank_root:
                return None
            bank_root = parent
        if (
            os.path.islink(bank_root)
            or not os.path.isdir(bank_root)
            or os.path.islink(target)
            or not os.path.isdir(target)
        ):
            return None

        # A bank's oto.ini may live in a nested subdirectory. Only accept
        # nested targets when the enclosing top-level bank is app-registered;
        # arbitrary nested folders discovered by scan_voices are not deletable.
        bank_name = os.path.basename(bank_root)
        if target != bank_root and bank_name not in self._read_managed_voice_registry():
            return None
        for current, dirs, files in os.walk(bank_root, followlinks=False):
            dirs[:] = [name for name in dirs if not os.path.islink(os.path.join(current, name))]
            if any(name.casefold() == "oto.ini" for name in files):
                oto_dir = os.path.realpath(current)
                if target == bank_root or target == oto_dir:
                    return bank_name
        return None

    def _register_managed_voice(self, voice_path):
        name = self._managed_voice_directory_name(voice_path)
        if name is None:
            raise ValueError("VO-SE管理領域の直下にある音源フォルダを登録できません。")
        names = self._read_managed_voice_registry()
        names.add(name)
        self._write_managed_voice_registry(names)

    def _unregister_managed_voice(self, voice_path):
        name = self._managed_voice_directory_name(voice_path)
        if name is None:
            # The folder may already have been removed; derive its direct-child name
            # only after verifying that its lexical parent is the managed root.
            if not isinstance(voice_path, str):
                return
            raw_path = os.path.realpath(os.path.abspath(os.path.expanduser(voice_path.strip())))
            root = os.path.realpath(self.user_voice_dir)
            if os.path.dirname(raw_path) != root or os.path.islink(raw_path):
                return
            name = os.path.basename(raw_path)
        names = self._read_managed_voice_registry()
        if name in names:
            names.remove(name)
            self._write_managed_voice_registry(names)

    def is_local_voice(self, voice_path):
        """Return whether a voicebank is a direct, real folder in VO-SE's writable store.

        This intentionally includes voicebanks imported by older releases before
        the ownership registry existed. External/OpenUTAU folders, embedded assets,
        nested paths, and symlinks are never considered local.
        """
        try:
            return self._managed_voice_directory_name(voice_path) is not None
        except (OSError, TypeError, ValueError):
            return False

    def is_managed_voice(self, voice_path):
        """Return whether this is a copied bank registered by the current VO-SE release.

        The registry is outside voicebank folders. Use is_local_voice() when the
        caller needs to manage legacy folders already stored in user_voice_dir.
        """
        try:
            name = self._managed_voice_directory_name(voice_path)
            if name is None or name not in self._read_managed_voice_registry():
                return False
            target = os.path.realpath(os.path.abspath(os.path.expanduser(voice_path.strip())))
            return (
                os.path.isdir(target)
                and not os.path.islink(target)
                and os.path.isfile(os.path.join(target, "oto.ini"))
            )
        except (OSError, TypeError, ValueError):
            return False

    def _managed_voice_root_for_nested_path(self, voice_path):
        """Resolve an imported nested oto.ini directory to its registered bank root."""
        target = os.path.realpath(os.path.abspath(os.path.expanduser(voice_path)))
        root = os.path.realpath(self.user_voice_dir)
        try:
            if os.path.commonpath([root, target]) != root:
                return None
        except ValueError:
            return None

        current = target
        while os.path.dirname(current) != root:
            parent = os.path.dirname(current)
            if parent == current:
                return None
            current = parent

        name = os.path.basename(current)
        if (
            name not in self._read_managed_voice_registry()
            or os.path.islink(current)
            or not os.path.isdir(current)
        ):
            return None
        try:
            return current if os.path.commonpath([current, target]) == current else None
        except ValueError:
            return None

    def delete_user_voice(self, voice_path):
        """Delete a registered bank, including imports whose oto.ini is nested.

        Legacy folders directly inside user_voice_dir remain supported. Nested
        external paths and unregistered directories are never treated as local.
        """
        self.scan_voices()
        if not isinstance(voice_path, str):
            raise ValueError(
                "削除できるのはVO-SEの音源保存先に登録されたUTAU音源だけです。"
            )

        requested_target = os.path.realpath(os.path.abspath(os.path.expanduser(voice_path)))
        registered_paths = set()
        for registered in self.voices.values():
            if isinstance(registered, (str, os.PathLike)):
                value = str(registered)
                if value and not value.startswith("__INTERNAL__"):
                    registered_paths.add(os.path.realpath(os.path.abspath(os.path.expanduser(value))))
        if requested_target not in registered_paths:
            raise ValueError("削除できるのはVO-SEの音源保存先直下にあるUTAU音源だけです。")

        # Nested oto.ini paths from registered ZIP imports must delete the
        # enclosing bank root, never just the config subdirectory.
        target = self._managed_voice_root_for_nested_path(requested_target)
        if target is None and self.is_local_voice(requested_target):
            target = requested_target
        if target is None:
            raise ValueError(
                "削除できるのはVO-SEの音源保存先直下にある登録済み音源だけです。"
            )

        import shutil

        # Re-check immediately before removal so a stale selection or replaced
        # symlink cannot redirect this operation outside the writable voice store.
        if not self.is_local_voice(target):
            raise ValueError("削除対象の音源パスが安全でないため、中止しました。")
        shutil.rmtree(target)
        self._unregister_managed_voice(target)
        self.scan_voices()
        return os.path.basename(target)

    def get_voice_path(self, name):
        return self.voices.get(name)

    def set_current_voice(self, voice_name) -> None:
        """現在選択されている音源名を保持する。"""
        normalized = str(voice_name).strip() if voice_name is not None else ""
        self.current_voice_name = normalized or None

    def get_current_voice_path(self) -> Optional[str]:
        """選択中のローカル音源フォルダを返す。内蔵音源は対象外。"""
        if not self.current_voice_name:
            return None
        voice_path = self.get_voice_path(self.current_voice_name)
        if isinstance(voice_path, dict):
            voice_path = voice_path.get("path")
        if not isinstance(voice_path, str) or not voice_path or voice_path == "__INTERNAL__":
            return None
        voice_path = os.path.abspath(os.path.expanduser(voice_path))
        return voice_path if os.path.isdir(voice_path) else None

    def run_batch_voice_analysis(self, target_voice_dir, progress_callback=None):
        """Run oto analysis in-process and return aliases mapped to note parameters.

        The desktop UI runs this method from a QThread.  Starting a process pool
        from that thread is unsafe in frozen desktop builds, so this path always
        uses the optimizer's bounded serial mode.
        """
        voice_dir = os.path.abspath(os.path.expanduser(os.fspath(target_voice_dir)))
        if not os.path.isdir(voice_dir):
            raise FileNotFoundError(f"音源フォルダが見つかりません: {voice_dir}")

        from modules.tools.batch_voice_optimizer import BatchVoiceOptimizer

        cache_dir = os.path.join(os.path.dirname(self.user_voice_dir), "cache", "oto_cache")
        optimizer = BatchVoiceOptimizer(
            target_sr=16000,
            cache_dir=cache_dir,
            max_workers=1,
            use_multiprocessing=False,
        )
        optimized = optimizer.optimize_voice_bank(
            voice_dir,
            progress_callback=progress_callback,
        )

        results = {}
        for wav_path, params in optimized.items():
            alias = os.path.splitext(os.path.basename(wav_path))[0]
            if not alias or params is None:
                continue

            def _number(field):
                try:
                    value = float(getattr(params, field, 0.0) or 0.0)
                except (TypeError, ValueError):
                    return 0.0
                return value if value == value and abs(value) != float("inf") else 0.0

            results[alias] = [
                _number("offset"),
                _number("overlap"),
                _number("preutter"),
            ]
        return results
