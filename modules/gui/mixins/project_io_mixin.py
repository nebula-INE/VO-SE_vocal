# modules/gui/mixins/project_io_mixin.py
"""
VO-SE Vocal — プロジェクト入出力ミックスイン (完全版)

変更点 (vs 旧実装):
  [FIX-1] load_ust_file(): mido 経由 MIDI 処理を廃止し UstParser に完全移行
           → Flags / Vibrato / Modulation / Intensity / Portamento が失われない
  [FIX-2] import_external_project(): .ust 拡張子を検出して load_ust_file() を呼ぶ
  [FIX-3] save_file_dialog_and_save_midi(): プロジェクトを JSON 保存（従来通り）
  [FIX-4] load_json_project(): JSON から NoteEvent を復元し timeline_widget に設定
  [NEW-1] export_as_ust(): 現在のプロジェクトを UTAU .ust 形式で書き出す
"""
from __future__ import annotations

import json
import logging
import math
import multiprocessing
import os
import re
import threading
from typing import Any, Dict, List, Optional, cast
from copy import copy, deepcopy

from PySide6.QtCore import QObject, QRunnable, QThread, QThreadPool, QTimer, QSettings, Signal, Slot
from PySide6.QtWidgets import QFileDialog, QMessageBox, QInputDialog

from modules.data.data_models import NoteEvent, PitchEvent
from modules.data.ust_parser import UstParser, UstConverter
from modules.data.vsqx_parser import parse_vsqx
from modules.data.external_formats import export_svp_json, export_vsqx_xml, parse_svp_json
from modules.audio.master_effects import normalize_effect_chain
from modules.utils.project_autosave import AutosaveError, ProjectAutosaveStore, ProjectAutosaveExport

logger = logging.getLogger(__name__)


def _clone_track_collection(tracks: List[Any]) -> List[Any]:
    """Clone track containers and note lists without recursively copying note trees."""
    snapshots = []
    for track in tracks:
        try:
            track_snapshot = copy(track)
            notes = getattr(track, "notes", None)
            if isinstance(notes, list):
                track_snapshot.notes = list(notes)
            effects = getattr(track, "effects", None)
            if isinstance(effects, list):
                track_snapshot.effects = deepcopy(effects)
            snapshots.append(track_snapshot)
        except Exception:
            logger.exception("トラックの軽量コピーに失敗。deepcopyへフォールバック")
            snapshots.append(deepcopy(track))
    return snapshots


def _resolve_project_mixdown_current_index(window: Any, track_count: int) -> int:
    """Resolve the timeline owner from the visible track selection.

    The selected list row is the UI source of truth. current_track_idx is
    retained as a compatibility fallback for windows without a track list.
    """
    if track_count <= 0:
        return 0

    track_list = getattr(window, "track_list_widget", None)
    current_row = getattr(track_list, "currentRow", None)
    if callable(current_row):
        try:
            selected_value = current_row()
            if isinstance(selected_value, int) and 0 <= selected_value < track_count:
                return selected_value
        except (TypeError, ValueError, RuntimeError):
            pass

    try:
        fallback = int(getattr(window, "current_track_idx", 0))
    except (TypeError, ValueError, OverflowError):
        fallback = 0
    return min(max(fallback, 0), track_count - 1)


def _get_master_effect_chain(window: Any) -> list[dict[str, Any]]:
    """Return the project master chain, never the selected track's chain."""
    mixer = getattr(window, "audio_mixer", None)
    getter = getattr(mixer, "get_effect_chain", None)
    if callable(getter):
        return normalize_effect_chain(getter())

    panel = getattr(window, "effects_panel", None)
    scope_getter = getattr(panel, "get_scope", None)
    if callable(scope_getter) and scope_getter() == "track":
        return []
    panel_getter = getattr(panel, "get_effect_chain", None)
    return normalize_effect_chain(panel_getter() if callable(panel_getter) else [])


def _prepare_project_note(note_data: Dict[str, Any], description: str) -> NoteEvent:
    """Convert and validate a serialized note without accessing any GUI object."""
    if not isinstance(note_data, dict):
        raise ValueError(f"{description} の形式が不正です。")
    note = NoteEvent.from_dict(note_data)
    try:
        raw_note_number = float(note.note_number)
        note_number = int(raw_note_number)
        start_time = float(note.start_time)
        duration = float(note.duration)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{description} の音程・開始位置・長さが不正です。") from exc

    if (
        not math.isfinite(raw_note_number)
        or not raw_note_number.is_integer()
        or not 0 <= note_number <= 127
        or not math.isfinite(start_time)
        or start_time < 0.0
        or not math.isfinite(duration)
        or duration < 0.0
    ):
        raise ValueError(f"{description} の音程・開始位置・長さが範囲外です。")

    note.note_number = note_number
    note.start_time = start_time
    note.duration = duration
    for field_name in (
        "velocity", "vibrato_depth", "vibrato_rate", "formant_shift",
        "onset", "pre_utterance", "overlap",
    ):
        value = getattr(note, field_name, None)
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                f"{description} の {field_name} が数値ではありません。"
            ) from exc
        if not math.isfinite(number):
            raise ValueError(
                f"{description} の {field_name} に無効な数値があります。"
            )
    return note


def _prepare_ust_notes(note_dicts: List[Dict[str, Any]]) -> List[NoteEvent]:
    """Convert UST note dictionaries into models before returning to the GUI thread."""
    notes: List[NoteEvent] = []
    for index, data in enumerate(note_dicts):
        try:
            note = NoteEvent.from_dict(data)
            if data.get("pre_utterance") is not None:
                note.pre_utterance = data["pre_utterance"]
            if data.get("overlap") is not None:
                note.overlap = data["overlap"]
            for key, value in data.items():
                if key.startswith("_ust_"):
                    setattr(note, key, value)
            notes.append(note)
        except Exception as exc:
            logger.warning("UST NoteEvent 変換失敗: %s / note=%d", exc, index + 1)
    return notes


def _prepare_midi_note_tracks(
    note_dicts: List[Dict[str, Any]], tempo_bpm: float = 120.0
) -> Dict[str, Any]:
    notes_by_track: Dict[int, List[NoteEvent]] = {}
    names_by_track: Dict[int, str] = {}
    for note_data in note_dicts:
        track_index = int(note_data.get("_midi_track_index", 0))
        note = NoteEvent.from_dict(note_data)
        notes_by_track.setdefault(track_index, []).append(note)
        name = str(note_data.get("_midi_track_name", "") or "")
        if name:
            names_by_track[track_index] = name
    return {
        "notes_by_track": notes_by_track,
        "names_by_track": names_by_track,
        "note_count": len(note_dicts),
        "tempo_bpm": float(tempo_bpm),
    }


def _prepare_json_note_tracks(data: Dict[str, Any]) -> Dict[str, Any]:
    raw_tracks = data.get("tracks")
    if raw_tracks is not None and not isinstance(raw_tracks, list):
        raise ValueError("tracks は配列である必要があります。")
    if isinstance(raw_tracks, list) and raw_tracks:
        prepared_tracks: List[List[NoteEvent]] = []
        for track_index, raw_track in enumerate(raw_tracks):
            if not isinstance(raw_track, dict):
                raise ValueError(f"Track {track_index + 1} の形式が不正です。")
            raw_notes = raw_track.get("notes", [])
            if not isinstance(raw_notes, list):
                raise ValueError(
                    f"Track {track_index + 1} の notes は配列である必要があります。"
                )
            prepared_tracks.append([
                _prepare_project_note(note_data, f"Track {track_index + 1} / Note {note_index + 1}")
                for note_index, note_data in enumerate(raw_notes)
            ])
        return {"prepared_note_tracks": prepared_tracks, "prepared_legacy_notes": None}

    raw_notes = data.get("notes", [])
    if not isinstance(raw_notes, list):
        raise ValueError("notes は配列である必要があります。")
    prepared_legacy = [
        _prepare_project_note(note_data, f"Note {note_index + 1}")
        for note_index, note_data in enumerate(raw_notes)
    ]
    return {"prepared_note_tracks": None, "prepared_legacy_notes": prepared_legacy}


def _parse_external_project_file(file_path: str) -> Dict[str, Any]:
    """Parse an external project file without touching GUI objects."""
    extension = os.path.splitext(file_path)[1].lower()
    if extension == ".ust":
        project = UstParser().load(file_path)
        note_dicts = UstConverter.to_note_dicts(project)
        return {
            "format": "ust",
            "project": project,
            "note_dicts": note_dicts,
            "prepared_notes": _prepare_ust_notes(note_dicts),
        }
    if extension == ".vsqx":
        return {"format": "vsqx", "project": parse_vsqx(file_path)}
    if extension == ".svp":
        with open(file_path, "r", encoding="utf-8-sig") as handle:
            project = parse_svp_json(handle.read())
        return {"format": "svp", "project": project}
    if extension in {".mid", ".midi"}:
        from modules.data.midi_manager import get_midi_initial_tempo, load_midi_file

        notes = load_midi_file(file_path)
        if notes is None:
            raise ValueError("MIDIファイルを解析できませんでした。")
        initial_tempo = get_midi_initial_tempo(file_path)
        prepared = _prepare_midi_note_tracks(notes, tempo_bpm=initial_tempo)
        return {"format": "midi", "notes": notes, **prepared}
    if extension == ".vos":
        from modules.utils.vos_archive import read_vos_project

        data = read_vos_project(file_path)
        prepared = _prepare_json_note_tracks(data)
        return {"format": "json", "data": data, **prepared}
    if extension in {".json", ".vose"}:
        with open(file_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise ValueError("プロジェクトJSONのルートはオブジェクトである必要があります。")
        prepared = _prepare_json_note_tracks(data)
        return {"format": "json", "data": data, **prepared}
    raise ValueError(f"対応していない形式です: {extension}")


class _VoiceBankImportWorker(QThread):
    """Download, safely install and inspect a voicebank without blocking the GUI."""

    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, manager: Any, source_path: str, source_type: str = "local", parent=None):
        super().__init__(parent)
        self.manager = manager
        self.source_path = source_path
        self.source_type = source_type
        self.done = threading.Event()

    def run(self) -> None:
        temporary_path = None
        try:
            zip_path = self.source_path
            if self.source_type == "url":
                from urllib.parse import urlparse
                from urllib.request import urlretrieve
                import tempfile

                parsed = urlparse(self.source_path)
                if parsed.scheme not in ("http", "https"):
                    raise ValueError(f"未対応のURLスキームです: {parsed.scheme}")
                with tempfile.NamedTemporaryFile(delete=False, suffix=".zip") as handle:
                    temporary_path = handle.name
                urlretrieve(self.source_path, temporary_path)
                zip_path = temporary_path

            install = getattr(self.manager, "install_voice_from_zip", None)
            if not callable(install):
                raise RuntimeError("音源マネージャーにZIPインストール機能がありません。")
            installed_name = install(zip_path)
            if not installed_name:
                raise RuntimeError("音源のインストール結果を取得できませんでした。")

            # install_voice_from_zip() already refreshes VoiceManager.voices.
            # Avoid running the full recursive scan a second time here.
            voices = dict(getattr(self.manager, "voices", {}) or {})
            voice_record = voices.get(str(installed_name))
            if isinstance(voice_record, dict):
                voice_path = str(voice_record.get("path", "") or "")
            else:
                voice_path = str(voice_record or "")
            if not voice_path or not os.path.isdir(voice_path):
                scan = getattr(self.manager, "scan_voices", None)
                if callable(scan):
                    scanned = scan()
                    if isinstance(scanned, dict):
                        voices = dict(scanned)
                voice_record = voices.get(str(installed_name))
                if isinstance(voice_record, dict):
                    voice_path = str(voice_record.get("path", "") or "")
                else:
                    voice_path = str(voice_record or "")
            if not voice_path or not os.path.isdir(voice_path):
                raise RuntimeError(
                    f"インストール済み音源の保存先が見つかりません: {installed_name}"
                )

            # Optional ONNX model initialization can also be expensive. Keep it
            # off the GUI thread and only pass the prepared Python object back.
            from modules.gui.aural_engine import AuralAIEngine
            from modules.gui.shared import DynamicsAIEngine

            aural_model = os.path.join(voice_path, "aural_dynamics.onnx")
            standard_model = os.path.join(voice_path, "model.onnx")
            if os.path.isfile(aural_model):
                dynamics_ai = AuralAIEngine()
                load_model = getattr(dynamics_ai, "load_model", None)
                if callable(load_model):
                    load_model(aural_model)
                engine_message = "上位Auralモデル"
            elif os.path.isfile(standard_model):
                dynamics_ai = DynamicsAIEngine()
                load_model = getattr(dynamics_ai, "load_model", None)
                if callable(load_model):
                    load_model(standard_model)
                engine_message = "標準Dynamicsモデル"
            else:
                dynamics_ai = AuralAIEngine()
                engine_message = "汎用Auralエンジン"

            self.completed.emit({
                "name": str(installed_name),
                "voice_path": voice_path,
                "voices": voices,
                "dynamics_ai": dynamics_ai,
                "engine_message": engine_message,
            })
        except MemoryError:
            logger.exception("音源ZIPのバックグラウンド処理でメモリ不足が発生")
            self.failed.emit(
                "音源ZIPの処理中にメモリ不足が発生しました。"
                "空きメモリを確保してから再試行してください。"
            )
        except Exception as exc:
            logger.exception("音源ZIPのバックグラウンドインストールに失敗")
            self.failed.emit(str(exc) or exc.__class__.__name__)
        finally:
            if temporary_path:
                try:
                    if os.path.exists(temporary_path):
                        os.remove(temporary_path)
                except OSError:
                    logger.warning("一時ZIPを削除できません: %s", temporary_path)
            self.done.set()


class _ExternalProjectLoadSignals(QObject):
    completed = Signal(str, object)
    failed = Signal(str, str)


class _GoogleDriveActionWorker(QThread):
    """Run desktop OAuth and Google Drive I/O away from the Qt GUI thread."""

    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, action, parent=None):
        super().__init__(parent)
        self.action = action

    def run(self) -> None:
        try:
            self.completed.emit(self.action())
        except Exception as exc:
            logger.exception("Google Drive操作に失敗しました")
            self.failed.emit(str(exc) or exc.__class__.__name__)


class _GoogleDriveActionBridge(QObject):
    """Deliver worker results to the owning window's Qt thread."""

    def __init__(self, owner, title: str, on_success, parent=None):
        super().__init__(parent)
        self.owner = owner
        self.title = title
        self.on_success = on_success

    @Slot(object)
    def handle_completed(self, result) -> None:
        try:
            self.on_success(result)
        except Exception as exc:
            logger.exception("Google Drive結果の画面反映に失敗しました")
            QMessageBox.warning(self.owner, self.title, str(exc) or exc.__class__.__name__)

    @Slot(str)
    def handle_failed(self, message: str) -> None:
        QMessageBox.warning(self.owner, self.title, message)

    @Slot()
    def handle_finished(self) -> None:
        self.owner._google_drive_worker = None
        self.owner._google_drive_bridge = None
        self.deleteLater()


class _ExternalProjectLoadWorker(QRunnable):
    """Run potentially expensive parsing outside the Qt GUI thread."""

    def __init__(self, file_path: str) -> None:
        super().__init__()
        self.file_path = file_path
        self.signals = _ExternalProjectLoadSignals()
        self.done = threading.Event()

    def run(self) -> None:
        try:
            payload = _parse_external_project_file(self.file_path)
            self.signals.completed.emit(self.file_path, payload)
        except Exception as exc:
            logger.exception("外部プロジェクトのバックグラウンド解析に失敗: %s", self.file_path)
            self.signals.failed.emit(self.file_path, str(exc))
        finally:
            self.done.set()


# UST 書き出し時のデフォルト解像度 (ticks/beat)
_TICKS_PER_BEAT = 480



