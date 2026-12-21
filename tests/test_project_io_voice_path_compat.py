from types import SimpleNamespace

from modules.gui.mixins.project_io_mixin import ProjectIOMixin


def test_selected_voicebank_path_supports_legacy_manager_without_current_path_method(tmp_path):
    voice_dir = tmp_path / "legacy-voice"
    voice_dir.mkdir()
    manager = SimpleNamespace(
        voices={"Legacy Voice": {"path": str(voice_dir)}}
    )
    window = SimpleNamespace(
        voice_manager=manager,
        current_voice="Legacy Voice",
    )

    assert ProjectIOMixin._resolve_selected_voicebank_path(window) == str(voice_dir.resolve())


def test_selected_voicebank_path_falls_back_when_current_path_method_returns_none(tmp_path):
    voice_dir = tmp_path / "voice"
    voice_dir.mkdir()
    manager = SimpleNamespace(
        get_current_voice_path=lambda: None,
        get_voice_path=lambda name: str(voice_dir) if name == "Voice" else None,
    )
    window = SimpleNamespace(
        voice_manager=manager,
        current_voice="Voice",
    )

    assert ProjectIOMixin._resolve_selected_voicebank_path(window) == str(voice_dir.resolve())


def test_selected_voicebank_path_rejects_embedded_and_missing_paths(tmp_path):
    manager = SimpleNamespace(
        voices={
            "Embedded": "__INTERNAL__",
            "Missing": str(tmp_path / "does-not-exist"),
        }
    )

    embedded_window = SimpleNamespace(voice_manager=manager, current_voice="Embedded")
    missing_window = SimpleNamespace(voice_manager=manager, current_voice="Missing")

    assert ProjectIOMixin._resolve_selected_voicebank_path(embedded_window) is None
    assert ProjectIOMixin._resolve_selected_voicebank_path(missing_window) is None


def test_selected_voicebank_path_rejects_empty_current_path_instead_of_using_working_directory(tmp_path, monkeypatch):
    manager = SimpleNamespace(
        get_current_voice_path=lambda: "",
        voices={"Voice": ""},
    )
    window = SimpleNamespace(
        voice_manager=manager,
        current_voice="Voice",
    )
    monkeypatch.chdir(tmp_path)

    assert ProjectIOMixin._resolve_selected_voicebank_path(window) is None
