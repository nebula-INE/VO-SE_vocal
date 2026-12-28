from pathlib import Path
from typing import Any, cast

from modules.gui.mixins.project_io_mixin import _ExternalProjectLoadWorker


ROOT = Path(__file__).resolve().parents[1]


def test_toolbar_render_entrypoint_uses_async_worker():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")

    render_handler = source.split("def on_render_button_clicked(self):", 1)[1].split(
        "@Slot()\n    def on_ai_button_clicked", 1
    )[0]
    assert "return self.request_render()" in render_handler
    assert "QThreadPool.globalInstance().start(worker)" in source
    assert "deepcopy(list(notes))" in source
    assert "parameters=deepcopy(parameters)" in source


def test_toolbar_render_prompts_for_wav_destination_and_exports_file(monkeypatch, tmp_path):
    from types import SimpleNamespace

    import modules.gui.main_window as main_window_module
    from modules.gui.main_window import MainWindow

    selected_path = tmp_path / "toolbar_render"
    dialog_calls = []
    started = []

    def fake_get_save_file_name(*args, **kwargs):
        dialog_calls.append((args, kwargs))
        return str(selected_path), "WAV Files (*.wav)"

    def fake_start_render(notes, parameters, output_path, *, play_after_success):
        started.append((notes, parameters, output_path, play_after_success))
        return True

    monkeypatch.setattr(
        main_window_module.QFileDialog,
        "getSaveFileName",
        fake_get_save_file_name,
    )
    notes = [{"lyric": "あ", "note_number": 60}]
    window = SimpleNamespace(
        timeline_widget=SimpleNamespace(get_all_notes_data=lambda: notes),
        graph_editor_widget=SimpleNamespace(
            all_parameters={
                "Pitch": [440.0],
                "Gender": [0.5],
                "Tension": [0.5],
                "Breath": [0.0],
                "Formant": [0.8],
            }
        ),
        _start_async_render=fake_start_render,
    )

    MainWindow.request_render(cast(Any, window))

    assert len(dialog_calls) == 1
    assert len(started) == 1
    exported_notes, parameters, output_path, play_after_success = started[0]
    assert exported_notes == notes
    assert parameters["Pitch"] == [440.0]
    assert parameters["Breath"] == [0.0]
    assert parameters["Formant"] == [0.8]
    assert output_path == str(selected_path) + ".wav"
    assert play_after_success is False


def test_toolbar_render_cancelled_save_dialog_does_not_start_render(monkeypatch):
    from types import SimpleNamespace

    import modules.gui.main_window as main_window_module
    from modules.gui.main_window import MainWindow

    started = []
    monkeypatch.setattr(
        main_window_module.QFileDialog,
        "getSaveFileName",
        lambda *_args, **_kwargs: ("", ""),
    )
    window = SimpleNamespace(
        timeline_widget=SimpleNamespace(
            get_all_notes_data=lambda: [{"lyric": "あ", "note_number": 60}]
        ),
        graph_editor_widget=SimpleNamespace(all_parameters={}),
        _start_async_render=lambda *args, **kwargs: started.append((args, kwargs)),
    )

    MainWindow.request_render(cast(Any, window))

    assert started == []


def test_file_menu_wav_export_uses_same_async_render_pipeline():
    source = (ROOT / "modules" / "gui" / "mixins" / "project_io_mixin.py").read_text(
        encoding="utf-8"
    )
    export_handler = source.split("def on_export_button_clicked(self: Any):", 1)[1].split(
        "def parse_ust_dict_to_note", 1
    )[0]
    assert "start_render(" in export_handler
    assert "play_after_success=False" in export_handler
    assert "export_to_wav_v2(" not in export_handler
    # Do not kick off asynchronous mixer shutdown and native rendering together.
    assert "stop_playback()" not in export_handler


def test_async_render_refuses_active_playback_and_audio_device_commands():
    from types import SimpleNamespace

    from modules.gui.main_window import MainWindow

    class FakeStatusBar:
        def __init__(self):
            self.messages = []

        def showMessage(self, message, *_args):
            self.messages.append(str(message))

    class FakeWorker:
        def __init__(self, running):
            self.running = running

        def isRunning(self):
            return self.running

    cases = (
        (True, True, False, "再生中"),
        (False, True, False, "音声ミキサー"),
        (False, False, True, "音声デバイス"),
    )
    for mixer_playing, mixer_busy, command_running, expected_message in cases:
        status_bar = FakeStatusBar()
        window = SimpleNamespace(
            current_worker=None,
            _playback_preparing=False,
            _playback_prepare_thread=None,
            _audio_mixer_command_thread=FakeWorker(command_running),
            audio_mixer=SimpleNamespace(
                is_playing=mixer_playing,
                is_busy=mixer_busy,
            ),
            is_playing=mixer_playing,
            statusBar=lambda: status_bar,
        )

        started = MainWindow._start_async_render(
            cast(Any, window),
            [],
            {},
            "must_not_be_created.wav",
            play_after_success=False,
        )

        assert started is False
        assert status_bar.messages
        assert expected_message in status_bar.messages[-1]



