"""Regression coverage for desktop MIDI recording, pen editing and Linux identity."""

from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.smoke

ROOT = Path(__file__).resolve().parents[1]


def test_pen_mode_is_routed_to_the_graph_editor():
    source = (ROOT / "modules/gui/main_window.py").read_text(encoding="utf-8")
    handler = source.split("def on_pen_mode_toggled", 1)[1].split(
        "def setup_performance_monitoring", 1
    )[0]
    assert 'getattr(self, "graph_editor_widget", None)' in handler
    assert "set_pen_mode(self.pen_mode_enabled)" in handler


def test_record_button_uses_a_real_timeline_recording_api():
    main_source = (ROOT / "modules/gui/main_window.py").read_text(encoding="utf-8")
    timeline_source = (ROOT / "modules/gui/timeline_widget.py").read_text(encoding="utf-8")
    assert "def set_recording_state(" in timeline_source
    assert "timeline.set_recording_state(True, started_at)" in main_source
    assert "timeline.set_recording_state(False, 0.0)" in main_source


def test_external_midi_events_reach_the_timestamped_recording_handler():
    main_source = (ROOT / "modules/gui/main_window.py").read_text(encoding="utf-8")
    midi_source = (ROOT / "modules/data/midi_manager.py").read_text(encoding="utf-8")
    assert "midi_signals.midi_event_record_signal" in main_source
    assert "self._midi_event_record_signal.connect(self.handle_midi_realtime)" in main_source
    assert "def _finish_recording_midi_note(" in main_source
    assert "timeline.add_note_from_midi(" in main_source
    assert "timestamp = time.monotonic()" in midi_source


def test_recording_note_duration_uses_monotonic_clock_domain():
    from modules.gui.main_window import _recording_elapsed_seconds

    # Project-relative start (e.g. 2 seconds) must never be subtracted from
    # a large absolute monotonic timestamp. Both inputs here are monotonic.
    assert _recording_elapsed_seconds(850000.25, 850001.75) == pytest.approx(1.5)
    assert _recording_elapsed_seconds(850001.75, 850001.25) == 0.0
    assert _recording_elapsed_seconds(float("nan"), 850001.75) == 0.0


def test_empty_auto_tune_state_explains_how_to_create_or_import_notes():
    source = (ROOT / "modules/gui/main_window.py").read_text(encoding="utf-8")
    handler = source.split("def auto_tune_selected", 1)[1].split("def ", 1)[0]
    assert "ピアノロールをダブルクリック" in handler
    assert "UST/MIDI" in handler


def test_linux_taskbar_identity_matches_the_packaged_desktop_entry():
    main_source = (ROOT / "main.py").read_text(encoding="utf-8")
    package_source = (ROOT / "scripts/package_linux_deb.sh").read_text(encoding="utf-8")
    assert 'app.setDesktopFileName("vo-se-vocal")' in main_source
    assert "StartupWMClass=VO-SE_vocal_Linux" in package_source


def test_desktop_toolbar_icons_use_readable_sizes():
    source = (ROOT / "modules/gui/main_window.py").read_text(encoding="utf-8")
    assert "ICON_SIZE = QSize(24, 24)" in source
    assert "button.setIconSize(QSize(22, 22))" in source


def test_automation_editor_is_optional_instead_of_taking_piano_roll_space():
    source = (ROOT / "modules/gui/main_window.py").read_text(encoding="utf-8")
    main_area = source.split("def setup_main_editor_area", 1)[1].split(
        "def _init_piano_roll_view", 1
    )[0]
    assert 'QDockWidget("オートメーション", self)' in main_area
    assert 'setObjectName("automationEditorDock")' in main_area
    assert "self.graph_editor_dock.hide()" in main_area
    assert "right_layout.addWidget(timeline_container, 1)" in main_area
    assert "timeline_splitter" not in main_area

    toolbar = source.split("def setup_toolbar", 1)[1].split(
        "def setup_main_editor_area", 1
    )[0]
    assert "self.graph_editor_dock.toggleViewAction()" in toolbar
    assert 'setText("詳細パラメータ")' in toolbar
    assert "self.editor_toolbar.addAction(self.automation_dock_action)" in toolbar

    # Pitch editing stays directly on the piano roll; other automation modes
    # remain available in the optional editor dock.
    assert "self.on_piano_roll_pitch_edit_toggled" in toolbar
    assert 'set_edit_mode = getattr(timeline, "set_pitch_curve_edit_mode", None)' in source
    assert "set_edit_mode(bool(checked))" in source
    assert '("Gender", "gender")' in source
    assert '("Tension", "tension")' in source
    assert '("Breath", "breath")' in source
    assert '("Formant", "formant")' in source


