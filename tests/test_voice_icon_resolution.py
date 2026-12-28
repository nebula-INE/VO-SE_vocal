from __future__ import annotations

from pathlib import Path

from modules.audio.voice_manager import VoiceManager


def test_voicebank_icon_uses_character_txt_image_relative_to_bank_root(tmp_path):
    bank = tmp_path / "voicebank"
    oto_dir = bank / "oto"
    image_dir = bank / "Pictures"
    oto_dir.mkdir(parents=True)
    image_dir.mkdir()
    image = image_dir / "Portrait.PNG"
    image.write_bytes(b"not decoded by this path test")
    (bank / "character.txt").write_text(
        "[CHARACTER]\nname=Test Voice\nimage=pictures/portrait.png\n",
        encoding="cp932",
    )
    (oto_dir / "oto.ini").write_text("a.wav=a,0,0,0,0,0\n", encoding="cp932")

    resolved = VoiceManager.find_voicebank_icon(str(oto_dir))

    assert resolved == str(image.resolve())


def test_voicebank_icon_finds_common_icon_names_case_insensitively(tmp_path):
    bank = tmp_path / "voicebank"
    oto_dir = bank / "voice"
    oto_dir.mkdir(parents=True)
    image = bank / "ICON.PNG"
    image.write_bytes(b"icon")
    (oto_dir / "oto.ini").write_text("a.wav=a,0,0,0,0,0\n", encoding="utf-8")

    assert VoiceManager.find_voicebank_icon(str(oto_dir)) == str(image.resolve())


def test_voicebank_icon_rejects_character_image_path_traversal(tmp_path):
    bank = tmp_path / "voicebank"
    oto_dir = bank / "oto"
    oto_dir.mkdir(parents=True)
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"outside")
    (bank / "character.txt").write_text(
        "[CHARACTER]\nimage=../outside.png\n",
        encoding="utf-8",
    )
    (oto_dir / "oto.ini").write_text("a.wav=a,0,0,0,0,0\n", encoding="utf-8")

    assert VoiceManager.find_voicebank_icon(str(oto_dir)) == ""


def test_voicebank_icon_returns_empty_for_missing_artwork(tmp_path):
    oto_dir = tmp_path / "voicebank" / "oto"
    oto_dir.mkdir(parents=True)
    (oto_dir / "oto.ini").write_text("a.wav=a,0,0,0,0,0\n", encoding="utf-8")

    assert VoiceManager.find_voicebank_icon(str(oto_dir)) == ""


def test_gallery_uses_resolved_utau_artwork_and_sizes_pixmap_to_label():
    source = Path(__file__).resolve().parents[1] / "modules" / "gui" / "main_window.py"
    contents = source.read_text(encoding="utf-8")

    assert 'getattr(self.manager, "find_voicebank_icon", None)' in contents
    assert "self.icon_label.width(), self.icon_label.height()" in contents
