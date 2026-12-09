from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from modules.utils.vos_archive import read_vos_project, write_vos_project


pytestmark = pytest.mark.smoke


def test_vos_round_trip_includes_user_wave_assets(tmp_path: Path) -> None:
    audio_path = tmp_path / "user-recording.wav"
    audio_bytes = b"RIFF\x04\x00\x00\x00WAVE"
    audio_path.write_bytes(audio_bytes)
    project = {
        "project_name": "Cross-platform",
        "tempo": 128,
        "tracks": [
            {"name": "Vocal", "type": "vocal", "voicebank_name": "Teto", "notes": []},
            {"name": "Recording", "type": "wave", "audio_path": str(audio_path), "notes": []},
        ],
        "effect_chain": [],
        "parameters": {},
    }
    archive_path = tmp_path / "song.vos"
    write_vos_project(archive_path, project)

    with zipfile.ZipFile(archive_path) as archive:
        assert set(archive.namelist()) == {
            "manifest.json", "project.json",
            next(name for name in archive.namelist() if name.startswith("assets/audio/")),
        }
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["format"] == "vo-se-project"
        assert manifest["format_version"] == 1
        assert manifest["assets"][0]["sha256"] == hashlib.sha256(audio_bytes).hexdigest()

    restored = read_vos_project(archive_path, asset_cache_dir=tmp_path / "cache")
    assert restored["project_name"] == "Cross-platform"
    assert restored["tracks"][0]["voicebank_name"] == "Teto"
    restored_audio = Path(restored["tracks"][1]["audio_path"])
    assert restored_audio.read_bytes() == audio_bytes
    assert restored["tracks"][1]["asset_id"]


def test_vos_does_not_package_voicebank_paths(tmp_path: Path) -> None:
    voicebank_wav = tmp_path / "voice.wav"
    voicebank_wav.write_bytes(b"voicebank-data")
    project = {
        "tracks": [
            {"type": "vocal", "audio_path": str(voicebank_wav), "voicebank_name": "Licensed voice"},
        ],
    }
    archive_path = tmp_path / "voice.vos"
    write_vos_project(archive_path, project)
    with zipfile.ZipFile(archive_path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["assets"] == []
    with zipfile.ZipFile(archive_path) as archive:
        packaged_project = json.loads(archive.read("project.json"))
    assert "audio_path" not in packaged_project["tracks"][0]


def test_vos_rejects_path_traversal(tmp_path: Path) -> None:
    path = tmp_path / "unsafe.vos"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("manifest.json", json.dumps({
            "format": "vo-se-project", "format_version": 1,
            "project_uuid": "unsafe", "assets": [],
        }))
        archive.writestr("project.json", json.dumps({"tracks": []}))
        archive.writestr("../outside.txt", "not allowed")
    with pytest.raises(ValueError, match="危険|不正|想定外"):
        read_vos_project(path, asset_cache_dir=tmp_path / "cache")


def test_vos_rejects_checksum_mismatch(tmp_path: Path) -> None:
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"original-data")
    archive_path = tmp_path / "checksum.vos"
    write_vos_project(archive_path, {
        "tracks": [{"type": "wave", "audio_path": str(audio_path)}],
    })
    with zipfile.ZipFile(archive_path, "r") as source:
        manifest = source.read("manifest.json")
        project = source.read("project.json")
        asset_name = next(name for name in source.namelist() if name.startswith("assets/audio/"))
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_STORED) as target:
        target.writestr("manifest.json", manifest)
        target.writestr("project.json", project)
        target.writestr(asset_name, b"tampered-data")
    with pytest.raises(ValueError, match="SHA-256|サイズ検証"):
        read_vos_project(archive_path, asset_cache_dir=tmp_path / "cache")


def test_vos_rejects_compressed_entries(tmp_path: Path) -> None:
    path = tmp_path / "compressed.vos"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", "{}")
        archive.writestr("project.json", '{"tracks":[]}')
    with pytest.raises(ValueError, match="圧縮方式"):
        read_vos_project(path)


def test_vos_rejects_non_portable_paths_inside_project_json(tmp_path: Path) -> None:
    path = tmp_path / "local-path.vos"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("manifest.json", json.dumps({
            "format": "vo-se-project", "format_version": 1,
            "project_uuid": "localpath", "assets": [],
        }))
        archive.writestr("project.json", json.dumps({
            "tracks": [{"type": "wave", "audio_path": "/Users/example/recording.wav"}],
        }))
    with pytest.raises(ValueError, match="ローカルファイルパス"):
        read_vos_project(path, asset_cache_dir=tmp_path / "cache")


def test_vos_preserves_project_uuid_but_does_not_package_drive_snapshot_metadata(tmp_path: Path) -> None:
    project_uuid = "stable-project-uuid-42"
    archive_path = tmp_path / "identity.vos"
    write_vos_project(archive_path, {
        "_vos_project_uuid": project_uuid,
        "_google_drive_base_snapshot_id": "drive-private-snapshot-id",
        "tracks": [{"name": "Vocal", "type": "vocal", "notes": []}],
    })

    with zipfile.ZipFile(archive_path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        payload = json.loads(archive.read("project.json"))
    assert manifest["project_uuid"] == project_uuid
    assert "_vos_project_uuid" not in payload
    assert "_google_drive_base_snapshot_id" not in payload

    restored = read_vos_project(archive_path, asset_cache_dir=tmp_path / "cache")
    assert restored["_vos_project_uuid"] == project_uuid
    assert "_google_drive_base_snapshot_id" not in restored