@pytest.fixture(scope="module")
def qapp():
    qt_widgets = pytest.importorskip("PySide6.QtWidgets")
    return qt_widgets.QApplication.instance() or qt_widgets.QApplication([])


def test_graph_widget_pen_mode_can_be_enabled(qapp):
    from modules.gui.graph_editor_widget import GraphEditorWidget

    widget = GraphEditorWidget()
    widget.set_pen_mode(True)
    assert widget.pen_mode is True
    widget.set_pen_mode(False)
    assert widget.pen_mode is False
    widget.close()


def test_timeline_recording_state_and_midi_velocity(qapp):
    from modules.gui.timeline_widget import TimelineWidget

    widget = TimelineWidget()
    widget.tempo = 120.0
    widget.set_recording_state(True, 123.0)
    assert widget.is_recording is True
    assert widget.recording_started_at == 123.0

    widget.add_note_from_midi(64, 1.0, 0.5, 92)
    assert len(widget.notes_list) == 1
    note = widget.notes_list[0]
    assert note.note_number == 64
    assert note.start_time == pytest.approx(0.5)
    assert note.duration == pytest.approx(0.25)
    assert note.velocity == 92
    assert note.lyric == "あ"
    assert note.phonemes == ["a"]
    assert note.to_dict()["phonemes"] == ["a"]

    widget.set_recording_state(False)
    assert widget.is_recording is False
    assert widget.recording_started_at is None
    widget.close()


def test_graph_blank_click_creates_points_in_each_edit_mode(qapp):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from modules.gui.graph_editor_widget import GraphEditorWidget

    widget = GraphEditorWidget()
    widget.resize(360, 180)
    widget.show()
    qapp.processEvents()

    for mode in ("Pitch", "Gender", "Tension", "Breath", "Formant"):
        widget.set_mode(mode)
        QTest.mouseClick(
            widget,
            Qt.MouseButton.LeftButton,
            pos=QPoint(70 + len(widget.all_parameters[mode]) * 35, 85),
        )
        assert len(widget.all_parameters[mode]) == 1
        assert widget.all_parameters[mode][0].time >= 0.0

    widget.close()


def test_note_local_ust_pitch_curve_is_sampled_for_display(qapp):
    from modules.data.data_models import NoteEvent
    from modules.gui.timeline_widget import TimelineWidget

    widget = TimelineWidget()
    note = NoteEvent(note_number=60, start_time=1.0, duration=0.5, lyric="a")
    note._ust_pbs = "0;0"
    note._ust_pbw = "250"
    note._ust_pby = "20"
    note._ust_pbm = "s"

    points = widget._note_pitch_curve_points(note)
    assert len(points) >= 16
    assert points[0][0] == pytest.approx(1.0)
    assert max(pitch for _time, pitch in points) > 61.5
    assert points[-1][0] == pytest.approx(1.5)
    widget.close()


def test_lower_graph_editor_syncs_imported_ust_pitch_curves(qapp):
    from modules.data.data_models import NoteEvent
    from modules.gui.graph_editor_widget import GraphEditorWidget
    from modules.gui.timeline_widget import TimelineWidget

    note = NoteEvent(note_number=60, start_time=1.0, duration=0.5, lyric="a")
    note._ust_pbs = "0;0"
    note._ust_pbw = "250"
    note._ust_pby = "20"
    note._ust_pbm = "s"

    timeline = TimelineWidget()
    graph = GraphEditorWidget()
    timeline.set_parameter_source(graph)
    timeline.set_notes([note])

    points = graph._note_ust_pitch_curve_points(note)
    assert graph._pitch_curve_notes == [note]
    assert len(points) >= 16
    assert points[0][0] == pytest.approx(1.0)
    assert points[-1][0] == pytest.approx(1.5)
    assert max(value for _time, value in points) == pytest.approx(graph.PITCH_MAX)

    timeline.set_notes([])
    assert graph._pitch_curve_notes == []
    timeline.close()
    graph.close()