def test_render_freezes_playback_timer_and_timeline_auto_scroll():
    from types import SimpleNamespace

    from modules.gui.main_window import MainWindow

    class FakeWidget:
        def __init__(self):
            self.enabled = True
            self.auto_scroll_enabled = True
            self.updates_enabled = True
            self._render_paint_suspended = False

        def setEnabled(self, value):
            self.enabled = bool(value)

        def isEnabled(self):
            return self.enabled

        def setUpdatesEnabled(self, value):
            self.updates_enabled = bool(value)

        def updatesEnabled(self):
            return self.updates_enabled

    class FakeTimer:
        def __init__(self):
            self.active = True

        def stop(self):
            self.active = False

        def isActive(self):
            return self.active

    timeline = FakeWidget()
    timer = FakeTimer()
    window = SimpleNamespace(
        timeline_widget=timeline,
        playback_timer=timer,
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
    )

    MainWindow._set_render_controls_enabled(cast(Any, window), True)
    assert timer.isActive() is False
    assert timeline.auto_scroll_enabled is False
    assert timeline.updates_enabled is False
    assert timeline._render_paint_suspended is True
    assert timeline.enabled is False

    MainWindow._set_render_controls_enabled(cast(Any, window), False)
    assert timeline.auto_scroll_enabled is True
    assert timeline.updates_enabled is True
    assert timeline._render_paint_suspended is False
    assert timeline.enabled is True


def test_project_mixdown_paint_suspension_restores_timeline_state():
    from types import SimpleNamespace

    from modules.gui.mixins.project_io_mixin import ProjectIOMixin

    class FakeTimeline:
        def __init__(self):
            self._render_paint_suspended = False
            self.updates_enabled = True

        def updatesEnabled(self):
            return self.updates_enabled

        def setUpdatesEnabled(self, value):
            self.updates_enabled = bool(value)

    timeline = FakeTimeline()
    window = SimpleNamespace(timeline_widget=timeline)

    ProjectIOMixin._set_project_mixdown_paint_suspended(
        cast(Any, window), True
    )
    assert timeline._render_paint_suspended is True
    assert timeline.updates_enabled is False

    ProjectIOMixin._set_project_mixdown_paint_suspended(
        cast(Any, window), False
    )
    assert timeline._render_paint_suspended is False
    assert timeline.updates_enabled is True


def test_timeline_paint_event_short_circuits_during_native_render():
    source = (ROOT / "modules" / "gui" / "timeline_widget.py").read_text(
        encoding="utf-8"
    )
    paint_event = source.split("def paintEvent(self, event: QPaintEvent) -> None:", 1)[1].split(
        "def trigger_flash", 1
    )[0]
    assert "if self._is_render_paint_suspended():" in paint_event
    assert paint_event.index("if self._is_render_paint_suspended():") < paint_event.index(
        "self._rebuild_note_rects_if_needed()"
    )


def test_render_outputs_are_staged_before_replacing_user_file():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    assert 'suffix=".tmp.wav"' in source
    assert "os.replace(produced_path, final_path)" in source


def test_analysis_thread_does_not_override_qthread_finished_signal():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    worker = source.split("class AnalysisThread(QThread):", 1)[1].split(
        "# メインウィンドウクラス", 1
    )[0]
    assert "completed = Signal(dict)" in worker
    assert "finished = Signal(dict)" not in worker
    assert "worker.finished.connect(self._on_analysis_thread_finished)" in source


def test_window_waits_for_analysis_and_voice_import_workers_before_close():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    close_handler = source.split("def closeEvent(self, event):", 1)[1].split(
        "# レリタリング実行メゾット", 1
    )[0]
    assert 'getattr(self, "analysis_thread", None)' in close_handler
    assert 'getattr(gallery, "_import_worker", None)' in close_handler
    assert "worker.wait(15000)" in close_handler
    assert "event.ignore()" in close_handler


