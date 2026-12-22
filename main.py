# main.py

import sys
import os
import platform
import ctypes
import ctypes.util
import json
import tempfile
import threading

import importlib
from importlib.util import find_spec

try:
    from modules.utils.pyside_stub import setup_pyside_stub
    setup_pyside_stub()
except Exception:
    pass

from typing import Any

if sys.platform.startswith("win"):
    try:
        # 静的解析を回避するため一旦 Any にキャストしてから hasattr で確認して呼ぶ
        _out: Any = sys.stdout
        _err: Any = sys.stderr
        if hasattr(_out, "reconfigure"):
            _out.reconfigure(encoding="utf-8")
        if hasattr(_err, "reconfigure"):
            _err.reconfigure(encoding="utf-8")
    except Exception:
        # reconfigure が無い環境や埋め込み環境向けのフォールバック
        import os as _os
        _os.environ.setdefault("PYTHONUTF8", "1")

def global_exception_handler(exctype, value, tb):
    """
    アプリ全体の未キャッチ例外をすべて捕捉し、無言クラッシュを防ぐグローバルハンドラー。
    """
    import traceback
    error_message = "".join(traceback.format_exception(exctype, value, tb))
    print(f"[Fatal Crash] {error_message}", file=sys.stderr)
    
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        if QApplication.instance():
            QMessageBox.critical(
                None,
                "致命的なエラー (VO-SE Pro)",
                f"アプリケーション内で予期しないエラーが発生しました。\n"
                f"開発者にこのエラーを報告してください。\n\n"
                f"【エラー内容】\n{value}\n\n"
                f"※詳細はコンソールログ、またはログファイルを確認してください。"
            )
    except Exception as e:
        print(f"Failed to show crash dialog: {e}", file=sys.stderr)
        
    sys.exit(1)

sys.excepthook = global_exception_handler


def _enable_fatal_crash_diagnostics():
    """Persist Python/native fatal-signal tracebacks for post-crash diagnosis."""
    try:
        import faulthandler

        system = platform.system()
        if system == "Windows":
            base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
            log_dir = os.path.join(base, "VO-SE Pro", "Logs")
        elif system == "Darwin":
            log_dir = os.path.expanduser("~/Library/Logs/VO-SE Pro")
        else:
            state_home = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
            log_dir = os.path.join(state_home, "vo-se-pro", "logs")
        os.makedirs(log_dir, exist_ok=True)
        log_handle = open(os.path.join(log_dir, "fatal-crash.log"), "ab", buffering=0)
        faulthandler.enable(file=log_handle, all_threads=True)
        return log_handle
    except (OSError, RuntimeError, ValueError):
        # Some embedded/windowed launchers provide no writable diagnostics path.
        try:
            if sys.stderr is not None:
                import faulthandler
                faulthandler.enable(file=sys.stderr, all_threads=True)
        except (OSError, RuntimeError, ValueError):
            pass
    return None


# Keep the handle alive for as long as faulthandler is enabled.
_FATAL_CRASH_LOG_HANDLE = _enable_fatal_crash_diagnostics()


# --- [1] リソースパス解決関数 (PyInstaller対応) ---
def get_resource_path(relative_path):
    if getattr(sys, 'frozen', False):
        base_path = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    else:
        base_path = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_path, relative_path)


def get_engine_library_path():
    system = platform.system()
    if system == "Windows":
        lib_names = ("vose_core.dll",)
    elif system == "Darwin":
        lib_names = ("libvose_core.dylib", "vose_core.dylib")
    else:
        lib_names = ("libvose_core.so", "vose_core.so")

    for lib_name in lib_names:
        dll_path = get_resource_path(os.path.join("bin", lib_name))
        if os.path.exists(dll_path):
            return dll_path

    return get_resource_path(os.path.join("bin", lib_names[0]))


# --- [2] 設定管理クラス (ConfigHandler) ---
# [FIX] temp/ ではなく OS 標準のユーザーデータディレクトリを使用する。
# PyInstaller バンドル後も書き込み権限が確保され、バージョンアップでも消えない。
def _get_user_config_path() -> str:
    """OS ごとの標準設定ディレクトリに config.json のパスを返す。"""
    system = platform.system()
    if system == "Windows":
        base = os.environ.get("APPDATA", os.path.expanduser("~"))
        return os.path.join(base, "VO-SE Pro", "config.json")
    elif system == "Darwin":
        return os.path.expanduser("~/Library/Application Support/VO-SE Pro/config.json")
    else:  # Linux / その他
        xdg = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
        return os.path.join(xdg, "vo-se-pro", "config.json")


