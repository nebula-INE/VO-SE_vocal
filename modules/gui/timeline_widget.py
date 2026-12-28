import json
import math
import logging
import os
import ctypes
import wave
import bisect
from copy import deepcopy
import numpy as np
from datetime import datetime
from typing import List, Dict, Any, Optional, Protocol, runtime_checkable, cast

from PySide6.QtWidgets import (QWidget, QApplication, QInputDialog, QLineEdit,
                               QMainWindow, QMenu, QDialog)
from PySide6.QtCore import Qt, QRect, QRectF, Signal, Slot, QPoint, QPointF, QSize, QObject, QRunnable, QThreadPool
from PySide6.QtGui import (QPainter, QPen, QBrush, QColor, QFont, QAction, QContextMenuEvent,
                            QLinearGradient, QPaintEvent, QMouseEvent, QKeyEvent, QWheelEvent,
                            QPixmap)  # [OPT] QPixmap追加

from modules.gui.pitch_curve_style import PITCH_CURVE_RGB

logger = logging.getLogger(__name__)


class _WaveformWorkerSignals(QObject):
    completed = Signal(str, object)
    failed = Signal(str, str)


class _WaveformWorker(QRunnable):
    def __init__(self, file_path: str, num_peaks: int) -> None:
        super().__init__()
        self.file_path = file_path
        self.num_peaks = num_peaks
        self.signals = _WaveformWorkerSignals()

    def run(self) -> None:
        try:
            from modules.audio.waveform import read_waveform_peaks
            peaks = read_waveform_peaks(self.file_path, self.num_peaks)
            self.signals.completed.emit(self.file_path, peaks)
        except Exception as exc:
            self.signals.failed.emit(self.file_path, str(exc))



# ============================================================
# 1. データモデル
# ============================================================

@runtime_checkable
class NoteEventProtocol(Protocol):
    start_time: float
    duration: float
    note_number: int
    lyrics: str
    is_selected: bool
    phoneme: str
    onset: float
    overlap: float
    pre_utterance: float
    has_analysis: bool
    def to_dict(self) -> Dict[str, Any]: ...


class _FallbackNoteEvent:
    def __init__(self, note_number: int, start_time: float, 
                 duration: float, lyric: str = "あ") -> None:  #順序統一
        self.note_number: int = note_number
        self.start_time: float = start_time
        self.duration: float = duration
        self.lyric: str = lyric  # 
        self.lyrics: str = lyric  # 
        self.is_selected: bool = False
        self.phoneme: str = ""
        self.onset: float = 0.0
        self.overlap: float = 0.0
        self.pre_utterance: float = 0.0
        self.has_analysis: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "note_number": self.note_number,
            "start_time": self.start_time,
            "duration": self.duration,
            "lyric": self.lyric,
            "phoneme": self.phoneme,
            "onset": self.onset,
            "overlap": self.overlap,
            "pre_utterance": self.pre_utterance,
        }


try:
    import modules.data.data_models as _data_models
    NoteEventClass: Any = getattr(_data_models, "NoteEvent", _FallbackNoteEvent)
except Exception:
    NoteEventClass = _FallbackNoteEvent


# ============================================================
# 2. Janome Tokenizer
# ============================================================

class _FallbackTokenizer:
    def tokenize(self, text: str) -> List[Any]:
        return []


try:
    from janome.tokenizer import Tokenizer as _JanomeTokenizer
    _TOKENIZER_CLASS: Any = _JanomeTokenizer
except Exception:
    _TOKENIZER_CLASS = _FallbackTokenizer


# ============================================================
# 3. TimelineWidget
# ============================================================

