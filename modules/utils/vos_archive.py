"""Portable .vos project archive reader/writer.

The archive uses ZIP's STORE method (no compression) so browser and desktop
implementations share a tiny, deterministic format without extra dependencies.
"""
from __future__ import annotations

import copy
import hashlib
import json
import mimetypes
import os
import re
import stat
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any, Mapping

FORMAT_ID = "vo-se-project"
FORMAT_VERSION = 1
MAX_ENTRIES = 2048
MAX_ENTRY_BYTES = 256 * 1024 * 1024
MAX_TOTAL_BYTES = 512 * 1024 * 1024
_ASSET_ID = re.compile(r"^[A-Za-z0-9_-]{1,96}$")
_ARCHIVE_EXT = re.compile(r"^\.[A-Za-z0-9]{1,8}$")


def _safe_archive_path(value: Any) -> str:
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value or "\x00" in value:
        raise ValueError("不正な.vos内ファイルパスです。")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("危険な.vos内ファイルパスです。")
    if value not in {"manifest.json", "project.json"} and not value.startswith("assets/audio/"):
        raise ValueError("想定外の.vos内ファイルです。")
    return value


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=".vos-", suffix=".tmp", dir=str(path.parent))
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def write_vos_project(file_path: str | os.PathLike[str], project_data: Mapping[str, Any]) -> None:
    """Write a .vos archive and include referenced wave-track files when available."""
    if not isinstance(project_data, Mapping):
        raise ValueError("プロジェクトデータの形式が不正です。")
    data = copy.deepcopy(dict(project_data))
    project_uuid = data.pop("_vos_project_uuid", None)
    data.pop("_google_drive_base_snapshot_id", None)
    if project_uuid is None:
        project_uuid = str(uuid.uuid4())
    if not isinstance(project_uuid, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,80}", project_uuid):
        raise ValueError(".vosのプロジェクトIDが不正です。")
    tracks = data.get("tracks", [])
    if not isinstance(tracks, list):
        raise ValueError("tracksは配列である必要があります。")

    assets: list[dict[str, Any]] = []
    asset_entries: dict[str, bytes] = {}
    total_asset_bytes = 0
    for index, track in enumerate(tracks):
        if not isinstance(track, dict):
            raise ValueError(f"Track {index + 1} の形式が不正です。")
        if str(track.get("type", track.get("track_type", "vocal"))).lower() != "wave":
            # UTAU voicebanks are represented by identity metadata, never machine-local paths.
            track.pop("asset_id", None)
            track.pop("audio_path", None)
            continue
        source = str(track.get("audio_path", "") or "").strip()
        if not source:
            track.pop("asset_id", None)
            continue
        source_path = Path(source).expanduser()
        if not source_path.is_file():
            raise ValueError(f"音声素材が見つからないため.vosを保存できません: {source}")
        size = source_path.stat().st_size
        if size > MAX_ENTRY_BYTES:
            raise ValueError(f"音声素材が大きすぎます: {source_path.name}")
        if total_asset_bytes + size > MAX_TOTAL_BYTES:
            raise ValueError(".vos全体の素材サイズが上限を超えています。")
        audio = source_path.read_bytes()
        total_asset_bytes += len(audio)
        digest = _sha256(audio)
        extension = source_path.suffix.lower()
        if not _ARCHIVE_EXT.fullmatch(extension):
            extension = ".bin"
        asset_id = f"audio_{digest[:24]}"
        archive_path = _safe_archive_path(f"assets/audio/{digest}{extension}")
        if asset_id not in asset_entries:
            asset_entries[asset_id] = audio
            assets.append({
                "id": asset_id,
                "path": archive_path,
                "media_type": mimetypes.guess_type(source_path.name)[0] or "application/octet-stream",
                "size": len(audio),
                "sha256": digest,
                "file_name": source_path.name,
            })
        track["asset_id"] = asset_id
        track["audio_path"] = ""

    project_bytes = json.dumps(
        data, ensure_ascii=False, indent=2, allow_nan=False
    ).encode("utf-8")
    if len(project_bytes) > MAX_ENTRY_BYTES:
        raise ValueError("プロジェクトデータが大きすぎます。")
    manifest = {
        "format": FORMAT_ID,
        "format_version": FORMAT_VERSION,
        "project_uuid": project_uuid,
        "created_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
        "assets": assets,
    }
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

    total_size = len(project_bytes) + len(manifest_bytes) + sum(map(len, asset_entries.values()))
    if total_size > MAX_TOTAL_BYTES or len(assets) + 2 > MAX_ENTRIES:
        raise ValueError(".vos全体のサイズまたはファイル数が上限を超えています。")

    target = Path(file_path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_STORED, allowZip64=False) as archive:
            archive.writestr("manifest.json", manifest_bytes, compress_type=zipfile.ZIP_STORED)
            archive.writestr("project.json", project_bytes, compress_type=zipfile.ZIP_STORED)
            for asset in assets:
                archive.writestr(asset["path"], asset_entries[asset["id"]], compress_type=zipfile.ZIP_STORED)
        with temporary.open("rb+") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def read_vos_project(
    file_path: str | os.PathLike[str],
    *,
    asset_cache_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Validate a .vos archive and return project JSON with extracted wave assets."""
    target = Path(file_path)
    try:
        archive = zipfile.ZipFile(target, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise ValueError(f".vos ZIPを開けません: {exc}") from exc

    with archive:
        infos = archive.infolist()
        if len(infos) < 2 or len(infos) > MAX_ENTRIES:
            raise ValueError(".vos内のファイル数が不正です。")
        entries: dict[str, zipfile.ZipInfo] = {}
        total_size = 0
        for info in infos:
            name = _safe_archive_path(info.filename)
            if name in entries or info.is_dir():
                raise ValueError(".vos内に重複ファイルまたはディレクトリエントリがあります。")
            if info.flag_bits & 0x0009 or info.compress_type != zipfile.ZIP_STORED:
                raise ValueError("暗号化、data descriptor、または未対応の圧縮方式を含む.vosです。")
            if info.extra or info.comment:
                raise ValueError("未対応のZIP追加フィールドを含む.vosです。")
            mode = (info.external_attr >> 16) & 0xFFFF
            if mode and stat.S_ISLNK(mode):
                raise ValueError("シンボリックリンクを含む.vosは開けません。")
            if info.file_size > MAX_ENTRY_BYTES or info.compress_size != info.file_size:
                raise ValueError(".vos内のファイルサイズが不正です。")
            total_size += info.file_size
            if total_size > MAX_TOTAL_BYTES:
                raise ValueError(".vos展開後のサイズが上限を超えています。")
            entries[name] = info

        if "manifest.json" not in entries or "project.json" not in entries:
            raise ValueError(".vosに必要なJSONファイルがありません。")
        manifest = json.loads(archive.read(entries["manifest.json"]).decode("utf-8"))
        project = json.loads(archive.read(entries["project.json"]).decode("utf-8"))
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT_ID or manifest.get("format_version") != FORMAT_VERSION:
            raise ValueError("未対応の.vos形式です。")
        if not isinstance(project, dict) or not isinstance(project.get("tracks", []), list):
            raise ValueError("プロジェクトJSONの形式が不正です。")
        for track in project.get("tracks", []):
            if not isinstance(track, dict):
                raise ValueError("トラックデータの形式が不正です。")
            for key in ("audio_path", "audio_url", "sourcePath", "audioUrl"):
                if isinstance(track.get(key), str) and track[key].strip():
                    raise ValueError(".vosにローカルファイルパスまたはブラウザURLが含まれています。")
        asset_specs = manifest.get("assets")
        if not isinstance(asset_specs, list) or len(asset_specs) > MAX_ENTRIES - 2:
            raise ValueError("素材マニフェストが不正です。")

        expected_paths = {"manifest.json", "project.json"}
        assets_by_id: dict[str, tuple[dict[str, Any], bytes]] = {}
        for item in asset_specs:
            if not isinstance(item, dict):
                raise ValueError("素材マニフェストの項目が不正です。")
            asset_id = item.get("id")
            path = _safe_archive_path(item.get("path"))
            if not isinstance(asset_id, str) or not _ASSET_ID.fullmatch(asset_id):
                raise ValueError("素材IDが不正です。")
            if not path.startswith("assets/audio/") or path in expected_paths or asset_id in assets_by_id:
                raise ValueError("素材IDまたは素材パスが重複しています。")
            expected_paths.add(path)
            info = entries.get(path)
            if info is None:
                raise ValueError(f"素材ファイルが見つかりません: {path}")
            raw = archive.read(info)
            if item.get("size") != len(raw) or item.get("sha256") != _sha256(raw):
                raise ValueError(f"音声素材のSHA-256またはサイズ検証に失敗しました: {path}")
            assets_by_id[asset_id] = (item, raw)

        if set(entries) != expected_paths:
            raise ValueError("マニフェストに記載されていないファイルが.vosに含まれています。")

    project_uuid = str(manifest.get("project_uuid", ""))
    if not re.fullmatch(r"[A-Za-z0-9-]{1,80}", project_uuid):
        raise ValueError(".vosのプロジェクトIDが不正です。")
    cache_root = Path(asset_cache_dir).expanduser() if asset_cache_dir else (
        Path(tempfile.gettempdir()) / "VO-SE Project" / "vos-assets" / project_uuid
    )
    for track in project.get("tracks", []):
        if not isinstance(track, dict):
            raise ValueError("トラックデータの形式が不正です。")
        asset_id = track.get("asset_id")
        if not asset_id:
            continue
        if asset_id not in assets_by_id:
            raise ValueError(f"トラックが存在しない音声素材を参照しています: {asset_id}")
        item, raw = assets_by_id[asset_id]
        extension = Path(str(item["path"])).suffix
        output = cache_root / f"{item['sha256']}{extension}"
        if not output.is_file() or output.stat().st_size != len(raw) or _sha256(output.read_bytes()) != item["sha256"]:
            _write_atomic(output, raw)
        track["audio_path"] = str(output)
    project["_vos_project_uuid"] = project_uuid
    return project