class ConfigHandler:
    def __init__(self, config_path: str | None = None):
        # config_path が明示的に渡されなければ OS 標準パスを使う
        self.config_path = config_path if config_path else _get_user_config_path()
        self.default_config = {
            "last_save_dir": os.path.expanduser("~"),
            "default_voice": "mei_normal",
            "volume": 0.8
        }

    def load_config(self):
        if not os.path.exists(self.config_path):
            os.makedirs(os.path.dirname(self.config_path), exist_ok=True)
            self.save_config(self.default_config)
            return self.default_config
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return self.default_config

    def save_config(self, config_dict):
        output_dir = os.path.dirname(os.path.abspath(self.config_path))
        temporary_path = ""
        try:
            os.makedirs(output_dir, exist_ok=True)
            descriptor, temporary_path = tempfile.mkstemp(
                prefix=".vose-config-",
                suffix=".tmp",
                dir=output_dir,
            )
            with os.fdopen(descriptor, "w", encoding="utf-8") as f:
                json.dump(config_dict, f, indent=4, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary_path, self.config_path)
        except Exception as e:
            if temporary_path:
                try:
                    if os.path.exists(temporary_path):
                        os.remove(temporary_path)
                except OSError:
                    pass
            print(f"Config save error: {e}")


# --- [3] エンジンクラス (VoSeEngine) ---
# [FIX-SAMPLE-RATE] C++ コア (kFs_internal = 44100) に合わせて固定。
_INTERNAL_SAMPLE_RATE = 44100