class _ProjectMixdownWorker(QThread):
    """Render vocal tracks and create one project-wide WAV outside the GUI thread."""

    progress = Signal(int, str)
    completed = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        engine: Any,
        tracks: List[Any],
        parameters: Dict[str, Any],
        tempo: float,
        output_path: str,
        mode_flag: int = 0,
        parent=None,
        effect_chain: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        super().__init__(parent)
        self.engine = engine
        self.tracks = tracks
        self.parameters = parameters
        self.tempo = float(tempo)
        self.output_path = output_path
        self.mode_flag = int(mode_flag)
        self.effect_chain = normalize_effect_chain(effect_chain or [])
        self._cancel_event = threading.Event()
        self._native_progress_context = None

    def request_cancel(self) -> None:
        self._cancel_event.set()

    @Slot()
    def run(self) -> None:
        import tempfile

        try:
            from modules.audio.vo_se_engine import VO_SE_Engine
            from modules.audio.vo_se_engine_patch import voice_library_transaction
            if isinstance(self.engine, VO_SE_Engine):
                from modules.audio.vo_se_engine_patch import ensure_desktop_export_ready
                ensure_desktop_export_ready(self.engine)

            export_v2 = getattr(self.engine, "export_to_wav_v2", None)
            vocal_jobs = [
                (index, track)
                for index, track in enumerate(self.tracks)
                if str(getattr(track, "track_type", "vocal")).lower() == "vocal"
                and bool(getattr(track, "notes", []) or [])
            ]
            total_vocals = max(1, len(vocal_jobs))
            solo_tracks = [
                str(getattr(track, "name", f"Track {index + 1}"))
                for index, track in enumerate(self.tracks)
                if bool(getattr(track, "is_solo", False))
            ]
            if solo_tracks:
                # Solo is intentionally shared with live mixer behavior. Make
                # this visible so a one-track mix is not mistaken for a failed
                # multi-track export.
                self.progress.emit(
                    0,
                    "Solo有効: " + ", ".join(solo_tracks) + " のみを書き出します",
                )

            with tempfile.TemporaryDirectory(prefix="vose_project_mixdown_") as temp_dir:
                for job_index, (track_index, track) in enumerate(vocal_jobs):
                    if self._cancel_event.is_set():
                        raise RuntimeError("プロジェクトのミックスダウンがキャンセルされました。")
                    if not callable(export_v2):
                        raise RuntimeError(
                            "ボーカルトラックの書き出しに必要な export_to_wav_v2 がありません。"
                        )

                    track_name = str(getattr(track, "name", f"Vocal {track_index + 1}"))
                    self._native_progress_context = {
                        "offset": job_index,
                        "total": total_vocals,
                        "message": f"{track_name} を個別レンダリング中...",
                    }
                    self.progress.emit(
                        int(job_index * 65 / total_vocals),
                        f"{track_name} を個別レンダリング中...",
                    )
                    vocal_path = os.path.join(temp_dir, f"vocal_track_{track_index:03d}.wav")

                    def report_vocal_progress(percent: int, offset: int = job_index) -> None:
                        local = max(0, min(100, int(percent)))
                        overall = int(((offset + local / 100.0) / total_vocals) * 65)
                        self.progress.emit(
                            overall,
                            f"{track_name} を個別レンダリング中...",
                        )

                    # Note objects can be numerous and may be modified by render
                    # preparation. Snapshot them here so deepcopy never blocks
                    # the GUI thread that requested the project export.
                    notes_snapshot = deepcopy(
                        list(getattr(track, "notes", []) or [])
                    )
                    with voice_library_transaction(
                        self.engine,
                        str(getattr(track, "_voicebank_render_path", "") or ""),
                    ):
                        result = export_v2(
                            notes_snapshot,
                            self.parameters,
                            vocal_path,
                            mode_flag=self.mode_flag,
                            progress_callback=report_vocal_progress,
                            cancel_check=self._cancel_event.is_set,
                            tempo_bpm=self.tempo,
                        )
                    self._native_progress_context = None
                    # Some renderers signal cancellation by returning None.
                    # Check the event before classifying a missing path as a
                    # render failure, so the UI reports a normal cancellation.
                    if self._cancel_event.is_set():
                        raise RuntimeError(
                            "プロジェクトのミックスダウンがキャンセルされました。"
                        )
                    if not isinstance(result, (str, bytes, os.PathLike)):
                        raise RuntimeError(f"「{track_name}」のWAV生成パスが不正です。")
                    if not result:
                        raise RuntimeError(f"「{track_name}」のWAV生成に失敗しました。")
                    rendered_path = os.path.abspath(os.fsdecode(os.fspath(result)))
                    if not os.path.isfile(rendered_path):
                        raise RuntimeError(f"「{track_name}」のWAVが生成されませんでした。")
                    # AudioMixer resolves playback_path before audio_path.
                    track.playback_path = rendered_path

                if self._cancel_event.is_set():
                    raise RuntimeError("プロジェクトのミックスダウンがキャンセルされました。")

                from modules.audio.project_mixdown import mixdown_tracks_to_wav

                self.progress.emit(70, "全トラックを共通タイムラインで合成中...")
                result_path = mixdown_tracks_to_wav(
                    self.tracks,
                    self.output_path,
                    sample_rate=44100,
                    block_size=65536,
                    progress_callback=lambda percent: self.progress.emit(
                        70 + int(max(0, min(100, int(percent))) * 0.29),
                        "全トラックを共通タイムラインで合成中...",
                    ),
                    cancel_check=self._cancel_event.is_set,
                    effect_chain=self.effect_chain,
                )
                self.completed.emit(result_path)
        except Exception as exc:
            logger.exception("プロジェクト全体のWAVミックスダウンに失敗しました")
            self.failed.emit(str(exc))