def test_recording_defers_native_cache_preparation_until_stopped():
    from types import SimpleNamespace
    from modules.gui.main_window import MainWindow

    fake: Any = SimpleNamespace(
        vo_se_engine=object(),
        is_recording=True,
        _engine_cache_deferred=False,
    )
    MainWindow._queue_engine_cache(fake, [])
    assert fake._engine_cache_deferred is True


def test_native_cache_drain_is_serial_and_uses_latest_pending_snapshot():
    import threading
    from types import SimpleNamespace
    from modules.gui.main_window import MainWindow

    calls = []
    fake: Any = SimpleNamespace(
        _engine_cache_lock=threading.Lock(),
        _engine_cache_pending_notes=[{"note": "latest"}],
        _engine_cache_worker_active=True,
        _run_engine_cache=lambda notes: calls.append(notes),
    )
    MainWindow._drain_engine_cache_queue(fake)
    assert calls == [[{"note": "latest"}]]
    assert fake._engine_cache_worker_active is False




def test_piano_roll_pitch_curve_points_can_be_added_moved_and_deleted(qapp):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from modules.data.data_models import NoteEvent, PitchEvent
    from modules.gui.graph_editor_widget import GraphEditorWidget
    from modules.gui.timeline_widget import TimelineWidget

    timeline = TimelineWidget()
    timeline.resize(800, 320)
    timeline.tempo = 120.0
    timeline.pixels_per_beat = 100.0
    timeline.key_height_pixels = 20.0
    timeline.scroll_y_offset = 1250.0
    timeline.notes_list = [
        NoteEvent(note_number=60, start_time=0.0, duration=2.0, lyric="a")
    ]

    graph = GraphEditorWidget()
    graph.all_parameters["Pitch"] = [PitchEvent(time=0.5, value=0.0)]
    timeline.set_parameter_source(graph)
    timeline.set_pitch_curve_edit_mode(True)

    commits = []
    graph.edit_committed_signal.connect(
        lambda before, after, description: commits.append(description)
    )
    timeline.show()
    qapp.processEvents()

    original = graph.all_parameters["Pitch"][0]
    original_pos = timeline._pitch_curve_point_position(original).toPoint()
    QTest.mousePress(timeline, Qt.MouseButton.LeftButton, pos=original_pos)
    moved_pos = QPoint(original_pos.x() + 30, original_pos.y() - 20)
    QTest.mouseMove(timeline, moved_pos, delay=5)
    QTest.mouseRelease(timeline, Qt.MouseButton.LeftButton, pos=moved_pos)
    qapp.processEvents()

    moved = graph.all_parameters["Pitch"][0]
    assert moved.time == pytest.approx(0.65)
    assert moved.value > 3000.0
    assert commits[-1] == "ピッチカーブポイント移動"

    added_pos = QPoint(260, 70)
    QTest.mouseDClick(timeline, Qt.MouseButton.LeftButton, pos=added_pos)
    qapp.processEvents()
    assert len(graph.all_parameters["Pitch"]) == 2
    assert commits[-1] == "ピッチカーブポイント追加"

    added = min(
        graph.all_parameters["Pitch"],
        key=lambda item: abs(float(item.time) - timeline.x_to_time(added_pos.x())),
    )
    delete_pos = timeline._pitch_curve_point_position(added).toPoint()
    QTest.mouseClick(timeline, Qt.MouseButton.RightButton, pos=delete_pos)
    qapp.processEvents()
    assert len(graph.all_parameters["Pitch"]) == 1
    assert commits[-1] == "ピッチカーブポイント削除"

    timeline.close()
    graph.close()