class VoSeEngine:
    def __init__(self):
        self.os_name = platform.system()
        self.c_engine = None
        # [FIX-LOCK] _lock を __init__ で確実に生成しレースコンディションを根絶する
        self._lock = threading.Lock()
        self._load_c_engine()

    def _load_c_engine(self):
        """VO-SE Coreを共通FFIローダー経由で読み込む。"""
        try:
            from modules.ffi.vose_api import load_engine

            dll_path = get_engine_library_path()
            if not os.path.exists(dll_path):
                print(f"[Warning] C-Engine file not found at: {dll_path}")
                self.c_engine = None
                return

            self.c_engine = load_engine(search_dirs=[os.path.dirname(os.path.abspath(dll_path))])
            if self.c_engine is None:
                print(f"[Warning] C-Engine could not be loaded: {dll_path}")
                return

            process_voice = getattr(self.c_engine, "process_voice", None)
            if process_voice is None:
                print("[Warning] C-Engine loaded but 'process_voice' not found")
            else:
                print(f"[Success] C-Engine loaded via unified FFI loader: {dll_path}")

        except OSError as e:
            print(f"[Error] Failed to load C-Engine (OSError): {e}")
            if self.os_name == "Windows":
                print("[Hint] Microsoft Visual C++ Redistributable がインストールされているか確認してください。")
            self.c_engine = None
        except Exception as e:
            print(f"[Error] Failed to load C-Engine: {e}")
            import traceback
            traceback.print_exc()
            self.c_engine = None

    def analyze_intonation(self, text):
        """【読み上げ用】音韻解析"""
        print(f"\n--- 読み上げ解析実行: '{text}' ---")
        try:
            pyopenjtalk = importlib.import_module("pyopenjtalk")
            labels = pyopenjtalk.extract_fullcontext(text)
            return labels
        except Exception as e:
            return [f"Analysis failed: {str(e)}"]

    def analyze_singing_pitch(self, notes, frame_period_ms=5.0):
        """
        【歌唱用・WORLDエンジン連携】ノート列からF0カーブ（フレーム単位の周波数配列）を生成する。

        [FIX-SAMPLE-RATE] sample_rate 引数を削除し、C++ コアと同じ kFs_internal=44100 に固定。
        以前は Python 側がデフォルト 48000 Hz を使っており、C++ 側の 44100 Hz と
        フレーム計算がずれてピッチエラーが生じていた。
        """
        print("--- WORLD歌唱ピッチ解析実行 ---")
        try:
            import sys as _sys
            if "numpy" in _sys.modules:
                np = _sys.modules["numpy"]
            else:
                import importlib as _il
                np = _il.import_module("numpy")

            if not notes:
                return np.zeros(1, dtype=np.float32)

            frame_sec = max(frame_period_ms / 1000.0, 1e-4)
            min_hz = 20.0
            max_hz = 5000.0

            def _read_note_value(note_obj, key, default=None):
                if isinstance(note_obj, dict):
                    return note_obj.get(key, default)
                return getattr(note_obj, key, default)

            hz_segments = []
            for note in notes:
                if note is None:
                    continue
                
                try:
                    duration = float(_read_note_value(note, "duration", 0.0) or 0.0)
                except (TypeError, ValueError):
                    duration = 0.0

                if duration <= 0:
                    continue

                midi_note = _read_note_value(
                    note,
                    "note_number",
                    _read_note_value(note, "pitch", _read_note_value(note, "note", 69))
                )
                try:
                    midi_value = float(midi_note)
                except (TypeError, ValueError):
                    midi_value = 69.0

                hz = 440.0 * (2.0 ** ((midi_value - 69.0) / 12.0))
                hz = min(max(hz, min_hz), max_hz)

                frame_count = max(1, int(round(duration / frame_sec)))
                hz_segments.append(np.full(frame_count, hz, dtype=np.float32))

            if not hz_segments:
                return np.zeros(1, dtype=np.float32)

            f0_curve = np.concatenate(hz_segments)

            smooth_window = max(1, int(round(0.03 / frame_sec)))  # 約30ms
            if smooth_window > 1 and len(f0_curve) > smooth_window:
                kernel = np.hanning(smooth_window)
                kernel_sum = float(kernel.sum())
                if kernel_sum > 0:
                    kernel /= kernel_sum
                    f0_curve = np.convolve(f0_curve, kernel, mode='same').astype(np.float32)
                    
            return f0_curve

        except Exception as e:
            print(f"[Error] analyze_singing_pitch failed: {e}")
            try:
                import sys as _sys
                if "numpy" in _sys.modules:
                    np = _sys.modules["numpy"]
                else:
                    import numpy as np
                # [FIX-NONE-RETURN] 最悪ケースでも None ではなくゼロ配列を返す。
                # None を受け取った process_with_c が Segfault を起こすのを防ぐ。
                return np.zeros(1, dtype=np.float32)
            except Exception:
                # numpy すら壊れている場合は空リストで代替（C++ 側が長さ 0 を検知して skip）
                return []

    def process_with_c(self, data_array, f0_array=None):
        """
        【共通処理】波形データとピッチデータ（WORLD F0カーブなど）をC++エンジンに送り込みます。
        """
        if not self.c_engine or not hasattr(self.c_engine, 'process_voice'):
            print("[Warning] C-Engine not available, skipping processing")
            return data_array

        # [FIX-LOCK] _lock は __init__ で生成済みなので hasattr チェック不要
        try:
            import sys as _sys
            if "numpy" in _sys.modules:
                np = _sys.modules["numpy"]
            else:
                import importlib as _il
                np = _il.import_module("numpy")

            with self._lock:
                wav_float = np.ascontiguousarray(data_array, dtype=np.float32)
                wav_ptr = wav_float.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
                length = len(wav_float)

                f0_float = None
                f0_ptr = None
                if f0_array is not None and len(f0_array) > 0:
                    f0_float = np.ascontiguousarray(f0_array, dtype=np.float32)
                    f0_ptr = f0_float.ctypes.data_as(ctypes.POINTER(ctypes.c_float))

                self.c_engine.process_voice(wav_ptr, length, f0_ptr)

            return wav_float

        except Exception as e:
            print(f"C-Process error: {e}")
            return data_array


PYTHON_RUNTIME_PACKAGES = (
    "numpy",
    "pyopenjtalk",
    "PySide6",
    "sounddevice",
    "soundfile",
)

OS_RUNTIME_LIBRARIES = {
    "Linux": (
        ("libGL.so.1", "GL", "libgl1"),
        ("libEGL.so.1", "EGL", "libegl1"),
        ("libxkbcommon.so.0", "xkbcommon", "libxkbcommon0"),
        ("libxkbcommon-x11.so.0", "xkbcommon-x11", "libxkbcommon-x11-0"),
        ("libdbus-1.so.3", "dbus-1", "libdbus-1-3"),
        ("libxcb-cursor.so.0", "xcb-cursor", "libxcb-cursor0"),
        ("libXrender.so.1", "Xrender", "libxrender1"),
        ("libXi.so.6", "Xi", "libxi6"),
        ("libSM.so.6", "SM", "libsm6"),
        ("libXext.so.6", "Xext", "libxext6"),
        ("libfontconfig.so.1", "fontconfig", "libfontconfig1"),
        ("libpulse.so.0", "pulse", "libpulse0"),
        ("libasound.so.2", "asound", "libasound2t64/libasound2"),
        ("libsndfile.so.1", "sndfile", "libsndfile1"),
        ("libportaudio.so.2", "portaudio", "libportaudio2"),
    ),
    "Darwin": (
        ("libportaudio.dylib", "portaudio", "portaudio"),
        ("libsndfile.dylib", "sndfile", "libsndfile"),
    ),
}