class TimelineWidget(QWidget):
    """
    VO-SE Pro: メインタイムライン（ピアノロール）

    最適化一覧:
    [OPT-1] グリッドキャッシュ: _grid_pixmap にグリッドを一度だけ描画し、
            スクロール・ズーム変更時のみ再生成する。
            毎フレーム2000本の線を描く処理をゼロコストに削減。

    [OPT-2] 可視範囲クリッピング: _draw_notes / _draw_ai_phoneme_ghosts /
            _draw_parameter_curves で可視範囲外のノートを早期スキップ。
            ノート数が多い曲での描画コストをO(n)→O(visible)に削減。

    [OPT-3] ノート矩形キャッシュ: _note_rects_cache に QRectF を保持し、
            ノートリストが変化したときだけ再計算する。
            get_note_rect() の繰り返し計算を排除。

    [OPT-4] 選択変更の差分更新: is_selected が変わったノートだけ
            update(rect) で部分再描画する（将来拡張用に構造を用意）。
    """

    notes_changed_signal = Signal()
    scroll_synced_signal = Signal(int)
    seek_requested_signal = Signal(float)
    # Undo/Redo用: ノート編集が確定したタイミングで
    # (操作前のnotes_list, 操作後のnotes_list, 操作の説明文) を渡す。
    # notes_changed_signal は描画更新やエンジン同期など高頻度に発火するのに対し、
    # このシグナルは「1つの編集操作が完了した」時にのみ発火する。
    edit_committed_signal = Signal(object, object, str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)

        self._drag_copy_notes: List[Any] = []   # コピー元ノート（移動中）
        self._drag_copy_offset: float = 0.0     # マウス

        self.tempo: float = 120.0
        self.pixels_per_beat: float = 80.0
        self.key_height_pixels: float = 20.0
        self.quantize_resolution: float = 0.25

        self.scroll_x_offset: float = 0.0
        self.scroll_y_offset: float = 0.0
        self._current_playback_time: float = 0.0
        self.is_recording: bool = False
        self.recording_started_at: Optional[float] = None

        self.notes_list: List[Any] = []
        # An already queued Qt paint event may be dispatched after QWidget
        # updates are disabled. Render jobs set this guard so painting returns
        # before touching note caches or allocating QPainter resources.
        self._render_paint_suspended: bool = False
        self.parameters: Dict[str, Dict[float, float]] = {
            "Dynamics": {}, "Pitch": {}, "Vibrato": {}, "Formant": {}
        }
        self.current_param_layer: str = "Pitch"

        # GraphEditorWidgetの実データを直接参照する（ピアノロールのオーバーレイ描画専用）
        self._param_source: Any = None
        self.notes_changed_signal.connect(self._sync_parameter_source_notes)
        self.pitch_curve_edit_enabled: bool = False
        self._pitch_curve_drag_point: Any = None
        self._pitch_curve_drag_points: List[tuple[Any, float, float]] = []
        self._pitch_curve_drag_origin: Optional[QPointF] = None
        self._pitch_curve_selected_points: List[Any] = []
        self._pitch_curve_selection_start: Optional[QPointF] = None
        self._pitch_curve_selection_rect: Optional[QRectF] = None
        self._pitch_curve_selection_base: List[Any] = []
        self._pitch_curve_edit_snapshot: Optional[Any] = None
        self._pitch_curve_pen_last_pos: Optional[QPointF] = None
        # One selected note makes the same piano-roll tool edit its note-local
        # UST Mode 2 bend. With no single note selected, it edits global Pitch
        # automation as before.
        self._pitch_curve_note_target: Optional[Any] = None
        self._pitch_curve_note_events: List[Any] = []
        self._pitch_curve_note_shapes: List[str] = []
        self._pitch_curve_note_semitone_range: float = 2.0
        self.show_parameter_overlay: bool = True
        self.PITCH_AUTOMATION_SEMITONE_RANGE: float = 2.0

        self.audio_level: float = 0.0

        self.edit_mode: Optional[str] = None
        self.drag_start_pos: Optional[QPoint] = None
        self.selection_rect: QRect = QRect()
        self._resizing_note: Optional[Any] = None
        # Undo用: move/resize 操作開始時点のノート状態のスナップショット。
        # mousePressEvent で記録し、mouseReleaseEvent で変化があれば
        # edit_committed_signal を発火してから None に戻す。
        self._edit_snapshot_before: Optional[List[Any]] = None

        self._wave_cache: List[float] = []
        self._wave_cache_path: str = ""
        self._waveform_cache: Dict[str, tuple[tuple[int, int], List[float]]] = {}
        self._waveform_pending: set[str] = set()
        self._waveform_errors: Dict[str, tuple[tuple[int, int], str]] = {}
        self._waveform_workers: Dict[str, _WaveformWorker] = {}
        self._waveform_pool = QThreadPool(self)
        self._waveform_pool.setMaxThreadCount(2)

        self.show_ai_phonemes: bool = True
        self.ai_ghost_alpha: int = 100
        # Web版のGhostTrackOverlayと同じ、他のボーカルトラックのノート透視表示。
        self.show_ghost_tracks: bool = True

        # [OPT-1] グリッドキャッシュ
        self._grid_pixmap: Optional[QPixmap] = None
        self._grid_cache_key: tuple = ()  # (width, height, ppb, kh, scroll_y) で無効化

        # [OPT-3] ノート矩形キャッシュ
        # notes_list の id と scroll に依存するため、
        # _invalidate_note_rects() で明示的に無効化する
        self._note_rects_cache: Dict[int, QRectF] = {}  # id(note) -> QRectF
        self._note_rects_scroll: tuple = ()             # (scroll_x, scroll_y, ppb, kh)
        self._sorted_notes_cache: List[Any] = []
        self._sorted_note_times: List[float] = []
        self._sorted_note_prefix_max_end: List[float] = []
        self._notes_index_dirty: bool = True

        try:
            self.tokenizer: Any = _TOKENIZER_CLASS()
        except Exception:
            self.tokenizer = _FallbackTokenizer()

        self.vose_core: Any = None
        self.init_voice_engine()

        self.setMinimumSize(400, 200)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setToolTip("再生位置を変更: 赤い再生ヘッドをドラッグ、または Alt+クリック")

        self._transient_flashes = []  # トランジェント（一時的）なエフェクト管理用

    def _sync_parameter_source_notes(self) -> None:
        source = self._param_source
        sync = getattr(source, "sync_with_notes", None)
        if callable(sync):
            sync(self.notes_list)

    def set_parameter_source(self, graph_editor_widget: Any) -> None:
        """Register the shared graph editor and sync its note-local UST preview."""
        self._param_source = graph_editor_widget
        self._sync_parameter_source_notes()

    def set_pitch_curve_edit_mode(self, enabled: bool) -> None:
        """Use one piano-roll tool for note-local UST bends and global Pitch automation."""
        self.pitch_curve_edit_enabled = bool(enabled)
        if self.pitch_curve_edit_enabled:
            source = self._param_source
            set_mode = getattr(source, "set_mode", None)
            if callable(set_mode):
                set_mode("Pitch")
            elif source is not None:
                source.current_mode = "Pitch"
            self.set_show_parameter_overlay(True)
            # Resolve the target immediately so the correct curve and handles
            # are visible as soon as edit mode is enabled.
            self._pitch_curve_events()
        else:
            self._pitch_curve_drag_point = None
            self._pitch_curve_drag_points = []
            self._pitch_curve_drag_origin = None
            self._pitch_curve_selected_points = []
            self._pitch_curve_selection_start = None
            self._pitch_curve_selection_rect = None
            self._pitch_curve_selection_base = []
            self._pitch_curve_pen_last_pos = None
            self._pitch_curve_note_target = None
            self._pitch_curve_note_events = []
            self._pitch_curve_note_shapes = []
            if self.edit_mode in (
                "pitch_curve_drag", "pitch_curve_pen", "pitch_curve_select"
            ):
                self.edit_mode = None
                self.drag_start_pos = None
                self._pitch_curve_edit_snapshot = None
        self.setMouseTracking(True)
        self.setCursor(
            Qt.CursorShape.CrossCursor if self.pitch_curve_edit_enabled
            else Qt.CursorShape.ArrowCursor
        )
        self.update()

    def _pitch_curve_events(self) -> Optional[list]:
        """Return note-local bend points for one selected note, or global Pitch points."""
        selected = [
            note for note in self.notes_list
            if bool(getattr(note, "is_selected", False))
        ]
        note = selected[0] if len(selected) == 1 else None
        if note is not None:
            if note is not self._pitch_curve_note_target:
                self._pitch_curve_note_target = note
                self._pitch_curve_note_events = []
                self._pitch_curve_note_shapes = []
                self._pitch_curve_selected_points = []
                try:
                    from modules.data.data_models import PitchEvent
                    from modules.data.ust_parser import UstConverter

                    duration_ms = max(
                        1.0, float(getattr(note, "duration", 0.0) or 0.0) * 1000.0
                    )
                    controls, shapes, _offset = UstConverter._build_ust_control_points(
                        str(getattr(note, "_ust_pbs", "") or ""),
                        str(getattr(note, "_ust_pbw", "") or ""),
                        str(getattr(note, "_ust_pby", "") or ""),
                        str(getattr(note, "_ust_pbm", "") or ""),
                        duration_ms,
                    )
                    if len(controls) < 2:
                        controls = [(0.0, 0.0), (duration_ms, 0.0)]
                        shapes = ["s"]
                    self._pitch_curve_note_semitone_range = min(
                        24.0,
                        max(
                            2.0,
                            math.ceil(
                                max(abs(float(value)) for _time, value in controls) / 2.0
                            ) * 2.0,
                        ),
                    )
                    start_seconds = float(getattr(note, "start_time", 0.0) or 0.0)
                    scale = 8191.0 / self._pitch_curve_note_semitone_range
                    self._pitch_curve_note_events = [
                        PitchEvent(
                            time=start_seconds + float(time_ms) / 1000.0,
                            value=float(semitones) * scale,
                        )
                        for time_ms, semitones in controls
                    ]
                    self._pitch_curve_note_shapes = list(shapes[:len(controls) - 1])
                except (TypeError, ValueError, OverflowError, ZeroDivisionError):
                    self._pitch_curve_note_events = []
                    self._pitch_curve_note_shapes = []
            return self._pitch_curve_note_events

        if self._pitch_curve_note_target is not None:
            self._pitch_curve_note_target = None
            self._pitch_curve_note_events = []
            self._pitch_curve_note_shapes = []
            self._pitch_curve_selected_points = []

        source = self._param_source
        parameters = getattr(source, "all_parameters", None)
        if not isinstance(parameters, dict):
            return None
        events = parameters.get("Pitch")
        return events if isinstance(events, list) else None

    def _sync_note_pitch_curve_events(self) -> None:
        """Write edited piano-roll control points back to the selected note's UST fields."""
        note = self._pitch_curve_note_target
        events = self._pitch_curve_note_events
        if note is None or len(events) < 2:
            return
        try:
            from modules.gui.pitch_curve_dialog import serialize_pitch_points

            start_seconds = float(getattr(note, "start_time", 0.0) or 0.0)
            scale = max(0.001, float(self._pitch_curve_note_semitone_range)) / 8191.0
            points = [
                (
                    (float(point.time) - start_seconds) * 1000.0,
                    float(point.value) * scale,
                )
                for point in sorted(events, key=lambda item: float(item.time))
            ]
            fields = serialize_pitch_points(points, self._pitch_curve_note_shapes)
            for key, value in zip(
                ("_ust_pbs", "_ust_pbw", "_ust_pby", "_ust_pbm"), fields
            ):
                setattr(note, key, value)
            # Explicit-presence flags ensure that a deliberately edited neutral
            # curve is not discarded as an implicit UTAU placeholder.
            note._ust_has_pbs = True
            note._ust_has_pbw = True
            note._ust_has_pby = True
        except (TypeError, ValueError, OverflowError, ZeroDivisionError):
            logger.exception("ノートのピッチカーブをUSTデータへ保存できませんでした")

    def _pitch_curve_snapshot(self) -> Optional[Any]:
        if self._pitch_curve_note_target is not None:
            return self._snapshot_notes()
        source = self._param_source
        snapshot = getattr(source, "_snapshot_parameters", None)
        if callable(snapshot):
            result = snapshot()
            if isinstance(result, dict):
                return result
        parameters = getattr(source, "all_parameters", None)
        if not isinstance(parameters, dict):
            return None
        from copy import deepcopy
        return deepcopy(parameters)

    def _notify_pitch_curve_changed(self) -> None:
        if self._pitch_curve_note_target is not None:
            self._sync_note_pitch_curve_events()
            self.notes_changed_signal.emit()
            source = self._param_source
            update = getattr(source, "update", None)
            if callable(update):
                update()
            self.update()
            return

        source = self._param_source
        signal = getattr(source, "parameters_changed", None)
        parameters = getattr(source, "all_parameters", None)
        if signal is not None and hasattr(signal, "emit") and isinstance(parameters, dict):
            signal.emit(parameters)
        update = getattr(source, "update", None)
        if callable(update):
            update()
        self.update()

    def _commit_pitch_curve_edit(self, description: str) -> None:
        before = self._pitch_curve_edit_snapshot
        if self._pitch_curve_note_target is not None:
            self._commit_edit(before, description)
        else:
            source = self._param_source
            commit = getattr(source, "_commit_edit", None)
            if callable(commit):
                commit(before, description)
        self._pitch_curve_edit_snapshot = None

    def _pitch_curve_note_starts(self) -> List[float]:
        return sorted(float(getattr(note, "start_time", 0.0)) for note in self.notes_list)

    def _pitch_curve_value_at_position(self, pos: QPointF) -> tuple[float, float]:
        time_sec = max(0.0, float(self.x_to_time(pos.x())))
        note_starts = self._pitch_curve_note_starts()
        target_note = self._pitch_curve_note_target if self.pitch_curve_edit_enabled else None
        base_note = (
            float(getattr(target_note, "note_number", 60))
            if target_note is not None
            else self._get_note_pitch_at_time(time_sec, note_starts)
        )
        key_height = max(1.0, float(self.key_height_pixels))
        absolute_pitch = 127.0 - (
            (float(pos.y()) + float(self.scroll_y_offset)) / key_height
        )
        pitch_range = (
            self._pitch_curve_note_semitone_range
            if target_note is not None
            else self.PITCH_AUTOMATION_SEMITONE_RANGE
        )
        pitch_value = (
            (absolute_pitch - base_note)
            * 8191.0
            / max(0.001, float(pitch_range))
        )
        return time_sec, max(-8192.0, min(8191.0, pitch_value))

    def _pitch_curve_point_position(
        self, point: Any, note_starts: Optional[List[float]] = None
    ) -> QPointF:
        time_sec = float(getattr(point, "time", 0.0))
        value = float(getattr(point, "value", 0.0))
        if note_starts is None:
            note_starts = self._pitch_curve_note_starts()
        return QPointF(
            float(self.time_to_x(time_sec)),
            float(self._param_value_to_y("Pitch", time_sec, value, note_starts)),
        )

    def _hit_test_pitch_curve_point(self, pos: QPointF, radius: float = 12.0) -> Any:
        events = self._pitch_curve_events()
        if not events:
            return None
        note_starts = self._pitch_curve_note_starts()
        radius_squared = float(radius) * float(radius)
        nearest = None
        nearest_distance = radius_squared
        for point in events:
            center = self._pitch_curve_point_position(point, note_starts)
            dx = center.x() - pos.x()
            dy = center.y() - pos.y()
            distance = dx * dx + dy * dy
            if distance <= nearest_distance:
                nearest = point
                nearest_distance = distance
        return nearest

    def _set_pitch_curve_selection(self, points: List[Any]) -> None:
        """Keep only live Pitch events in the current multi-selection."""
        events = self._pitch_curve_events() or []
        live_ids = {id(point) for point in events}
        seen: set[int] = set()
        selected = []
        for point in points:
            point_id = id(point)
            if point_id in live_ids and point_id not in seen:
                selected.append(point)
                seen.add(point_id)
        self._pitch_curve_selected_points = selected
        self.update()

    @staticmethod
    def _sample_parameter_curve(
        events: list, mode: str, subdivisions: int = 8
    ) -> List[tuple[float, float]]:
        """Return bounded Catmull-Rom samples for a smooth Pitch preview.

        The stored control points remain untouched; only the visible curve is
        interpolated. Non-Pitch parameters and two-point Pitch curves retain
        their existing straight-line rendering.
        """
        points: List[tuple[float, float]] = []
        for event in events:
            try:
                time_sec = float(getattr(event, "time", 0.0))
                value = float(getattr(event, "value", 0.0))
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(time_sec) and math.isfinite(value):
                points.append((time_sec, value))

        if mode != "Pitch" or len(points) < 3:
            return points

        steps = max(2, int(subdivisions))
        sampled = [points[0]]
        for index in range(len(points) - 1):
            p0 = points[max(0, index - 1)]
            p1 = points[index]
            p2 = points[index + 1]
            p3 = points[min(len(points) - 1, index + 2)]
            t1, v1 = p1
            t2, v2 = p2
            if t2 <= t1:
                continue

            v0 = p0[1]
            v3 = p3[1]
            low_value = min(v1, v2)
            high_value = max(v1, v2)
            for step in range(1, steps + 1):
                u = step / steps
                u2 = u * u
                u3 = u2 * u
                value = 0.5 * (
                    (2.0 * v1)
                    + (-v0 + v2) * u
                    + (2.0 * v0 - 5.0 * v1 + 4.0 * v2 - v3) * u2
                    + (-v0 + 3.0 * v1 - 3.0 * v2 + v3) * u3
                )
                # Prevent spline overshoot between neighbouring control points.
                value = max(low_value, min(high_value, value))
                time_sec = t1 + (t2 - t1) * u
                sampled.append((time_sec, value))

        return sampled

    def _begin_pitch_curve_drag(self, pos: QPointF) -> None:
        """Capture every selected point so a drag preserves their relative shape."""
        events = self._pitch_curve_events() or []
        self._set_pitch_curve_selection(
            self._pitch_curve_selected_points or [self._pitch_curve_drag_point]
        )
        self._pitch_curve_drag_points = [
            (point, float(point.time), float(point.value))
            for point in self._pitch_curve_selected_points
            if point in events
        ]
        self._pitch_curve_drag_origin = QPointF(pos)
        self._pitch_curve_edit_snapshot = self._pitch_curve_snapshot()
        self.edit_mode = "pitch_curve_drag"

    def _move_pitch_curve_selection(self, pos: QPointF) -> None:
        """Move the selected control points by one shared time/pitch offset."""
        origin = self._pitch_curve_drag_origin
        if origin is None or not self._pitch_curve_drag_points:
            return

        pixels_per_beat = max(0.0001, float(self.pixels_per_beat))
        delta_time = self.beats_to_seconds(
            (float(pos.x()) - float(origin.x())) / pixels_per_beat
        )
        # Do not allow one point to cross before time zero.
        delta_time = max(
            delta_time,
            max(-start_time for _point, start_time, _value in self._pitch_curve_drag_points),
        )
        key_height = max(1.0, float(self.key_height_pixels))
        pitch_range = (
            self._pitch_curve_note_semitone_range
            if self._pitch_curve_note_target is not None
            else self.PITCH_AUTOMATION_SEMITONE_RANGE
        )
        delta_value = (
            -(float(pos.y()) - float(origin.y()))
            * 8191.0
            / (key_height * max(0.001, float(pitch_range)))
        )
        # Clamp one shared delta against every selected point. Independent
        # clamps would distort the relative pitch shape at the bend limits.
        min_delta = max(
            -8192.0 - start_value
            for _point, _start_time, start_value in self._pitch_curve_drag_points
        )
        max_delta = min(
            8191.0 - start_value
            for _point, _start_time, start_value in self._pitch_curve_drag_points
        )
        if min_delta <= max_delta:
            delta_value = max(min_delta, min(max_delta, delta_value))
        else:
            delta_value = 0.0

        for point, start_time, start_value in self._pitch_curve_drag_points:
            point.time = max(0.0, start_time + delta_time)
            point.value = start_value + delta_value

        events = self._pitch_curve_events()
        if events is not None:
            events.sort(key=lambda item: float(item.time))
        self._notify_pitch_curve_changed()

    def _update_pitch_curve_selection_rect(self, pos: QPointF) -> None:
        start = self._pitch_curve_selection_start
        if start is None:
            return
        rect = QRectF(start, pos).normalized()
        self._pitch_curve_selection_rect = rect
        selected = list(self._pitch_curve_selection_base)
        selected_ids = {id(point) for point in selected}
        events = self._pitch_curve_events() or []
        note_starts = self._pitch_curve_note_starts()
        hit_rect = rect.adjusted(-6.0, -6.0, 6.0, 6.0)
        for point in events:
            if id(point) in selected_ids:
                continue
            if hit_rect.contains(self._pitch_curve_point_position(point, note_starts)):
                selected.append(point)
                selected_ids.add(id(point))
        self._set_pitch_curve_selection(selected)
        self._pitch_curve_selection_rect = rect

    def _add_pitch_curve_point(self, pos: QPointF) -> Any:
        events = self._pitch_curve_events()
        if events is None:
            return None
        from modules.data.data_models import PitchEvent
        time_sec, value = self._pitch_curve_value_at_position(pos)
        for point in events:
            if abs(float(getattr(point, "time", 0.0)) - time_sec) <= 0.001:
                point.value = value
                events.sort(key=lambda item: float(item.time))
                return point
        point = PitchEvent(time=time_sec, value=value)
        events.append(point)
        events.sort(key=lambda item: float(item.time))
        return point

    def set_show_parameter_overlay(self, enabled: bool) -> None:
        self.show_parameter_overlay = bool(enabled)
        self.update()

    def set_recording_state(self, state: bool, timestamp: float = 0.0) -> None:
        """Track recording state without requiring an unrelated legacy stub."""
        self.is_recording = bool(state)
        self.recording_started_at = float(timestamp) if self.is_recording else None
        self.update()

    def copy_selected_notes_to_clipboard(self) -> None:
        """MainWindow互換: 選択ノートをJSONでクリップボードへ。"""
        try:
            from PySide6.QtWidgets import QApplication
            import json

            selected_pitch_points = [
                point for point in self._pitch_curve_selected_points
                if point in (self._pitch_curve_events() or [])
            ]
            if self.pitch_curve_edit_enabled and selected_pitch_points:
                ordered_points = sorted(
                    selected_pitch_points, key=lambda point: float(point.time)
                )
                first_time = float(ordered_points[0].time)
                payload = {
                    "kind": "vose-pitch-automation",
                    "version": 1,
                    "points": [
                        {
                            "time": float(point.time) - first_time,
                            "value": float(point.value),
                        }
                        for point in ordered_points
                    ],
                }
                QApplication.clipboard().setText(
                    json.dumps(payload, ensure_ascii=False)
                )
                return

            selected = [n for n in self.notes_list if getattr(n, "is_selected", False)]
            payload = []
            for n in selected:
                if hasattr(n, "to_dict"):
                    payload.append(n.to_dict())
                else:
                    payload.append({
                        "start_time": float(getattr(n, "start_time", 0.0)),
                        "duration": float(getattr(n, "duration", 0.0)),
                        "note_number": int(getattr(n, "note_number", 60)),
                        "lyrics": str(getattr(n, "lyrics", "la")),
                    })
    
            QApplication.clipboard().setText(json.dumps(payload, ensure_ascii=False))
        except Exception:
            # CI/環境差異でも落とさない
            pass

    def paste_notes_from_clipboard(self) -> None:
        """MainWindow互換: クリップボードJSONをノートとして追加。"""
        try:
            from PySide6.QtWidgets import QApplication
            import json

            text = QApplication.clipboard().text().strip()
            if not text:
                return

            data = json.loads(text)
            if isinstance(data, dict) and data.get("kind") == "vose-pitch-automation":
                if not self.pitch_curve_edit_enabled:
                    return
                events = self._pitch_curve_events()
                raw_points = data.get("points")
                if events is None or not isinstance(raw_points, list):
                    return

                from modules.data.data_models import PitchEvent

                before = self._pitch_curve_snapshot()
                try:
                    paste_origin = float(self._current_playback_time)
                except (TypeError, ValueError, OverflowError):
                    paste_origin = 0.0
                if not math.isfinite(paste_origin):
                    paste_origin = 0.0
                paste_origin = max(0.0, paste_origin)

                pasted_points = []
                for item in raw_points:
                    if not isinstance(item, dict):
                        continue
                    try:
                        relative_time = float(item.get("time", 0.0))
                        value = float(item.get("value", 0.0))
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if not math.isfinite(relative_time) or not math.isfinite(value):
                        continue
                    point = PitchEvent(
                        time=paste_origin + max(0.0, relative_time),
                        value=max(-8192.0, min(8191.0, value)),
                    )
                    pasted_points.append(point)

                if not pasted_points:
                    return
                pasted_times = [float(point.time) for point in pasted_points]
                events[:] = [
                    point for point in events
                    if all(abs(float(point.time) - pasted_time) > 0.001
                           for pasted_time in pasted_times)
                ]
                events.extend(pasted_points)
                events.sort(key=lambda item: float(item.time))
                self._set_pitch_curve_selection(pasted_points)
                self._pitch_curve_edit_snapshot = before
                self._notify_pitch_curve_changed()
                self._commit_pitch_curve_edit("ピッチカーブ範囲貼り付け")
                return

            if not isinstance(data, list):
                return

            before_snapshot = self._snapshot_notes()

            for item in data:
                if not isinstance(item, dict):
                    continue
                
                # --- 修正ポイント: 定義済みの NoteEventClass (Fallback含む) を使用 ---
                note = NoteEventClass(
                    note_number=int(item.get("note_number", 60)),      # ✅ 正しい順序
                    start_time=float(item.get("start_time", 0.0)),
                    duration=float(item.get("duration", 0.5)),
                    lyric=str(item.get("lyric", item.get("lyrics", "la")))  # ✅ 後方互換性
                )
                note.is_selected = False
                # -----------------------------------------------------------
                
                self.notes_list.append(note)
                
                # 🌟 追加: ペーストされた各ノートに金色のフェードイン・エフェクトをトリガー
                self.trigger_flash(note, "add")

            self._invalidate_note_rects()  # [OPT-3] ノートが増えたのでキャッシュを無効化
            self.notes_changed_signal.emit()
            self._commit_edit(before_snapshot, "ペースト")
            self.update()
        except Exception:
            # CI環境や例外時にプロセスを落とさないためのガード
            pass

    def delete_selected_notes(self) -> None:
        """MainWindow互換: 選択ノート削除。"""
        try:
            before_snapshot = self._snapshot_notes()
            before = len(self.notes_list)
            
            # 🌟 追加: 実際の配列から削除される前に、選択されたノートをスキャンして消滅エフェクトを焼き付ける
            for n in self.notes_list:
                if getattr(n, "is_selected", False):
                    self.trigger_flash(n, "delete")
            
            # ノート配列の削除更新（代表のスマートな内包表記を100%維持）
            self.notes_list = [n for n in self.notes_list if not getattr(n, "is_selected", False)]
            
            if len(self.notes_list) != before:
                self._invalidate_note_rects()
                self.notes_changed_signal.emit()
                self._commit_edit(before_snapshot, "ノート削除")
                self.update()
        except Exception:
            pass

    # --- 座標変換メソッド  ---
    def time_to_x(self, t_seconds: float) -> float:
        """秒単位の時間を現在のスクロール・ズーム状態に応じたX座標に変換"""
        beats = self.seconds_to_beats(t_seconds)
        return beats * self.pixels_per_beat - self.scroll_x_offset

    def x_to_time(self, x_px: float) -> float:
        """X座標を秒単位の時間に変換（逆変換）"""
        beats = (x_px + self.scroll_x_offset) / self.pixels_per_beat
        return self.beats_to_seconds(beats)

    
    # ============================================================
    # [OPT-1] グリッドキャッシュ管理
    # ============================================================

    def _get_grid_cache_key(self) -> tuple:
        return (self.width(), self.height(),
                self.pixels_per_beat, self.key_height_pixels,
                self.scroll_y_offset)

    def _invalidate_grid(self) -> None:
        """スクロール・ズーム変更時にグリッドキャッシュを破棄する"""
        self._grid_pixmap = None

    def _ensure_grid_pixmap(self) -> QPixmap:
        """
        グリッドキャッシュを返す。
        キャッシュキーが変わっていれば再生成する。
        """
        key = self._get_grid_cache_key()
        if self._grid_pixmap is not None and self._grid_cache_key == key:
            return self._grid_pixmap

        # キャッシュミス: グリッドを QPixmap に描画して保存
        pixmap = QPixmap(self.width(), self.height())
        pixmap.fill(QColor(31, 32, 40))   # 白鍵行

        p = QPainter(pixmap)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)  # グリッドはAAなし

        # --- 横線（黒鍵行を沈め、Cの境界を強調） ---
        pen_row = QPen(QColor(46, 48, 60), 1)
        pen_c = QPen(QColor(104, 110, 132), 1)
        for n in range(128):
            y = (127 - n) * self.key_height_pixels - self.scroll_y_offset
            if y + self.key_height_pixels < 0:
                continue
            if y > self.height():
                continue   # nが増えるほどyは減る。ここでbreakすると最初の行で終わってしまう
            if (n % 12) in (1, 3, 6, 8, 10):
                p.fillRect(QRectF(0, y, self.width(), self.key_height_pixels),
                           QColor(20, 21, 26))
            p.setPen(pen_c if n % 12 == 0 else pen_row)
            # 線は音の下端（=Cの下端）に引く
            yl = int(y + self.key_height_pixels)
            p.drawLine(0, yl, self.width(), yl)

        # --- 縦線（小節 > 拍 > 16分）[OPT-2] ---
        first_beat = int(self.scroll_x_offset / self.pixels_per_beat)
        last_beat  = int((self.scroll_x_offset + self.width()) / self.pixels_per_beat) + 2
        show_sub = self.pixels_per_beat >= 90
        pen_sub = QPen(QColor(38, 40, 50), 1)
        pen_beat = QPen(QColor(58, 61, 75), 1)
        pen_bar = QPen(QColor(118, 125, 150), 1)
        for i in range(first_beat, last_beat):
            x = i * self.pixels_per_beat - self.scroll_x_offset
            if show_sub:
                p.setPen(pen_sub)
                for k in (1, 2, 3):
                    xs = int(x + k * self.pixels_per_beat / 4)
                    p.drawLine(xs, 0, xs, self.height())
            p.setPen(pen_bar if i % 4 == 0 else pen_beat)
            p.drawLine(int(x), 0, int(x), self.height())

        p.end()

        self._grid_pixmap = pixmap
        self._grid_cache_key = key
        return pixmap

    # ============================================================
    # [OPT-3] ノート矩形キャッシュ管理
    # ============================================================

    def _get_scroll_key(self) -> tuple:
        return (self.scroll_x_offset, self.scroll_y_offset,
                self.pixels_per_beat, self.key_height_pixels)

    def _invalidate_note_rects(self) -> None:
        """ノートリスト変更時にキャッシュを全破棄する"""
        self._note_rects_cache.clear()
        self._note_rects_scroll = ()
        self._notes_index_dirty = True

    def _ensure_notes_index(self) -> None:
        """ノート変更時だけ索引を再構築し、paintごとのsortを回避する。"""
        if not self._notes_index_dirty:
            return
        self._sorted_notes_cache = sorted(self.notes_list, key=lambda n: n.start_time)
        self._sorted_note_times = [float(n.start_time) for n in self._sorted_notes_cache]
        prefix_max_end: List[float] = []
        max_end = float("-inf")
        for note in self._sorted_notes_cache:
            note_end = float(note.start_time) + max(0.0, float(note.duration))
            max_end = max(max_end, note_end)
            prefix_max_end.append(max_end)
        self._sorted_note_prefix_max_end = prefix_max_end
        self._notes_index_dirty = False

    def _visible_notes(self) -> List[Any]:
        """表示時間範囲と重なるノートだけを、長さに関係なく返す。"""
        self._ensure_notes_index()
        pixels_per_beat = max(0.0001, float(self.pixels_per_beat))
        left_beats = max(0.0, self.scroll_x_offset / pixels_per_beat)
        right_beats = (self.scroll_x_offset + self.width()) / pixels_per_beat
        left = self.beats_to_seconds(left_beats)
        right = self.beats_to_seconds(right_beats)
        # Prefix maximum end-time lets long notes that begin well before the
        # viewport remain visible without an arbitrary fixed look-back window.
        start = bisect.bisect_right(self._sorted_note_prefix_max_end, left)
        end = bisect.bisect_right(self._sorted_note_times, right)
        return self._sorted_notes_cache[start:end]

    def _rebuild_note_rects_if_needed(self) -> None:
        """
        スクロール・ズームが変わったらノート矩形を全再計算する。
        ノートリスト変更時は _invalidate_note_rects() を先に呼ぶこと。
        """
        key = self._get_scroll_key()
        if self._note_rects_scroll == key and self._note_rects_cache:
            return
        self._note_rects_cache = {
            id(n): self._calc_note_rect(n) for n in self._visible_notes()
        }
        self._note_rects_scroll = key

    def _calc_note_rect(self, note: Any) -> QRectF:
        """座標計算の実体（キャッシュなし）"""
        x = self.seconds_to_beats(note.start_time) * self.pixels_per_beat - self.scroll_x_offset
        y = (127 - note.note_number) * self.key_height_pixels - self.scroll_y_offset
        w = self.seconds_to_beats(note.duration) * self.pixels_per_beat
        h = self.key_height_pixels
        return QRectF(x, y, w, h)

    def get_note_rect(self, note: Any) -> QRectF:
        """
        キャッシュ済み矩形を返す。
        マウスイベントなど頻繁に呼ばれる箇所でキャッシュを活用する。
        """
        nid = id(note)
        if nid in self._note_rects_cache:
            return self._note_rects_cache[nid]
        # キャッシュミス（新規ノートなど）: 計算して登録
        rect = self._calc_note_rect(note)
        self._note_rects_cache[nid] = rect
        return rect

    # ============================================================
    # 座標変換
    # ============================================================

    def seconds_to_beats(self, s: float) -> float:
        return s / (60.0 / self.tempo)

    def beats_to_seconds(self, b: float) -> float:
        return b * (60.0 / self.tempo)

    def quantize(self, val: float) -> float:
        return round(val / self.quantize_resolution) * self.quantize_resolution

    # ============================================================
    # 歌詞 → 音素解析
    # ============================================================

    def analyze_lyric_to_phoneme(self, text: str) -> str:
        try:
            tokens = self.tokenizer.tokenize(text)
            phonemes = []
            for t in tokens:
                reading = str(getattr(t, 'reading', '*'))
                surface = str(getattr(t, 'surface', ''))
                phonemes.append(reading if reading != "*" else surface)
            return "".join(phonemes) if phonemes else text
        except Exception:
            return text

    # ============================================================
    # 音声エンジン
    # ============================================================

    def init_voice_engine(self) -> None:
        voice_db_path = "assets/voice_db/"
        if not os.path.exists(voice_db_path):
            return
        for file in os.listdir(voice_db_path):
            if file.endswith(".wav"):
                phoneme = file.replace(".wav", "")
                try:
                    with wave.open(os.path.join(voice_db_path, file), 'rb') as wr:
                        frames = wr.readframes(wr.getnframes())
                        data = np.frombuffer(frames, dtype=np.int16)
                        if self.vose_core:
                            self.vose_core.load_embedded_resource(
                                phoneme.encode('utf-8'),
                                data.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)),
                                len(data)
                            )
                except Exception as e:
                    logger.error(f"Voice load error: {e}")

    # ============================================================
    # データ入出力
    # ============================================================

    def export_all_data(self, file_path: str = "engine_input.json") -> None:
        top = self.window()
        char_name = getattr(top, 'current_voice', "Default_Standard")
        char_id = getattr(top, 'current_voice_id', "__INTERNAL__:standard")
        active_device = getattr(top, 'active_device', "CPU")

        data = {
            "metadata": {
                "tempo": self.tempo,
                "version": "1.4.0",
                "project": "VO-SE_Project",
                "character_name": char_name,
                "character_id": char_id,
                "render_device": active_device,
                "timestamp": datetime.now().isoformat(),
            },
            "notes": [
                {
                    "t": n.start_time, "d": n.duration, "n": n.note_number,
                    "p": self.analyze_lyric_to_phoneme(n.lyrics),
                    "lyric": n.lyrics,
                    "onset": float(getattr(n, 'onset', 0.0)),
                    "overlap": float(getattr(n, 'overlap', 0.0)),
                    "pre_utterance": float(getattr(n, 'pre_utterance', 0.0)),
                    "optimized": bool(getattr(n, 'has_analysis', False)),
                }
                for n in self.notes_list
            ],
            "parameters": {
                "pitch": [
                    {"time": cast(Any, ev).time, "value": cast(Any, ev).value} 
                    for ev in self.parameters.get("Pitch", [])
                ],
                "gender": [
                    {"time": cast(Any, ev).time, "value": cast(Any, ev).value} 
                    for ev in self.parameters.get("Gender", [])
                ],
                "tension": [
                    {"time": cast(Any, ev).time, "value": cast(Any, ev).value} 
                    for ev in self.parameters.get("Tension", [])
                ],
                "breath": [
                    {"time": cast(Any, ev).time, "value": cast(Any, ev).value} 
                    for ev in self.parameters.get("Breath", [])
                ],
            },
        }

        try:
            abs_path = os.path.abspath(file_path)
            os.makedirs(os.path.dirname(abs_path), exist_ok=True)
            with open(abs_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            logger.info(f"Exported (Voice: {char_name}) -> {abs_path}")
            if isinstance(top, QMainWindow):
                sb = top.statusBar()
                if sb:
                    sb.showMessage(f"Export Complete: {char_name}", 5000)
        except Exception as e:
            logger.error(f"Export failed: {e}")

    def get_all_notes_data(self) -> list:
        return self.notes_list

    def get_notes(self) -> list:
        return self.notes_list

    def get_max_beat_position(self) -> float:
        """現在のノート列の最終位置を「拍」単位で返す（スクロールバー範囲計算用）"""
        if not self.notes_list:
            return 0.0
        max_end_sec = max((n.start_time + n.duration) for n in self.notes_list)
        return self.seconds_to_beats(max_end_sec)

    def set_notes(self, notes: List[Any]) -> None:
        self.notes_list = list(notes or [])
        self._invalidate_note_rects()
        self.notes_changed_signal.emit()
        self.update()

    def _snapshot_notes(self) -> List[Any]:
        """
        Undo/Redo用にノートリストの深いコピーを作る。

        NoteEventClass は実行時に modules.data.data_models.NoteEvent または
        _FallbackNoteEvent に動的解決されるため、属性を個別に列挙して
        再構築するのではなく copy.deepcopy で丸ごとコピーする方が安全。
        """
        import copy
        return copy.deepcopy(self.notes_list)

    def _restore_notes_snapshot(self, snapshot: List[Any]) -> None:
        """_snapshot_notes() で取得したスナップショットを復元する(Undo/Redo用)。"""
        import copy
        self.notes_list = copy.deepcopy(snapshot)
        self._invalidate_note_rects()
        self.notes_changed_signal.emit()
        self.update()

    def _commit_edit(self, before_snapshot: Optional[List[Any]], description: str) -> None:
        """
        編集操作の確定処理。

        before_snapshot（操作開始前の状態）と現在の notes_list を比較し、
        実質的な変化がある場合のみ edit_committed_signal を発火して
        MainWindow 側に Undo 履歴への登録を依頼する。
        変化が無い場合（クリックだけでドラッグが発生しなかった等）は発火しない。
        """
        if before_snapshot is None:
            return
        after_snapshot = self._snapshot_notes()
        if self._notes_equal(before_snapshot, after_snapshot):
            return
        self.edit_committed_signal.emit(before_snapshot, after_snapshot, description)

    @staticmethod
    def _notes_equal(a: List[Any], b: List[Any]) -> bool:
        """2つのノートリストが実質的に同じ内容かを比較する(Undo判定用)。"""
        if len(a) != len(b):
            return False
        try:
            for na, nb in zip(a, b):
                if (na.start_time != nb.start_time or
                        na.duration != nb.duration or
                        na.note_number != nb.note_number or
                        getattr(na, "lyrics", None) != getattr(nb, "lyrics", None)):
                    return False
                # UST Mode 2 pitch automation, including interpolation shape and
                # explicit-field markers, is part of the editable note state.
                for attribute in (
                    "_ust_pbs", "_ust_pbw", "_ust_pby", "_ust_pbm",
                    "_ust_has_pbs", "_ust_has_pbw", "_ust_has_pby",
                ):
                    if getattr(na, attribute, None) != getattr(nb, attribute, None):
                        return False
            return True
        except Exception:
            # 比較に失敗した場合は安全側に倒し、変化ありとして扱う
            return False

    def get_selected_notes_range(self) -> Optional[tuple[float, float]]:
        selected = [n for n in self.notes_list if getattr(n, "is_selected", False)]
        if not selected:
            return None
        start = min(float(getattr(n, "start_time", 0.0)) for n in selected)
        end = max(
            float(getattr(n, "start_time", 0.0)) + float(getattr(n, "duration", 0.0))
            for n in selected
        )
        return start, end

    def set_current_time(self, t: float) -> None:
        self.set_playback_time(t)

    def add_note_from_midi(
        self,
        pitch: int,
        start_beat: float,
        duration_beat: float,
        velocity: int = 100,
    ) -> None:
        """Add a timestamped MIDI recording note as a regular undoable edit."""
        before_snapshot = self._snapshot_notes()
        new_note = NoteEventClass(
            note_number=max(0, min(127, int(pitch))),
            start_time=max(0.0, self.beats_to_seconds(float(start_beat))),
            duration=max(0.0, self.beats_to_seconds(float(duration_beat))),
            lyric="あ",
            phonemes=["a"],
            velocity=max(1, min(127, int(velocity))),
        )
        self.notes_list.append(new_note)
        self._invalidate_note_rects()
        self.notes_changed_signal.emit()
        self._commit_edit(before_snapshot, "MIDIノート追加")
        self.update()

    # ============================================================
    # 音声波形
    # ============================================================

    def _waveform_file_signature(self, file_path: str) -> tuple[int, int]:
        stat = os.stat(file_path)
        return (int(stat.st_mtime_ns), int(stat.st_size))

    def _active_waveform_path(self) -> str:
        main_window = self.window()
        tracks = getattr(main_window, "tracks", []) or []
        try:
            current_index = int(getattr(main_window, "current_track_idx", -1))
            current_track = tracks[current_index] if 0 <= current_index < len(tracks) else None
        except (TypeError, ValueError, IndexError):
            current_track = None

        if current_track is not None and str(
            getattr(current_track, "track_type", "")
        ).lower() == "wave":
            track_path = str(getattr(current_track, "audio_path", "") or "")
            if track_path:
                return track_path
        return str(getattr(main_window, "current_audio_path", "") or "")

    def get_audio_peaks(self, file_path: str, num_peaks: int = 2000) -> List[float]:
        """Return cached peaks immediately; otherwise schedule bounded background analysis."""
        if not file_path or not os.path.isfile(file_path):
            return []
        absolute_path = os.path.abspath(file_path)
        try:
            signature = self._waveform_file_signature(absolute_path)
        except OSError:
            return []

        previous_error = self._waveform_errors.get(absolute_path)
        if previous_error is not None and previous_error[0] == signature:
            return []

        cached = self._waveform_cache.get(absolute_path)
        if cached is not None and cached[0] == signature:
            peaks = list(cached[1])
            if self._active_waveform_path() and os.path.abspath(
                self._active_waveform_path()
            ) == absolute_path:
                self._wave_cache_path = absolute_path
                self._wave_cache = peaks
            return peaks

        if absolute_path not in self._waveform_pending:
            worker = _WaveformWorker(absolute_path, num_peaks)
            worker.signals.completed.connect(self._on_waveform_ready)
            worker.signals.failed.connect(self._on_waveform_failed)
            self._waveform_pending.add(absolute_path)
            self._waveform_workers[absolute_path] = worker
            self._waveform_pool.start(worker)
        return []

    @Slot(str, object)
    def _on_waveform_ready(self, file_path: str, peaks: object) -> None:
        absolute_path = os.path.abspath(file_path)
        self._waveform_pending.discard(absolute_path)
        self._waveform_workers.pop(absolute_path, None)
        peak_values = [float(value) for value in peaks] if isinstance(peaks, (list, tuple)) else []
        try:
            signature = self._waveform_file_signature(absolute_path)
        except OSError:
            return
        self._waveform_errors.pop(absolute_path, None)
        self._waveform_cache[absolute_path] = (signature, peak_values)

        main_window = self.window()
        for track in getattr(main_window, "tracks", []) or []:
            track_path = str(getattr(track, "audio_path", "") or "")
            if track_path and os.path.abspath(track_path) == absolute_path:
                track.vose_peaks = list(peak_values)

        active_path = self._active_waveform_path()
        if active_path and os.path.abspath(active_path) == absolute_path:
            self._wave_cache_path = absolute_path
            self._wave_cache = list(peak_values)
            self.update()

    @Slot(str, str)
    def _on_waveform_failed(self, file_path: str, error_message: str) -> None:
        absolute_path = os.path.abspath(file_path)
        self._waveform_pending.discard(absolute_path)
        self._waveform_workers.pop(absolute_path, None)
        try:
            signature = self._waveform_file_signature(absolute_path)
            self._waveform_errors[absolute_path] = (signature, error_message)
        except OSError:
            pass
        active_path = self._active_waveform_path()
        if active_path and os.path.abspath(active_path) == absolute_path:
            main_window = self.window()
            status_bar = getattr(main_window, "statusBar", lambda: None)()
            if status_bar is not None:
                status_bar.showMessage(
                    f"波形を読み込めませんでした: {os.path.basename(file_path)} ({error_message})",
                    6000,
                )

    def _draw_audio_waveform(self, p: QPainter) -> None:
        audio_path = self._active_waveform_path()
        if not audio_path or not os.path.isfile(audio_path):
            return
        peaks = self.get_audio_peaks(audio_path)
        if not peaks:
            return

        p.setPen(QPen(QColor(0, 255, 255, 50), 1))
        mid_y = self.height() / 2.0
        max_h = self.height() * 0.7
        interval_px = (self.tempo / 60.0) * self.pixels_per_beat * 0.05
        for index, peak in enumerate(peaks):
            x = index * interval_px - self.scroll_x_offset
            if x < -interval_px:
                continue
            if x > self.width():
                break
            height = peak * max_h
            p.drawLine(
                int(x),
                int(mid_y - height / 2),
                int(x),
                int(mid_y + height / 2),
            )

    # ============================================================
    # 描画
    # ============================================================

    _PARAM_COLORS: Dict[str, QColor] = {
        "Dynamics": QColor(255, 45, 85),
        "Pitch":    QColor(*PITCH_CURVE_RGB),
        "Vibrato":  QColor(255, 165, 0),
        "Formant":  QColor(200, 100, 255),
    }

    def _is_render_paint_suspended(self) -> bool:
        """Check both the local paint lock and the top-level render lifecycle."""
        if bool(getattr(self, "_render_paint_suspended", False)):
            return True
        try:
            owner = self.window()
            return bool(getattr(owner, "_native_render_active", False))
        except RuntimeError:
            # A widget whose C++ owner is being torn down must not enter paint.
            return True

    def paintEvent(self, event: QPaintEvent) -> None:
        # setUpdatesEnabled(False) cannot retract a paint event already queued
        # by Qt. Check the top-level lifecycle flag before reading note data or
        # creating QPainter, on Windows, macOS, and Linux alike.
        if self._is_render_paint_suspended():
            return
        self._rebuild_note_rects_if_needed()
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)

            p.drawPixmap(0, 0, self._ensure_grid_pixmap())
            self._draw_audio_waveform(p)
            self._draw_glow(p)
            if self.show_ai_phonemes:
                self._draw_ai_phoneme_ghosts(p)
            if self.show_ghost_tracks:
                self._draw_ghost_tracks(p)

            self._draw_notes(p)
            self._draw_note_pitch_curves(p)
            self._draw_parameter_curves(p)
            self._draw_transient_flashes(p)

            self._draw_selection_rect(p)
            self._draw_playhead(p)
        finally:
            # An exception in a paint helper must not leave a live painter
            # attached to the QWidget.
            if p.isActive():
                p.end()

    def trigger_flash(self, note: Any, flash_type: str = "add") -> None:
        """ノートの追加・削除時にグリッド同期型の美麗なフェードエフェクトを発生させる"""
        if not hasattr(self, "_transient_flashes"):
            self._transient_flashes = []

        # オブジェクトそのものではなく固定の「時間・音高」を記録するため、
        # 削除されたノートであってもその座標にエフェクトを焼き付けることが可能
        flash_item = {
            "start_time": float(note.start_time),
            "duration": float(note.duration),
            "note_number": int(note.note_number),
            "type": flash_type,
            "alpha": 220 if flash_type == "add" else 255
        }
        self._transient_flashes.append(flash_item)
        
        # 40ms間隔（約25fps）で滑らかにフェードアウトを計算するタイマーループ
        self._run_flash_animation_step(flash_item, steps=8)

    def _run_flash_animation_step(self, flash_item: dict, steps: int) -> None:
        from PySide6.QtCore import QTimer
        if steps <= 0:
            if flash_item in self._transient_flashes:
                self._transient_flashes.remove(flash_item)
            self.update()
            return

        # 指数関数的にアルファを減衰させて滑らかな消え方を演出
        flash_item["alpha"] = int(flash_item["alpha"] * 0.55)
        self.update()
        
        QTimer.singleShot(40, lambda: self._run_flash_animation_step(flash_item, steps - 1))

    def _draw_transient_flashes(self, p: QPainter) -> None:
        """現在のスクロール・ズーム状態を毎フレーム動的に反映してエフェクトを描画"""
        if not hasattr(self, "_transient_flashes") or not self._transient_flashes:
            return

        for f in self._transient_flashes:
            x = self.time_to_x(f["start_time"])
            y = (127 - f["note_number"]) * self.key_height_pixels - self.scroll_y_offset
            w = self.seconds_to_beats(f["duration"]) * self.pixels_per_beat
            h = self.key_height_pixels

            rect = QRectF(x, y, w, h)
            
            # 可視範囲外（画面外）ならクリッピングして計算リソースを保護
            if rect.right() < 0 or rect.left() > self.width():
                continue

            p.save()
            if f["type"] == "add":
                # 追加時：サイバーゴールド（金色）の鮮烈な枠線＋ネオン塗り
                gold = QColor(255, 215, 0, f["alpha"])
                p.setPen(QPen(gold, 2, Qt.PenStyle.SolidLine))
                p.setBrush(QBrush(QColor(255, 215, 0, int(f["alpha"] * 0.25))))
                p.drawRect(rect)
            elif f["type"] == "delete":
                # 削除時：熱源が融解するように消え去るネオンオレンジ
                orange = QColor(255, 69, 0, f["alpha"])
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(orange))
                p.drawRect(rect)
            p.restore()

    def resizeEvent(self, event: Any) -> None:
        """ウィンドウリサイズ時にグリッドキャッシュを無効化する"""
        self._invalidate_grid()
        super().resizeEvent(event)

    def _draw_glow(self, p: QPainter) -> None:
        if self.audio_level <= 0.001:
            return
        cx = int(self.seconds_to_beats(self._current_playback_time)
                 * self.pixels_per_beat - self.scroll_x_offset)
        gw = int(self.audio_level * 150)
        grad = QLinearGradient(float(cx - gw), 0.0, float(cx + gw), 0.0)
        grad.setColorAt(0, QColor(255, 45, 85, 0))
        grad.setColorAt(0.5, QColor(255, 45, 85, int(self.audio_level * 150)))
        grad.setColorAt(1, QColor(255, 45, 85, 0))
        p.fillRect(self.rect(), QBrush(grad))

    def _draw_ai_phoneme_ghosts(self, p: QPainter) -> None:
        """onset をノート左側にグラデーションで可視化 [OPT-2: 可視範囲クリッピング]"""
        if self._is_render_paint_suspended():
            return
        vw = self.width()
        for n in self._visible_notes():
            rect = self.get_note_rect(n)
            # [OPT-2] 可視範囲外を早期スキップ
            if rect.right() < 0 or rect.left() > vw:
                continue
            onset_px = self.seconds_to_beats(float(getattr(n, 'onset', 0.1))) * self.pixels_per_beat
            ghost_rect = QRectF(rect.left() - onset_px, rect.top(), onset_px, rect.height())
            p.setPen(Qt.PenStyle.NoPen)
            grad = QLinearGradient(ghost_rect.topLeft(), ghost_rect.topRight())
            grad.setColorAt(0, QColor(0, 255, 255, 0))
            grad.setColorAt(1, QColor(0, 255, 255, self.ai_ghost_alpha))
            p.setBrush(QBrush(grad))
            p.drawRect(ghost_rect)
            p.setPen(QPen(QColor(0, 255, 255, 180), 1, Qt.PenStyle.DashLine))
            p.drawLine(int(rect.left()), int(rect.top()),
                       int(rect.left()), int(rect.bottom()))

    def _get_ghost_track_entries(self) -> list[tuple[Any, list[Any]]]:
        """Return notes from other vocal tracks without copying their data."""
        main_window = self.window()
        tracks = getattr(main_window, "tracks", None) or []
        try:
            current_index = int(getattr(main_window, "current_track_idx", -1))
        except (TypeError, ValueError):
            current_index = -1

        entries: list[tuple[Any, list[Any]]] = []
        for index, track in enumerate(tracks):
            if index == current_index or getattr(track, "track_type", "") != "vocal":
                continue
            track_notes = getattr(track, "notes", None) or []
            if track_notes:
                entries.append((track, list(track_notes)))
        return entries

    def _draw_ghost_tracks(self, painter: QPainter) -> None:
        """Render other vocal tracks as non-interactive, translucent piano-roll notes."""
        viewport = self.rect()
        for track, notes in self._get_ghost_track_entries():
            try:
                track_color = QColor(str(getattr(track, "color_label", "#64D2FF")))
                if not track_color.isValid():
                    track_color = QColor("#64D2FF")
                fill = QColor(track_color)
                fill.setAlpha(42)
                outline = QColor(track_color)
                outline.setAlpha(145)
                painter.save()
                try:
                    for note in notes:
                        try:
                            rect = self._calc_note_rect(note)
                        except (AttributeError, TypeError, ValueError):
                            continue
                        if not rect.intersects(QRectF(viewport)):
                            continue
                        painter.setBrush(QBrush(fill))
                        painter.setPen(QPen(outline, 1, Qt.PenStyle.DashLine))
                        painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 3, 3)
                        lyric = str(getattr(note, "lyrics", getattr(note, "lyric", "")) or "")
                        if rect.width() >= 28 and rect.height() >= 12 and lyric:
                            painter.setPen(QColor(track_color).lighter(145))
                            painter.setFont(QFont("Segoe UI", 7, QFont.Weight.Medium))
                            painter.drawText(
                                rect.adjusted(4, 0, -2, 0),
                                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                                lyric,
                            )
                finally:
                    painter.restore()
            except (TypeError, ValueError):
                logger.debug("Skipping invalid ghost track color/data", exc_info=True)

    def _draw_notes(self, painter: QPainter) -> None:
        """
        [VO-SE Pro: Ultra Fast Rendering & High-End UX]
        代表、二分探索に加えて、Apple/Logic Pro級の視覚的階層化(LOD)を実装しました。
        """
        if not self.notes_list:
            return

        # --- 1. 描画範囲の計算 ---
        vh = self.height()

        # --- 2. 高速シーク（変更時だけ構築した索引を再利用） ---
        notes = self._visible_notes()

        # --- 3. 描画ループ ---
        for n in notes:

            rect = self.get_note_rect(n)
            if rect.bottom() < 0 or rect.top() > vh:
                continue

            # --- [三：ブラッシュアップ] 視覚演出ロジック ---
            is_selected = bool(getattr(n, 'is_selected', False))
            
            # 配色決定（Apple Neon Style）
            if is_selected:
                base_color = QColor(255, 159, 10)  # オレンジ
                border_color = base_color.lighter(140)
            else:
                base_color = QColor(10, 132, 255)  # ブルー
                border_color = base_color.lighter(120)

            # A. 本体グラデーション描画
            gradient = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            gradient.setColorAt(0, border_color)   # 上部は明るく
            gradient.setColorAt(1, base_color)     # 下部は基本色
            
            painter.setBrush(QBrush(gradient))
            painter.setPen(QPen(border_color, 1.2)) # わずかに光るエッジ
            painter.drawRoundedRect(rect, 3, 3)

            # B. LOD (Level of Detail) ロジック
            # ノートの横幅に応じて描画する情報の密度を変える
            note_w = rect.width()

            if note_w > 20: # 歌詞を表示する最小幅
                # 歌詞描画
                painter.setPen(Qt.GlobalColor.white)
                painter.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
                
                # テキストがはみ出さないように elidedText 的な処理
                lyric_text = n.lyrics
                painter.drawText(
                    rect.adjusted(5, 0, -2, 0),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    lyric_text
                )

                if note_w > 50 and rect.height() > 18: # 音素を表示する幅と高さ
                    # 音素描画（少し透明度を下げて階層化）
                    painter.setPen(QColor(255, 255, 255, 170))
                    painter.setFont(QFont("Consolas", 7))
                    phoneme = getattr(n, 'phoneme', "") or self.analyze_lyric_to_phoneme(n.lyrics)
                    painter.drawText(
                        rect.adjusted(5, int(self.key_height_pixels * 0.55), 0, 0),
                        Qt.AlignmentFlag.AlignLeft,
                        phoneme
                    )

            # C. 選択中の「グロー（発光）」演出（オプション）
            if is_selected:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(255, 255, 255, 100), 2))
                painter.drawRoundedRect(rect.adjusted(-1, -1, 1, 1), 4, 4)

    def _note_pitch_curve_points(self, note: Any) -> List[tuple[float, float]]:
        """Return sampled (project-seconds, absolute-semitone) points for one note."""
        try:
            from modules.data.ust_parser import (
                UstConverter,
                _interp_shape,
                has_explicit_ust_portamento,
            )
            start_seconds = float(getattr(note, "start_time", 0.0) or 0.0)
            duration_ms = max(1.0, float(getattr(note, "duration", 0.0) or 0.0) * 1000.0)
            base_pitch = float(getattr(note, "note_number", 60))
            if not math.isfinite(start_seconds) or not math.isfinite(duration_ms):
                return []
            if has_explicit_ust_portamento(note):
                controls, shapes, _pbs_offset = UstConverter._build_ust_control_points(
                    str(getattr(note, "_ust_pbs", "") or ""),
                    str(getattr(note, "_ust_pbw", "") or ""),
                    str(getattr(note, "_ust_pby", "") or ""),
                    str(getattr(note, "_ust_pbm", "") or ""),
                    duration_ms,
                )
            else:
                controls = [(0.0, 0.0), (duration_ms, 0.0)]
                shapes = ["s"]
            if len(controls) < 2:
                return []
            first_ms = min(0.0, float(controls[0][0]))
            last_ms = max(duration_ms, float(controls[-1][0]))
            if last_ms <= first_ms:
                return []
            sample_count = max(16, min(128, int((last_ms - first_ms) / 24.0) + 1))
            sampled: List[tuple[float, float]] = []
            for index in range(sample_count + 1):
                time_ms = first_ms + (last_ms - first_ms) * index / sample_count
                offset = float(_interp_shape(time_ms, controls, shapes))
                sampled.append((start_seconds + time_ms / 1000.0, base_pitch + offset))
            return sampled
        except (TypeError, ValueError, OverflowError, ZeroDivisionError):
            return []

    def _draw_note_pitch_curves(self, painter: QPainter) -> None:
        """Draw note-local UST Mode 2 bends and neutral baselines over piano-roll notes."""
        if not self.show_parameter_overlay:
            return
        glow = QColor(*PITCH_CURVE_RGB, 70)
        core = QColor(*PITCH_CURVE_RGB, 235)
        painter.save()
        try:
            for note in self.notes_list:
                # The selected note's editable curve is drawn in the shared
                # Pitch overlay below, with control-point handles.
                if self.pitch_curve_edit_enabled and note is self._pitch_curve_note_target:
                    continue
                points = self._note_pitch_curve_points(note)
                if len(points) < 2:
                    continue
                previous: Optional[QPointF] = None
                for time_seconds, absolute_pitch in points:
                    x = (
                        self.seconds_to_beats(time_seconds) * self.pixels_per_beat
                        - self.scroll_x_offset
                    )
                    if x < -24 or x > self.width() + 24:
                        previous = None
                        continue
                    y = (127.0 - absolute_pitch) * self.key_height_pixels - self.scroll_y_offset
                    current = QPointF(float(x), float(y))
                    if previous is not None:
                        painter.setPen(QPen(
                            glow, 5, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin
                        ))
                        painter.drawLine(previous, current)
                        painter.setPen(QPen(
                            core, 1.8, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin
                        ))
                        painter.drawLine(previous, current)
                    previous = current
        finally:
            painter.restore()

    def _draw_parameter_curves(self, p: QPainter) -> None:
        if not self.show_parameter_overlay or self._param_source is None:
            return

        source = self._param_source
        all_params = getattr(source, "all_parameters", None)
        if not all_params:
            return

        current_mode = getattr(source, "current_mode", "Pitch")
        colors = getattr(source, "colors", self._PARAM_COLORS)

        # Pitchモードの描画がある場合だけ、ノート検索用の開始時刻リストを1回作る
        note_starts = sorted(float(n.start_time) for n in self.notes_list) if self.notes_list else []

        # 非アクティブなパラメーターは薄いゴースト表示
        for name, events in all_params.items():
            if name == current_mode or not events:
                continue
            self._draw_param_events(p, events, name,
                                     colors.get(name, QColor(200, 200, 200)),
                                     alpha=50, width=1, note_starts=note_starts)

        # アクティブなパラメーターは太く鮮やかに、最後に描いて最前面に
        active_events = all_params.get(current_mode, [])
        if self.pitch_curve_edit_enabled and current_mode == "Pitch":
            active_events = self._pitch_curve_events() or []
        if active_events:
            self._draw_param_events(p, active_events, current_mode,
                                     colors.get(current_mode, QColor(255, 255, 255)),
                                     alpha=235, width=2, note_starts=note_starts)

        if self.pitch_curve_edit_enabled and current_mode == "Pitch":
            handle_colour = QColor(colors.get("Pitch", QColor(*PITCH_CURVE_RGB)))
            selected_ids = {id(point) for point in self._pitch_curve_selected_points}
            p.save()
            try:
                for point in active_events:
                    center = self._pitch_curve_point_position(point, note_starts)
                    if not -12.0 <= center.x() <= self.width() + 12.0:
                        continue
                    if id(point) in selected_ids:
                        p.setBrush(QColor(255, 205, 90))
                        p.setPen(QPen(QColor(255, 255, 255, 245), 2.0))
                        p.drawEllipse(center, 8.0, 8.0)
                        p.setBrush(handle_colour)
                        p.setPen(QPen(QColor(255, 255, 255, 235), 1.0))
                        p.drawEllipse(center, 4.0, 4.0)
                    else:
                        p.setBrush(handle_colour)
                        p.setPen(QPen(QColor(245, 250, 255, 230), 1.2))
                        p.drawEllipse(center, 5.0, 5.0)

                if self._pitch_curve_selection_rect is not None:
                    selection_pen = QPen(
                        QColor(*PITCH_CURVE_RGB, 230), 1.4, Qt.PenStyle.DashLine
                    )
                    selection_fill = QColor(*PITCH_CURVE_RGB, 35)
                    p.setPen(selection_pen)
                    p.setBrush(selection_fill)
                    p.drawRect(self._pitch_curve_selection_rect)

                p.setPen(QColor(170, 230, 205))
                p.drawText(
                    10, 18,
                    "PITCH EDIT  ·  Shift-click / drag-select / group drag / Ctrl+C,V"
                )
            finally:
                p.restore()

    def _draw_param_events(self, p: QPainter, events: list, mode: str, color: QColor,
                            alpha: int, width: int, note_starts: List[float]) -> None:
        if not events:
            return

        vw = self.width()
        ordered = sorted(events, key=lambda e: getattr(e, "time", 0.0))

        glow_color = QColor(color)
        glow_color.setAlpha(int(alpha * 0.30))
        glow_pen = QPen(glow_color, width * 3, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)

        core_color = QColor(color)
        core_color.setAlpha(alpha)
        core_pen = QPen(core_color, width, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)

        prev: Optional[QPointF] = None
        samples = self._sample_parameter_curve(ordered, mode)
        for time_sec, value in samples:
            x = (
                self.seconds_to_beats(time_sec) * self.pixels_per_beat
                - self.scroll_x_offset
            )

            if x > vw + 10:
                break

            y = self._param_value_to_y(mode, time_sec, value, note_starts)
            curr = QPointF(x, y)

            if prev is not None and x > -10:
                p.setPen(glow_pen)
                p.drawLine(prev, curr)
                p.setPen(core_pen)
                p.drawLine(prev, curr)

            prev = curr

    def _param_value_to_y(self, mode: str, time_sec: float, value: float,
                          note_starts: List[float]) -> float:
        """パラメーター値をピアノロール上のY座標に変換する。

        Pitch: そのノートの実音高 + ピッチベンド偏差(半音換算) を絶対音高として求め、
               ノート描画と全く同じ座標系 (127 - note_number) * key_height_pixels で
               マッピングする。これによりカーブが実際のノートの上を通って見える。
        それ以外: 0.0〜1.0のパラメーターとして、ピアノロール下部の帯にミニグラフ表示する。
        """
        if mode == "Pitch":
            target_note = self._pitch_curve_note_target if self.pitch_curve_edit_enabled else None
            base_note = (
                float(getattr(target_note, "note_number", 60))
                if target_note is not None
                else self._get_note_pitch_at_time(time_sec, note_starts)
            )
            pitch_range = (
                self._pitch_curve_note_semitone_range
                if target_note is not None
                else self.PITCH_AUTOMATION_SEMITONE_RANGE
            )
            semitone_offset = (value / 8191.0) * pitch_range
            absolute_pitch = base_note + semitone_offset
            return (127.0 - absolute_pitch) * self.key_height_pixels - self.scroll_y_offset

        band_h = max(40.0, self.height() * 0.18)
        band_top = self.height() - band_h - 4
        clamped = max(0.0, min(1.0, value))
        return band_top + band_h * (1.0 - clamped)

    def _get_note_pitch_at_time(self, time_sec: float, note_starts: List[float]) -> float:
        """指定時刻を含む(または直前の)ノートの音高を返す。ノートが1つもなければA4(69)を仮定値とする。
        note_starts は self.notes_list と同じ並び順・昇順ソート済みであること。"""
        if not self.notes_list:
            return 69.0
        self._ensure_notes_index()
        ordered_notes = self._sorted_notes_cache
        ordered_starts = self._sorted_note_times
        if not ordered_notes:
            return 69.0
        idx = bisect.bisect_right(ordered_starts, time_sec) - 1
        if idx < 0:
            return float(ordered_notes[0].note_number)
        return float(ordered_notes[idx].note_number)

    def _draw_selection_rect(self, p: QPainter) -> None:
        if self.edit_mode == "select_box" and self.selection_rect.isValid():
            # Apple風の洗練された選択エリア（システムブルーの透過）
            base_blue = QColor(10, 132, 255)
            
            # 枠線（少し明るく）
            p.setPen(QPen(base_blue.lighter(120), 1.5, Qt.PenStyle.DashLine))
            
            # 塗りつぶし（極めて薄く）
            bg_color = QColor(base_blue)
            bg_color.setAlpha(30)
            p.setBrush(QBrush(bg_color))
            
            p.drawRect(self.selection_rect)

    def _draw_playhead(self, p: QPainter) -> None:
        cx = int(self.seconds_to_beats(self._current_playback_time)
                 * self.pixels_per_beat - self.scroll_x_offset)
                 
        # 画面外なら描画をスキップして負荷削減
        if cx < -10 or cx > self.width() + 10:
            return

        head_color = QColor(255, 45, 85) # ビビッドなレッド（アクセントカラー）

        # 1. 線の発光エフェクト（太い半透明）
        p.setPen(QPen(QColor(255, 45, 85, 80), 3))
        p.drawLine(cx, 0, cx, self.height())

        # 2. 中心のソリッドな線
        p.setPen(QPen(head_color, 1.5))
        p.drawLine(cx, 0, cx, self.height())

        # 3. プレイヘッドの「頭（逆三角形）」を描画
        p.setBrush(QBrush(head_color))
        p.setPen(Qt.PenStyle.NoPen)
        from PySide6.QtCore import QPoint
        p.drawPolygon([
            QPoint(cx - 7, 0),   # 左上
            QPoint(cx + 7, 0),   # 右上
            QPoint(cx, 10)       # 下の尖った部分
        ])

    # ============================================================
    # マウス・ホイールイベント    
    # ============================================================

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            # --- [吸い付くズームのロジック] ---
            zoom_factor = 1.1 if event.angleDelta().y() > 0 else 0.9
            
            # 1. 現在のマウス位置（ピクセル）を取得
            mouse_x = event.position().x()
            
            # 2. ズーム前の「マウス下の時間（拍数）」を固定する
            # (ピクセル + スクロール量) / 倍率 = ズーム前の絶対時間
            time_at_mouse = (mouse_x + self.scroll_x_offset) / self.pixels_per_beat
            
            # 3. 倍率を更新
            self.pixels_per_beat = max(10.0, min(500.0, self.pixels_per_beat * zoom_factor))
            
            # 4. ズーム後のスクロール位置を再計算
            # 新しいスクロール位置 = (絶対時間 * 新倍率) - マウスのピクセル位置
            self.scroll_x_offset = (time_at_mouse * self.pixels_per_beat) - mouse_x
            self.scroll_x_offset = max(0, self.scroll_x_offset)
            
            self._invalidate_grid() # グリッド再描画
            self._invalidate_note_rects()
            self.scroll_synced_signal.emit(int(self.scroll_x_offset))
            self.update()
        else:
            # 通常のスクロール（横）
            delta = event.angleDelta().y()
            self.scroll_x_offset = max(0, self.scroll_x_offset - delta)
            self._invalidate_grid()
            self._invalidate_note_rects()
            self.scroll_synced_signal.emit(int(self.scroll_x_offset))
            self.update()

    def _select_pitch_curve_note_at_position(
        self, pos: QPointF, event: QMouseEvent
    ) -> bool:
        """Select a different note without treating the click as curve drawing."""
        # Pen mode owns every left-button gesture so users can draw across notes.
        if bool(getattr(self._param_source, "pen_mode", False)):
            return False

        candidate = next(
            (
                note for note in reversed(self.notes_list)
                if self.get_note_rect(note).contains(pos)
            ),
            None,
        )
        if candidate is None:
            return False

        # A visible curve handle takes precedence over the note body below it.
        # This is essential while editing project-wide Pitch with no note selected.
        if self._hit_test_pitch_curve_point(pos) is not None:
            return False

        selected = [
            note for note in self.notes_list
            if bool(getattr(note, "is_selected", False))
        ]
        active_note = selected[0] if len(selected) == 1 else None
        if candidate is active_note:
            return False

        additive = bool(
            event.modifiers()
            & (
                Qt.KeyboardModifier.ShiftModifier
                | Qt.KeyboardModifier.ControlModifier
            )
        )
        if additive:
            candidate.is_selected = not bool(
                getattr(candidate, "is_selected", False)
            )
        else:
            for note in self.notes_list:
                note.is_selected = note is candidate

        # A note switch invalidates point selection and any unfinished gesture
        # from the previous target. Re-resolve the bend before repainting.
        self._pitch_curve_selected_points = []
        self._pitch_curve_drag_point = None
        self._pitch_curve_drag_points = []
        self._pitch_curve_drag_origin = None
        self._pitch_curve_selection_start = None
        self._pitch_curve_selection_rect = None
        self._pitch_curve_selection_base = []
        self._pitch_curve_pen_last_pos = None
        self._pitch_curve_edit_snapshot = None
        self.edit_mode = None
        self.drag_start_pos = None
        self._pitch_curve_events()
        self.update()
        event.accept()
        return True

    @property
    def is_seeking_playhead(self) -> bool:
        return self.edit_mode == "seek_playhead"

    def _set_seek_preview_time(self, x_px: float) -> None:
        """Update the visible playhead while the user drags to scrub."""
        try:
            target_time = float(self.x_to_time(float(x_px)))
        except (TypeError, ValueError, OverflowError):
            return
        if not math.isfinite(target_time):
            return
        self._current_playback_time = max(0.0, target_time)
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event is None:
            return
        pos_f = event.position()
        self.drag_start_pos = QPoint(int(pos_f.x()), int(pos_f.y()))

        if self.pitch_curve_edit_enabled:
            events = self._pitch_curve_events()
            source = self._param_source
            if events is None or source is None:
                event.accept()
                return
            if event.button() == Qt.MouseButton.RightButton:
                target = self._hit_test_pitch_curve_point(pos_f)
                if target is not None:
                    selected = self._pitch_curve_selected_points
                    targets = selected if target in selected else [target]
                    target_ids = {id(point) for point in targets}
                    before = self._pitch_curve_snapshot()
                    events[:] = [point for point in events if id(point) not in target_ids]
                    self._set_pitch_curve_selection([
                        point for point in selected if id(point) not in target_ids
                    ])
                    self._pitch_curve_edit_snapshot = before
                    self._notify_pitch_curve_changed()
                    description = (
                        "ピッチカーブポイント一括削除"
                        if len(target_ids) > 1 else "ピッチカーブポイント削除"
                    )
                    self._commit_pitch_curve_edit(description)
                self.drag_start_pos = None
                event.accept()
                return
            if event.button() == Qt.MouseButton.LeftButton:
                # Clicking a different note changes the note-local bend target;
                # curve handles on the active note keep their existing priority.
                if self._select_pitch_curve_note_at_position(pos_f, event):
                    return
                if bool(getattr(source, "pen_mode", False)):
                    self._pitch_curve_selected_points = []
                    self._pitch_curve_edit_snapshot = self._pitch_curve_snapshot()
                    self._pitch_curve_drag_point = self._add_pitch_curve_point(pos_f)
                    self._pitch_curve_pen_last_pos = pos_f
                    self.edit_mode = "pitch_curve_pen"
                    self._notify_pitch_curve_changed()
                    event.accept()
                    return

                target = self._hit_test_pitch_curve_point(pos_f)
                modifiers = event.modifiers()
                additive = bool(
                    modifiers & (
                        Qt.KeyboardModifier.ShiftModifier
                        | Qt.KeyboardModifier.ControlModifier
                    )
                )
                if target is not None:
                    selected = list(self._pitch_curve_selected_points)
                    if additive and target in selected:
                        selected.remove(target)
                        self._set_pitch_curve_selection(selected)
                        self.drag_start_pos = None
                        event.accept()
                        return
                    if target not in selected:
                        selected = selected + [target] if additive else [target]
                    self._set_pitch_curve_selection(selected)
                    self._pitch_curve_drag_point = target
                    self._begin_pitch_curve_drag(pos_f)
                else:
                    self._pitch_curve_selection_start = QPointF(pos_f)
                    self._pitch_curve_selection_rect = QRectF(pos_f, pos_f)
                    self._pitch_curve_selection_base = (
                        list(self._pitch_curve_selected_points) if additive else []
                    )
                    if not additive:
                        self._set_pitch_curve_selection([])
                    self.edit_mode = "pitch_curve_select"
                event.accept()
                return

        # Seeking takes priority only when the red playhead is grabbed, or Alt is held.
        # Pitch-curve editing above keeps its existing mouse gesture semantics.
        if event.button() == Qt.MouseButton.LeftButton:
            seek_by_modifier = bool(
                event.modifiers() & Qt.KeyboardModifier.AltModifier
            )
            playhead_x = self.time_to_x(self._current_playback_time)
            grabbed_playhead = abs(float(pos_f.x()) - playhead_x) <= 8.0
            if seek_by_modifier or grabbed_playhead:
                self.edit_mode = "seek_playhead"
                self._set_seek_preview_time(float(pos_f.x()))
                event.accept()
                return

        if event.button() == Qt.MouseButton.RightButton:
            return


        # ★ Ctrlキーが押されていて、かつノートの上ならコピーモード開始
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            for n in reversed(self.notes_list):
                r = self.get_note_rect(n)
                if r.contains(pos_f):
                    # 選択中のノートをすべてコピー
                    selected = [n for n in self.notes_list if getattr(n, 'is_selected', False)]
                    if not selected:
                        # クリックしたノートだけ選択
                        self.deselect_all()
                        n.is_selected = True
                        selected = [n]
                    
                    # コピーを作成（ディープコピー）
                    import copy
                    self._drag_copy_notes = []
                    for src in selected:
                        clone = copy.deepcopy(src)
                        clone.is_selected = True
                        src.is_selected = False  # 元の選択を外す
                        self.notes_list.append(clone)
                        self._drag_copy_notes.append(clone)

                    self._invalidate_note_rects()
                    # オフセット計算（マウス位置を基点にドラッグ）
                    self._drag_copy_offset = pos_f.x() - self.time_to_x(clone.start_time)
                    self.edit_mode = "drag_copy"
                    self._edit_snapshot_before = self._snapshot_notes()
                    self.update()
                    return

        for n in reversed(self.notes_list):
            r = self.get_note_rect(n)
            if QRectF(r.right() - 12, r.top(), 12, r.height()).contains(pos_f):
                self.edit_mode = "resize"
                self._resizing_note = n
                self._edit_snapshot_before = self._snapshot_notes()
                self.deselect_all()
                n.is_selected = True
                return
            if r.contains(pos_f):
                if not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                    if not n.is_selected:
                        self.deselect_all()
                n.is_selected = True
                self.edit_mode = "move"
                self._edit_snapshot_before = self._snapshot_notes()
                self.update()
                return

        if not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.deselect_all()
        self.edit_mode = "select_box"
        self.selection_rect = QRect(self.drag_start_pos, QSize(0, 0))
        self.update()

    def _get_snapped_time(self, raw_time: float) -> float:
        """[UX: マグネット] 最も近いグリッドに吸い付かせる計算"""
        # grid_unit: 0.25 = 16分音符
        grid_unit = 0.25 
        snapped = round(raw_time / grid_unit) * grid_unit
        
        # 吸い付いた瞬間にわずかにフィードバック（振動や色変化）を
        # 与えるためのフラグをここで立てることも可能です
        return snapped

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if event is None:
            return

        pos_f = event.position()
        if self.pitch_curve_edit_enabled and self.edit_mode == "pitch_curve_drag":
            self._move_pitch_curve_selection(pos_f)
            event.accept()
            return

        if self.pitch_curve_edit_enabled and self.edit_mode == "pitch_curve_select":
            self._update_pitch_curve_selection_rect(pos_f)
            event.accept()
            return

        if self.pitch_curve_edit_enabled and self.edit_mode == "pitch_curve_pen":
            last_pos = self._pitch_curve_pen_last_pos
            interval = max(
                4.0, float(getattr(self._param_source, "pen_interval", 6) or 6)
            )
            if last_pos is None or (pos_f - last_pos).manhattanLength() >= interval:
                self._pitch_curve_drag_point = self._add_pitch_curve_point(pos_f)
                self._pitch_curve_pen_last_pos = pos_f
                self._notify_pitch_curve_changed()
            event.accept()
            return

        if self.edit_mode == "seek_playhead" and (
            event.buttons() & Qt.MouseButton.LeftButton
        ):
            self._set_seek_preview_time(float(pos_f.x()))
            event.accept()
            return

        if self.drag_start_pos is None:
            return

        curr_pos = QPoint(int(pos_f.x()), int(pos_f.y()))

        # --- [1. エッジ・オートスクロール処理] ---
        # ドラッグ中にマウスが画面端にあるかチェック
        self._check_edge_scroll(curr_pos)

        # ★ コピードラッグ中
        if self.edit_mode == "drag_copy" and self._drag_copy_notes:
            dx_beats = (curr_pos.x() - self.drag_start_pos.x()) / self.pixels_per_beat
            dt = self.beats_to_seconds(dx_beats)
            
            # 基点となる最初のノートの元の開始時刻を保持
            base_start = self._drag_copy_notes[0].start_time - dt
            for clone in self._drag_copy_notes:
                clone.start_time = max(0.0, base_start + dt)
            self._invalidate_note_rects()
            self.update()
            return


        if self.edit_mode == "draw_parameter":
            self._add_param_pt(pos_f)

        elif self.edit_mode == "move":
            # --- [2. マグネット・スナップ移動] ---
            # 移動量を拍数で計算
            dx_beats = (curr_pos.x() - self.drag_start_pos.x()) / self.pixels_per_beat
            dy_notes = -int(round((curr_pos.y() - self.drag_start_pos.y()) / self.key_height_pixels))
            
            # クオンタイズ（吸い付き）処理: 例 0.25 = 16分音符
            res = getattr(self, "quantize_resolution", 0.25)
            snapped_dx = round(dx_beats / res) * res
            dt = self.beats_to_seconds(snapped_dx)

            if abs(dt) > 0.0001 or dy_notes != 0:
                for n in self.notes_list:
                    if getattr(n, 'is_selected', False):
                        # スナップした分だけ移動
                        n.start_time = max(0.0, n.start_time + dt)
                        n.note_number = max(0, min(127, n.note_number + dy_notes))
                        # 操作中の視覚フィードバック用フラグ
                        setattr(n, 'is_dragging', True)

                self._invalidate_note_rects()
                # スナップした位置を基準に次のドラッグを開始（累積誤差防止）
                self.drag_start_pos = curr_pos
                self.notes_changed_signal.emit()

        elif self.edit_mode == "resize" and self._resizing_note is not None:
            # --- [3. リサイズのスナップ] ---
            note_start_px = (self.seconds_to_beats(self._resizing_note.start_time) 
                             * self.pixels_per_beat)
            raw_w_beats = (curr_pos.x() + self.scroll_x_offset - note_start_px) / self.pixels_per_beat
            
            res = getattr(self, "quantize_resolution", 0.25)
            snapped_w_beats = max(res, round(raw_w_beats / res) * res)
            
            self._resizing_note.duration = self.beats_to_seconds(snapped_w_beats)
            self._invalidate_note_rects()

        elif self.edit_mode == "select_box":
            self.selection_rect = QRect(self.drag_start_pos, curr_pos).normalized()
            for n in self.notes_list:
                # 高速化した矩形キャッシュを利用
                n.is_selected = self.selection_rect.intersects(self.get_note_rect(n).toRect())

        self.update()

    def _check_edge_scroll(self, pos: QPoint) -> None:
        """ドラッグ中に画面の端で自動スクロールさせる内部メソッド"""
        margin = 40  # 反応する範囲（ピクセル）
        max_speed = 20.0
        scrolled = False
        
        # 右端付近
        if pos.x() > self.width() - margin:
            # 端に近いほど速くスクロール
            ratio = (pos.x() - (self.width() - margin)) / margin
            self.scroll_x_offset += max_speed * min(1.0, ratio)
            scrolled = True
        # 左端付近
        elif pos.x() < margin and self.scroll_x_offset > 0:
            ratio = (margin - pos.x()) / margin
            self.scroll_x_offset = max(0, self.scroll_x_offset - max_speed * min(1.0, ratio))
            scrolled = True

        if scrolled:
            self._invalidate_grid()
            self._invalidate_note_rects()
            self.scroll_synced_signal.emit(int(self.scroll_x_offset))
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self.edit_mode == "seek_playhead":
            target_time = max(0.0, float(self._current_playback_time))
            self.edit_mode = None
            self.drag_start_pos = None
            self.seek_requested_signal.emit(target_time)
            self.update()
            event.accept()
            return

        if self.pitch_curve_edit_enabled and self.edit_mode == "pitch_curve_select":
            self._pitch_curve_selection_start = None
            self._pitch_curve_selection_rect = None
            self._pitch_curve_selection_base = []
            self.edit_mode = None
            self.drag_start_pos = None
            self.update()
            event.accept()
            return

        if self.pitch_curve_edit_enabled and self.edit_mode in (
            "pitch_curve_drag", "pitch_curve_pen"
        ):
            events = self._pitch_curve_events()
            if events is not None:
                events.sort(key=lambda item: float(item.time))
            if self.edit_mode == "pitch_curve_drag":
                self._notify_pitch_curve_changed()
                description = (
                    "ピッチカーブポイント一括移動"
                    if len(self._pitch_curve_drag_points) > 1
                    else "ピッチカーブポイント移動"
                )
            else:
                description = "ピッチカーブペン描画"
            self._commit_pitch_curve_edit(description)
            self._pitch_curve_drag_point = None
            self._pitch_curve_drag_points = []
            self._pitch_curve_drag_origin = None
            self._pitch_curve_pen_last_pos = None
            self.edit_mode = None
            self.drag_start_pos = None
            event.accept()
            return

        if self.edit_mode == "draw_parameter":
            self._smooth_param()

        if self.edit_mode == "drag_copy" and self._drag_copy_notes:
            # コピー完了 → 履歴に登録
            self.notes_changed_signal.emit()
            self._commit_edit(self._edit_snapshot_before, "ノートコピー")
            self._drag_copy_notes = []
            self.edit_mode = None
            self.drag_start_pos = None
            self.update()
            return
        elif self.edit_mode in ("move", "resize"):
            for n in self.notes_list:
                if getattr(n, 'is_selected', False) or n == self._resizing_note:
                    n.start_time = self.beats_to_seconds(
                        self.quantize(self.seconds_to_beats(n.start_time)))
                    n.duration = self.beats_to_seconds(
                        max(self.quantize_resolution,
                            self.quantize(self.seconds_to_beats(n.duration))))
            self._invalidate_note_rects()  # [OPT-3] 量子化後に再計算
            self.notes_changed_signal.emit()
            description = "ノート移動" if self.edit_mode == "move" else "ノートリサイズ"
            self._commit_edit(self._edit_snapshot_before, description)
        self._edit_snapshot_before = None
        self.edit_mode = None
        self._resizing_note = None
        self.drag_start_pos = None
        self.update()
        super().mouseReleaseEvent(event)  # または元のコードをそのままコピー

    def _edit_selected_note_details(self) -> None:
        """Open the full note inspector while preserving project/UST edit history."""
        selected = [note for note in self.notes_list if getattr(note, "is_selected", False)]
        if len(selected) != 1:
            return
        note = selected[0]
        from modules.gui.note_inspector_dialog import NoteInspectorDialog

        dialog = NoteInspectorDialog(note, self.tempo, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        before = self._snapshot_notes()
        if not dialog.apply_to_note(note):
            return
        note.phoneme = self.analyze_lyric_to_phoneme(
            str(getattr(note, "lyrics", getattr(note, "lyric", "")) or "")
        )
        self._invalidate_note_rects()
        self.notes_changed_signal.emit()
        self._commit_edit(before, "ノート詳細編集")
        self.update()

    def _edit_selected_lyric(self) -> None:
        """Edit the selected note's lyric from the same context-menu action as Web."""
        selected = [note for note in self.notes_list if getattr(note, "is_selected", False)]
        if len(selected) != 1:
            return
        note = selected[0]
        current_lyric = str(getattr(note, "lyrics", getattr(note, "lyric", "")) or "")
        text, accepted = QInputDialog.getText(
            self,
            "歌詞の編集",
            "ノートの歌詞:",
            QLineEdit.EchoMode.Normal,
            current_lyric,
        )
        if not accepted or text == current_lyric:
            return
        before = self._snapshot_notes()
        note.lyrics = text
        note.phoneme = self.analyze_lyric_to_phoneme(text)
        self._invalidate_note_rects()
        self.notes_changed_signal.emit()
        self._commit_edit(before, "歌詞編集")
        self.update()

    def _duplicate_selected_notes(self) -> None:
        """Duplicate the selected note block immediately after its current time span."""
        selected = [note for note in self.notes_list if getattr(note, "is_selected", False)]
        if not selected:
            return
        before = self._snapshot_notes()
        first_start = min(float(note.start_time) for note in selected)
        last_end = max(
            float(note.start_time) + max(0.0, float(note.duration))
            for note in selected
        )
        offset = max(0.05, last_end - first_start)
        duplicates = deepcopy(selected)
        for original in selected:
            original.is_selected = False
        for duplicate in duplicates:
            duplicate.start_time = float(duplicate.start_time) + offset
            duplicate.is_selected = True
        self.notes_list.extend(duplicates)
        self._invalidate_note_rects()
        self.notes_changed_signal.emit()
        self._commit_edit(before, "ノート複製")
        self.update()

    def _set_ghost_tracks_visible(self, visible: bool) -> None:
        self.show_ghost_tracks = bool(visible)
        self.update()

    def _edit_selected_pitch_curve(self) -> None:
        """Route the note context-menu command to the same in-place piano-roll editor."""
        selected = [
            note for note in self.notes_list
            if bool(getattr(note, "is_selected", False))
        ]
        if len(selected) != 1:
            try:
                self.window().statusBar().showMessage(
                    "ピッチカーブを編集するノートを1つ選択してください。",
                    5000,
                )
            except (AttributeError, RuntimeError):
                pass
            return
        self.set_pitch_curve_edit_mode(True)
        try:
            self.window().statusBar().showMessage(
                "選択ノートのピッチカーブをピアノロール上で編集できます。"
                " 点をドラッグ、ペンモードで描画、右クリックで削除。",
                6000,
            )
        except (AttributeError, RuntimeError):
            pass
        self.update()

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        menu = QMenu(self)
        selected_notes = [n for n in self.notes_list if getattr(n, 'is_selected', False)]

        act_ghost_tracks = QAction("他トラックのノートを透視", self)
        act_ghost_tracks.setCheckable(True)
        act_ghost_tracks.setChecked(self.show_ghost_tracks)
        act_ghost_tracks.toggled.connect(self._set_ghost_tracks_visible)
        menu.addAction(act_ghost_tracks)
        menu.addSeparator()

        if selected_notes:
            if len(selected_notes) == 1:
                act_edit_lyric = QAction("歌詞を編集...", self)
                act_edit_lyric.triggered.connect(self._edit_selected_lyric)
                menu.addAction(act_edit_lyric)

                act_note_details = QAction("ノート詳細を編集...", self)
                act_note_details.triggered.connect(self._edit_selected_note_details)
                menu.addAction(act_note_details)

                act_pitch_curve = QAction("ピアノロールでこのノートのピッチカーブを編集", self)
                act_pitch_curve.triggered.connect(self._edit_selected_pitch_curve)
                menu.addAction(act_pitch_curve)

            act_duplicate = QAction("選択ノートを複製", self)
            act_duplicate.triggered.connect(self._duplicate_selected_notes)
            menu.addAction(act_duplicate)

            act_delete = QAction("選択ノートを削除", self)
            act_delete.triggered.connect(self.delete_selected_notes)
            menu.addAction(act_delete)
            menu.addSeparator()

            act_clear = QAction(f"選択したノートの {self.current_param_layer} をリセット", self)
            act_clear.triggered.connect(self._clear_selected_params)
            menu.addAction(act_clear)

            act_reset = QAction("歌詞を 'la' にリセット", self)
            act_reset.triggered.connect(self._reset_selected_lyrics)
            menu.addAction(act_reset)

            act_ghost = QAction(
                "AIゴーストを非表示" if self.show_ai_phonemes else "AIゴーストを表示", self)
            act_ghost.triggered.connect(self._toggle_ai_ghost)
            menu.addAction(act_ghost)

            menu.addSeparator()

        act_export = QAction("JSONエクスポート...", self)
        act_export.triggered.connect(self.export_all_data)
        menu.addAction(act_export)

        menu.exec(event.globalPos())

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event is None:
            return
        pos_f = event.position()
        if (
            self.pitch_curve_edit_enabled
            and event.button() == Qt.MouseButton.LeftButton
            and not bool(getattr(self._param_source, "pen_mode", False))
        ):
            before = self._pitch_curve_snapshot()
            point = self._add_pitch_curve_point(pos_f)
            if point is not None:
                self._pitch_curve_edit_snapshot = before
                self._notify_pitch_curve_changed()
                self._commit_pitch_curve_edit("ピッチカーブポイント追加")
            self.drag_start_pos = None
            event.accept()
            return

        for n in self.notes_list:
            if self.get_note_rect(n).contains(pos_f):
                before_snapshot = self._snapshot_notes()
                text, ok = QInputDialog.getText(
                    self, "歌詞入力", "ノートの歌詞:",
                    QLineEdit.EchoMode.Normal, n.lyrics)
                if ok and text:
                    n.lyrics = text
                    n.phoneme = self.analyze_lyric_to_phoneme(text)
                    chars = [str(getattr(t, 'surface', ''))
                             for t in self.tokenizer.tokenize(text)]
                    if len(chars) > 1:
                        self._split_note(n, chars)
                    self._invalidate_note_rects()  # [OPT-3]
                    self.notes_changed_signal.emit()
                    self._commit_edit(before_snapshot, "歌詞編集")
                    self.update()
                return
        # 既存ノート外をダブルクリックした場合は新規ノートを配置
        before_snapshot = self._snapshot_notes()
        beat_pos = (pos_f.x() + self.scroll_x_offset) / self.pixels_per_beat
        start_beat = max(0.0, self.quantize(float(beat_pos)))
        note_number = 127 - int((pos_f.y() + self.scroll_y_offset) / self.key_height_pixels)
        note_number = max(0, min(127, note_number))
        duration_beat = max(self.quantize_resolution, self.quantize_resolution)

        new_note = NoteEventClass(
            note_number=note_number,
            start_time=self.beats_to_seconds(start_beat),
            duration=self.beats_to_seconds(duration_beat),
            lyric="la",
        )
        new_note.is_selected = False
        new_note.phoneme = self.analyze_lyric_to_phoneme("la")
        self.notes_list.append(new_note)
        self._invalidate_note_rects()
        self.notes_changed_signal.emit()
        self._commit_edit(before_snapshot, "ノート追加")
        self.update()

    # ============================================================
    # キーボード操作
    # ============================================================

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event is None:
            return

        modifiers = event.modifiers()
        ctrl = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        key_int = event.key()

        layer_map = {
            Qt.Key.Key_1.value: "Pitch",      # 
            Qt.Key.Key_2.value: "Gender",     # 
            Qt.Key.Key_3.value: "Tension",    # 
            Qt.Key.Key_4.value: "Breath",     #
            Qt.Key.Key_5.value: "Formant",    #
        }

        main_window = self.window()
        status_bar = getattr(main_window, "statusBar", lambda: None)()

        if key_int in layer_map:
            target_layer = layer_map[key_int]
            self.change_layer(target_layer)
            if status_bar:
                status_bar.showMessage(f"Layer switched to: {target_layer}", 2000)

        elif ctrl:
            if key_int == Qt.Key.Key_S.value:
                self.export_all_data()
            elif key_int == Qt.Key.Key_D.value:
                self._duplicate_notes()
            elif key_int == Qt.Key.Key_A.value:
                self.select_all()
            # Ctrl+C / Ctrl+V は MainWindow.copy_action / paste_action
            # (QAction、ファイル/編集メニューにも表示される) と同じ
            # キーシーケンスを持つ。Qt はフォーカスウィジェットの
            # keyPressEvent より先にアプリ全体のショートカットマップを
            # 解決するため、ここに同じ処理を書いても実際には呼ばれず、
            # 死んだコードとして混乱の元になるだけだった。MainWindow側に一本化する。

        # Delete / Backspace は MainWindow.setup_vose_keyboard_navigation の
        # QShortcut (self.delete_selected_note -> timeline_widget.delete_selected())
        # に一本化した。ここに同じ処理を残すと、上記と同じ理由で
        # 常に MainWindow 側の QShortcut に処理を奪われる死んだコードになるため削除した。

        self.update()

    # ============================================================
    # 編集ロジック
    # ============================================================

    def change_layer(self, name: str) -> None:
        self.current_param_layer = name
        if self._param_source is not None and hasattr(self._param_source, "set_mode"):
            self._param_source.set_mode(name)   # GraphEditorWidget側も追従させる
        main_win = self.window()
        if isinstance(main_win, QMainWindow):
            sb = main_win.statusBar()
            if sb:
                sb.showMessage(f"Active Layer: {name}", 2000)
        self.update()
        logger.info(f"Graph Editor: Layer changed to '{name}'")

    def _toggle_ai_ghost(self) -> None:
        self.show_ai_phonemes = not self.show_ai_phonemes
        self.update()

    def _add_param_pt(self, pos: QPointF) -> None:
        t = self.beats_to_seconds((pos.x() + self.scroll_x_offset) / self.pixels_per_beat)
        val = max(0.0, min(1.0, (self.height() - 20 - pos.y()) / (self.height() * 0.4)))
        self.parameters[self.current_param_layer][float(t)] = float(val)
        self.update()

    def _smooth_param(self) -> None:
        layer = self.current_param_layer
        data = self.parameters[layer]
        if len(data) < 3:
            return

        import copy
        before = copy.deepcopy(self.parameters)
        keys = sorted(data.keys())
        smoothed = {}
        for i, t in enumerate(keys):
            window = [data[keys[j]] for j in range(max(0, i - 1), min(len(keys), i + 2))]
            smoothed[t] = sum(window) / len(window)
        self.parameters[layer] = smoothed
        after = copy.deepcopy(self.parameters)

        main_window = self.window()
        history = getattr(main_window, "history", None)
        if history is not None:
            def apply_snapshot(snapshot):
                self.parameters = copy.deepcopy(snapshot)
                self.notes_changed_signal.emit()
                self.update()

            class _ParameterHistoryCommand:
                def redo(self):
                    apply_snapshot(after)

                def undo(self):
                    apply_snapshot(before)

            history.push(_ParameterHistoryCommand())

        self.notes_changed_signal.emit()
        self.update()

    def _clear_selected_params(self) -> None:
        """選択中のノートの時間範囲にある、現在のレイヤーのパラメーターポイントを削除する。
        GraphEditorWidgetの実データ(all_parameters)を操作するように変更。"""
        source = self._param_source
        if source is None or not hasattr(source, "all_parameters"):
            return

        layer = self.current_param_layer
        events = source.all_parameters.get(layer)
        if not events:
            return

        selected_ranges = [
            (n.start_time, n.start_time + n.duration)
            for n in self.notes_list if getattr(n, 'is_selected', False)
        ]
        if not selected_ranges:
            return

        before = source._snapshot_parameters() if hasattr(source, "_snapshot_parameters") else None
        events[:] = [
            ev for ev in events
            if not any(start <= getattr(ev, 'time', 0.0) <= end for start, end in selected_ranges)
        ]

        if hasattr(source, "parameters_changed"):
            source.parameters_changed.emit(source.all_parameters)
        if before is not None and hasattr(source, "_commit_edit"):
            source._commit_edit(before, f"{layer} パラメーターリセット")

        source.update()
        self.update()

    def _reset_selected_lyrics(self) -> None:
        """選択ノートの歌詞を「la」に戻す編集もUndo/Redo対象にする。"""
        selected = [
            n for n in self.notes_list
            if getattr(n, "is_selected", False)
        ]
        if not selected:
            return

        before_snapshot = self._snapshot_notes()
        changed = False
        for n in selected:
            if getattr(n, "lyrics", None) != "la" or getattr(n, "phoneme", None) != "la":
                n.lyrics = "la"
                n.phoneme = "la"
                changed = True

        if changed:
            self.notes_changed_signal.emit()
            self._commit_edit(before_snapshot, "歌詞を 'la' にリセット")
            self.update()

    def _split_note(self, n: Any, chars: List[str]) -> None:
        if n not in self.notes_list:
            return
        single_dur = n.duration / len(chars)
        start_t, pitch = n.start_time, n.note_number
        self.notes_list.remove(n)
        for i, char in enumerate(chars):
            new_n = NoteEventClass(start_t + i * single_dur, single_dur, pitch, char)
            new_n.phoneme = self.analyze_lyric_to_phoneme(char)
            self.notes_list.append(new_n)
        self._invalidate_note_rects()  # [OPT-3]

    def _copy_notes(self) -> None:
        sel = [n for n in self.notes_list if getattr(n, 'is_selected', False)]
        if not sel:
            return
        base_t = min(n.start_time for n in sel)
        payload = [{"l": n.lyrics, "n": n.note_number,
                    "o": n.start_time - base_t, "d": n.duration} for n in sel]
        QApplication.clipboard().setText(json.dumps(payload))

    def _paste_notes(self) -> None:
        try:
            data = json.loads(QApplication.clipboard().text())
            before_snapshot = self._snapshot_notes()
            self.deselect_all()
            for d in data:
                nn = NoteEventClass(
                    self._current_playback_time + d["o"], d["d"], d["n"], d["l"])
                nn.is_selected = True
                nn.phoneme = self.analyze_lyric_to_phoneme(d["l"])
                self.notes_list.append(nn)
            self._invalidate_note_rects()  # [OPT-3]
            self.notes_changed_signal.emit()
            self._commit_edit(before_snapshot, "ペースト")
            self.update()
        except Exception:
            pass

    def _duplicate_notes(self) -> None:
        sel = [n for n in self.notes_list if getattr(n, 'is_selected', False)]
        if not sel:
            return
        before_snapshot = self._snapshot_notes()
        offset = (max(n.start_time + n.duration for n in sel)
                  - min(n.start_time for n in sel))
        self.deselect_all()
        for n in sel:
            clone = NoteEventClass(n.start_time + offset, n.duration,
                                   n.note_number, n.lyrics)
            clone.is_selected = True
            clone.phoneme = n.phoneme
            self.notes_list.append(clone)
        self._invalidate_note_rects()  # [OPT-3]
        self.notes_changed_signal.emit()
        self._commit_edit(before_snapshot, "ノート複製")
        self.update()

    def select_all(self) -> None:
        for n in self.notes_list:
            n.is_selected = True
        self.update()

    def deselect_all(self) -> None:
        for n in self.notes_list:
            n.is_selected = False
        self.update()

    def select_next_note_in_time(self) -> None:
        """
        start_time順で「現在選択中のノートの次」を単一選択する。

        MainWindow.select_next_note (Alt+Right) から呼ばれる。
        以前は self.notes という別管理のリストを操作していたが、
        実際に画面に表示されるデータと同期していなかったため、
        timeline_widget.notes_list を直接参照する形に統一した。
        """
        if not self.notes_list:
            return
        ordered = sorted(self.notes_list, key=lambda n: n.start_time)
        selected_idx = next(
            (i for i, n in enumerate(ordered) if getattr(n, "is_selected", False)),
            None,
        )
        if selected_idx is None:
            next_idx = 0
        elif selected_idx < len(ordered) - 1:
            next_idx = selected_idx + 1
        else:
            return  # 既に末尾のノートを選択中
        self.deselect_all()
        ordered[next_idx].is_selected = True
        self.update()

    def select_prev_note_in_time(self) -> None:
        """start_time順で「現在選択中のノートの前」を単一選択する。MainWindow.select_prev_note (Alt+Left) から呼ばれる。"""
        if not self.notes_list:
            return
        ordered = sorted(self.notes_list, key=lambda n: n.start_time)
        selected_idx = next(
            (i for i, n in enumerate(ordered) if getattr(n, "is_selected", False)),
            None,
        )
        if selected_idx is None or selected_idx == 0:
            return
        self.deselect_all()
        ordered[selected_idx - 1].is_selected = True
        self.update()

    def delete_selected(self) -> None:
        before_snapshot = self._snapshot_notes()
        self.notes_list = [n for n in self.notes_list
                           if not getattr(n, 'is_selected', False)]
        self._invalidate_note_rects()  # [OPT-3]
        self.notes_changed_signal.emit()
        self._commit_edit(before_snapshot, "ノート削除")
        self.update()

    # ============================================================
    # 外部スロット
    # ============================================================

    @Slot(float)
    def update_audio_level(self, level: float) -> None:
        self.audio_level = level
        self.update()

    @Slot(float)
    def set_playback_time(self, t: float) -> None:
        """Sync the playhead and keep it at a stable point while auto-following."""
        try:
            target_time = float(t)
        except (TypeError, ValueError, OverflowError):
            return
        if not math.isfinite(target_time):
            return
        self._current_playback_time = max(0.0, target_time)

        if getattr(self, "auto_scroll_enabled", True):
            # Keep the playhead at the 70% guide after it reaches that point.
            # The previous easing chased a moving target and made the red line
            # appear to wobble while the viewport was catching up.
            playback_px = self.time_to_x(self._current_playback_time) + self.scroll_x_offset
            target_offset = max(0.0, playback_px - self.width() * 0.7)
            if target_offset > self.scroll_x_offset + 0.5:
                self.scroll_x_offset = target_offset
                self._invalidate_grid()

        self.update()

    @Slot(int)
    def set_vertical_offset(self, val: int) -> None:
        self.scroll_y_offset = float(val)
        self._invalidate_grid()        # [OPT-1]
        self.update()

    @Slot(int)
    def set_horizontal_offset(self, val: int) -> None:
        self.scroll_x_offset = float(val)
        self._invalidate_grid()        # [OPT-1]
        self._invalidate_note_rects()  # [OPT-3]
        self.update()
