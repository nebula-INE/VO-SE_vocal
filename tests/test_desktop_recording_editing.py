"""Regression coverage for desktop MIDI recording, pen editing and Linux identity."""

from pathlib import Path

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

    widget.set_recording_state(False)
    assert widget.is_recording is False
    assert widget.recording_started_at is None
    widget.close()