class ProjectIOMixin:
    """
    MainWindow に mix-in して使うファイル入出力クラス。
    self は MainWindow インスタンスとして扱われるが、
    型チェックの複雑さを避けるため self: Any でアノテートする。
    """

    # ------------------------------------------------------------------
    # プロジェクト全体のUndo/Redo
    # ------------------------------------------------------------------

    def _capture_project_edit_state(self: Any) -> Dict[str, Any]:
        """ファイル読み込み前後のプロジェクト状態を履歴用に取得する。"""
        timeline = getattr(self, "timeline_widget", None)
        graph = getattr(self, "graph_editor_widget", None)
        tempo = float(getattr(timeline, "tempo", 120.0))
        track_snapshots = _clone_track_collection(
            list(getattr(self, "tracks", []) or [])
        )

        raw_graph_parameters = getattr(graph, "all_parameters", {}) or {}
        graph_parameter_snapshot = {
            name: list(values) if isinstance(values, list) else copy(values)
            for name, values in raw_graph_parameters.items()
        } if isinstance(raw_graph_parameters, dict) else deepcopy(raw_graph_parameters)

        return {
            "tracks": track_snapshots,
            "current_track_idx": int(getattr(self, "current_track_idx", 0)),
            "tempo": tempo,
            "graph_tempo": float(getattr(graph, "tempo", tempo)),
            "graph_parameters": graph_parameter_snapshot,
            "current_playback_time": float(getattr(self, "current_playback_time", 0.0)),
            # Desktop currently uses one active singer for all vocal tracks.
            # Persist that identity so reopening a project restores the same voice.
            "current_voice_id": str(getattr(self, "current_voice_id", "NONE") or "NONE"),
            "current_voice": str(getattr(self, "current_voice", "未選択") or "未選択"),
            "current_project_path": str(getattr(self, "current_project_path", "") or ""),
            "effect_chain": _get_master_effect_chain(self),
        }

    def _restore_project_edit_state(self: Any, state: Dict[str, Any]) -> None:
        """ファイル読み込みのUndo/Redoでプロジェクト状態を完全に復元する。"""
        self.tracks = deepcopy(state.get("tracks", []))
        if self.tracks:
            requested_idx = int(state.get("current_track_idx", 0))
            self.current_track_idx = min(max(requested_idx, 0), len(self.tracks) - 1)
        else:
            self.current_track_idx = 0

        tempo = float(state.get("tempo", 120.0))
        timeline = getattr(self, "timeline_widget", None)
        if timeline is not None:
            timeline.tempo = tempo
            notes = self.tracks[self.current_track_idx].notes if self.tracks else []
            if hasattr(timeline, "set_notes"):
                timeline.set_notes(notes)
            else:
                timeline.notes_list = list(notes)
            timeline.update()

        graph = getattr(self, "graph_editor_widget", None)
        if graph is not None:
            graph.tempo = float(state.get("graph_tempo", tempo))
            graph_parameters = deepcopy(state.get("graph_parameters", {}))
            if hasattr(graph, "_restore_parameters_snapshot"):
                graph._restore_parameters_snapshot(graph_parameters)
            else:
                graph.all_parameters = graph_parameters
                if hasattr(graph, "parameters_changed"):
                    graph.parameters_changed.emit(graph.all_parameters)
            graph.update()

        tempo_input = getattr(self, "tempo_input", None)
        if tempo_input is not None:
            tempo_input.blockSignals(True)
            tempo_input.setText(str(tempo))
            tempo_input.blockSignals(False)

        # Undo/Redo 後も合成エンジン側のテンポを UI と一致させる。
        engine = getattr(self, "vo_se_engine", None)
        set_tempo = getattr(engine, "set_tempo", None)
        if callable(set_tempo):
            set_tempo(tempo)

        self.current_project_path = str(state.get("current_project_path", "") or "")
        audio_mixer = getattr(self, "audio_mixer", None)
        restore_tracks = getattr(audio_mixer, "restore_tracks_preserving_sources", None)
        if callable(restore_tracks):
            restore_tracks(self.tracks)
        effect_chain = normalize_effect_chain(state.get("effect_chain", []))
        effects_panel = getattr(self, "effects_panel", None)
        set_panel_chain = getattr(effects_panel, "set_effect_chain", None)
        if callable(set_panel_chain):
            set_panel_chain(effect_chain)
        set_mixer_chain = getattr(audio_mixer, "set_effect_chain", None)
        if callable(set_mixer_chain):
            set_mixer_chain(effect_chain)
        sync_effect_panel = getattr(self, "_sync_effect_panel_to_active_target", None)
        if callable(sync_effect_panel):
            sync_effect_panel()
        self.current_playback_time = float(state.get("current_playback_time", 0.0))
        set_time = getattr(self, "_set_transport_time", None)
        if callable(set_time):
            set_time(self.current_playback_time)

        refresh = getattr(self, "refresh_track_list_ui", None)
        if callable(refresh):
            refresh()
        sync_strips = getattr(self, "_sync_track_strips", None)
        if callable(sync_strips):
            sync_strips()

        voice_id = state.get("current_voice_id")
        voice_name = state.get("current_voice", "未選択")
        if not self._apply_project_voice_selection(voice_id, voice_name):
            status_bar = getattr(self, "statusBar", lambda: None)()
            if status_bar is not None:
                status_bar.showMessage(
                    "保存されていた音源が見つからないため、現在の音源を維持しました。",
                    5000,
                )

        self.update_scrollbar_range() if callable(
            getattr(self, "update_scrollbar_range", None)
        ) else None

    def _apply_project_voice_selection(
        self: Any,
        voice_id: Any,
        display_name: Any = "",
    ) -> bool:
        """Restore a project singer only when its stable gallery ID is available."""
        if voice_id is None:
            # Older project files did not store singer identity.
            return True
        if not isinstance(voice_id, str):
            return False

        name = display_name if isinstance(display_name, str) else ""
        if voice_id.strip() in {"", "NONE"}:
            self.current_voice_id = "NONE"
            self.current_voice = name or "未選択"
            gallery = getattr(self, "voice_gallery", None)
            cards = getattr(gallery, "cards", {}) if gallery is not None else {}
            for card in cards.values():
                setter = getattr(card, "set_selected", None)
                if callable(setter):
                    setter(False)
            combo = getattr(self, "character_selector", None)
            if combo is not None:
                combo.blockSignals(True)
                combo.setCurrentIndex(-1)
                combo.blockSignals(False)
            return True

        gallery = getattr(self, "voice_gallery", None)
        cards = getattr(gallery, "cards", {}) if gallery is not None else {}
        card = cards.get(voice_id) if isinstance(cards, dict) else None
        if card is not None and not bool(getattr(card, "is_recruiting", False)):
            card_name = str(getattr(card, "display_name", name) or name)
            select_card = getattr(gallery, "on_card_clicked", None)
            if callable(select_card):
                previous_suppression = bool(getattr(self, "_suppress_track_voice_assignment", False))
                self._suppress_track_voice_assignment = True
                try:
                    select_card(card_name, voice_id)
                finally:
                    self._suppress_track_voice_assignment = previous_suppression
                return True

        combo = getattr(self, "character_selector", None)
        if combo is not None:
            index = combo.findData(voice_id)
            if index >= 0:
                resolved_name = str(combo.itemText(index))
                on_voice_changed = getattr(self, "on_voice_changed", None)
                if callable(on_voice_changed):
                    previous_suppression = bool(getattr(self, "_suppress_track_voice_assignment", False))
                    self._suppress_track_voice_assignment = True
                    try:
                        on_voice_changed(resolved_name, voice_id)
                    finally:
                        self._suppress_track_voice_assignment = previous_suppression
                    combo.blockSignals(True)
                    combo.setCurrentIndex(index)
                    combo.blockSignals(False)
                    return True
        return False

    def _record_project_state_edit(
        self: Any,
        before_state: Dict[str, Any],
        after_state: Dict[str, Any],
        description: str,
    ) -> None:
        """既に適用済みのプロジェクト変更をUndo履歴へ登録する。"""
        if before_state == after_state:
            return
        history = getattr(self, "history", None)
        if history is None:
            return

        from modules.gui.main_window import EditCommand

        history.push(EditCommand(
            lambda: self._restore_project_edit_state(after_state),
            lambda: self._restore_project_edit_state(before_state),
            description,
        ))

    def _apply_project_tempo(self: Any, tempo: float) -> float:
        """Apply one project tempo consistently to the timeline, graph, control and engine."""
        value = float(tempo)
        if not math.isfinite(value) or value <= 0.0:
            raise ValueError("プロジェクトのテンポが不正です。")
        timeline = getattr(self, "timeline_widget", None)
        if timeline is not None:
            timeline.tempo = value
            update = getattr(timeline, "update", None)
            if callable(update):
                update()
        graph = getattr(self, "graph_editor_widget", None)
        if graph is not None:
            graph.tempo = value
            update = getattr(graph, "update", None)
            if callable(update):
                update()
        tempo_input = getattr(self, "tempo_input", None)
        if tempo_input is not None:
            tempo_input.blockSignals(True)
            tempo_input.setText(f"{value:.15g}")
            tempo_input.blockSignals(False)
        tempo_spinbox = getattr(self, "tempo_spinbox", None)
        if tempo_spinbox is not None and tempo_input is None:
            tempo_spinbox.setValue(value)
        engine = getattr(self, "vo_se_engine", None)
        set_tempo = getattr(engine, "set_tempo", None)
        if callable(set_tempo):
            set_tempo(value)
        update_scrollbar = getattr(self, "update_scrollbar_range", None)
        if callable(update_scrollbar):
            update_scrollbar()
        return value

    def _sync_voice_selection_from_path(self: Any, voice_path: str) -> bool:
        """Reflect a UST VoiceDir in the gallery, or clear a stale unrelated selection."""
        normalized_path = os.path.normcase(os.path.realpath(voice_path))
        gallery = getattr(self, "voice_gallery", None)
        cards = getattr(gallery, "cards", {}) if gallery is not None else {}
        if isinstance(cards, dict):
            for voice_id, card in cards.items():
                if str(voice_id).startswith("__"):
                    continue
                try:
                    matches = os.path.normcase(os.path.realpath(str(voice_id))) == normalized_path
                except (OSError, TypeError, ValueError):
                    matches = False
                if matches:
                    display_name = str(getattr(card, "display_name", "") or "")
                    select_card = getattr(gallery, "on_card_clicked", None)
                    if callable(select_card):
                        select_card(display_name, str(voice_id))
                        return True
        # UST may refer to an external folder not yet registered in the gallery.
        if isinstance(cards, dict):
            for card in cards.values():
                setter = getattr(card, "set_selected", None)
                if callable(setter):
                    setter(False)
        self.current_voice_id = "NONE"
        self.current_voice = os.path.basename(os.path.normpath(voice_path)) or "外部音源"
        combo = getattr(self, "character_selector", None)
        if combo is not None:
            combo.blockSignals(True)
            combo.setCurrentIndex(-1)
            combo.blockSignals(False)
        return False

    # ------------------------------------------------------------------
    # UST 読み込み
    # ------------------------------------------------------------------

    def load_ust_file(
        self: Any,
        file_path: str,
        parsed_project: Any = None,
        parsed_note_dicts: Optional[List[Dict[str, Any]]] = None,
        prepared_notes: Optional[List[NoteEvent]] = None,
    ) -> bool:
        """
        .ust ファイルをネイティブパーサーで読み込み、
        タイムラインに反映する。

        Args:
            file_path: .ust ファイルのパス

        Returns:
            True なら成功
        """
        try:
            before_state = self._capture_project_edit_state()
            project = parsed_project if parsed_project is not None else UstParser().load(file_path)
            note_dicts = (
                parsed_note_dicts
                if parsed_note_dicts is not None
                else UstConverter.to_note_dicts(project)
            )

            # UST の VoiceDir を解決し、実在する音源なら読み込み時点で
            # エンジンの音源ライブラリを切り替える。%VOICE% のような
            # UTAU側プレースホルダや存在しないパスは現在の音源を維持する。
            voice_dir = str(project.voice_dir or "").strip()
            if voice_dir and voice_dir.upper() not in {"%VOICE%", "%VOICE"}:
                if not os.path.isabs(voice_dir):
                    voice_dir = os.path.abspath(
                        os.path.join(os.path.dirname(os.path.abspath(file_path)), voice_dir)
                    )
                if os.path.isdir(voice_dir):
                    engine = getattr(self, "vo_se_engine", None)
                    set_voice_library = getattr(engine, "set_voice_library", None)
                    if callable(set_voice_library):
                        try:
                            set_voice_library(voice_dir)
                            self._sync_voice_selection_from_path(voice_dir)
                            logger.info("UST VoiceDir を音源ライブラリへ適用: %s", voice_dir)
                        except Exception as exc:
                            logger.warning("UST VoiceDir の適用に失敗: %s", exc)
                    else:
                        logger.debug("vo_se_engine.set_voice_library が利用できないため VoiceDir を無視")
                else:
                    logger.warning("UST VoiceDir が存在しません: %s", voice_dir)

            if not note_dicts:
                self.statusBar().showMessage("UST: ノートが見つかりませんでした。")
                return False

            # Worker で変換済みならそのまま使用し、旧呼び出しは互換変換する。
            if prepared_notes is not None:
                notes = list(prepared_notes)
            else:
                notes = _prepare_ust_notes(note_dicts)


            # 現在のトラックにも実データを同期する。
            tracks = list(getattr(self, "tracks", []) or [])
            current_idx = int(getattr(self, "current_track_idx", 0))
            if 0 <= current_idx < len(tracks):
                tracks[current_idx].notes = list(notes)

            if hasattr(self, "timeline_widget") and self.timeline_widget is not None:
                if hasattr(self.timeline_widget, "set_notes"):
                    self.timeline_widget.set_notes(notes)
                elif hasattr(self.timeline_widget, "notes_list"):
                    self.timeline_widget.notes_list = notes
                    if hasattr(self.timeline_widget, "update"):
                        self.timeline_widget.update()
            self._apply_project_tempo(float(project.tempo))

            self.statusBar().showMessage(
                f"UST 読み込み完了: {len(notes)} ノート / Tempo {project.tempo:.1f} BPM"
            )
            logger.info(
                "UST ロード: %d ノート, Tempo=%.1f (%s)",
                len(notes), project.tempo, os.path.basename(file_path)
            )
            self._record_project_state_edit(
                before_state,
                self._capture_project_edit_state(),
                "UST読み込み",
            )
            return True

        except FileNotFoundError:
            self.statusBar().showMessage(f"ファイルが見つかりません: {file_path}")
            return False
        except Exception as exc:
            logger.exception("UST 読み込みエラー: %s", exc)
            QMessageBox.critical(self, "読み込みエラー", f"UST の読み込みに失敗しました:\n{exc}")
            return False

    # ------------------------------------------------------------------
    # 外部プロジェクト読み込みのディスパッチャー
    # ------------------------------------------------------------------

    def import_external_project(self: Any) -> None:
        """ファイル選択後、解析をワーカースレッドで実行してからUIへ反映する。"""
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "プロジェクトを開く",
            "",
            "対応ファイル (*.vos *.ust *.vsqx *.svp *.mid *.midi *.json *.vose);;"
            "UTAU プロジェクト (*.ust);;"
            "Vocaloid プロジェクト (*.vsqx);;"
            "Synthesizer V プロジェクト (*.svp);;"
            "MIDI ファイル (*.mid *.midi);;"
            "VO-SE プロジェクト (*.vos *.vose *.json);;"
            "JSON ファイル (*.json)",
        )
        if file_path:
            self.load_external_project_async(file_path)

    def load_external_project_async(self: Any, file_path: str) -> bool:
        """Load a known project path asynchronously; suitable for menus and drag/drop."""
        if not file_path:
            return False
        extension = os.path.splitext(file_path)[1].lower()
        if extension not in {".vos", ".ust", ".vsqx", ".svp", ".mid", ".midi", ".json", ".vose"}:
            self.statusBar().showMessage(
                f"未対応のファイル形式です: {extension}", 4000
            )
            return False

        worker = getattr(self, "_project_load_worker", None)
        if worker is not None:
            self.statusBar().showMessage(
                "別のファイルを読み込み中です。完了してから次のファイルを開いてください。",
                4000,
            )
            return False

        self._project_load_worker = _ExternalProjectLoadWorker(file_path)
        self._project_load_worker.signals.completed.connect(
            self._on_external_project_loaded
        )
        self._project_load_worker.signals.failed.connect(
            self._on_external_project_load_failed
        )
        self.statusBar().showMessage(
            f"ファイルを解析中: {os.path.basename(file_path)}", 0
        )
        QThreadPool.globalInstance().start(self._project_load_worker)
        return True

    @Slot(str, object)
    def _on_external_project_loaded(self: Any, file_path: str, payload: object) -> None:
        self._project_load_worker = None
        if not isinstance(payload, dict):
            self._on_external_project_load_failed(
                file_path, "ファイル解析結果が不正です。"
            )
            return

        file_format = payload.get("format")
        try:
            if file_format == "ust":
                self.load_ust_file(
                    file_path,
                    parsed_project=payload.get("project"),
                    parsed_note_dicts=payload.get("note_dicts"),
                    prepared_notes=payload.get("prepared_notes"),
                )
            elif file_format == "vsqx":
                self._load_vsqx(
                    file_path,
                    parsed_project=payload.get("project"),
                )
            elif file_format == "svp":
                self._load_svp(
                    file_path,
                    parsed_project=payload.get("project"),
                )
            elif file_format == "midi":
                self.load_midi_file_from_path(
                    file_path,
                    parsed_notes=payload.get("notes"),
                    prepared_note_tracks=payload,
                )
            elif file_format == "json":
                self.load_json_project(
                    file_path,
                    parsed_data=payload.get("data"),
                    prepared_note_tracks=payload.get("prepared_note_tracks"),
                    prepared_legacy_notes=payload.get("prepared_legacy_notes"),
                )
            else:
                raise ValueError(f"不明なファイル形式です: {file_format}")
        except Exception as exc:
            logger.exception("解析済みプロジェクトの反映に失敗: %s", file_path)
            self._on_external_project_load_failed(file_path, str(exc))

    @Slot(str, str)
    def _on_external_project_load_failed(
        self: Any, file_path: str, error_message: str
    ) -> None:
        self._project_load_worker = None
        logger.error("プロジェクト読み込み失敗 (%s): %s", file_path, error_message)
        self.statusBar().showMessage(
            f"読み込み失敗: {os.path.basename(file_path)}", 6000
        )
        QMessageBox.critical(
            self,
            "読み込みエラー",
            f"{os.path.basename(file_path)} を読み込めませんでした。\n{error_message}",
        )

    # ------------------------------------------------------------------
    # Synthesizer V / VOCALOID project export
    # ------------------------------------------------------------------

    def _active_export_snapshot(self: Any) -> tuple[str, float, List[Any]]:
        timeline = getattr(self, "timeline_widget", None)
        if timeline is None:
            raise RuntimeError("タイムラインが初期化されていません。")
        notes = list(getattr(timeline, "notes_list", []) or [])
        if not notes:
            raise ValueError("書き出すノートがありません。")
        tempo = float(getattr(timeline, "tempo", 120.0) or 120.0)
        project_path = str(getattr(self, "current_project_path", "") or "")
        project_name = os.path.splitext(os.path.basename(project_path))[0] or "VO-SE Vocal"
        return project_name, tempo, notes

    def export_as_svp(self: Any) -> bool:
        """Export the current vocal track as a Synthesizer V .svp project."""
        try:
            project_name, tempo, notes = self._active_export_snapshot()
            file_path, _ = QFileDialog.getSaveFileName(
                self, "Synthesizer V として書き出す",
                f"{project_name}.svp", "Synthesizer V Project (*.svp)"
            )
            if not file_path:
                return False
            if not file_path.lower().endswith(".svp"):
                file_path += ".svp"
            payload = export_svp_json(project_name, tempo, notes)
            with open(file_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
            self.statusBar().showMessage(
                f"SVP 書き出し完了: {os.path.basename(file_path)}", 5000
            )
            return True
        except Exception as exc:
            logger.exception("SVP 書き出しエラー: %s", exc)
            QMessageBox.critical(
                self, "SVP 書き出しエラー",
                f"Synthesizer V プロジェクトの書き出しに失敗しました:\n{exc}"
            )
            return False

    def export_as_vsqx(self: Any) -> bool:
        """Export the current vocal track as a VOCALOID4 .vsqx project."""
        try:
            project_name, tempo, notes = self._active_export_snapshot()
            file_path, _ = QFileDialog.getSaveFileName(
                self, "VOCALOID として書き出す",
                f"{project_name}.vsqx", "VOCALOID4 Project (*.vsqx)"
            )
            if not file_path:
                return False
            if not file_path.lower().endswith(".vsqx"):
                file_path += ".vsqx"
            payload = export_vsqx_xml(project_name, tempo, notes)
            with open(file_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
            self.statusBar().showMessage(
                f"VSQX 書き出し完了: {os.path.basename(file_path)}", 5000
            )
            return True
        except Exception as exc:
            logger.exception("VSQX 書き出しエラー: %s", exc)
            QMessageBox.critical(
                self, "VSQX 書き出しエラー",
                f"VOCALOID プロジェクトの書き出しに失敗しました:\n{exc}"
            )
            return False

    # ------------------------------------------------------------------
    # UST 書き出し
    # ------------------------------------------------------------------

    def export_as_ust(self: Any) -> None:
        """
        現在のプロジェクトを .ust 形式で書き出す。
        ビブラート・強度・フラグは NoteEvent の _ust_* 拡張フィールドから復元する。

        [テンポ対応]
        各ノートに `_ust_tempo` 属性があればその値を優先し、無ければ
        timeline_widget.tempo を使う。テンポが変化する位置には Tempo= 行を
        挿入し、ticks もそのノート自身のテンポで逆算する。
        """
        if not hasattr(self, "timeline_widget") or self.timeline_widget is None:
            return

        notes_list = getattr(self.timeline_widget, "notes_list", [])
        if not notes_list:
            self.statusBar().showMessage("書き出すノートがありません。")
            return

        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "UST として書き出す",
            "output.ust",
            "UTAU プロジェクト (*.ust)",
        )
        if not file_path:
            return

        try:
            default_tempo = float(
                getattr(getattr(self, "timeline_widget", None), "tempo", 120.0)
            )

            # ---- ヘッダー [#SETTING] の Tempo 決定 ----
            # UTAU の慣例に合わせ、最初のノートの _ust_tempo を優先採用する。
            # (_ust_tempo が無いノートしか無い場合は timeline_widget.tempo)
            first_note_tempo = float(
                getattr(notes_list[0], "_ust_tempo", None) or default_tempo
            )

            lines: List[str] = [
                "[#VERSION]",
                "UST Version 1.2",
                "[#SETTING]",
                f"Tempo={first_note_tempo:.2f}",
                "Tracks=1",
                "ProjectName=VO-SE Export",
                "VoiceDir=%voice%",
                "OutFile=output.wav",
                "CacheDir=cache",
                "Tool1=utau.exe",
                "Mode2=True",
                "",
            ]

            # 直前に出力した Tempo= を追跡（同じ値を繰り返さないため）
            current_tempo: Optional[float] = first_note_tempo

            timeline_cursor_sec = 0.0
            section_index = 0

            for note_index, note in enumerate(notes_list):
                # UST is a sequential format. Recreate gaps as explicit R blocks
                # because desktop import no longer represents rests as piano-roll
                # NoteEvents.
                try:
                    note_start_sec = float(getattr(note, "start_time", timeline_cursor_sec))
                except (TypeError, ValueError):
                    note_start_sec = timeline_cursor_sec
                if not math.isfinite(note_start_sec) or note_start_sec < 0.0:
                    note_start_sec = timeline_cursor_sec

                if note_start_sec > timeline_cursor_sec + 1e-6:
                    rest_tempo = current_tempo or first_note_tempo
                    gap_sec = note_start_sec - timeline_cursor_sec
                    gap_ticks = int(round(gap_sec * rest_tempo * _TICKS_PER_BEAT / 60.0))
                    if gap_ticks > 0:
                        rest_section_id = f"{section_index:04X}"
                        lines += [
                            f"[#{rest_section_id}]",
                            f"Length={gap_ticks}",
                            "Lyric=R",
                            "NoteNum=60",
                            "",
                        ]
                        section_index += 1
                    # Anchor the next note to its actual absolute position. The
                    # one-tick rounding above must not accumulate across many gaps.
                    timeline_cursor_sec = note_start_sec

                # ---- このノート自身のテンポを決定 ----
                note_tempo = float(
                    getattr(note, "_ust_tempo", None) or default_tempo
                )

                # ---- そのノートのテンポで秒 → ticks へ逆変換 ----
                duration_sec = float(getattr(note, "duration", 0.5))
                if not math.isfinite(duration_sec) or duration_sec <= 0.0:
                    duration_sec = 60.0 / (max(note_tempo, 1.0) * _TICKS_PER_BEAT)

                tie_sections = list(
                    getattr(note, "_ust_tie_sections", None) or []
                )
                had_tie_metadata = bool(tie_sections)
                try:
                    base_duration_sec = float(
                        getattr(note, "_ust_base_duration", duration_sec)
                    )
                except (TypeError, ValueError):
                    base_duration_sec = duration_sec
                if not math.isfinite(base_duration_sec) or base_duration_sec <= 0.0:
                    base_duration_sec = duration_sec

                try:
                    base_length_ticks = int(
                        getattr(
                            note,
                            "_ust_base_length_ticks",
                            max(1, round(
                                base_duration_sec * note_tempo
                                * _TICKS_PER_BEAT / 60.0
                            )),
                        )
                    )
                except (TypeError, ValueError, OverflowError):
                    base_length_ticks = max(1, round(
                        base_duration_sec * note_tempo
                        * _TICKS_PER_BEAT / 60.0
                    ))
                base_length_ticks = max(1, base_length_ticks)

                primary_duration_sec = duration_sec
                if tie_sections:
                    # Keep the original UST segment boundaries for untouched
                    # notes. When the user resizes a combined node, consume or
                    # extend the continuation sections from the end so export
                    # duration still matches the edited piano-roll duration.
                    remaining_duration = duration_sec - base_duration_sec
                    retained_ties = []

                    if remaining_duration > 1e-6:
                        for tie_section in tie_sections:
                            if not isinstance(tie_section, dict):
                                continue
                            try:
                                tie_ticks = int(tie_section.get("length", 0))
                                tie_tempo = float(
                                    tie_section.get("tempo") or note_tempo
                                )
                            except (TypeError, ValueError, OverflowError):
                                continue
                            if (
                                tie_ticks <= 0
                                or not math.isfinite(tie_tempo)
                                or tie_tempo <= 0.0
                            ):
                                continue

                            section_duration = (
                                tie_ticks / _TICKS_PER_BEAT * 60.0 / tie_tempo
                            )
                            if remaining_duration >= section_duration - 1e-6:
                                retained_ties.append(dict(tie_section))
                                remaining_duration = max(
                                    0.0, remaining_duration - section_duration
                                )
                                continue

                            if remaining_duration > 1e-6:
                                adjusted_tie = dict(tie_section)
                                adjusted_tie["length"] = max(
                                    1,
                                    int(round(
                                        remaining_duration * tie_tempo
                                        * _TICKS_PER_BEAT / 60.0
                                    )),
                                )
                                retained_ties.append(adjusted_tie)
                            remaining_duration = 0.0
                            break

                        if remaining_duration > 1e-6 and retained_ties:
                            # The edited node is longer than all original tie
                            # sections; extend the final section using its tempo.
                            last_tie = dict(retained_ties[-1])
                            last_tie_tempo = float(
                                last_tie.get("tempo") or note_tempo
                            )
                            additional_ticks = max(
                                0,
                                int(round(
                                    remaining_duration * last_tie_tempo
                                    * _TICKS_PER_BEAT / 60.0
                                )),
                            )
                            last_tie["length"] = int(last_tie["length"]) + additional_ticks
                            retained_ties[-1] = last_tie
                        elif remaining_duration > 1e-6 and not retained_ties:
                            # No valid continuation section remains; grow the
                            # base note itself rather than silently losing time.
                            base_length_ticks = max(
                                1,
                                int(round(
                                    duration_sec * note_tempo
                                    * _TICKS_PER_BEAT / 60.0
                                )),
                            )
                            base_duration_sec = (
                                base_length_ticks / _TICKS_PER_BEAT
                                * 60.0 / note_tempo
                            )
                    else:
                        # Shrinking to the base note (or shorter) drops all ties
                        # and shortens the base block instead of exporting a
                        # longer note than the edited timeline node.
                        base_length_ticks = max(
                            1,
                            int(round(
                                duration_sec * note_tempo
                                * _TICKS_PER_BEAT / 60.0
                            )),
                        )
                        base_duration_sec = (
                            base_length_ticks / _TICKS_PER_BEAT
                            * 60.0 / note_tempo
                        )

                    tie_sections = retained_ties
                    primary_duration_sec = base_duration_sec
                if had_tie_metadata:
                    ticks = base_length_ticks
                else:
                    beats = primary_duration_sec / (60.0 / note_tempo)
                    ticks = max(1, int(round(beats * _TICKS_PER_BEAT)))

                note_num = int(getattr(note, "note_number", 60))
                lyric = str(getattr(note, "lyric", "あ"))

                section_id = f"{section_index:04X}"
                lines += [
                    f"[#{section_id}]",
                    f"Length={ticks}",
                    f"Lyric={lyric}",
                    f"NoteNum={note_num}",
                ]
                section_index += 1

                # ---- テンポ変化の位置に Tempo= を挿入 ----
                # UTAU はこの行があればそのノートから先のテンポを上書きする。
                # 同値が続く場合は省略し、変化点のみ出力する。
                if note_tempo != current_tempo:
                    lines.append(f"Tempo={note_tempo:.2f}")
                    current_tempo = note_tempo

                # ---- 先行発声・オーバーラップ ----
                pre_raw = getattr(note, "pre_utterance", 0.0)
                overlap_raw = getattr(note, "overlap", 0.0)
                pre_ms = float(pre_raw) if pre_raw is not None else 0.0
                ov_ms = float(overlap_raw) if overlap_raw is not None else 0.0
                if (
                    pre_ms != 0.0
                    or bool(getattr(note, "_ust_preutterance_explicit", False))
                ):
                    lines.append(f"PreUtterance={pre_ms:.3f}")
                if (
                    ov_ms != 0.0
                    or bool(getattr(note, "_ust_overlap_explicit", False))
                ):
                    lines.append(f"VoiceOverlap={ov_ms:.3f}")

                # ---- 強度・モジュレーション ----
                intensity = float(getattr(note, "_ust_intensity", 100.0))
                modulation = float(getattr(note, "_ust_modulation", 0.0))
                lines += [f"Intensity={intensity:.0f}", f"Modulation={modulation:.0f}"]

                # ---- フラグ ----
                flags = str(getattr(note, "_ust_flags", ""))
                if flags or bool(getattr(note, "_ust_flags_present", False)):
                    lines.append(f"Flags={flags}")

                # ---- ビブラート ----
                vib_dict = getattr(note, "_ust_vibrato", None)
                if isinstance(vib_dict, dict):
                    vbr_vals = [
                        vib_dict.get("length", 0),
                        vib_dict.get("cycle", 160),
                        vib_dict.get("depth", 35),
                        vib_dict.get("fade_in", 20),
                        vib_dict.get("fade_out", 20),
                        vib_dict.get("phase", 0),
                        vib_dict.get("height", 0),
                    ]
                    lines.append("VBR=" + ",".join(str(v) for v in vbr_vals))

                # ---- ポルタメント ----
                base_portamento = getattr(note, "_ust_base_portamento", None)
                for attr, key in [
                    ("_ust_pbs", "PBS"),
                    ("_ust_pbw", "PBW"),
                    ("_ust_pby", "PBY"),
                    ("_ust_pbm", "PBM"),
                ]:
                    if isinstance(base_portamento, dict):
                        val = str(base_portamento.get(key.lower(), "") or "")
                    else:
                        val = str(getattr(note, attr, ""))
                    if val:
                        lines.append(f"{key}={val}")

                lines.append("")

                # Recreate the original sequential '+' sections after the
                # combined piano-roll note. This preserves section-local tempo,
                # dynamics, flags, vibrato, portamento, and oto overrides.
                for tie_section in tie_sections:
                    if not isinstance(tie_section, dict):
                        continue
                    try:
                        tie_ticks = int(tie_section.get("length", 0))
                    except (TypeError, ValueError):
                        continue
                    if tie_ticks <= 0:
                        continue

                    try:
                        tie_tempo = float(
                            tie_section.get("tempo") or current_tempo or first_note_tempo
                        )
                    except (TypeError, ValueError):
                        tie_tempo = current_tempo or first_note_tempo
                    tie_num = int(tie_section.get("note_num", note_num))

                    tie_section_id = f"{section_index:04X}"
                    lines += [
                        f"[#{tie_section_id}]",
                        f"Length={tie_ticks}",
                        "Lyric=+",
                        f"NoteNum={tie_num}",
                    ]
                    section_index += 1

                    if tie_tempo != current_tempo:
                        lines.append(f"Tempo={tie_tempo:.2f}")
                        current_tempo = tie_tempo

                    tie_pre = tie_section.get("pre_utterance")
                    tie_overlap = tie_section.get("overlap")
                    if tie_pre is not None:
                        lines.append(f"PreUtterance={float(tie_pre):.3f}")
                    if tie_overlap is not None:
                        lines.append(f"VoiceOverlap={float(tie_overlap):.3f}")

                    lines += [
                        f"Intensity={float(tie_section.get('intensity', 100.0)):.0f}",
                        f"Modulation={float(tie_section.get('modulation', 0.0)):.0f}",
                    ]

                    tie_flags = (
                        tie_section.get("flags", "")
                        if tie_section.get("flags_present")
                        else tie_section.get("effective_flags", "")
                    )
                    if tie_flags or tie_section.get("flags_present"):
                        lines.append(f"Flags={tie_flags}")

                    tie_vibrato = tie_section.get("vibrato")
                    if isinstance(tie_vibrato, dict):
                        vbr_vals = [
                            tie_vibrato.get("length", 0),
                            tie_vibrato.get("cycle", 160),
                            tie_vibrato.get("depth", 35),
                            tie_vibrato.get("fade_in", 20),
                            tie_vibrato.get("fade_out", 20),
                            tie_vibrato.get("phase", 0),
                            tie_vibrato.get("height", 0),
                        ]
                        lines.append("VBR=" + ",".join(str(value) for value in vbr_vals))

                    for key in ("pbs", "pbw", "pby", "pbm"):
                        value = str(tie_section.get(key, "") or "")
                        if value:
                            lines.append(f"{key.upper()}={value}")

                    lines.append("")

                # A rest has no piano-roll node, so its duration is stored on
                # the preceding note. Emit it here (rather than only after the
                # last list item) so a subsequently inserted note remains after
                # the original silence when the project is exported.
                try:
                    note_trailing_rest_sec = float(
                        getattr(note, "_ust_trailing_rest_duration_sec", 0.0) or 0.0
                    )
                except (TypeError, ValueError):
                    note_trailing_rest_sec = 0.0
                if (
                    math.isfinite(note_trailing_rest_sec)
                    and note_trailing_rest_sec > 1e-6
                    and note_index + 1 < len(notes_list)
                ):
                    try:
                        next_note_start = float(
                            getattr(notes_list[note_index + 1], "start_time", 0.0)
                        )
                    except (TypeError, ValueError):
                        next_note_start = note_start_sec + duration_sec
                    available_gap = max(
                        0.0,
                        next_note_start - (note_start_sec + duration_sec),
                    )
                    note_trailing_rest_sec = min(
                        note_trailing_rest_sec, available_gap
                    )

                trailing_ticks = 0
                if math.isfinite(note_trailing_rest_sec) and note_trailing_rest_sec > 1e-6:
                    rest_tempo = current_tempo or first_note_tempo
                    trailing_ticks = int(round(
                        note_trailing_rest_sec * rest_tempo * _TICKS_PER_BEAT / 60.0
                    ))
                    if trailing_ticks > 0:
                        rest_section_id = f"{section_index:04X}"
                        lines += [
                            f"[#{rest_section_id}]",
                            f"Length={trailing_ticks}",
                            "Lyric=R",
                            "NoteNum=60",
                            "",
                        ]
                        section_index += 1

                timeline_cursor_sec = max(
                    timeline_cursor_sec,
                    note_start_sec + max(0.0, duration_sec)
                    + (
                        trailing_ticks / _TICKS_PER_BEAT
                        * 60.0 / (current_tempo or first_note_tempo)
                    ),
                )

            lines += ["[#TRACKEND]", ""]

            # Shift-JIS で書き出し（UTAU 互換）
            with open(file_path, "w", encoding="cp932", errors="replace") as f:
                f.write("\r\n".join(lines))

            self.statusBar().showMessage(
                f"UST 書き出し完了: {os.path.basename(file_path)}"
            )
            logger.info(
                "UST 書き出し完了: %s (%d ノート / default_tempo=%.1f)",
                file_path, len(notes_list), default_tempo,
            )

        except Exception as exc:
            logger.exception("UST 書き出しエラー: %s", exc)
            QMessageBox.critical(
                self, "書き出しエラー", f"UST の書き出しに失敗しました:\n{exc}"
            )

    # ------------------------------------------------------------------
    # JSON プロジェクト保存・読み込み (従来通り)
    # ------------------------------------------------------------------

    def _start_google_drive_task(
        self: Any,
        action,
        on_success,
        *,
        title: str = "Google Drive",
    ) -> bool:
        """Run one Drive operation with Qt-safe completion and error delivery."""
        running = getattr(self, "_google_drive_worker", None)
        if running is not None and running.isRunning():
            QMessageBox.information(
                self, title, "Google Driveの処理が実行中です。完了してからもう一度お試しください。"
            )
            return False

        worker = _GoogleDriveActionWorker(action, self)
        bridge = _GoogleDriveActionBridge(self, title, on_success, self)
        worker.completed.connect(bridge.handle_completed)
        worker.failed.connect(bridge.handle_failed)
        worker.finished.connect(bridge.handle_finished)
        worker.finished.connect(worker.deleteLater)
        self._google_drive_worker = worker
        self._google_drive_bridge = bridge
        worker.start()
        return True

    def _get_google_drive_client(self: Any):
        from modules.utils.google_drive import (
            GoogleDriveDesktopClient,
            get_default_desktop_client_id,
        )

        client = getattr(self, "_google_drive_client", None)
        if client is None:
            # Official release configuration takes priority over old per-user
            # overrides; legacy settings remain a fallback for development builds.
            client_id = get_default_desktop_client_id() or str(
                QSettings("VO-SE", "vocal").value("google_drive/desktop_client_id", "") or ""
            ).strip()
            client = GoogleDriveDesktopClient(client_id or None)
        return client

    def connect_google_drive(self: Any) -> bool:
        """Open the system browser and authorize optional Desktop Drive access."""
        client = self._get_google_drive_client()
        try:
            client._require_client_id()
        except Exception as exc:
            QMessageBox.information(self, "Google Drive", str(exc))
            return False

        def connect_and_list():
            persistent = client.connect()
            projects = client.list_projects()
            return {
                "client": client,
                "persistent": persistent,
                "warning": client.credential_storage_warning,
                "project_count": len(projects),
            }

        def connected(result):
            self._google_drive_client = result["client"]
            if result["persistent"]:
                detail = "OSの資格情報ストアに接続情報を安全に保存しました。"
            else:
                detail = (
                    result["warning"]
                    or "OS資格情報ストアへ保存できなかったため、接続はVO-SEを起動している間だけ有効です。"
                )
            self.statusBar().showMessage(
                f"Google Drive接続完了: .vosプロジェクト {result['project_count']} 件", 8000
            )
            QMessageBox.information(
                self, "Google Driveに接続しました",
                detail + "\n音源フォルダはアップロードせず、.vosプロジェクトのみを扱います。"
            )

        return self._start_google_drive_task(
            connect_and_list, connected, title="Google Drive接続エラー"
        )

    def switch_google_drive_account(self: Any) -> bool:
        """Revoke the current Drive grant and explicitly choose another Google account."""
        client = self._get_google_drive_client()
        try:
            client._require_client_id()
        except Exception as exc:
            QMessageBox.information(self, "Google Drive", str(exc))
            return False

        def switch_and_list():
            client.disconnect()
            persistent = client.connect(prompt="select_account")
            projects = client.list_projects()
            return {
                "client": client,
                "persistent": persistent,
                "warning": client.credential_storage_warning,
                "project_count": len(projects),
            }

        def switched(result):
            self._google_drive_client = result["client"]
            # The snapshot ID belongs to the previous Google account.
            self._google_drive_base_snapshot_id = ""
            autosave = getattr(self, "_run_project_autosave", None)
            if callable(autosave):
                try:
                    autosave(force=True)
                except Exception:
                    logger.exception("Driveアカウント切替後の復旧データを更新できませんでした")
            if result["persistent"]:
                detail = "新しいGoogleアカウントの接続情報をOS資格情報ストアに保存しました。"
            else:
                detail = (
                    result["warning"]
                    or "OS資格情報ストアへ保存できなかったため、接続はVO-SEを起動している間だけ有効です。"
                )
            self.statusBar().showMessage(
                f"Google Driveアカウント変更完了: .vosプロジェクト {result['project_count']} 件", 8000
            )
            QMessageBox.information(
                self, "Google Driveアカウントを変更しました",
                detail + "\n今後の保存・読み込みは選択したアカウントを使用します。"
            )

        return self._start_google_drive_task(
            switch_and_list, switched, title="Google Driveアカウント変更エラー"
        )

    def disconnect_google_drive(self: Any) -> bool:
        """Revoke and clear the OS-stored refresh token when possible."""
        client = self._get_google_drive_client()

        def disconnect():
            client.disconnect()
            return True

        def disconnected(_result):
            self._google_drive_client = None
            self._google_drive_base_snapshot_id = ""
            autosave = getattr(self, "_run_project_autosave", None)
            if callable(autosave):
                try:
                    autosave(force=True)
                except Exception:
                    logger.exception("Drive切断後の復旧データを更新できませんでした")
            self.statusBar().showMessage(
                "Google Driveを切断しました。ローカル保存と編集は引き続き利用できます。", 6000
            )

        return self._start_google_drive_task(
            disconnect, disconnected, title="Google Drive切断エラー"
        )

    def save_project_to_google_drive(self: Any) -> bool:
        """Create a new immutable .vos snapshot in the user's Drive folder."""
        import tempfile
        from pathlib import Path
        from modules.utils.vos_archive import write_vos_project

        client = self._get_google_drive_client()
        current_path = str(getattr(self, "current_project_path", "") or "")
        try:
            snapshot = ProjectIOMixin._build_project_data(
                self, current_path or os.path.join(os.getcwd(), "VO-SE_Project.vos")
            )
        except Exception as exc:
            QMessageBox.warning(self, "Google Drive保存エラー", str(exc))
            return False

        def upload():
            with tempfile.TemporaryDirectory(prefix="vose-drive-save-") as temp_dir:
                base = str(snapshot.get("project_name") or "VO-SE_Project")
                safe = "".join(
                    "_" if ord(char) < 32 or char in '/\\:*?"<>|' else char
                    for char in base
                ).strip(" .") or "VO-SE_Project"
                local_path = Path(temp_dir) / (safe + ".vos")
                write_vos_project(local_path, snapshot)
                project_bytes = local_path.read_bytes()
            project_uuid = str(snapshot.get("_vos_project_uuid") or "")
            base_snapshot_id = str(getattr(self, "_google_drive_base_snapshot_id", "") or "")
            saved = client.save_project_bytes(
                safe + ".vos",
                project_bytes,
                project_uuid=project_uuid,
                base_snapshot_id=base_snapshot_id or None,
            )
            return saved

        def saved(metadata):
            self._google_drive_client = client
            self._vos_project_uuid = str(metadata.get("appProperties", {}).get("voseProjectId") or getattr(self, "_vos_project_uuid", "") or "")
            self._google_drive_base_snapshot_id = str(metadata.get("id") or "")
            autosave = getattr(self, "_run_project_autosave", None)
            if callable(autosave):
                try:
                    autosave(force=True)
                except Exception:
                    logger.exception("DriveスナップショットIDを復旧データへ保存できませんでした")
            self.statusBar().showMessage(
                f"Google Driveに保存しました: {metadata.get('name', '')}", 8000
            )
            QMessageBox.information(
                self, "Google Drive保存完了",
                f"{metadata.get('name', 'プロジェクト.vos')} を「VO-SE Projects」に新しい履歴として保存しました。"
            )

        return self._start_google_drive_task(
            upload, saved, title="Google Drive保存エラー"
        )

    def open_project_from_google_drive(self: Any) -> bool:
        """List remote snapshots, let the user choose one, and validate it as .vos."""
        import tempfile
        from pathlib import Path
        from modules.utils.vos_archive import read_vos_project

        client = self._get_google_drive_client()

        def list_projects():
            return client.list_projects()

        def choose_project(projects):
            self._google_drive_client = client
            if not projects:
                QMessageBox.information(
                    self, "Google Drive", "VO-SE Projectsフォルダに .vos プロジェクトがありません。"
                )
                return
            labels = []
            for item in projects:
                modified = str(item.get("modifiedTime") or "更新日時不明")
                labels.append(f"{item.get('name', 'Project.vos')} — {modified}")
            selected, accepted = QInputDialog.getItem(
                self, "Google Driveから開く",
                "読み込むプロジェクトを選択してください:", labels, 0, False
            )
            if not accepted:
                return
            index = labels.index(selected)
            selected_project = projects[index]

            def download_and_validate():
                metadata, archive_bytes = client.download_project_bytes(str(selected_project["id"]))
                with tempfile.NamedTemporaryFile(
                    prefix="vose-drive-open-", suffix=".vos", delete=False
                ) as handle:
                    temp_path = Path(handle.name)
                    handle.write(archive_bytes)
                    handle.flush()
                try:
                    project_data = read_vos_project(temp_path)
                    embedded_project_uuid = str(metadata.get("appProperties", {}).get("voseProjectId") or "")
                    archive_project_uuid = str(project_data.get("_vos_project_uuid") or "")
                    if embedded_project_uuid and embedded_project_uuid != archive_project_uuid:
                        raise ValueError("DriveのプロジェクトIDと.vosマニフェストが一致しません。安全のため読み込みを中止しました。")
                finally:
                    try:
                        temp_path.unlink(missing_ok=True)
                    except OSError:
                        logger.warning("Drive一時プロジェクトを削除できません: %s", temp_path)
                return {"metadata": metadata, "project": project_data}

            def apply_download(result):
                metadata = result["metadata"]
                logical_path = "drive://" + str(metadata.get("id", "project")) + "/" + str(metadata.get("name", "project.vos"))
                loaded = ProjectIOMixin.load_json_project(
                    self, logical_path, parsed_data=result["project"]
                )
                if not loaded:
                    raise ValueError("Driveプロジェクトをエディターに反映できませんでした。")
                # A cloud-opened document has no writable local path. Ctrl+S asks for
                # a local .vos Save As; Drive snapshots remain available explicitly.
                self.current_project_path = ""
                self._google_drive_client = client
                self._vos_project_uuid = str(result["project"].get("_vos_project_uuid") or metadata.get("appProperties", {}).get("voseProjectId") or getattr(self, "_vos_project_uuid", "") or "")
                self._google_drive_base_snapshot_id = str(metadata.get("id") or "")
                self._reset_project_autosave_baseline(clear_recovery=True)
                self.statusBar().showMessage(
                    f"Google Driveから開きました: {metadata.get('name', '')}", 8000
                )

            self._start_google_drive_task(
                download_and_validate,
                apply_download,
                title="Google Drive読み込みエラー",
            )

        return self._start_google_drive_task(
            list_projects, choose_project, title="Google Drive一覧取得エラー"
        )

    def save_file_dialog_and_save_midi(self: Any) -> bool:
        """Save the current project, prompting only before its first save."""
        current_path = str(getattr(self, "current_project_path", "") or "")
        if current_path and os.path.splitext(current_path)[1].lower() == ".vos":
            return bool(self.on_save_project_clicked(current_path))
        # Opening a legacy JSON project and pressing Save migrates it via Save As;
        # the original .vose/.json file is never overwritten by the new package.
        return bool(self.on_save_project_clicked())

    def load_json_project(
        self: Any,
        file_path: str,
        parsed_data: Optional[Dict[str, Any]] = None,
        prepared_note_tracks: Optional[List[List[NoteEvent]]] = None,
        prepared_legacy_notes: Optional[List[NoteEvent]] = None,
    ) -> bool:
        """旧単一トラックJSONと新マルチトラックVOSE/JSONを検証してから反映する。"""
        import math

        before_state = None
        commit_started = False
        try:
            if parsed_data is None:
                with open(file_path, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
            else:
                data = parsed_data
            if not isinstance(data, dict):
                raise ValueError("プロジェクトJSONのルートはオブジェクトである必要があります。")

            tempo = float(data.get("tempo", 120.0))
            current_time = float(data.get("current_time", 0.0))
            saved_voice_id = data.get("current_voice_id")
            if saved_voice_id is not None and not isinstance(saved_voice_id, str):
                raise ValueError("current_voice_id は文字列である必要があります。")
            saved_voice_name = data.get("current_voice", "")
            if not isinstance(saved_voice_name, str):
                saved_voice_name = ""
            restored_effect_chain = normalize_effect_chain(data.get("effect_chain", []))
            if not math.isfinite(tempo) or tempo <= 0.0:
                raise ValueError("プロジェクトのテンポが不正です。")
            if not math.isfinite(current_time) or current_time < 0.0:
                raise ValueError("プロジェクトの再生位置が不正です。")

            # すべてのトラック・ノート・オートメーションをUI変更前に構築する。
            def parse_project_note(note_data: Dict[str, Any], description: str) -> NoteEvent:
                note = NoteEvent.from_dict(note_data)
                try:
                    raw_note_number = float(note.note_number)
                    note_number = int(raw_note_number)
                    start_time = float(note.start_time)
                    duration = float(note.duration)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ValueError(f"{description} の音程・開始位置・長さが不正です。") from exc

                if (
                    not math.isfinite(raw_note_number)
                    or not raw_note_number.is_integer()
                    or not 0 <= note_number <= 127
                    or not math.isfinite(start_time)
                    or start_time < 0.0
                    or not math.isfinite(duration)
                    or duration < 0.0
                ):
                    raise ValueError(f"{description} の音程・開始位置・長さが範囲外です。")

                note.note_number = note_number
                note.start_time = start_time
                note.duration = duration
                for field_name in (
                    "velocity",
                    "vibrato_depth",
                    "vibrato_rate",
                    "formant_shift",
                    "onset",
                    "pre_utterance",
                    "overlap",
                ):
                    value = getattr(note, field_name, None)
                    if value is None:
                        continue
                    try:
                        number = float(value)
                    except (TypeError, ValueError, OverflowError) as exc:
                        raise ValueError(
                            f"{description} の {field_name} が数値ではありません。"
                        ) from exc
                    if not math.isfinite(number):
                        raise ValueError(
                            f"{description} の {field_name} に無効な数値があります。"
                        )

                return note

            existing_tracks = list(getattr(self, "tracks", []) or [])
            if not existing_tracks:
                raise ValueError("読み込み先のトラックがありません。")
            track_cls = type(existing_tracks[0])
            raw_tracks = data.get("tracks")
            if raw_tracks is not None and not isinstance(raw_tracks, list):
                raise ValueError("tracks は配列である必要があります。")

            missing_track_voicebanks = []
            if isinstance(raw_tracks, list) and raw_tracks:
                loaded_tracks = []
                for index, raw in enumerate(raw_tracks):
                    if not isinstance(raw, dict):
                        raise ValueError(f"Track {index + 1} の形式が不正です。")
                    raw_notes = raw.get("notes", [])
                    if not isinstance(raw_notes, list):
                        raise ValueError(f"Track {index + 1} の notes は配列である必要があります。")
                    if prepared_note_tracks is not None:
                        if index >= len(prepared_note_tracks):
                            raise ValueError("事前解析されたトラックノート数が一致しません。")
                        notes = list(prepared_note_tracks[index])
                    else:
                        notes = []
                        for note_index, note_data in enumerate(raw_notes):
                            if not isinstance(note_data, dict):
                                raise ValueError(
                                    f"Track {index + 1} / Note {note_index + 1} の形式が不正です。"
                                )
                            notes.append(
                                parse_project_note(
                                    note_data,
                                    f"Track {index + 1} / Note {note_index + 1}",
                                )
                            )

                    mixer = raw.get("mixer", {})
                    if not isinstance(mixer, dict):
                        raise ValueError(f"Track {index + 1} の mixer 設定が不正です。")
                    volume = float(raw.get("volume", mixer.get("vol", 1.0)))
                    pan = float(raw.get("pan", mixer.get("pan", 0.0)))
                    if not math.isfinite(volume) or not math.isfinite(pan):
                        raise ValueError(f"Track {index + 1} の音量・パン設定が不正です。")

                    track_type = str(raw.get("type", "vocal"))
                    track = track_cls(
                        str(raw.get("name", f"Track {index + 1}")),
                        track_type,
                    )
                    track.web_track_id = str(raw.get("web_track_id", "") or "")
                    track.voicebank_name = str(raw.get("voicebank_name", "") or "")
                    if track_type.lower() == "vocal":
                        raw_voicebank_id = raw.get(
                            "voicebank_id", saved_voice_id or getattr(self, "current_voice_id", "")
                        )
                        if raw_voicebank_id is not None and not isinstance(raw_voicebank_id, str):
                            raise ValueError(
                                f"Track {index + 1} の voicebank_id は文字列である必要があります。"
                            )
                        resolve_voicebank = getattr(self, "_resolve_voicebank_binding", None)
                        if callable(resolve_voicebank):
                            voice_binding = resolve_voicebank(
                                raw_voicebank_id,
                                fallback_id=saved_voice_id or getattr(self, "current_voice_id", ""),
                            )
                            track.voicebank_id = str(voice_binding.get("id") or "__INTERNAL__")
                            if voice_binding.get("missing"):
                                missing_track_voicebanks.append(
                                    str(raw_voicebank_id or "不明な音源")
                                )
                        else:
                            track.voicebank_id = str(raw_voicebank_id or "")
                    else:
                        track.voicebank_id = ""
                    track.notes = notes
                    audio_path = str(
                        raw.get("audio_path", raw.get("audio", "")) or ""
                    )
                    if audio_path and not os.path.isabs(audio_path):
                        audio_path = os.path.abspath(
                            os.path.join(os.path.dirname(os.path.abspath(file_path)), audio_path)
                        )
                    track.audio_path = audio_path
                    track.volume = volume
                    track.pan = pan
                    track.is_muted = bool(raw.get("is_muted", False))
                    track.is_solo = bool(raw.get("is_solo", False))
                    track.effects = normalize_effect_chain(raw.get("effects", []))
                    if "engine_type" in raw:
                        track.engine_type = str(raw["engine_type"])
                    if "color_label" in raw:
                        track.color_label = str(raw["color_label"])
                    loaded_tracks.append(track)

                requested_idx = int(data.get("current_track_idx", 0))
                new_current_idx = min(max(requested_idx, 0), len(loaded_tracks) - 1)
            else:
                # 旧1.3系JSON、または tracks=[] のJSONは現在のトラックへ読み込む。
                raw_notes = data.get("notes", [])
                if not isinstance(raw_notes, list):
                    raise ValueError("notes は配列である必要があります。")
                if prepared_legacy_notes is not None:
                    notes = list(prepared_legacy_notes)
                else:
                    notes = []
                    for note_index, note_data in enumerate(raw_notes):
                        if not isinstance(note_data, dict):
                            raise ValueError(f"Note {note_index + 1} の形式が不正です。")
                        notes.append(
                            parse_project_note(note_data, f"Note {note_index + 1}")
                        )

                loaded_tracks = _clone_track_collection(existing_tracks)
                requested_idx = int(getattr(self, "current_track_idx", 0))
                new_current_idx = min(max(requested_idx, 0), len(loaded_tracks) - 1)
                loaded_tracks[new_current_idx].notes = notes

            restored_parameters = None
            raw_parameters = data.get("parameters")
            if raw_parameters is not None:
                if not isinstance(raw_parameters, dict):
                    raise ValueError("parameters はオブジェクトである必要があります。")
                restored_parameters = {}
                for name in ("Pitch", "Gender", "Tension", "Breath", "Formant"):
                    raw_events = raw_parameters.get(name, [])
                    if not isinstance(raw_events, list):
                        raise ValueError(f"{name} オートメーションは配列である必要があります。")
                    events = []
                    for event_index, event in enumerate(raw_events):
                        if not isinstance(event, dict) or "time" not in event or "value" not in event:
                            raise ValueError(
                                f"{name} オートメーション {event_index + 1} の形式が不正です。"
                            )
                        event_time = float(event["time"])
                        event_value = float(event["value"])
                        if not math.isfinite(event_time) or not math.isfinite(event_value):
                            raise ValueError(
                                f"{name} オートメーション {event_index + 1} に不正な数値があります。"
                            )
                        events.append(PitchEvent.from_dict(event))
                    restored_parameters[name] = events

            # ここまで成功した場合のみ既存の状態を保存し、UI/プロジェクトを更新する。
            before_state = self._capture_project_edit_state()
            commit_started = True
            self.tracks = loaded_tracks
            self.current_track_idx = new_current_idx
            self.current_project_path = os.path.abspath(file_path)
            effects_panel = getattr(self, "effects_panel", None)
            set_panel_chain = getattr(effects_panel, "set_effect_chain", None)
            if callable(set_panel_chain):
                set_panel_chain(restored_effect_chain)
            audio_mixer = getattr(self, "audio_mixer", None)
            set_mixer_chain = getattr(audio_mixer, "set_effect_chain", None)
            if callable(set_mixer_chain):
                set_mixer_chain(restored_effect_chain)
            sync_effect_panel = getattr(self, "_sync_effect_panel_to_active_target", None)
            if callable(sync_effect_panel):
                sync_effect_panel()

            timeline = getattr(self, "timeline_widget", None)
            active_notes = self.tracks[self.current_track_idx].notes
            if timeline is not None:
                timeline.tempo = tempo
                if hasattr(timeline, "set_notes"):
                    timeline.set_notes(active_notes)
                else:
                    timeline.notes_list = list(active_notes)
                timeline.update()

            graph = getattr(self, "graph_editor_widget", None)
            if graph is not None:
                graph.tempo = tempo
                if restored_parameters is not None:
                    if hasattr(graph, "_restore_parameters_snapshot"):
                        graph._restore_parameters_snapshot(restored_parameters)
                    else:
                        graph.all_parameters = restored_parameters
                        if hasattr(graph, "parameters_changed"):
                            graph.parameters_changed.emit(graph.all_parameters)
                graph.update()

            tempo_input = getattr(self, "tempo_input", None)
            if tempo_input is not None:
                tempo_input.blockSignals(True)
                tempo_input.setText(str(tempo))
                tempo_input.blockSignals(False)

            self.current_playback_time = current_time
            set_time = getattr(self, "_set_transport_time", None)
            if callable(set_time):
                set_time(current_time)

            engine = getattr(self, "vo_se_engine", None)
            set_tempo = getattr(engine, "set_tempo", None)
            if callable(set_tempo):
                set_tempo(tempo)

            refresh = getattr(self, "refresh_track_list_ui", None)
            if callable(refresh):
                refresh()
            sync_strips = getattr(self, "_sync_track_strips", None)
            if callable(sync_strips):
                sync_strips()

            voice_restored = self._apply_project_voice_selection(
                saved_voice_id,
                saved_voice_name,
            )
            note_count = len(active_notes)
            status_message = (
                f"読み込み完了: {note_count} ノート ({os.path.basename(file_path)})"
            )
            if not voice_restored:
                status_message += " / 保存時の音源が未検出のため現在の音源を維持"
            if missing_track_voicebanks:
                unique_missing = ", ".join(dict.fromkeys(missing_track_voicebanks))
                status_message += f" / トラック音源未検出: {unique_missing}"
            self.statusBar().showMessage(
                status_message,
                6000 if (not voice_restored or missing_track_voicebanks) else 3000,
            )
            self._record_project_state_edit(
                before_state,
                self._capture_project_edit_state(),
                "JSONプロジェクト読み込み",
            )
            incoming_project_uuid = str(data.get("_vos_project_uuid") or "")
            if not re.fullmatch(r"[A-Za-z0-9-]{1,80}", incoming_project_uuid):
                import uuid
                incoming_project_uuid = str(uuid.uuid4())
            self._vos_project_uuid = incoming_project_uuid
            self._google_drive_base_snapshot_id = str(data.get("_google_drive_base_snapshot_id") or "")
            reset_autosave = getattr(self, "_reset_project_autosave_baseline", None)
            if callable(reset_autosave):
                reset_autosave(clear_recovery=True)
            return True

        except Exception as exc:
            if commit_started and before_state is not None:
                try:
                    self._restore_project_edit_state(before_state)
                except Exception:
                    logger.exception("JSON読込失敗後のプロジェクト復元にも失敗しました")
            logger.exception("JSON/VOSE 読み込みエラー: %s", exc)
            QMessageBox.critical(
                self,
                "読み込みエラー",
                f"プロジェクトの読み込みに失敗しました:\n{exc}",
            )
            return False

    def load_midi_file_from_path(
        self: Any,
        file_path: str,
        parsed_notes: Optional[List[Dict[str, Any]]] = None,
        prepared_note_tracks: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """MIDIを読み込み、元ファイルのトラック分割をデスクトッププロジェクトへ復元する。"""
        from modules.data.midi_manager import get_midi_initial_tempo, load_midi_file

        try:
            before_state = self._capture_project_edit_state()
            note_dicts = (
                parsed_notes
                if parsed_notes is not None
                else load_midi_file(file_path)
            )
            if not note_dicts and prepared_note_tracks is None:
                self.statusBar().showMessage("MIDI: ノートを読み込めませんでした。")
                return False

            if prepared_note_tracks is not None:
                notes_by_track = prepared_note_tracks.get("notes_by_track", {})
                names_by_track = prepared_note_tracks.get("names_by_track", {})
            else:
                notes_by_track: Dict[int, List[NoteEvent]] = {}
                names_by_track: Dict[int, str] = {}
                for note_data in (note_dicts or []):
                    track_index = int(note_data.get("_midi_track_index", 0))
                    note = NoteEvent.from_dict(note_data)
                    notes_by_track.setdefault(track_index, []).append(note)
                    track_name = str(note_data.get("_midi_track_name", "") or "")
                    if track_name:
                        names_by_track[track_index] = track_name

            source_track_indices = sorted(notes_by_track)
            if not source_track_indices:
                self.statusBar().showMessage("MIDI: ノートを読み込めませんでした。")
                return False

            tracks = list(getattr(self, "tracks", []) or [])
            current_idx = int(getattr(self, "current_track_idx", 0))
            if not tracks or not (0 <= current_idx < len(tracks)):
                raise ValueError("読み込み先のトラックがありません。")

            target_track = tracks[current_idx]
            first_source_index = source_track_indices[0]
            target_track.notes = list(notes_by_track[first_source_index])
            target_track.name = names_by_track.get(
                first_source_index,
                f"{os.path.splitext(os.path.basename(file_path))[0]} - Track {first_source_index + 1}",
            )

            track_class = type(target_track)
            for source_index in source_track_indices[1:]:
                new_track = track_class(
                    names_by_track.get(
                        source_index,
                        f"{os.path.splitext(os.path.basename(file_path))[0]} - Track {source_index + 1}",
                    ),
                    "vocal",
                )
                new_track.notes = list(notes_by_track[source_index])
                tracks.append(new_track)

            self.tracks = tracks
            timeline = getattr(self, "timeline_widget", None)
            active_notes = list(notes_by_track[first_source_index])
            if timeline is not None:
                if hasattr(timeline, "set_notes"):
                    timeline.set_notes(active_notes)
                else:
                    timeline.notes_list = active_notes
                    if hasattr(timeline, "update"):
                        timeline.update()
            midi_tempo = (
                float(prepared_note_tracks["tempo_bpm"])
                if prepared_note_tracks is not None and "tempo_bpm" in prepared_note_tracks
                else get_midi_initial_tempo(file_path)
            )
            self._apply_project_tempo(midi_tempo)

            refresh = getattr(self, "refresh_track_list_ui", None)
            if callable(refresh):
                refresh()
            note_count = (
                int(prepared_note_tracks.get("note_count", len(note_dicts or [])))
                if prepared_note_tracks is not None
                else len(note_dicts or [])
            )
            self.statusBar().showMessage(
                f"MIDI 読み込み完了: {note_count} ノート / {len(source_track_indices)} トラック "
                f"({os.path.basename(file_path)})"
            )
            self._record_project_state_edit(
                before_state,
                self._capture_project_edit_state(),
                "MIDI読み込み",
            )
            return True

        except Exception as exc:
            logger.exception("MIDI 読み込みエラー: %s", exc)
            QMessageBox.critical(
                self,
                "読み込みエラー",
                f"MIDI の読み込みに失敗しました:\n{exc}",
            )
            return False

    # ------------------------------------------------------------------
    # Internal: Synthesizer V .svp import
    # ------------------------------------------------------------------

    def _load_svp(self: Any, file_path: str, parsed_project: Any = None) -> bool:
        """Load Synthesizer V .svp notes into the current desktop track."""
        try:
            before_state = self._capture_project_edit_state()
            project = parsed_project
            if not isinstance(project, dict):
                with open(file_path, "r", encoding="utf-8-sig") as handle:
                    project = parse_svp_json(handle.read())
            notes = list(project.get("notes", []) or [])
            if not notes:
                raise ValueError("SVP に有効なノートがありません。")
            tracks = list(getattr(self, "tracks", []) or [])
            current_idx = int(getattr(self, "current_track_idx", 0))
            if not tracks or not (0 <= current_idx < len(tracks)):
                raise ValueError("読み込み先のトラックがありません。")
            tracks[current_idx].notes = notes
            self.tracks = tracks
            timeline = getattr(self, "timeline_widget", None)
            if timeline is not None:
                if hasattr(timeline, "set_notes"):
                    timeline.set_notes(notes)
                else:
                    timeline.notes_list = list(notes)
                    timeline.update()
            tempo = float(project.get("tempo", 120.0))
            self._apply_project_tempo(tempo)
            refresh = getattr(self, "refresh_track_list_ui", None)
            if callable(refresh):
                refresh()
            self.statusBar().showMessage(
                f"SVP 読み込み完了: {len(notes)} ノート / Tempo {tempo:.2f} BPM"
            )
            self._record_project_state_edit(
                before_state, self._capture_project_edit_state(), "SVP読み込み"
            )
            return True
        except Exception as exc:
            logger.exception("SVP 読み込みエラー: %s", exc)
            QMessageBox.critical(
                self, "読み込みエラー", f"SVP の読み込みに失敗しました:\n{exc}"
            )
            return False

    # ------------------------------------------------------------------
    # 内部: .vsqx 読み込み
    # ------------------------------------------------------------------

    def _load_vsqx(self: Any, file_path: str, parsed_project: Any = None) -> bool:
        """VOCALOID 3/4 .vsqx を読み込み、現在のトラックへ反映する。"""
        try:
            before_state = self._capture_project_edit_state()
            project = parsed_project if parsed_project is not None else parse_vsqx(file_path)
            if not project.notes:
                raise ValueError("VSQX に有効なノートがありません。")
            tracks = list(getattr(self, "tracks", []) or [])
            current_idx = int(getattr(self, "current_track_idx", 0))
            if not tracks or not (0 <= current_idx < len(tracks)):
                raise ValueError("読み込み先のトラックがありません。")
            tracks[current_idx].notes = list(project.notes)
            self.tracks = tracks
            timeline = getattr(self, "timeline_widget", None)
            if timeline is not None:
                if hasattr(timeline, "set_notes"):
                    timeline.set_notes(project.notes)
                else:
                    timeline.notes_list = list(project.notes)
                    timeline.update()
            self._apply_project_tempo(float(project.tempo))
            refresh = getattr(self, "refresh_track_list_ui", None)
            if callable(refresh):
                refresh()
            self.statusBar().showMessage(
                f"VSQX 読み込み完了: {len(project.notes)} ノート / Tempo {project.tempo:.2f} BPM"
            )
            self._record_project_state_edit(before_state, self._capture_project_edit_state(), "VSQX読み込み")
            return True
        except FileNotFoundError:
            self.statusBar().showMessage(f"ファイルが見つかりません: {file_path}")
            return False
        except Exception as exc:
            logger.exception("VSQX 読み込みエラー: %s", exc)
            QMessageBox.critical(self, "読み込みエラー", f"VSQX の読み込みに失敗しました:\n{exc}")
            return False

    # oto.ini 書き出し（AutoOtoEngine の結果を保存する用途）
    def save_oto_ini(self: Any, voice_dir: str, oto_data: List[Dict[str, Any]]) -> bool:
        """
        oto.ini を Shift-JIS で書き出す。

        Args:
            voice_dir: 書き出し先フォルダ
            oto_data:  {"alias": str, "filename": str, ...} の辞書リスト

        Returns:
            True なら成功
        """
        ini_path = os.path.join(voice_dir, "oto.ini")
        try:
            lines = []
            for entry in oto_data:
                filename      = entry.get("filename", "a.wav")
                alias         = entry.get("alias", "")
                left_blank    = entry.get("left_blank",    0.0)
                fixed_range   = entry.get("fixed_range",   0.0)
                right_blank   = entry.get("right_blank",   0.0)
                pre_utterance = entry.get("pre_utterance", 0.0)
                overlap       = entry.get("overlap",       0.0)
                lines.append(
                    f"{filename}={alias},{left_blank:.0f},{fixed_range:.0f},"
                    f"{right_blank:.0f},{pre_utterance:.0f},{overlap:.0f}"
                )
            with open(ini_path, "w", encoding="cp932", errors="replace") as f:
                f.write("\r\n".join(lines) + "\r\n")
            logger.info("oto.ini 書き出し完了: %s", ini_path)
            return True
        except Exception as exc:
            logger.exception("oto.ini 書き出しエラー: %s", exc)
            return False

    # ======================================================================
    # 【従来実装】音源インポート・oto.ini 生成
    # ======================================================================

    def import_voice_bank(
        self: Any,
        zip_path: str,
        source_type: str = "local",
    ) -> bool:
        """Start voicebank download/install/model inspection in a worker thread."""
        manager = getattr(self, "voice_manager", None)
        if manager is None:
            QMessageBox.critical(
                self,
                "導入エラー",
                "音源マネージャーが初期化されていません。",
            )
            return False

        active = getattr(self, "_voice_bank_import_worker", None)
        gallery = getattr(self, "voice_gallery", None)
        gallery_worker = getattr(gallery, "_import_worker", None) if gallery is not None else None
        scan_worker = getattr(gallery, "_scan_worker", None) if gallery is not None else None
        for running_worker in (active, gallery_worker, scan_worker):
            if running_worker is None:
                continue
            try:
                if running_worker.isRunning():
                    self.statusBar().showMessage(
                        "別の音源を導入中です。完了してから再試行してください。", 4000
                    )
                    return False
            except RuntimeError:
                continue

        worker = _VoiceBankImportWorker(manager, zip_path, source_type, self)
        worker.completed.connect(self._on_voice_bank_import_completed)
        worker.failed.connect(self._on_voice_bank_import_failed)
        worker.finished.connect(self._on_voice_bank_import_thread_finished)
        worker.finished.connect(worker.deleteLater)
        self._voice_bank_import_worker = worker
        self.statusBar().showMessage(
            f"音源をバックグラウンドで導入中: {os.path.basename(zip_path)}", 0
        )
        worker.start()
        return True

    @Slot(object)
    def _on_voice_bank_import_completed(self: Any, result: object) -> None:
        self._voice_bank_import_worker = None
        if not isinstance(result, dict):
            self._on_voice_bank_import_failed("音源インストール結果が不正です。")
            return

        self.dynamics_ai = result.get("dynamics_ai")
        gallery = getattr(self, "voice_gallery", None)
        if gallery is not None:
            refresh_gallery = getattr(gallery, "setup_gallery", None)
            if callable(refresh_gallery):
                voices = result.get("voices")
                try:
                    refresh_gallery(voices=voices if isinstance(voices, dict) else None)
                except TypeError:
                    refresh_gallery()
                gallery.update()

        name = str(result.get("name", ""))
        engine_message = str(result.get("engine_message", "汎用Auralエンジン"))
        self.statusBar().showMessage(
            f"音源インストール完了: {name} ({engine_message})", 5000
        )
        # The status-bar message above is sufficient for successful installs.
        # Avoid a modal dialog that interrupts the user's current workflow.

    @Slot(str)
    def _on_voice_bank_import_failed(self: Any, error_message: str) -> None:
        self._voice_bank_import_worker = None
        logger.error("ドラッグ＆ドロップ音源インストール失敗: %s", error_message)
        self.statusBar().showMessage("音源のインストールに失敗しました。", 6000)
        QMessageBox.critical(
            self,
            "導入エラー",
            f"インストール中にエラーが発生しました:\n{error_message}",
        )

    @Slot()
    def _on_voice_bank_import_thread_finished(self: Any) -> None:
        worker = getattr(self, "_voice_bank_import_worker", None)
        if worker is not None:
            try:
                if not worker.isRunning():
                    self._voice_bank_import_worker = None
            except RuntimeError:
                self._voice_bank_import_worker = None


    def generate_and_save_oto(self: Any, target_voice_dir: str, force_redo: bool = False) -> None:
        """
        [超高速化・並列処理版] WAV解析 → oto.ini生成
        - CPU全コアを使用した並列処理（ProcessPoolExecutor）
        - ダウンサンプリング＆ベクトル化FFTで演算を爆速化
        - 2回目以降はキャッシュから瞬時に復元（変更検知機能付き）
        """
        try:
            from modules.tools.batch_voice_optimizer import BatchVoiceOptimizer
        except ImportError:
            # 万一モジュールが存在しない場合のフォールバック（旧ロジック警告）
            print("⚠️ BatchVoiceOptimizer not found. Falling back to legacy single-core mode.")
            self._legacy_generate_oto(target_voice_dir)
            return

        # 1. ステータスバーの更新（UIフィードバック）
        status_bar = self.statusBar() if hasattr(self, "statusBar") else None
        if status_bar:
            status_bar.showMessage(
                f"⚡ 超高速原音解析中（{multiprocessing.cpu_count()}コア並列）...",
                0  # タイムアウトなし（永続表示）
            )

        # 2. オプティマイザーのインスタンス化（キャッシュディレクトリはデフォルトでOK）
        optimizer = BatchVoiceOptimizer(target_sr=16000)

        # 3. 並列バッチ実行（force_redo=Trueならキャッシュを無視して再解析）
        print(f"[VO-SE] 音源フォルダをスキャン中: {target_voice_dir}")
        results = optimizer.optimize_voice_bank(target_voice_dir, force_redo=force_redo)

        # 4. 結果の書き出し
        if results:
            BatchVoiceOptimizer.export_oto_ini(target_voice_dir, results)
            msg = f"✅ oto.ini 生成完了！ ({len(results)} エントリ / キャッシュ利用含む)"
            print(msg)
            if status_bar:
                status_bar.showMessage(msg, 5000)  # 5秒間表示
        else:
            msg = "⚠️ 解析対象のWAVファイルが見つからないか、全ての解析に失敗しました。"
            print(msg)
            if status_bar:
                status_bar.showMessage(msg, 5000)

    # ================================================================
    # 旧ロジックのフォールバック（緊急時・モジュール欠落時）
    # ================================================================
    def _legacy_generate_oto(self: Any, target_voice_dir: str) -> None:
        """旧来の逐次処理版（バックアップ用）"""
        from modules.gui.main_window import AutoOtoEngine

        analyzer = AutoOtoEngine(sample_rate=44100)
        oto_lines = []
        files = [f for f in os.listdir(target_voice_dir) if f.lower().endswith('.wav')]

        if not files:
            print("解析対象のWAVファイルが見つかりませんでした。")
            return

        print(f"Starting legacy analysis for {len(files)} files (single-core)...")
        for filename in files:
            file_path = os.path.join(target_voice_dir, filename)
            try:
                params = analyzer.analyze_wav(file_path)
                line = analyzer.generate_oto_text(filename, params)
                oto_lines.append(line)
            except Exception as e:
                print(f"Error analyzing {filename}: {e}")

        oto_path = os.path.join(target_voice_dir, "oto.ini")
        try:
            with open(oto_path, "w", encoding="cp932", errors="ignore") as f:
                f.write("\n".join(oto_lines))
            print(f"Successfully generated (legacy): {oto_path}")
        except Exception as e:
            print(f"Failed to write oto.ini: {e}")

    # ======================================================================
    # 【従来実装】ドラッグ&ドロップ
    # ======================================================================

    def dragEnterEvent(self: Any, event):
        """[LIVE] ドラッグ受け入れ判定"""
        if event.mimeData().hasUrls():
            event.accept()
        else:
            event.ignore()

    def dropEvent(self: Any, event):
        """[LIVE] ファイルドロップ処理。重いファイル処理は専用ワーカーへ委譲する。"""
        mime_data = event.mimeData()
        if not mime_data.hasUrls():
            return
            
        file_items: List[Dict[str, str]] = []
        for url in mime_data.urls():
            local_path = url.toLocalFile()
            if local_path:
                file_items.append({"path": local_path, "source": "local"})
            else:
                raw_url = url.toString()
                if raw_url:
                    file_items.append({"path": raw_url, "source": "url"})

        for item in file_items:
            file_path = item["path"]
            source_type = item["source"]
            file_lower = file_path.lower()

            if file_lower.endswith(".zip") or (source_type == "url" and ".zip" in file_lower):
                self.import_voice_bank(file_path, source_type=source_type)

            elif file_lower.endswith((".vos", ".mid", ".midi", ".json", ".vose", ".ust", ".vsqx", ".svp")):
                if self.load_file_from_path(file_path):
                    status_bar = self.statusBar()
                    if status_bar:
                        status_bar.showMessage(
                            f"読み込みを開始しました: {os.path.basename(file_path)}", 3000
                        )

    # ======================================================================
    # 【従来実装】その他メソッド
    # ======================================================================

    def load_file_from_path(self: Any, filepath: str) -> bool:
        """Compatibility entry point that routes every supported file through the async loader."""
        return self.load_external_project_async(filepath)

    def _parse_midi(self: Any, filepath: str):
        """互換用MIDIローダー。正式経路は load_midi_file_from_path()."""
        return self.load_midi_file_from_path(filepath)

    def _parse_ustx(self: Any, filepath: str):
        """USTXは未実装であることを明示する。"""
        QMessageBox.information(
            self,
            "未対応形式",
            ".ustx の読み込みは現在未実装です。\nUST / MIDI / JSON / VO-SE プロジェクトをご利用ください。",
        )

    def save_project(self: Any):
        """マルチトラック対応のVO-SEプロジェクト保存。"""
        return bool(self.on_save_project_clicked())

    def _build_project_data(self: Any, file_path: str) -> Dict[str, Any]:
        """Build the canonical VO-SE project payload for manual and automatic saves."""
        tracks = list(getattr(self, "tracks", []) or [])
        timeline = getattr(self, "timeline_widget", None)
        current_idx = int(getattr(self, "current_track_idx", 0))
        if timeline is not None and 0 <= current_idx < len(tracks):
            tracks[current_idx].notes = list(getattr(timeline, "notes_list", []) or [])
        tempo = float(getattr(timeline, "tempo", 120.0)) if timeline is not None else 120.0
        serialized_tracks = []
        for track in tracks:
            serialized_tracks.append({
                "name": str(getattr(track, "name", "Track")),
                "type": str(getattr(track, "track_type", "vocal")),
                "audio_path": str(getattr(track, "audio_path", "") or ""),
                "volume": float(getattr(track, "volume", 1.0)),
                "pan": float(getattr(track, "pan", 0.0)),
                "is_muted": bool(getattr(track, "is_muted", False)),
                "is_solo": bool(getattr(track, "is_solo", False)),
                "engine_type": str(getattr(track, "engine_type", "Aural")),
                "color_label": str(getattr(track, "color_label", "")),
                "voicebank_id": str(getattr(track, "voicebank_id", "") or ""),
                "voicebank_name": str(getattr(track, "voicebank_name", "") or ""),
                "web_track_id": str(getattr(track, "web_track_id", "") or ""),
                "effects": normalize_effect_chain(getattr(track, "effects", []) or []),
                "notes": [n.to_dict() if hasattr(n, "to_dict") else dict(n)
                          for n in (getattr(track, "notes", []) or [])],
            })
        graph = getattr(self, "graph_editor_widget", None)
        all_parameters = getattr(graph, "all_parameters", {}) if graph is not None else {}
        serialized_parameters = {
            name: [
                event.to_dict() if hasattr(event, "to_dict") else {
                    "time": float(getattr(event, "time", 0.0)),
                    "value": float(getattr(event, "value", 0.0)),
                }
                for event in (all_parameters.get(name, []) or [])
            ]
            for name in ("Pitch", "Gender", "Tension", "Breath", "Formant")
        }
        current_voice_id = str(getattr(self, "current_voice_id", "NONE") or "NONE")
        if current_voice_id == "NONE":
            current_voice_id = ""
        project_uuid = str(getattr(self, "_vos_project_uuid", "") or "")
        if not re.fullmatch(r"[A-Za-z0-9-]{1,80}", project_uuid):
            import uuid
            project_uuid = str(uuid.uuid4())
            self._vos_project_uuid = project_uuid
        project_data = {
            "_vos_project_uuid": project_uuid,
            "_google_drive_base_snapshot_id": str(getattr(self, "_google_drive_base_snapshot_id", "") or ""),
            "app_id": "VO_SE_Pro_2026",
            "version": "1.5.0",
            "project_name": os.path.splitext(os.path.basename(file_path))[0],
            "tempo": tempo,
            "current_track_idx": max(0, current_idx),
            "current_time": float(getattr(self, "current_playback_time", 0.0)),
            "current_voice_id": current_voice_id,
            "current_voice": str(getattr(self, "current_voice", "未選択") or "未選択"),
            "effect_chain": _get_master_effect_chain(self),
            "parameters": serialized_parameters,
            "tracks": serialized_tracks,
        }
        return project_data

    def _project_autosave_location(self: Any) -> tuple[str, bool]:
        """Return a logical project path and whether it has been manually saved."""
        current_path = str(getattr(self, "current_project_path", "") or "")
        if current_path:
            return os.path.abspath(os.path.expanduser(current_path)), True
        return os.path.abspath(os.path.join(os.getcwd(), "Untitled.vose")), False

    def _reset_project_autosave_baseline(
        self: Any,
        *,
        clear_recovery: bool = True,
    ) -> None:
        """Mark the current project clean and optionally remove both recovery copies."""
        store = getattr(self, "_project_autosave_store", None)
        export_store = getattr(self, "_project_autosave_export", None)
        if store is None and export_store is None:
            return
        try:
            source_path, _was_saved = self._project_autosave_location()
            project_data = self._build_project_data(source_path)
            fingerprint = (
                store.fingerprint(project_data)
                if store is not None
                else ProjectAutosaveStore.fingerprint(project_data)
            )
            self._last_project_autosave_fingerprint = fingerprint
            self._last_project_download_autosave_fingerprint = fingerprint
            if clear_recovery:
                if store is not None:
                    store.clear()
                if export_store is not None:
                    export_store.clear()
        except (AutosaveError, OSError, TypeError, ValueError):
            logger.exception("自動保存の基準状態を更新できませんでした")

    def setup_project_autosave(self: Any) -> None:
        """Start periodic crash-recovery snapshots after the editor is initialized."""
        from PySide6.QtCore import QTimer

        self._project_autosave_store = ProjectAutosaveStore()
        self._project_autosave_export = ProjectAutosaveExport()
        self._last_project_autosave_fingerprint = ""
        self._last_project_download_autosave_fingerprint = ""
        self._project_autosave_timer = QTimer(self)
        self._project_autosave_timer.setInterval(30_000)
        self._project_autosave_timer.timeout.connect(self._run_project_autosave)

        smoke_test = os.environ.get("VOSE_STARTUP_SMOKE_TEST", "").lower() in {
            "1", "true", "yes", "on",
        }
        disabled = os.environ.get("VOSE_DISABLE_AUTOSAVE", "").lower() in {
            "1", "true", "yes", "on",
        }
        self._reset_project_autosave_baseline(clear_recovery=False)
        if smoke_test or disabled:
            return

        self._project_autosave_timer.start()
        QTimer.singleShot(750, self._check_project_autosave_recovery)

    def _run_project_autosave(self: Any, force: bool = False) -> bool:
        """Save changed project data internally and as a normal .vose in Downloads."""
        store = getattr(self, "_project_autosave_store", None)
        export_store = getattr(self, "_project_autosave_export", None)
        if store is None and export_store is None:
            return False

        mixer = getattr(self, "audio_mixer", None)
        if (
            bool(getattr(self, "is_playing", False))
            or bool(getattr(self, "is_playing_state", False))
            or bool(getattr(self, "is_recording", False))
            or bool(getattr(mixer, "is_playing", False))
        ):
            return False

        try:
            source_path, was_saved = self._project_autosave_location()
            project_data = self._build_project_data(source_path)
            fingerprint = (
                store.fingerprint(project_data)
                if store is not None
                else ProjectAutosaveStore.fingerprint(project_data)
            )
        except (AutosaveError, OSError, TypeError, ValueError) as exc:
            logger.exception("自動保存用プロジェクトデータを作成できません: %s", exc)
            return False

        saved_internal = False
        saved_downloads = False
        errors = []

        internal_fingerprint = getattr(self, "_last_project_autosave_fingerprint", "")
        if store is not None and (force or fingerprint != internal_fingerprint):
            try:
                store.write(project_data, source_path=source_path, was_saved=was_saved)
                self._last_project_autosave_fingerprint = fingerprint
                saved_internal = True
            except (AutosaveError, OSError, TypeError, ValueError) as exc:
                errors.append(f"復旧領域: {exc}")
                logger.exception("アプリ専用領域への自動保存に失敗しました")

        downloads_fingerprint = getattr(
            self, "_last_project_download_autosave_fingerprint", ""
        )
        if export_store is not None and (force or fingerprint != downloads_fingerprint):
            try:
                export_store.write(project_data)
                self._last_project_download_autosave_fingerprint = fingerprint
                saved_downloads = True
            except (AutosaveError, OSError, TypeError, ValueError) as exc:
                errors.append(f"Downloads: {exc}")
                logger.exception("DownloadsへのVO-SEプロジェクト自動保存に失敗しました")

        if saved_internal or saved_downloads:
            status_bar = getattr(self, "statusBar", lambda: None)()
            if status_bar is not None:
                if saved_downloads:
                    status_bar.showMessage(
                        "自動保存しました: ダウンロード / VO-SE Project / AutoSave",
                        3000,
                    )
                elif errors:
                    status_bar.showMessage(
                        "復旧用には自動保存しましたが、Downloadsへのコピーに失敗しました",
                        5000,
                    )
            return True

        if errors:
            status_bar = getattr(self, "statusBar", lambda: None)()
            if status_bar is not None:
                status_bar.showMessage("自動保存に失敗しました: " + " / ".join(errors), 5000)
        return False

    def _check_project_autosave_recovery(self: Any) -> None:
        """Offer the last valid autosave only when it is newer than the source."""
        store = getattr(self, "_project_autosave_store", None)
        if store is None:
            return
        try:
            record = store.read()
        except AutosaveError as exc:
            logger.warning("破損した自動保存ファイルを破棄します: %s", exc)
            try:
                store.clear()
            except AutosaveError:
                logger.exception("破損した自動保存ファイルを削除できません")
            export_store = getattr(self, "_project_autosave_export", None)
            if export_store is not None:
                try:
                    export_store.clear()
                except AutosaveError:
                    logger.exception("破損したDownloads自動保存ファイルを削除できません")
            self.statusBar().showMessage("自動保存ファイルを読み込めませんでした", 5000)
            return
        if record is None:
            return

        source_path = str(record.get("source_path", "") or "")
        if record.get("was_saved") and source_path and os.path.isfile(source_path):
            try:
                from datetime import datetime

                saved_at = datetime.fromisoformat(str(record["saved_at"])).timestamp()
                if os.path.getmtime(source_path) > saved_at + 1.0:
                    store.clear()
                    return
            except (OSError, TypeError, ValueError):
                logger.warning("自動保存と元プロジェクトの更新日時を比較できません")

        reply = QMessageBox.question(
            self,
            "自動保存から復元",
            "前回の作業内容の自動保存が見つかりました。\n"
            "保存されていない変更を復元しますか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            store.clear()
            export_store = getattr(self, "_project_autosave_export", None)
            if export_store is not None:
                try:
                    export_store.clear()
                except AutosaveError:
                    logger.exception("Downloads自動保存ファイルを削除できません")
            return

        logical_path = source_path or os.path.abspath(
            os.path.join(os.getcwd(), "Untitled.vose")
        )
        if not self.load_json_project(logical_path, parsed_data=record["project"]):
            return

        if bool(record.get("was_saved")) and source_path and os.path.isfile(source_path):
            self.current_project_path = source_path
        else:
            self.current_project_path = ""
        try:
            store.clear()
        except AutosaveError:
            logger.exception("復元後の自動保存ファイルを削除できません")
        export_store = getattr(self, "_project_autosave_export", None)
        if export_store is not None:
            try:
                export_store.clear()
            except AutosaveError:
                logger.exception("復元後のDownloads自動保存ファイルを削除できません")
        self._reset_project_autosave_baseline(clear_recovery=False)
        self.statusBar().showMessage("前回の自動保存からプロジェクトを復元しました", 6000)

    def stop_project_autosave(self: Any, *, clear_recovery: bool = False) -> None:
        """Stop the timer during a confirmed shutdown; optionally discard recovery."""
        timer = getattr(self, "_project_autosave_timer", None)
        if timer is not None:
            timer.stop()
        if clear_recovery:
            store = getattr(self, "_project_autosave_store", None)
            if store is not None:
                try:
                    store.clear()
                except AutosaveError:
                    logger.exception("終了時に自動保存ファイルを削除できません")
            export_store = getattr(self, "_project_autosave_export", None)
            if export_store is not None:
                try:
                    export_store.clear()
                except AutosaveError:
                    logger.exception("終了時にDownloads自動保存ファイルを削除できません")

    def on_save_project_clicked(self: Any, file_path: Optional[str] = None) -> bool:
        """Save the current project as portable .vos by default; keep legacy JSON import/export."""
        if not file_path:
            file_path, _selected_filter = QFileDialog.getSaveFileName(
                self,
                "プロジェクトを保存",
                "project.vos",
                "VO-SE Project (*.vos);;Legacy VO-SE JSON (*.vose *.json);;All Files (*)",
            )
            if file_path and not os.path.splitext(file_path)[1]:
                file_path += ".vos"
        if not file_path:
            return False
        file_path = os.path.abspath(os.path.expanduser(str(file_path)))
        tmp_file_path = f"{file_path}.tmp"
        try:
            project_data = ProjectIOMixin._build_project_data(self, file_path)
            if os.path.splitext(file_path)[1].lower() == ".vos":
                from modules.utils.vos_archive import write_vos_project

                write_vos_project(file_path, project_data)
            else:
                with open(tmp_file_path, "w", encoding="utf-8") as handle:
                    json.dump(project_data, handle, ensure_ascii=False, indent=2, allow_nan=False)
                os.replace(tmp_file_path, file_path)
            self.current_project_path = file_path
            ProjectIOMixin._reset_project_autosave_baseline(self, clear_recovery=True)
            self.statusBar().showMessage(f"保存完了: {os.path.basename(file_path)}", 3000)
            return True
        except Exception as exc:
            if os.path.exists(tmp_file_path):
                try:
                    os.remove(tmp_file_path)
                except OSError:
                    pass
            logger.exception("プロジェクト保存エラー: %s", exc)
            QMessageBox.critical(self, "保存エラー", f"プロジェクトの保存に失敗しました:\n{exc}")
            return False

    def _resolve_selected_voicebank_path(self: Any) -> Optional[str]:
        """Resolve the selected local voicebank across current and legacy managers."""
        manager = getattr(self, "voice_manager", None)
        if manager is None:
            return None

        # New VoiceManager versions expose this convenience method. Older
        # desktop packages may still load a manager without it, so do not
        # make project I/O depend on that method being present.
        getter = getattr(manager, "get_current_voice_path", None)
        if callable(getter):
            try:
                current_path = getter()
            except Exception:
                logger.debug("Current voice path lookup failed; using compatibility lookup", exc_info=True)
                current_path = None
            if isinstance(current_path, (str, os.PathLike)):
                raw_current_path = os.fspath(current_path).strip()
                # An empty legacy/fallback value must not resolve to the
                # process working directory via abspath("").
                if raw_current_path and not raw_current_path.startswith("__INTERNAL__"):
                    resolved_current_path = os.path.abspath(os.path.expanduser(raw_current_path))
                    if os.path.isdir(resolved_current_path):
                        return resolved_current_path

        # Resolve by the MainWindow selection and the manager's existing
        # voice lookup API. Both legacy dict records and current string paths
        # are supported.
        voice_name = str(getattr(self, "current_voice", "") or "").strip()
        if not voice_name or voice_name in {"未選択", "NONE", "None"}:
            return None

        voice_record = None
        voice_path_getter = getattr(manager, "get_voice_path", None)
        if callable(voice_path_getter):
            try:
                voice_record = voice_path_getter(voice_name)
            except Exception:
                logger.debug("Legacy voice path lookup failed; using voice index", exc_info=True)

        if voice_record is None:
            voices = getattr(manager, "voices", None)
            if isinstance(voices, dict):
                voice_record = voices.get(voice_name)

        if isinstance(voice_record, dict):
            voice_record = voice_record.get("path")
        if isinstance(voice_record, os.PathLike):
            voice_record = os.fspath(voice_record)
        if not isinstance(voice_record, str):
            return None

        voice_record = voice_record.strip()
        if not voice_record or voice_record.startswith("__INTERNAL__"):
            return None

        resolved_path = os.path.abspath(os.path.expanduser(voice_record))
        return resolved_path if os.path.isdir(resolved_path) else None

    def export_analysis_to_oto_ini(self: Any):
        """[LIVE] 解析結果 → oto.ini"""
        import shutil
        target_dir = self._resolve_selected_voicebank_path()
        if not target_dir:
            return
        
        file_path = os.path.join(target_dir, "oto.ini")
        
        if os.path.exists(file_path):
            try:
                shutil.copy2(file_path, file_path + ".bak")
            except Exception as e:
                print(f"Backup Warning: {e}")

        oto_lines = []
        processed_keys = set()
        for note in self.timeline_widget.notes_list:
            if getattr(note, 'has_analysis', False) and note.lyrics not in processed_keys:
                line = f"{note.lyrics}.wav={note.lyrics},0,0,0,{note.pre_utterance},{note.overlap}"
                oto_lines.append(line)
                processed_keys.add(note.lyrics)

        try:
            content = "\n".join(oto_lines)
            with open(file_path, "w", encoding="cp932", errors="replace") as f:
                f.write(content)
            QMessageBox.information(self, "Global Standard Saved", "設定ファイル(oto.ini)を更新しました。")
        except Exception as e:
            QMessageBox.critical(self, "Write Error", f"保存に失敗しました:\n{e}")

    def read_file_safely(self: Any, filepath: str) -> Optional[str]:
        """文字コードを厳密に検証して読み込む。誤った文字コードでの文字化けを防ぐ。"""
        try:
            import chardet
        except ImportError:
            chardet = None

        if not os.path.isfile(filepath):
            logger.warning("ファイルが見つかりません: %s", filepath)
            return None

        try:
            with open(filepath, "rb") as handle:
                raw_data = handle.read()
            if not raw_data:
                return ""

            candidates: List[str] = []
            if raw_data.startswith(bytes((0xEF, 0xBB, 0xBF))):
                candidates.append("utf-8-sig")

            detected_encoding: Optional[str] = None
            confidence = 0.0
            if chardet is not None:
                try:
                    result = chardet.detect(raw_data)
                    detected_encoding = result.get("encoding")
                    confidence = float(result.get("confidence") or 0.0)
                except Exception:
                    detected_encoding = None

            normalized_detected = (detected_encoding.lower().replace("_", "-") if detected_encoding else "")
            known_text_encoding = normalized_detected.startswith("utf-") or normalized_detected in {"cp932", "shift-jis", "shift-jis-2004", "euc-jp", "iso-2022-jp"}
            if detected_encoding and confidence >= 0.80 and known_text_encoding:
                candidates.append(detected_encoding)

            candidates.extend([
                "utf-8-sig",
                "utf-8",
                "cp932",
                "shift_jis",
                "euc_jp",
                "iso2022_jp",
            ])

            tried = set()
            for encoding in candidates:
                normalized = encoding.lower().replace("-", "_")
                if normalized in tried:
                    continue
                tried.add(normalized)
                try:
                    decoded = raw_data.decode(encoding, errors="strict")
                except (UnicodeDecodeError, LookupError):
                    continue
                logger.debug("ファイル読み込み成功: %s (%s)", filepath, encoding)
                return decoded

            # Last-resort fallback is explicit and logged; successful strict
            # decoding is preferred so a wrong candidate cannot silently mojibake.
            logger.warning("文字コードを確定できず cp932 で置換デコードします: %s", filepath)
            return raw_data.decode("cp932", errors="replace")

        except OSError:
            logger.exception("ファイル読み込みエラー: %s", filepath)
            return None

    def get_safe_installed_name(self: Any, filename: str, zip_path: str) -> str:
        """[LIVE] パス解析"""
        player = cast(Any, getattr(self, 'player', None))
        if player is not None:
            if hasattr(player, 'stop'):
                player.stop()
        
        self.is_playing = False
        
        timeline = cast(Any, getattr(self, 'timeline_widget', None))
        if timeline is not None:
            if hasattr(timeline, 'set_current_time'):
                timeline.set_current_time(0.0)
            
        clean_path = os.path.normpath(filename)
        parts = [p for p in clean_path.split(os.sep) if p]
        
        if len(parts) >= 2:
            return str(parts[-2])
            
        return str(os.path.splitext(os.path.basename(zip_path))[0])

    def on_export_button_clicked(self: Any):
        """WAVを書き出す。長時間レンダリングはGUIを止めずにバックグラウンドで行う。"""
        from modules.data.licensing import LicenseManager

        timeline = getattr(self, "timeline_widget", None)
        graph = getattr(self, "graph_editor_widget", None)
        engine = getattr(self, "vo_se_engine", None)
        if timeline is None or graph is None or engine is None:
            QMessageBox.warning(
                self,
                "エラー",
                "書き出しに必要な初期化が完了していません。",
            )
            return

        notes = list(getattr(timeline, "notes_list", []) or [])
        if not notes:
            QMessageBox.warning(
                self,
                "エラー",
                "ノートがないため書き出しできません。",
            )
            return

        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "音声ファイルを保存",
            "output.wav",
            "WAV Files (*.wav)",
        )
        if not file_path:
            return

        all_params = getattr(graph, "all_parameters", {}) or {}
        parameters: Dict[str, Any] = {
            "Pitch": list(all_params.get("Pitch", [])),
            "Gender": list(all_params.get("Gender", [])),
            "Tension": list(all_params.get("Tension", [])),
            "Breath": list(all_params.get("Breath", [])),
            "Formant": list(all_params.get("Formant", [])),
        }

        playback_worker = getattr(self, "_playback_prepare_thread", None)
        mixer_worker = getattr(self, "_audio_mixer_command_thread", None)
        if (
            playback_worker is not None and playback_worker.isRunning()
        ) or (
            mixer_worker is not None and mixer_worker.isRunning()
        ):
            self.statusBar().showMessage(
                "再生準備・音声デバイス処理の完了後にWAVを書き出してください。", 5000
            )
            return

        start_render = getattr(self, "_start_async_render", None)
        if not callable(start_render):
            QMessageBox.critical(
                self,
                "エラー",
                "非同期レンダリング機能が初期化されていません。",
            )
            return

        started = start_render(
            notes,
            parameters,
            file_path,
            is_pro=LicenseManager.is_pro(),
            play_after_success=False,
        )
        if not started:
            logger.warning("WAV書き出しを開始できませんでした: %s", file_path)

    def _set_project_mixdown_paint_suspended(self: Any, suspended: bool) -> None:
        """Apply the shared render lock while a project mixdown is active."""
        timeline = getattr(self, "timeline_widget", None)
        state = getattr(self, "_project_mixdown_paint_state", None)
        if suspended:
            if state is not None:
                return
            previous_updates = None
            if timeline is not None:
                updates_enabled = getattr(timeline, "updatesEnabled", None)
                try:
                    previous_updates = (
                        bool(updates_enabled()) if callable(updates_enabled) else None
                    )
                except RuntimeError:
                    previous_updates = None
            state = {
                "window_render_active": bool(
                    getattr(self, "_native_render_active", False)
                ),
                "paint_suspended": bool(
                    getattr(timeline, "_render_paint_suspended", False)
                ) if timeline is not None else False,
                "updates_enabled": previous_updates,
            }
            self._project_mixdown_paint_state = state
            # The top-level guard catches events already queued by Qt, even
            # when QWidget.setUpdatesEnabled is unavailable or delayed.
            self._native_render_active = True
            if timeline is not None:
                set_updates = getattr(timeline, "setUpdatesEnabled", None)
                try:
                    timeline._render_paint_suspended = True
                    if callable(set_updates):
                        set_updates(False)
                except (AttributeError, RuntimeError):
                    # The window-level guard remains active as a fallback.
                    pass
            return

        if state is None:
            return
        if timeline is not None:
            try:
                timeline._render_paint_suspended = bool(state["paint_suspended"])
                set_updates = getattr(timeline, "setUpdatesEnabled", None)
                if state["updates_enabled"] is not None and callable(set_updates):
                    set_updates(bool(state["updates_enabled"]))
            except (AttributeError, RuntimeError, KeyError):
                pass
        self._native_render_active = bool(state["window_render_active"])
        self._project_mixdown_paint_state = None

    def export_project_mixdown(self: Any) -> bool:
        """Export every project track to one WAV without changing single-track export."""
        from modules.data.licensing import LicenseManager

        timeline = getattr(self, "timeline_widget", None)
        graph = getattr(self, "graph_editor_widget", None)
        if timeline is None or graph is None:
            QMessageBox.warning(
                self,
                "ミックスダウン",
                "プロジェクトのタイムラインまたはパラメーター画面が初期化されていません。",
            )
            return False

        def is_running(worker: Any) -> bool:
            if worker is None:
                return False
            try:
                return bool(worker.isRunning())
            except (AttributeError, RuntimeError):
                return False

        playback_worker = getattr(self, "_playback_prepare_thread", None)
        mixer_worker = getattr(self, "_audio_mixer_command_thread", None)
        mixdown_worker = getattr(self, "_project_mixdown_worker", None)
        if (
            is_running(playback_worker)
            or is_running(mixer_worker)
            or is_running(mixdown_worker)
            or getattr(self, "current_worker", None) is not None
            or bool(getattr(self, "_native_render_active", False))
        ):
            self.statusBar().showMessage(
                "再生準備・レンダリング・別のミックスダウンが完了してから実行してください。",
                5000,
            )
            return False

        mixer = getattr(self, "audio_mixer", None)
        from modules.backend.audio_mixer import audio_mixer_is_busy
        mixer_busy = audio_mixer_is_busy(mixer)
        if mixer_busy:
            self.statusBar().showMessage(
                "ミックスダウンの前に再生・音声ミキサー処理を停止してください。",
                5000,
            )
            return False

        tracks = list(getattr(self, "tracks", []) or [])
        if not tracks:
            QMessageBox.warning(self, "ミックスダウン", "プロジェクトにトラックがありません。")
            return False

        current_notes = list(getattr(timeline, "notes_list", []) or [])
        current_index = _resolve_project_mixdown_current_index(self, len(tracks))
        # Keep the model and the active editor in sync before snapshotting.
        # The timeline is authoritative while a track is being edited; other
        # tracks retain the note lists saved when they were last deselected.
        if 0 <= current_index < len(tracks):
            active_track = tracks[current_index]
            if str(getattr(active_track, "track_type", "vocal")).lower() == "vocal":
                active_track.notes = list(current_notes)

        track_snapshots = []
        has_renderable_content = False
        for index, track in enumerate(tracks):
            snapshot = copy(track)
            track_type = str(getattr(track, "track_type", "vocal")).lower()
            source_notes = (
                current_notes
                if index == current_index and track_type == "vocal"
                else list(getattr(track, "notes", []) or [])
            )
            # The editor is disabled until the background worker finishes.
            # Keep this list snapshot shallow here; clone note objects in the worker.
            snapshot.notes = list(source_notes)
            snapshot.audio_path = str(getattr(track, "audio_path", "") or "")
            # Do not reuse a stale playback cache from a previous transport session.
            snapshot.playback_path = ""
            snapshot._playback_signature = ""
            if track_type == "vocal":
                resolve_track_voicebank = getattr(self, "_resolve_track_voicebank", None)
                if callable(resolve_track_voicebank):
                    binding = resolve_track_voicebank(
                        track, fallback_id=getattr(self, "current_voice_id", ""), notify=False
                    )
                else:
                    binding = {
                        "id": str(getattr(track, "voicebank_id", "") or getattr(self, "current_voice_id", "")),
                        "path": "",
                    }
                if binding.get("pending"):
                    self.statusBar().showMessage(
                        "Voicebank一覧のスキャン完了後にミックスダウンしてください。", 5000
                    )
                    return False
                snapshot.voicebank_id = str(binding.get("id") or "__INTERNAL__")
                snapshot._voicebank_render_path = str(binding.get("path") or "")
            snapshot.volume = float(getattr(track, "volume", 1.0))
            snapshot.pan = float(getattr(track, "pan", 0.0))
            snapshot.is_muted = bool(getattr(track, "is_muted", False))
            snapshot.is_solo = bool(getattr(track, "is_solo", False))
            track_snapshots.append(snapshot)
            if (track_type == "vocal" and snapshot.notes) or snapshot.audio_path:
                has_renderable_content = True

        if not has_renderable_content:
            QMessageBox.warning(
                self,
                "ミックスダウン",
                "書き出せるノートまたはオーディオトラックがありません。",
            )
            return False

        if any(
            str(getattr(track, "track_type", "vocal")).lower() == "vocal"
            and bool(getattr(track, "notes", []) or [])
            for track in track_snapshots
        ) and getattr(self, "vo_se_engine", None) is None:
            QMessageBox.warning(
                self,
                "ミックスダウン",
                "ボーカルトラックの合成エンジンが初期化されていません。",
            )
            return False

        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "プロジェクト全体をWAVにミックスダウン",
            "project_mixdown.wav",
            "WAV Files (*.wav)",
        )
        if not file_path:
            return False
        if not file_path.lower().endswith(".wav"):
            file_path += ".wav"

        all_params = getattr(graph, "all_parameters", {}) or {}
        parameters: Dict[str, Any] = {
            "Pitch": list(all_params.get("Pitch", [])),
            "Gender": list(all_params.get("Gender", [])),
            "Tension": list(all_params.get("Tension", [])),
            "Breath": list(all_params.get("Breath", [])),
            "Formant": list(all_params.get("Formant", [])),
        }
        try:
            tempo = float(getattr(timeline, "tempo", 120.0))
        except (TypeError, ValueError, OverflowError):
            tempo = 120.0
        if not math.isfinite(tempo) or tempo <= 0.0:
            tempo = 120.0

        effect_chain = _get_master_effect_chain(self)

        vocal_track_names = [
            str(getattr(track, "name", f"Vocal {index + 1}"))
            for index, track in enumerate(track_snapshots)
            if str(getattr(track, "track_type", "vocal")).lower() == "vocal"
            and bool(getattr(track, "notes", []) or [])
        ]
        audio_track_names = [
            str(getattr(track, "name", f"Audio {index + 1}"))
            for index, track in enumerate(track_snapshots)
            if str(getattr(track, "track_type", "vocal")).lower() != "vocal"
            and bool(getattr(track, "audio_path", "") or "")
        ]
        solo_track_names = [
            str(getattr(track, "name", f"Track {index + 1}"))
            for index, track in enumerate(track_snapshots)
            if bool(getattr(track, "is_solo", False))
        ]
        logger.info(
            "Project mixdown snapshot: current=%s vocals=%s audio=%s muted=%s solo=%s",
            current_index,
            vocal_track_names,
            audio_track_names,
            [
                str(getattr(track, "name", f"Track {index + 1}"))
                for index, track in enumerate(track_snapshots)
                if bool(getattr(track, "is_muted", False))
            ],
            solo_track_names,
        )

        worker = _ProjectMixdownWorker(
            getattr(self, "vo_se_engine", None),
            track_snapshots,
            parameters,
            tempo,
            file_path,
            mode_flag=1 if LicenseManager.is_pro() else 0,
            parent=self,
            effect_chain=effect_chain,
        )
        worker.progress.connect(self._on_project_mixdown_progress)
        worker.completed.connect(self._on_project_mixdown_completed)
        worker.failed.connect(self._on_project_mixdown_failed)
        worker.finished.connect(self._on_project_mixdown_thread_finished)
        worker.finished.connect(worker.deleteLater)
        self._project_mixdown_worker = worker

        # ctypes callbacks only write plain integers. Poll those values here,
        # on the GUI thread, so progress UI is never updated from native code.
        progress_timer = QTimer(self)
        progress_timer.setInterval(100)

        def poll_native_mixdown_progress() -> None:
            state = getattr(worker.engine, "_native_render_progress", None)
            context = getattr(worker, "_native_progress_context", None)
            if (
                not isinstance(state, dict)
                or not bool(state.get("active", False))
                or not isinstance(context, dict)
            ):
                return
            try:
                phase_percent = max(
                    0, min(100, int(state.get("overall_pct", 20)))
                )
                offset = max(0, int(context.get("offset", 0)))
                total = max(1, int(context.get("total", 1)))
                overall = int(((offset + phase_percent / 100.0) / total) * 65)
                message = str(context.get("message") or "個別レンダリング中...")
                self._on_project_mixdown_progress(overall, message)
            except (RuntimeError, TypeError, ValueError):
                progress_timer.stop()

        progress_timer.timeout.connect(poll_native_mixdown_progress)
        self._project_mixdown_progress_timer = progress_timer
        progress_timer.start()
        self._set_project_mixdown_paint_suspended(True)
        self._set_playback_preparation_ui(True)
        cancel_button = getattr(self, "cancel_render_btn", None)
        if cancel_button is not None:
            cancel_button.setText("✖ ミックスダウンをキャンセル")
            cancel_button.setVisible(True)
            cancel_button.setEnabled(True)
        eta_label = getattr(self, "render_eta_label", None)
        if eta_label is not None:
            eta_label.setText("ミックスダウン準備中...")
        self.statusBar().showMessage("プロジェクト全体のWAVミックスダウンを開始しました。")
        try:
            worker.start()
        except Exception as exc:
            progress_timer.stop()
            progress_timer.deleteLater()
            self._project_mixdown_progress_timer = None
            self._project_mixdown_worker = None
            self._set_project_mixdown_paint_suspended(False)
            self._set_playback_preparation_ui(False)
            cancel_button = getattr(self, "cancel_render_btn", None)
            if cancel_button is not None:
                cancel_button.setVisible(False)
                cancel_button.setEnabled(False)
                cancel_button.setText("✖ キャンセル")
            eta_label = getattr(self, "render_eta_label", None)
            if eta_label is not None:
                eta_label.setText("エラー")
            QMessageBox.critical(
                self,
                "ミックスダウン",
                f"バックグラウンド処理を開始できませんでした: {exc}",
            )
            return False
        return True

    @Slot(int, str)
    def _on_project_mixdown_progress(self: Any, percent: int, message: str) -> None:
        self.statusBar().showMessage(f"ミックスダウン {int(percent)}% — {message}")

    @Slot(str)
    def _on_project_mixdown_completed(self: Any, output_path: str) -> None:
        self._set_project_mixdown_paint_suspended(False)
        self._set_playback_preparation_ui(False)
        cancel_button = getattr(self, "cancel_render_btn", None)
        if cancel_button is not None:
            cancel_button.setVisible(False)
            cancel_button.setEnabled(False)
            cancel_button.setText("✖ キャンセル")
        eta_label = getattr(self, "render_eta_label", None)
        if eta_label is not None:
            eta_label.setText("完了")
        self.statusBar().showMessage(
            f"プロジェクト全体のWAV書き出しが完了しました: {os.path.basename(output_path)}",
            10000,
        )

    @Slot(str)
    def _on_project_mixdown_failed(self: Any, message: str) -> None:
        self._set_project_mixdown_paint_suspended(False)
        self._set_playback_preparation_ui(False)
        cancel_button = getattr(self, "cancel_render_btn", None)
        if cancel_button is not None:
            cancel_button.setVisible(False)
            cancel_button.setEnabled(False)
            cancel_button.setText("✖ キャンセル")
        eta_label = getattr(self, "render_eta_label", None)
        if eta_label is not None:
            eta_label.setText("キャンセル済み" if "キャンセル" in str(message) else "エラー")
        if "キャンセル" in str(message):
            self.statusBar().showMessage("プロジェクトのミックスダウンをキャンセルしました。", 5000)
            return
        self.statusBar().showMessage("プロジェクトのミックスダウンに失敗しました。", 5000)
        QMessageBox.critical(
            self,
            "ミックスダウンに失敗しました",
            str(message),
        )

    @Slot()
    def _on_project_mixdown_thread_finished(self: Any) -> None:
        self._set_project_mixdown_paint_suspended(False)
        progress_timer = getattr(self, "_project_mixdown_progress_timer", None)
        if progress_timer is not None:
            try:
                progress_timer.stop()
                progress_timer.deleteLater()
            except RuntimeError:
                pass
            self._project_mixdown_progress_timer = None

        worker = getattr(self, "_project_mixdown_worker", None)
        if worker is not None:
            try:
                if not worker.isRunning():
                    self._project_mixdown_worker = None
            except RuntimeError:
                self._project_mixdown_worker = None

    def parse_ust_dict_to_note(self: Any, d: Dict[str, Any], current_time_sec: float = 0.0, tempo: float = 120.0) -> Any:
        """[LIVE] UST辞書 → NoteEvent変換"""
        from dataclasses import dataclass
        import importlib

        @dataclass
        class _UstFallbackNoteEvent:
            lyrics: str
            note_number: int
            start_time: float
            duration: float

        try:
            model_mod = importlib.import_module("modules.data.data_models")
            NoteEventCls: Any = getattr(model_mod, "NoteEvent", _UstFallbackNoteEvent)
        except Exception:
            NoteEventCls = _UstFallbackNoteEvent

        try:
            length_ticks_str = d.get('Length', '480')
            note_num_str = d.get('NoteNum', '64')
            lyric = str(d.get('Lyric', 'あ'))

            length_ticks = int(length_ticks_str)
            note_num = int(note_num_str)

            duration_sec = (length_ticks / 480.0) * (60.0 / tempo)

            note = NoteEventCls(lyrics=lyric, note_number=note_num, start_time=current_time_sec, duration=duration_sec)

            setattr(note, 'length', length_ticks)
            setattr(note, 'lyric', lyric)
            setattr(note, 'note_num', note_num)

            for k, v in d.items():
                if k.startswith("_ust_"):
                    setattr(note, k, v)

            return note, current_time_sec + duration_sec

        except (ValueError, TypeError) as e:
            print(f"DEBUG: UST Parse Error in note: {e}")
            # 壊れたノートをダミーの無音ノートとして混入させると、
            # タイムライン上の位置や後続ノートの時間計算を壊すため、
            # 呼び出し側で無視できる None を返す。
            return None, current_time_sec

    # MainWindow 側の実装を MRO で隠さないため、ここにはダミー実装を置かない。

    def export_to_midi_file(self: Any):
        """現在のボーカルトラックを標準MIDIファイルへ書き出す。"""
        timeline = getattr(self, "timeline_widget", None)
        if timeline is None:
            QMessageBox.warning(self, "MIDI書き出し", "タイムラインが初期化されていません。")
            return False

        tracks = list(getattr(self, "tracks", []) or [])
        current_index = int(getattr(self, "current_track_idx", 0))
        export_tracks: List[Dict[str, Any]] = []
        for index, track in enumerate(tracks):
            if str(getattr(track, "track_type", "vocal")).lower() != "vocal":
                continue
            notes = (
                list(getattr(timeline, "notes_list", []) or [])
                if index == current_index
                else list(getattr(track, "notes", []) or [])
            )
            if notes:
                export_tracks.append({
                    "name": str(getattr(track, "name", f"Vocal {index + 1}")),
                    "notes": notes,
                })

        # Compatibility with older single-track sessions without a track model.
        if not export_tracks:
            notes = list(getattr(timeline, "notes_list", []) or [])
            if notes:
                export_tracks.append({"name": "Vocal", "notes": notes})
        if not export_tracks:
            self.statusBar().showMessage("MIDIに書き出すノートがありません。", 4000)
            return False

        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "MIDIファイルを書き出す",
            "output.mid",
            "MIDI Files (*.mid *.midi)",
        )
        if not file_path:
            return False
        if not file_path.lower().endswith((".mid", ".midi")):
            file_path += ".mid"

        try:
            from modules.data.midi_manager import save_midi_file

            tempo = float(getattr(timeline, "tempo", 120.0))
            save_midi_file(file_path, export_tracks, tempo=tempo)
            self.statusBar().showMessage(
                f"MIDI書き出し完了: {os.path.basename(file_path)}", 5000
            )
            return True
        except Exception as exc:
            logger.exception("MIDI書き出しエラー: %s", exc)
            QMessageBox.critical(
                self,
                "MIDI書き出しエラー",
                f"MIDIファイルの書き出しに失敗しました:\n{exc}",
            )
            return False