OS_DEPENDENCY_INSTALL_HINTS = {
    "Linux": (
        "Ubuntu/Debian: sudo apt-get install -y "
        "libgl1 libegl1 libxkbcommon0 libxkbcommon-x11-0 libdbus-1-3 "
        "libxcb-cursor0 libxrender1 libxi6 libsm6 libxext6 libfontconfig1 "
        "libpulse0 libasound2t64 libsndfile1 libportaudio2"
    ),
    "Darwin": "macOS: brew install portaudio libsndfile",
}


def _is_os_library_loadable(library_lookup_name):
    library_path = ctypes.util.find_library(library_lookup_name)
    if library_path is None:
        return False
    try:
        ctypes.CDLL(library_path)
    except OSError:
        return False
    return True


def _check_runtime_requirements():
    """起動前に実行環境をチェックし、足りない要件をユーザーへ明示する。"""
    missing = []

    for module_name in PYTHON_RUNTIME_PACKAGES:
        if find_spec(module_name) is None:
            missing.append(f"Python package: {module_name}")

    system_name = platform.system()
    check_os_libraries = not (getattr(sys, "frozen", False) and system_name == "Darwin")
    if check_os_libraries:
        for display_name, lookup_name, package_name in OS_RUNTIME_LIBRARIES.get(system_name, ()):
            if not _is_os_library_loadable(lookup_name):
                missing.append(f"OS library: {display_name} ({package_name})")

    return missing