def test_window_waits_for_external_project_parser_before_close():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    close_handler = source.split("def closeEvent(self, event):", 1)[1].split(
        "# レリタリング実行メゾット", 1
    )[0]
    assert 'getattr(self, "_project_load_worker", None)' in close_handler
    assert 'done.wait(15.0)' in close_handler
    assert "QCoreApplication.processEvents()" in close_handler
    assert 'getattr(self, "_audio_mixer_command_thread", None)' in close_handler
    assert "audio_command_worker.wait(15000)" in close_handler


def test_external_project_worker_signals_failure_and_always_sets_done(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{broken json", encoding="utf-8")
    worker = _ExternalProjectLoadWorker(str(path))
    failures = []
    worker.signals.failed.connect(
        lambda file_path, error: failures.append((file_path, error))
    )

    worker.run()

    assert worker.done.is_set()
    assert len(failures) == 1
    assert failures[0][0] == str(path)


def test_project_open_dialog_includes_native_vose_extension():
    source = (ROOT / "modules" / "gui" / "mixins" / "project_io_mixin.py").read_text(
        encoding="utf-8"
    )
    dispatcher = source.split(
        "def import_external_project(self: Any) -> None:", 1
    )[1].split("def _on_external_project_loaded", 1)[0]
    assert "*.vose" in dispatcher


def test_file_menu_exposes_open_save_and_save_as():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    actions = source.split("def setup_actions(self):", 1)[1].split("def setup_connections(self):", 1)[0]
    menu = source.split("def setup_menus(self):", 1)[1].split("def setup_connections(self):", 1)[0]
    assert 'QAction("開く(&O)", self)' in actions
    assert "QKeySequence.StandardKey.Open" in actions
    assert 'QAction("名前を付けて保存(&A)...", self)' in actions
    assert "file_menu.addAction(self.open_action)" in menu
    assert "file_menu.addAction(self.save_as_action)" in menu


def test_project_open_dialog_does_not_advertise_unsupported_ustx():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    open_handler = source.split("def open_file_dialog_and_load_midi(", 1)[1].split("def setup_status_bar", 1)[0]
    assert "*.ustx" not in open_handler
    assert "*.ust);;" in open_handler


def test_legacy_ust_menu_routes_to_async_project_loader():
    source = (ROOT / "modules" / "gui" / "main_window_patch.py").read_text(encoding="utf-8")
    callback = source.split("def _open_ust_project_async():", 1)[1].split(
        "act_import_ust.triggered.connect", 1
    )[0]
    assert 'getattr(window, "load_external_project_async", None)' in callback
    assert "window.load_ust_file(file_path)" in callback



def test_voice_gallery_uses_worker_scanned_voice_index():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    worker = source.split("class _VoiceImportWorker", 1)[1].split(
        "class VoiceCardGallery", 1
    )[0]
    assert 'voices = dict(getattr(self._manager, "voices", {}) or {})' in worker

    gallery = source.split("class VoiceCardGallery", 1)[1]
    import_done = gallery.split("def _on_import_done", 1)[1].split(
        "def _on_import_failed", 1
    )[0]
    assert "self.setup_gallery(voices=voices)" in import_done
    assert "self.on_card_clicked(name, voice_path)" not in import_done
    assert "ensureWidgetVisible" not in import_done

    setup = gallery.split("def setup_gallery(self, voices=None):", 1)[1].split(
        "def _register_card", 1
    )[0]
    assert "all_voices = voices" in setup
    assert "self.manager.scan_voices()" not in setup


def test_window_waits_for_voicebank_zip_worker_before_close():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    close_handler = source.split("def closeEvent(self, event):", 1)[1].split(
        "# レリタリング実行メゾット", 1
    )[0]
    assert 'getattr(self, "_voice_bank_import_worker", None)' in close_handler
    assert "worker.wait(15000)" in close_handler


def test_voice_gallery_removes_unusable_reservation_slots():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    assert '("recruiting", "募集枠")' not in source
    assert "PARTNER ID-" not in source
    assert "recruiting_placeholder.png" not in source
    assert "set_partner_data" not in source
    assert "confirmed_partners" not in source
    assert "AURAL FOUNDING VOICE PARTNERS" not in source
    assert "is_recruiting" not in source

    credits = source.split("class CreditsDialog", 1)[1].split(
        "class EditCommand", 1
    )[0]
    assert "partner_names" not in credits
    assert "create_partner_row" not in credits


def test_voice_library_initial_and_manual_scans_run_on_worker():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    worker = source.split("class _VoiceScanWorker", 1)[1].split(
        "class VoiceCardGallery", 1
    )[0]
    assert "cancel_event=self._cancel_event" in worker
    assert "progress_callback=self.progress.emit" in worker
    assert "self.completed.emit(dict(voices or {}))" in worker

    gallery = source.split("def setup_gallery(self, voices=None):", 1)[1].split(
        "def _on_voice_scan_completed", 1
    )[0]
    assert "_VoiceScanWorker(self.manager, self)" in gallery
    assert "worker.start()" in gallery
    assert "self.manager.scan_voices()" not in gallery


def test_voice_scan_worker_is_waited_for_during_window_shutdown():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    close_handler = source.split("def closeEvent(self, event):", 1)[1].split(
        "# レリタリング実行メゾット", 1
    )[0]
    assert 'getattr(gallery, "_scan_worker", None)' in close_handler
    assert "voice_scan_worker" in close_handler


def test_window_drains_audio_mixer_command_callbacks_before_shutdown():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    close_handler = source.split("def closeEvent(self, event):", 1)[1].split(
        "# レリタリング実行メゾット", 1
    )[0]
    wait_position = close_handler.index("audio_command_worker.wait(15000)")
    process_position = close_handler.index(
        "QCoreApplication.processEvents()", wait_position
    )
    mixer_shutdown_position = close_handler.index(
        "stop_mixer()", process_position
    )
    assert wait_position < process_position < mixer_shutdown_position


def test_project_mixdown_is_a_separate_async_export_path():
    mixdown_source = (
        ROOT / "modules" / "audio" / "project_mixdown.py"
    ).read_text(encoding="utf-8")
    project_io_source = (
        ROOT / "modules" / "gui" / "mixins" / "project_io_mixin.py"
    ).read_text(encoding="utf-8")
    patch_source = (
        ROOT / "modules" / "gui" / "main_window_patch.py"
    ).read_text(encoding="utf-8")
    main_source = (ROOT / "modules" / "gui" / "main_window.py").read_text(
        encoding="utf-8"
    )

    assert "def mixdown_tracks_to_wav(" in mixdown_source
    assert "mixer._mix_block(" in mixdown_source
    assert "subtype=\"PCM_24\"" in mixdown_source
    assert "render_wav_atomically(destination, _write_mix)" in mixdown_source
    assert "class _ProjectMixdownWorker(QThread)" in project_io_source
    assert "def export_project_mixdown(" in project_io_source
    assert '"export_project_mixdown"' in patch_source
    assert "projectMixdownAction" in patch_source
    assert 'getattr(self, "_project_mixdown_worker", None)' in main_source


def test_close_waits_for_project_mixdown_worker():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(
        encoding="utf-8"
    )
    close_handler = source.split("def closeEvent(self, event):", 1)[1].split(
        "# Playback preparation uses a QThread", 1
    )[0]
    assert 'getattr(self, "_project_mixdown_worker", None)' in close_handler
    assert "request_cancel()" in close_handler
    assert "mixdown_worker.wait(15000)" in close_handler


def test_project_mixdown_uses_the_existing_toolbar_cancel_action():
    main_source = (ROOT / "modules" / "gui" / "main_window.py").read_text(
        encoding="utf-8"
    )
    project_io_source = (
        ROOT / "modules" / "gui" / "mixins" / "project_io_mixin.py"
    ).read_text(encoding="utf-8")

    cancel_handler = main_source.split("def cancel_current_render(self):", 1)[1].split(
        "def play_rendered_audio", 1
    )[0]
    assert 'getattr(self, "_project_mixdown_worker", None)' in cancel_handler
    assert 'getattr(mixdown_worker, "request_cancel", None)' in cancel_handler
    assert "実行中のボーカル合成は完了後に停止" in cancel_handler
    assert 'cancel_button.setText("✖ ミックスダウンをキャンセル")' in project_io_source
    assert 'cancel_button.setVisible(True)' in project_io_source
    assert 'cancel_button.setVisible(False)' in project_io_source
    assert 'self.statusBar().showMessage("プロジェクトのミックスダウンをキャンセルしました。", 5000)' in project_io_source


def test_synthesis_worker_prepares_vose_export_api_before_method_lookup():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    worker = source.split("class SynthesisWorker", 1)[1].split(
        "class AutoOtoEngine", 1
    )[0]
    assert "ensure_desktop_export_ready(self.vose_core)" in worker
    assert worker.index("ensure_desktop_export_ready") < worker.index(
        'getattr(self.vose_core, "export_to_wav_v2", None)'
    )


def test_project_mixdown_worker_prepares_vose_export_api_before_method_lookup():
    source = (ROOT / "modules" / "gui" / "mixins" / "project_io_mixin.py").read_text(
        encoding="utf-8"
    )
    worker = source.split("class _ProjectMixdownWorker", 1)[1].split(
        "class ProjectIOMixin", 1
    )[0]
    assert "ensure_desktop_export_ready(self.engine)" in worker
    assert worker.index("ensure_desktop_export_ready") < worker.index(
        'getattr(self.engine, "export_to_wav_v2", None)'
    )


def test_secondary_desktop_launcher_applies_engine_patch_after_loading_engine():
    source = (ROOT / "modules" / "gui" / "app_main.py").read_text(encoding="utf-8")
    assignment = source.index("window.vo_se_engine = engine")
    patch = source.index("patch_main_window(window)", assignment)
    assert patch > assignment


def test_playback_preparation_worker_initializes_vose_export_before_lookup():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    worker = source.split("class _VocalPlaybackPreparationThread", 1)[1].split(
        "class MainWindow", 1
    )[0]
    assert "ensure_desktop_export_ready(self.engine)" in worker
    assert worker.index("ensure_desktop_export_ready") < worker.index(
        'getattr(self.engine, "export_to_wav_v2", None)'
    )


def test_direct_playback_renderer_initializes_vose_export_before_lookup():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    renderer = source.split("def _render_vocal_track_for_playback", 1)[1].split(
        "\n    def ", 1
    )[0]
    assert "ensure_desktop_export_ready(self.vo_se_engine)" in renderer
    assert renderer.index("ensure_desktop_export_ready") < renderer.index(
        'getattr(self.vo_se_engine, "export_to_wav_v2", None)'
    )



def test_playback_reports_engine_initialization_state_before_native_render():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    worker = source.split("class _VocalPlaybackPreparationThread", 1)[1].split(
        "class MainWindow", 1
    )[0]
    assert "if needs_render:" in worker
    assert "ボーカル再生エンジンが初期化されていません。" in worker
    assert "ensure_desktop_export_ready(self.engine)" in worker

    play_handler = source.split("def on_play_pause_toggled(self):", 1)[1].split(
        "def on_record_toggled", 1
    )[0]
    assert "ボーカルエンジンを初期化中です。" in play_handler


def test_performance_mode_changes_mixer_buffer_without_legacy_native_symbols():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    handler = source.split("def toggle_performance(self, checked):", 1)[1].split(
        "def ", 1
    )[0]
    assert "slider.setValue" in handler
    assert "vose_set_buffer_size" not in handler
    assert "vose_set_performance_mode" not in handler



def test_close_event_waits_for_voice_delete_worker():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    close_handler = source.split("def closeEvent(self, event):", 1)[1].split(
        "# レリタリング実行メゾット", 1
    )[0]
    assert 'voice_delete_worker = getattr(gallery, "_delete_worker", None)' in close_handler
    assert '"音源削除終了待ち"' in close_handler
    assert "voice_delete_worker," in close_handler



def test_voice_scan_worker_supports_cooperative_cancellation_and_progress():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    worker = source.split("class _VoiceScanWorker", 1)[1].split(
        "class VoiceCardGallery", 1
    )[0]
    assert "self._cancel_event = threading.Event()" in worker
    assert "def request_cancel(self)" in worker
    assert "cancel_event=self._cancel_event" in worker
    assert "progress_callback=self.progress.emit" in worker
    assert "self.cancelled.emit()" in worker


def test_close_requests_voice_scan_cancellation_before_waiting():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    close_handler = source.split("def closeEvent(self, event):", 1)[1].split(
        "# レリタリング実行メゾット", 1
    )[0]
    assert "if running and worker is voice_scan_worker:" in close_handler
    assert "request_cancel()" in close_handler


def test_voice_gallery_dock_stays_in_main_window_without_forced_raise():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    setup = source.split("def setup_voice_gallery(self):", 1)[1].split(
        "def _populate_voice_selector", 1
    )[0]
    assert "self.voice_gallery_dock.setFloating(False)" in setup
    assert "QDockWidget.DockWidgetFeature.DockWidgetMovable" in setup
    assert "QDockWidget.DockWidgetFeature.DockWidgetFloatable" not in setup
    assert "self.voice_gallery_dock.raise_()" not in setup

