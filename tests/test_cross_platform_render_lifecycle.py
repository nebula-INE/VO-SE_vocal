from types import SimpleNamespace
from typing import Any, cast

import pytest


pytestmark = pytest.mark.smoke


def test_audio_mixer_busy_detects_legacy_producer_without_is_busy():
    from modules.backend.audio_mixer import audio_mixer_is_busy

    mixer = SimpleNamespace(
        is_playing=False,
        _stream=SimpleNamespace(active=False),
        _producer_thread=SimpleNamespace(is_alive=lambda: True),
    )

    assert audio_mixer_is_busy(mixer) is True


def test_audio_mixer_busy_detects_stream_and_producer_independently():
    from modules.backend.audio_mixer import audio_mixer_is_busy

    stream_only = SimpleNamespace(
        is_busy=False,
        is_playing=False,
        _stream=SimpleNamespace(active=True),
        _producer_thread=None,
    )
    producer_only = SimpleNamespace(
        is_busy=False,
        is_playing=False,
        _stream=None,
        _producer_thread=SimpleNamespace(is_alive=lambda: True),
    )
    idle = SimpleNamespace(
        is_busy=False,
        is_playing=False,
        _stream=SimpleNamespace(active=False),
        _producer_thread=SimpleNamespace(is_alive=lambda: False),
    )

    assert audio_mixer_is_busy(stream_only) is True
    assert audio_mixer_is_busy(producer_only) is True
    assert audio_mixer_is_busy(idle) is False


def test_audio_mixer_busy_fails_closed_when_activity_state_cannot_be_read():
    from modules.backend.audio_mixer import audio_mixer_is_busy

    class UnreadableMixer:
        @property
        def is_busy(self):
            raise RuntimeError("mixer state is unavailable")

    assert audio_mixer_is_busy(UnreadableMixer()) is True


def test_single_track_render_rejects_a_legacy_orphaned_mixer_producer():
    from modules.gui.main_window import MainWindow

    class FakeStatusBar:
        def __init__(self):
            self.messages = []

        def showMessage(self, message, *_args):
            self.messages.append(str(message))

    status = FakeStatusBar()
    window = SimpleNamespace(
        current_worker=None,
        _native_render_active=False,
        _playback_preparing=False,
        _playback_prepare_thread=None,
        _audio_mixer_command_thread=None,
        audio_mixer=SimpleNamespace(
            is_playing=False,
            _stream=SimpleNamespace(active=False),
            _producer_thread=SimpleNamespace(is_alive=lambda: True),
        ),
        is_playing=False,
        statusBar=lambda: status,
    )

    started = MainWindow._start_async_render(
        cast(Any, window), [], {}, "must-not-start.wav", play_after_success=False
    )

    assert started is False
    assert status.messages
    assert "音声ミキサー処理中" in status.messages[-1]


def test_project_mixdown_rejects_an_active_single_track_render():
    from modules.gui.mixins.project_io_mixin import ProjectIOMixin

    class FakeStatusBar:
        def __init__(self):
            self.messages = []

        def showMessage(self, message, *_args):
            self.messages.append(str(message))

    status = FakeStatusBar()
    window = SimpleNamespace(
        timeline_widget=SimpleNamespace(notes_list=[]),
        graph_editor_widget=SimpleNamespace(all_parameters={}),
        current_worker=None,
        _native_render_active=True,
        _playback_prepare_thread=None,
        _audio_mixer_command_thread=None,
        _project_mixdown_worker=None,
        statusBar=lambda: status,
    )

    started = ProjectIOMixin.export_project_mixdown(cast(Any, window))

    assert started is False
    assert status.messages
    assert "別のミックスダウン" in status.messages[-1]


def test_timeline_render_guard_observes_top_level_window_lock(qtbot):
    from PySide6.QtWidgets import QMainWindow

    from modules.gui.timeline_widget import TimelineWidget

    window = QMainWindow()
    timeline = TimelineWidget(window)
    window.setCentralWidget(timeline)
    qtbot.addWidget(window)

    window._native_render_active = True
    assert timeline._is_render_paint_suspended() is True

    window._native_render_active = False
    assert timeline._is_render_paint_suspended() is False

    timeline._render_paint_suspended = True
    assert timeline._is_render_paint_suspended() is True


def test_timeline_skips_paint_and_ai_ghosts_while_window_render_lock_is_active(
    qtbot, monkeypatch
):
    from PySide6.QtGui import QPaintEvent
    from PySide6.QtWidgets import QMainWindow

    from modules.gui.timeline_widget import TimelineWidget

    window = QMainWindow()
    timeline = TimelineWidget(window)
    window.setCentralWidget(timeline)
    qtbot.addWidget(window)
    window._native_render_active = True

    def unexpected_paint_work(*_args, **_kwargs):
        pytest.fail("timeline paint work ran during a native export")

    monkeypatch.setattr(timeline, "_rebuild_note_rects_if_needed", unexpected_paint_work)
    monkeypatch.setattr(timeline, "_visible_notes", unexpected_paint_work)

    # The early return must happen before note-cache rebuild or QPainter setup.
    timeline.paintEvent(QPaintEvent(timeline.rect()))
    timeline._draw_ai_phoneme_ghosts(cast(Any, object()))


def test_single_track_render_guard_is_shared_and_restored():
    from modules.gui.main_window import MainWindow

    class FakeTimeline:
        def __init__(self):
            self.auto_scroll_enabled = True
            self._render_paint_suspended = False
            self.updates_enabled = True
            self.enabled = True

        def setUpdatesEnabled(self, enabled):
            self.updates_enabled = bool(enabled)

        def updatesEnabled(self):
            return self.updates_enabled

        def setEnabled(self, enabled):
            self.enabled = bool(enabled)

        def isEnabled(self):
            return self.enabled

    timeline = FakeTimeline()
    window = SimpleNamespace(
        timeline_widget=timeline,
        playback_timer=None,
        graph_editor_widget=None,
        voice_gallery=None,
        character_selector=None,
        track_list_widget=None,
        tempo_input=None,
        play_btn=None,
        play_button=None,
        record_button=None,
        loop_btn=None,
        undo_action=None,
        redo_action=None,
        _native_render_active=False,
    )

    MainWindow._set_render_controls_enabled(cast(Any, window), True)
    assert window._native_render_active is True
    assert timeline._render_paint_suspended is True
    assert timeline.updates_enabled is False

    # Repeated activation is idempotent and cannot overwrite the saved state.
    MainWindow._set_render_controls_enabled(cast(Any, window), True)
    MainWindow._set_render_controls_enabled(cast(Any, window), False)

    assert window._native_render_active is False
    assert timeline._render_paint_suspended is False
    assert timeline.updates_enabled is True


def test_project_mixdown_guard_is_shared_and_restored():
    from modules.gui.mixins.project_io_mixin import ProjectIOMixin

    class FakeTimeline:
        def __init__(self):
            self._render_paint_suspended = False
            self.updates_enabled = True

        def updatesEnabled(self):
            return self.updates_enabled

        def setUpdatesEnabled(self, enabled):
            self.updates_enabled = bool(enabled)

    timeline = FakeTimeline()
    window = SimpleNamespace(timeline_widget=timeline, _native_render_active=False)

    ProjectIOMixin._set_project_mixdown_paint_suspended(cast(Any, window), True)
    assert window._native_render_active is True
    assert timeline._render_paint_suspended is True
    assert timeline.updates_enabled is False

    ProjectIOMixin._set_project_mixdown_paint_suspended(cast(Any, window), False)
    assert window._native_render_active is False
    assert timeline._render_paint_suspended is False
    assert timeline.updates_enabled is True