# --- [4] メイン実行処理 ---
def main():
    missing = _check_runtime_requirements()
    is_smoke_test = os.environ.get("VOSE_STARTUP_SMOKE_TEST") == "1"
    if missing:
        print("[Fatal] 起動に必要な依存関係が不足しています。")
        for item in missing:
            print(f"  - {item}")
        if is_smoke_test:
            print("[SmokeTest] 依存関係不足のため失敗しました。")
            return 1
        if getattr(sys, "frozen", False) and platform.system() == "Linux":
            print("Linux版は公式の Debian パッケージからインストールしてください。")
            print("GitHub Releases の vo-se-vocal_amd64.deb をソフトウェアマネージャーでインストールすると、")
            print("必要なOS依存ライブラリもパッケージ管理機能によって自動導入されます。")
        else:
            print("開発環境では requirements-runtime.txt と OS 依存ライブラリをインストールしてください。")
            install_hint = OS_DEPENDENCY_INSTALL_HINTS.get(platform.system())
            if install_hint:
                print(f"例: {install_hint}")
        sys.exit(1)

    if is_smoke_test:
        # CI のGUIセッション有無に左右されず、実際のQt/MainWindow初期化を検証する。
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    elif platform.system() == "Linux":
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            print("[Info] Linux headless mode detected. QT_QPA_PLATFORM=offscreen を使用します。")

    try:
        QtWidgets = importlib.import_module("PySide6.QtWidgets")
        QtGui = importlib.import_module("PySide6.QtGui")
        QtCore = importlib.import_module("PySide6.QtCore")
    except Exception as e:
        print(f"[Fatal] GUI モジュールの読み込みに失敗しました: {e}")
        sys.exit(1)

    try:
        MainWindow = importlib.import_module("modules.gui.main_window").MainWindow
    except Exception as e:
        print(f"[Fatal] メインウィンドウの読み込みに失敗しました: {e}")
        if hasattr(sys, "stderr"):
            import traceback
            traceback.print_exc()
        sys.exit(1)

    # Install the updater override before MainWindow.__init__ schedules its
    # startup timer; patching the instance afterward would leave the old bound
    # method queued and silently bypass the working updater.
    from modules.gui.update_notification_patch import install_update_notification_patch
    install_update_notification_patch(MainWindow)

    # Give Windows taskbar entries a stable identity in addition to the EXE icon.
    if sys.platform == "win32":
        try:
            windll = getattr(ctypes, "windll", None)
            shell32 = getattr(windll, "shell32", None)
            set_app_id = getattr(shell32, "SetCurrentProcessExplicitAppUserModelID", None)
            if callable(set_app_id):
                set_app_id("Axral.VO-SE.Pro")
        except (AttributeError, OSError):
            pass

    QApplication = QtWidgets.QApplication
    QMessageBox = QtWidgets.QMessageBox
    QIcon = QtGui.QIcon
    QTimer = QtCore.QTimer
    Qt = QtCore.Qt

    app = QApplication(sys.argv)
    app.setApplicationName("VO-SE Pro")
    # Match the installed Linux .desktop filename so GNOME/KDE attach the
    # application icon to the correct taskbar entry.
    if sys.platform.startswith("linux") and hasattr(app, "setDesktopFileName"):
        app.setDesktopFileName("vo-se-vocal")
    app.setStyle("Fusion")  # OSネイティブスタイルとQSSの混在による崩れを防ぐ

    # Use the normalized square PNG at runtime. Platform-specific ICO/ICNS
    # files are embedded separately by the Windows/macOS application builders.
    desktop_icon = QIcon()
    for icon_rel in ("assets/generated/icon.png", "assets/icon.png"):
        icon_path = get_resource_path(icon_rel)
        if os.path.isfile(icon_path):
            candidate_icon = QIcon(icon_path)
            if not candidate_icon.isNull():
                desktop_icon = candidate_icon
                app.setWindowIcon(desktop_icon)
                break

    configured_core = os.environ.get("VOSE_CORE_LIBRARY")
    dll_path = (
        os.path.abspath(os.path.expanduser(os.path.expandvars(configured_core)))
        if configured_core
        else get_engine_library_path()
    )
    if os.path.isfile(dll_path) and not configured_core:
        # PyInstaller stores the native core under _MEIPASS/bin. Pin the
        # verified bundled binary so the engine loader searches that directory.
        os.environ["VOSE_CORE_LIBRARY"] = dll_path

    if not os.path.exists(dll_path):
        if is_smoke_test:
            print(f"[SmokeTest] Core Engine が見つかりません: {dll_path}")
            return 1
        QMessageBox.warning(
            None,
            "コアエンジン未検出",
            f"VO-SE Core Engine が見つかりません。\n"
            f"音声合成・歌声合成機能は利用できません。\n\n"
            f"期待されるパス:\n{dll_path}"
        )

    config_handler = ConfigHandler()
    config = config_handler.load_config()

    try:
        # The desktop GUI uses VO_SE_Engine's VCV/UST-aware renderer.
        # VoSeEngine is a separate legacy process_voice bridge and does not
        # implement the desktop export_to_wav_v2 interface.
        from modules.audio.vo_se_engine import VO_SE_Engine
        engine = VO_SE_Engine()
        window = MainWindow(engine=engine)
        if not desktop_icon.isNull():
            window.setWindowIcon(desktop_icon)

        # Apply compatibility patches only after the actual desktop engine
        # has been injected into MainWindow.
        from modules.gui.main_window_patch import patch_main_window
        patch_main_window(window)
    except Exception as e:
        QMessageBox.critical(None, "起動エラー", f"メイン画面の初期化でエラーが発生しました。\n{e}")
        if hasattr(sys, "stderr"):
            import traceback
            traceback.print_exc()
        sys.exit(1)

    window.vo_se_engine = engine
    window.config = config

    if getattr(engine, "lib", None):
        window.statusBar().showMessage("VO-SE Core Engine: Ready")
    else:
        window.statusBar().showMessage("VO-SE Core Engine: Not Found (Offline Mode)")


    def show_main_window():
        if window.isMinimized():
            window.showNormal()
        else:
            window.show()
        window.raise_()
        window.activateWindow()
        window_handle = window.windowHandle()
        if window_handle is not None:
            window_handle.requestActivate()

    def release_startup_frontmost_hint():
        window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, False)
        show_main_window()

    window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    show_main_window()
    QTimer.singleShot(0, show_main_window)
    QTimer.singleShot(300, show_main_window)
    QTimer.singleShot(1200, release_startup_frontmost_hint)

    if is_smoke_test:
        # Signal CI only after Qt has started dispatching events. A marker file
        # works for windowed PyInstaller builds where stdout/stderr may be None.
        marker_path = os.environ.get("VOSE_STARTUP_SMOKE_MARKER", "").strip()
        if marker_path:
            def write_startup_smoke_marker():
                marker_dir = os.path.dirname(os.path.abspath(marker_path))
                os.makedirs(marker_dir, exist_ok=True)
                with open(marker_path, "w", encoding="utf-8") as marker_file:
                    marker_file.write("ready\\n")

            QTimer.singleShot(0, write_startup_smoke_marker)

        if sys.stdout is not None:
            print("[SmokeTest] MainWindow / C++ Engine initialization succeeded.")
        QTimer.singleShot(3000, app.quit)

    result = app.exec()
    config_handler.save_config(config)
    return result


if __name__ == "__main__":
    sys.exit(main())