def test_piano_roll_pitch_curve_points_can_be_multi_selected_and_dragged_together(qapp):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from modules.data.data_models import NoteEvent, PitchEvent
    from modules.gui.graph_editor_widget import GraphEditorWidget
    from modules.gui.timeline_widget import TimelineWidget

    timeline = TimelineWidget()
    timeline.resize(800, 320)
    timeline.tempo = 120.0
    timeline.pixels_per_beat = 100.0
    timeline.key_height_pixels = 20.0
    timeline.scroll_y_offset = 1250.0
    timeline.notes_list = [
        NoteEvent(note_number=60, start_time=0.0, duration=2.0, lyric="a")
    ]

    first = PitchEvent(time=0.5, value=0.0)
    second = PitchEvent(time=1.0, value=0.0)
    third = PitchEvent(time=1.5, value=0.0)
    graph = GraphEditorWidget()
    graph.all_parameters["Pitch"] = [first, second, third]
    timeline.set_parameter_source(graph)
    timeline.set_pitch_curve_edit_mode(True)

    commits = []
    graph.edit_committed_signal.connect(
        lambda before, after, description: commits.append(description)
    )
    timeline.show()
    qapp.processEvents()

    first_pos = timeline._pitch_curve_point_position(first).toPoint()
    second_pos = timeline._pitch_curve_point_position(second).toPoint()
    QTest.mouseClick(timeline, Qt.MouseButton.LeftButton, pos=first_pos)
    QTest.mouseClick(
        timeline,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.ShiftModifier,
        pos=second_pos,
    )
    assert timeline._pitch_curve_selected_points == [first, second]

    third_before = (third.time, third.value)
    first_before = (first.time, first.value)
    second_before = (second.time, second.value)
    drag_start = timeline._pitch_curve_point_position(first).toPoint()
    drag_finish = drag_start + QPoint(20, -20)
    QTest.mousePress(timeline, Qt.MouseButton.LeftButton, pos=drag_start)
    QTest.mouseMove(timeline, drag_finish, delay=5)
    QTest.mouseRelease(timeline, Qt.MouseButton.LeftButton, pos=drag_finish)
    qapp.processEvents()

    first_delta_time = first.time - first_before[0]
    second_delta_time = second.time - second_before[0]
    first_delta_value = first.value - first_before[1]
    second_delta_value = second.value - second_before[1]
    assert first_delta_time == pytest.approx(0.1)
    assert second_delta_time == pytest.approx(first_delta_time)
    assert second_delta_value == pytest.approx(first_delta_value)
    assert (third.time, third.value) == pytest.approx(third_before)
    assert commits[-1] == "ピッチカーブポイント一括移動"

    selection_start = QPoint(100, 45)
    selection_end = QPoint(245, 100)
    QTest.mousePress(timeline, Qt.MouseButton.LeftButton, pos=selection_start)
    QTest.mouseMove(timeline, selection_end, delay=5)
    QTest.mouseRelease(timeline, Qt.MouseButton.LeftButton, pos=selection_end)
    qapp.processEvents()
    assert set(map(id, timeline._pitch_curve_selected_points)) == {id(first), id(second)}

    timeline.close()
    graph.close()


def test_piano_roll_pitch_curve_pen_mode_draws_and_commits(qapp):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from modules.data.data_models import NoteEvent
    from modules.gui.graph_editor_widget import GraphEditorWidget
    from modules.gui.timeline_widget import TimelineWidget

    timeline = TimelineWidget()
    timeline.resize(800, 320)
    timeline.tempo = 120.0
    timeline.pixels_per_beat = 100.0
    timeline.scroll_y_offset = 1250.0
    timeline.notes_list = [
        NoteEvent(note_number=60, start_time=0.0, duration=2.0, lyric="a")
    ]
    graph = GraphEditorWidget()
    graph.set_pen_mode(True)
    timeline.set_parameter_source(graph)
    timeline.set_pitch_curve_edit_mode(True)

    commits = []
    graph.edit_committed_signal.connect(
        lambda before, after, description: commits.append(description)
    )
    timeline.show()
    qapp.processEvents()

    start = QPoint(100, 90)
    finish = QPoint(160, 65)
    QTest.mousePress(timeline, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(timeline, finish, delay=5)
    QTest.mouseRelease(timeline, Qt.MouseButton.LeftButton, pos=finish)
    qapp.processEvents()

    assert len(graph.all_parameters["Pitch"]) >= 2
    assert commits[-1] == "ピッチカーブペン描画"

    timeline.close()
    graph.close()

def test_undo_redo_toolbar_controls_follow_history(qapp):
    from types import MethodType, SimpleNamespace
    from typing import cast
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QPushButton
    from modules.gui.main_window import EditCommand, HistoryManager, MainWindow

    history = HistoryManager()
    window = cast(MainWindow, SimpleNamespace(
        history=history,
        undo_action=QAction("元に戻す"),
        redo_action=QAction("やり直す"),
        undo_button=QPushButton("元に戻す"),
        redo_button=QPushButton("やり直す"),
    ))
    window._refresh_history_controls = MethodType(
        MainWindow._refresh_history_controls, window
    )
    history.set_change_callback(window._refresh_history_controls)

    assert not window.undo_action.isEnabled()
    assert not window.redo_action.isEnabled()
    assert not window.undo_button.isEnabled()
    assert not window.redo_button.isEnabled()

    history.push(EditCommand(lambda: None, lambda: None, "edit"))
    assert window.undo_action.isEnabled()
    assert window.undo_button.isEnabled()
    assert not window.redo_action.isEnabled()
    assert not window.redo_button.isEnabled()

    history.undo()
    assert not window.undo_action.isEnabled()
    assert not window.undo_button.isEnabled()
    assert window.redo_action.isEnabled()
    assert window.redo_button.isEnabled()

    history.redo()
    assert window.undo_action.isEnabled()
    assert window.undo_button.isEnabled()
    assert not window.redo_action.isEnabled()
    assert not window.redo_button.isEnabled()

    window.undo_button.close()
    window.redo_button.close()




def test_pitch_group_drag_clamps_one_shared_pitch_delta(qapp):
    from PySide6.QtCore import QPointF
    from modules.data.data_models import PitchEvent
    from modules.gui.graph_editor_widget import GraphEditorWidget
    from modules.gui.timeline_widget import TimelineWidget

    timeline = TimelineWidget()
    timeline.tempo = 120.0
    timeline.pixels_per_beat = 100.0
    timeline.key_height_pixels = 20.0
    first = PitchEvent(time=0.5, value=8000.0)
    second = PitchEvent(time=1.0, value=-7000.0)
    graph = GraphEditorWidget()
    graph.all_parameters["Pitch"] = [first, second]
    timeline.set_parameter_source(graph)
    timeline._pitch_curve_drag_points = [
        (first, first.time, first.value),
        (second, second.time, second.value),
    ]
    timeline._pitch_curve_drag_origin = QPointF(0.0, 0.0)

    timeline._move_pitch_curve_selection(QPointF(20.0, -20.0))

    assert first.value == pytest.approx(8191.0)
    assert second.value == pytest.approx(-6809.0)
    assert first.value - second.value == pytest.approx(15000.0)

    timeline.close()
    graph.close()


def test_pitch_curve_preview_uses_bounded_smooth_interpolation():
    from modules.data.data_models import PitchEvent
    from modules.gui.timeline_widget import TimelineWidget

    events = [
        PitchEvent(time=0.0, value=0.0),
        PitchEvent(time=1.0, value=1000.0),
        PitchEvent(time=2.0, value=0.0),
    ]
    samples = TimelineWidget._sample_parameter_curve(events, "Pitch", subdivisions=8)

    assert len(samples) == 17
    assert samples[0] == pytest.approx((0.0, 0.0))
    assert samples[-1] == pytest.approx((2.0, 0.0))
    assert all(0.0 <= value <= 1000.0 for _time, value in samples)
    assert samples[4][1] > 0.0
    assert samples[12][1] > 0.0


def test_pitch_curve_range_copy_and_paste_preserve_relative_spacing_and_history(qapp):
    import json
    from modules.data.data_models import PitchEvent
    from modules.gui.graph_editor_widget import GraphEditorWidget
    from modules.gui.timeline_widget import TimelineWidget
    from PySide6.QtWidgets import QApplication

    timeline = TimelineWidget()
    graph = GraphEditorWidget()
    first = PitchEvent(time=1.0, value=1200.0)
    second = PitchEvent(time=1.75, value=-600.0)
    graph.all_parameters["Pitch"] = [first, second]
    timeline.set_parameter_source(graph)
    timeline.set_pitch_curve_edit_mode(True)
    timeline._set_pitch_curve_selection([first, second])
    timeline.copy_selected_notes_to_clipboard()

    copied = json.loads(QApplication.clipboard().text())
    assert copied["kind"] == "vose-pitch-automation"
    assert [item["time"] for item in copied["points"]] == pytest.approx([0.0, 0.75])

    graph.all_parameters["Pitch"] = []
    timeline._current_playback_time = 4.0
    commits = []
    graph.edit_committed_signal.connect(
        lambda before, after, description: commits.append(description)
    )
    timeline.paste_notes_from_clipboard()

    pasted = graph.all_parameters["Pitch"]
    assert [point.time for point in pasted] == pytest.approx([4.0, 4.75])
    assert [point.value for point in pasted] == pytest.approx([1200.0, -600.0])
    assert timeline._pitch_curve_selected_points == pasted
    assert commits == ["ピッチカーブ範囲貼り付け"]

    timeline.close()
    graph.close()


def test_project_payload_persists_pitch_automation_events():
    from types import SimpleNamespace
    from modules.data.data_models import PitchEvent
    from modules.gui.mixins.project_io_mixin import ProjectIOMixin

    pitch = [PitchEvent(time=0.25, value=640.0), PitchEvent(time=1.5, value=-320.0)]
    window = SimpleNamespace(
        tracks=[],
        current_track_idx=0,
        timeline_widget=SimpleNamespace(tempo=120.0, notes_list=[]),
        graph_editor_widget=SimpleNamespace(all_parameters={"Pitch": pitch}),
        current_voice_id="NONE",
        current_voice="未選択",
        current_playback_time=0.0,
        _vos_project_uuid="pitch-automation-test",
        _google_drive_base_snapshot_id="",
        audio_mixer=None,
        effects_panel=None,
    )

    payload = ProjectIOMixin._build_project_data(window, "/tmp/pitch-test.vose")

    assert payload["parameters"]["Pitch"] == [
        {"time": 0.25, "value": 640.0},
        {"time": 1.5, "value": -320.0},
    ]


def test_render_unlock_refreshes_undo_redo_controls(qapp):
    from types import MethodType, SimpleNamespace
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QPushButton
    from modules.gui.main_window import MainWindow

    window = SimpleNamespace(
        timeline_widget=None,
        _render_controls_active=False,
        _native_render_active=False,
        history=SimpleNamespace(undo_stack=[], redo_stack=[]),
        undo_action=QAction("元に戻す"),
        redo_action=QAction("やり直す"),
        undo_button=QPushButton("元に戻す"),
        redo_button=QPushButton("やり直す"),
    )
    window._refresh_history_controls = MethodType(
        MainWindow._refresh_history_controls, window
    )
    window._set_render_controls_enabled = MethodType(
        MainWindow._set_render_controls_enabled, window
    )

    window._set_render_controls_enabled(True)
    window.history.undo_stack.append(object())
    window._refresh_history_controls()
    assert not window.undo_action.isEnabled()
    assert not window.undo_button.isEnabled()

    window._set_render_controls_enabled(False)
    assert window.undo_action.isEnabled()
    assert window.undo_button.isEnabled()
    assert not window.redo_action.isEnabled()
    assert not window.redo_button.isEnabled()

    window.undo_button.close()
    window.redo_button.close()


def test_project_io_reloads_saved_pitch_automation_events():
    source = (ROOT / "modules/gui/mixins/project_io_mixin.py").read_text(encoding="utf-8")
    assert 'raw_parameters = data.get("parameters")' in source
    assert "events.append(PitchEvent.from_dict(event))" in source


def test_selected_note_ust_pitch_curve_uses_piano_roll_editor_and_preserves_global_curve(qapp):
    from modules.data.data_models import NoteEvent, PitchEvent
    from modules.gui.graph_editor_widget import GraphEditorWidget
    from modules.gui.timeline_widget import TimelineWidget

    timeline = TimelineWidget()
    note = NoteEvent(note_number=60, start_time=1.0, duration=0.5, lyric="a")
    note.is_selected = True
    note._ust_pbs = "0;0"
    note._ust_pbw = "250"
    note._ust_pby = "20"
    note._ust_pbm = "s"
    timeline.set_notes([note])

    global_point = PitchEvent(time=0.25, value=100.0)
    graph = GraphEditorWidget()
    graph.all_parameters["Pitch"] = [global_point]
    timeline.set_parameter_source(graph)
    timeline.set_pitch_curve_edit_mode(True)

    events = timeline._pitch_curve_events()
    assert events is not None
    assert events is timeline._pitch_curve_note_events
    assert len(events) == 3
    assert events[1].time == pytest.approx(1.25)
    assert events[1].value == pytest.approx(8191.0)
    assert graph.all_parameters["Pitch"] == [global_point]

    before = timeline._pitch_curve_snapshot()
    timeline._pitch_curve_edit_snapshot = before
    events[1].value = 4095.5
    timeline._notify_pitch_curve_changed()
    timeline._commit_pitch_curve_edit("ノートのピッチカーブ編集")

    assert note._ust_pby == "10,0"
    assert note._ust_has_pbs is True
    assert note._ust_has_pbw is True
    assert note._ust_has_pby is True
    assert graph.all_parameters["Pitch"] == [global_point]

    timeline.close()
    graph.close()


def test_ust_pitch_curve_shape_changes_are_undoable(qapp):
    from modules.data.data_models import NoteEvent
    from modules.gui.timeline_widget import TimelineWidget

    timeline = TimelineWidget()
    note = NoteEvent(note_number=60, start_time=0.0, duration=0.5, lyric="a")
    note._ust_pbs = "0;0"
    note._ust_pbw = "250"
    note._ust_pby = "10"
    note._ust_pbm = "s"
    note._ust_has_pbs = True
    timeline.set_notes([note])

    commits = []
    timeline.edit_committed_signal.connect(
        lambda before, after, description: commits.append((before, after, description))
    )
    before = timeline._snapshot_notes()
    note._ust_pbm = "r"
    timeline._commit_edit(before, "USTピッチカーブ補間形状変更")

    assert len(commits) == 1
    assert commits[0][0][0]._ust_pbm == "s"
    assert commits[0][1][0]._ust_pbm == "r"
    timeline.close()



def test_pitch_edit_mode_can_switch_to_another_note_by_clicking_its_body(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from modules.data.data_models import NoteEvent, PitchEvent
    from modules.gui.graph_editor_widget import GraphEditorWidget
    from modules.gui.timeline_widget import TimelineWidget

    timeline = TimelineWidget()
    timeline.resize(800, 320)
    timeline.tempo = 120.0
    timeline.pixels_per_beat = 100.0
    timeline.key_height_pixels = 20.0
    timeline.scroll_y_offset = 1250.0

    first = NoteEvent(note_number=64, start_time=0.0, duration=0.75, lyric="a")
    first.is_selected = True
    first._ust_pbs = "0;0"
    first._ust_pbw = "250"
    first._ust_pby = "12"
    first._ust_pbm = "s"
    second = NoteEvent(note_number=60, start_time=1.0, duration=0.75, lyric="i")
    second._ust_pbs = "0;0"
    second._ust_pbw = "375"
    second._ust_pby = "0"

    timeline.set_notes([first, second])
    global_point = PitchEvent(time=0.25, value=120.0)
    graph = GraphEditorWidget()
    graph.all_parameters["Pitch"] = [global_point]
    timeline.set_parameter_source(graph)
    timeline.set_pitch_curve_edit_mode(True)
    assert timeline._pitch_curve_note_target is first

    timeline.show()
    qapp.processEvents()
    click_pos = timeline.get_note_rect(second).center().toPoint()
    QTest.mouseClick(timeline, Qt.MouseButton.LeftButton, pos=click_pos)
    qapp.processEvents()

    assert first.is_selected is False
    assert second.is_selected is True
    assert timeline._pitch_curve_note_target is second
    assert timeline._pitch_curve_events() is timeline._pitch_curve_note_events
    assert len(timeline._pitch_curve_note_events) >= 2
    assert graph.all_parameters["Pitch"] == [global_point]
    assert timeline.edit_mode is None

    timeline.close()
    graph.close()
