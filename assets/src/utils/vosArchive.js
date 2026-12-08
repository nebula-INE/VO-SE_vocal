const FORMAT_ID = 'vo-se-project';
const FORMAT_VERSION = 1;
const MAX_ENTRIES = 2048;
const MAX_ENTRY_BYTES = 256 * 1024 * 1024;
const MAX_TOTAL_BYTES = 512 * 1024 * 1024;

const encoder = new TextEncoder();
const decoder = new TextDecoder('utf-8', { fatal: true });

const crcTable = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n += 1) {
    let value = n;
    for (let bit = 0; bit < 8; bit += 1) {
      value = (value & 1) ? (0xedb88320 ^ (value >>> 1)) : (value >>> 1);
    }
    table[n] = value >>> 0;
  }
  return table;
})();

function crc32(bytes) {
  let crc = 0xffffffff;
  for (const byte of bytes) crc = crcTable[(crc ^ byte) & 0xff] ^ (crc >>> 8);
  return (crc ^ 0xffffffff) >>> 0;
}

function concatBytes(parts) {
  const length = parts.reduce((sum, part) => sum + part.length, 0);
  const result = new Uint8Array(length);
  let offset = 0;
  for (const part of parts) {
    result.set(part, offset);
    offset += part.length;
  }
  return result;
}

function safeArchivePath(path) {
  if (typeof path !== 'string' || !path || path.startsWith('/') || path.includes('\\') || path.includes('\0')) {
    throw new Error('Invalid .vos archive path');
  }
  const segments = path.split('/');
  if (segments.some((segment) => !segment || segment === '.' || segment === '..')) {
    throw new Error('Unsafe .vos archive path');
  }
  if (path !== 'manifest.json' && path !== 'project.json' && !path.startsWith('assets/audio/')) {
    throw new Error('Unexpected .vos archive entry');
  }
  return path;
}

function safeAssetId(value) {
  if (typeof value !== 'string' || !/^[A-Za-z0-9_-]{1,96}$/.test(value)) {
    throw new Error('Invalid .vos asset ID');
  }
  return value;
}

function extensionFromName(fileName) {
  const match = typeof fileName === 'string' ? fileName.match(/\.([A-Za-z0-9]{1,8})$/) : null;
  return match ? '.' + match[1].toLowerCase() : '.bin';
}

async function sha256(bytes) {
  if (!globalThis.crypto?.subtle) {
    throw new Error('この環境ではSHA-256検証を利用できません。安全な接続で再試行してください。');
  }
  const digest = await globalThis.crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('');
}

function writeStoredZip(entries) {
  if (entries.length > MAX_ENTRIES) throw new Error('.vosのファイル数が上限を超えています。');
  const localParts = [];
  const centralParts = [];
  let localOffset = 0;
  let totalSize = 0;

  for (const entry of entries) {
    const name = encoder.encode(safeArchivePath(entry.path));
    const data = entry.data instanceof Uint8Array ? entry.data : new Uint8Array(entry.data);
    if (data.length > MAX_ENTRY_BYTES) throw new Error('.vos内のファイルが大きすぎます。');
    totalSize += data.length;
    if (totalSize > MAX_TOTAL_BYTES) throw new Error('.vos全体のサイズが上限を超えています。');
    if (name.length > 0xffff || data.length > 0xffffffff || localOffset > 0xffffffff) {
      throw new Error('ZIP64形式のファイルにはまだ対応していません。');
    }
    const crc = crc32(data);
    const local = new Uint8Array(30 + name.length);
    const localView = new DataView(local.buffer);
    localView.setUint32(0, 0x04034b50, true);
    localView.setUint16(4, 20, true);
    localView.setUint16(6, 0x0800, true);
    localView.setUint16(8, 0, true);
    localView.setUint16(10, 0, true);
    localView.setUint16(12, 0, true);
    localView.setUint32(14, crc, true);
    localView.setUint32(18, data.length, true);
    localView.setUint32(22, data.length, true);
    localView.setUint16(26, name.length, true);
    localView.setUint16(28, 0, true);
    local.set(name, 30);
    localParts.push(local, data);

    const central = new Uint8Array(46 + name.length);
    const centralView = new DataView(central.buffer);
    centralView.setUint32(0, 0x02014b50, true);
    centralView.setUint16(4, 20, true);
    centralView.setUint16(6, 20, true);
    centralView.setUint16(8, 0x0800, true);
    centralView.setUint16(10, 0, true);
    centralView.setUint16(12, 0, true);
    centralView.setUint16(14, 0, true);
    centralView.setUint32(16, crc, true);
    centralView.setUint32(20, data.length, true);
    centralView.setUint32(24, data.length, true);
    centralView.setUint16(28, name.length, true);
    centralView.setUint16(30, 0, true);
    centralView.setUint16(32, 0, true);
    centralView.setUint16(34, 0, true);
    centralView.setUint16(36, 0, true);
    centralView.setUint32(38, 0, true);
    centralView.setUint32(42, localOffset, true);
    central.set(name, 46);
    centralParts.push(central);
    localOffset += local.length + data.length;
  }

  const centralDirectory = concatBytes(centralParts);
  if (localOffset > 0xffffffff || centralDirectory.length > 0xffffffff) {
    throw new Error('ZIP64形式のファイルにはまだ対応していません。');
  }
  const end = new Uint8Array(22);
  const view = new DataView(end.buffer);
  view.setUint32(0, 0x06054b50, true);
  view.setUint16(4, 0, true);
  view.setUint16(6, 0, true);
  view.setUint16(8, entries.length, true);
  view.setUint16(10, entries.length, true);
  view.setUint32(12, centralDirectory.length, true);
  view.setUint32(16, localOffset, true);
  view.setUint16(20, 0, true);
  return concatBytes([...localParts, centralDirectory, end]);
}

function readStoredZip(input) {
  const bytes = input instanceof Uint8Array ? input : new Uint8Array(input);
  if (bytes.length < 22 || bytes.length > MAX_TOTAL_BYTES + 1024 * 1024) {
    throw new Error('不正な、または大きすぎる.vosファイルです。');
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const minOffset = Math.max(0, bytes.length - 22 - 0xffff);
  let endOffset = -1;
  for (let offset = bytes.length - 22; offset >= minOffset; offset -= 1) {
    if (view.getUint32(offset, true) === 0x06054b50) {
      endOffset = offset;
      break;
    }
  }
  if (endOffset < 0) throw new Error('ZIP終了レコードが見つかりません。');

  const diskNumber = view.getUint16(endOffset + 4, true);
  const centralDisk = view.getUint16(endOffset + 6, true);
  const diskEntries = view.getUint16(endOffset + 8, true);
  const entryCount = view.getUint16(endOffset + 10, true);
  const centralSize = view.getUint32(endOffset + 12, true);
  const centralOffset = view.getUint32(endOffset + 16, true);
  const commentLength = view.getUint16(endOffset + 20, true);
  if (diskNumber !== 0 || centralDisk !== 0 || diskEntries !== entryCount
    || entryCount < 2 || entryCount > MAX_ENTRIES
    || endOffset + 22 + commentLength !== bytes.length
    || centralOffset + centralSize !== endOffset) {
    throw new Error('未対応または不正なZIP構造です。');
  }

  const entries = new Map();
  const ranges = [];
  let cursor = centralOffset;
  let totalSize = 0;
  for (let index = 0; index < entryCount; index += 1) {
    if (cursor + 46 > endOffset || view.getUint32(cursor, true) !== 0x02014b50) {
      throw new Error('ZIP中央ディレクトリが破損しています。');
    }
    const flags = view.getUint16(cursor + 8, true);
    const method = view.getUint16(cursor + 10, true);
    const crc = view.getUint32(cursor + 16, true);
    const compressedSize = view.getUint32(cursor + 20, true);
    const uncompressedSize = view.getUint32(cursor + 24, true);
    const nameLength = view.getUint16(cursor + 28, true);
    const extraLength = view.getUint16(cursor + 30, true);
    const entryCommentLength = view.getUint16(cursor + 32, true);
    const diskStart = view.getUint16(cursor + 34, true);
    const localOffset = view.getUint32(cursor + 42, true);
    const recordEnd = cursor + 46 + nameLength + extraLength + entryCommentLength;
    if (recordEnd > endOffset || (flags & 0x0009) !== 0
      || method !== 0 || diskStart !== 0 || extraLength !== 0 || entryCommentLength !== 0
      || compressedSize !== uncompressedSize || uncompressedSize > MAX_ENTRY_BYTES
      || localOffset >= centralOffset) {
      throw new Error('圧縮方式、暗号化、またはZIPエントリが未対応です。');
    }
    const nameBytes = bytes.subarray(cursor + 46, cursor + 46 + nameLength);
    if ((flags & 0x0800) === 0 && nameBytes.some((byte) => byte > 0x7f)) {
      throw new Error('UTF-8フラグのないZIPに非ASCIIファイル名があります。');
    }
    const name = decoder.decode(nameBytes);
    safeArchivePath(name);
    if (entries.has(name)) throw new Error('ZIP内に重複ファイルがあります。');
    totalSize += uncompressedSize;
    if (totalSize > MAX_TOTAL_BYTES) throw new Error('ZIP展開後サイズが上限を超えています。');

    if (localOffset + 30 > centralOffset || view.getUint32(localOffset, true) !== 0x04034b50) {
      throw new Error('ZIPローカルヘッダーが不正です。');
    }
    const localFlags = view.getUint16(localOffset + 6, true);
    const localMethod = view.getUint16(localOffset + 8, true);
    const localCrc = view.getUint32(localOffset + 14, true);
    const localCompressed = view.getUint32(localOffset + 18, true);
    const localUncompressed = view.getUint32(localOffset + 22, true);
    const localNameLength = view.getUint16(localOffset + 26, true);
    const localExtraLength = view.getUint16(localOffset + 28, true);
    const dataOffset = localOffset + 30 + localNameLength + localExtraLength;
    const dataEnd = dataOffset + compressedSize;
    const localName = decoder.decode(bytes.subarray(localOffset + 30, localOffset + 30 + localNameLength));
    if (localFlags !== flags || localMethod !== method || localCrc !== crc
      || localCompressed !== compressedSize || localUncompressed !== uncompressedSize
      || localExtraLength !== 0 || localName !== name || dataEnd > centralOffset) {
      throw new Error('ZIPローカルヘッダーと中央ディレクトリが一致しません。');
    }
    const data = bytes.slice(dataOffset, dataEnd);
    if (crc32(data) !== crc) throw new Error('ZIP CRC32チェックに失敗しました。');
    ranges.push([localOffset, dataEnd]);
    entries.set(name, data);
    cursor = recordEnd;
  }
  if (cursor !== endOffset || ranges.sort((a, b) => a[0] - b[0]).some((range, index, all) =>
    index > 0 && range[0] < all[index - 1][1])) {
    throw new Error('ZIPエントリの範囲が重複または不正です。');
  }
  return entries;
}

export async function createVosArchive(projectJson, assets = [], { projectUuid = '' } = {}) {
  if (typeof projectJson !== 'string') throw new TypeError('projectJson must be a JSON string');
  const project = JSON.parse(projectJson);
  if (!project || typeof project !== 'object' || Array.isArray(project)) {
    throw new Error('プロジェクトJSONのルート形式が不正です。');
  }
  const projectTracks = project.tracks === undefined ? [] : project.tracks;
  if (!Array.isArray(projectTracks)) throw new Error('tracks must be an array');
  for (const track of projectTracks) {
    if (!track || typeof track !== 'object' || Array.isArray(track)) throw new Error('Invalid project track');
    if (['audio_path', 'audio_url', 'sourcePath', 'audioUrl'].some((key) =>
      typeof track[key] === 'string' && track[key].trim().length > 0
    )) {
      throw new Error('ローカルファイルパスやブラウザURLを.vosに保存できません。音声素材として同梱してください。');
    }
  }
  if (!Array.isArray(assets)) throw new TypeError('assets must be an array');

  const manifestAssets = [];
  const entries = [{ path: 'project.json', data: encoder.encode(projectJson) }];
  const seenIds = new Set();
  const seenPaths = new Set();
  for (const asset of assets) {
    const id = safeAssetId(asset.id);
    if (seenIds.has(id)) throw new Error('重複したasset IDがあります。');
    seenIds.add(id);
    const extension = extensionFromName(asset.fileName);
    const path = safeArchivePath(`assets/audio/${id}${extension}`);
    if (seenPaths.has(path)) throw new Error('重複したassetパスがあります。');
    seenPaths.add(path);
    const data = asset.data instanceof Uint8Array ? asset.data : new Uint8Array(asset.data);
    const digest = await sha256(data);
    manifestAssets.push({
      id,
      path,
      media_type: String(asset.mediaType || 'application/octet-stream'),
      size: data.length,
      sha256: digest,
      file_name: String(asset.fileName || id),
    });
    entries.push({ path, data });
  }

  for (const track of Array.isArray(project.tracks) ? project.tracks : []) {
    if (track && typeof track.asset_id === 'string' && track.asset_id && !seenIds.has(track.asset_id)) {
      throw new Error(`参照先の音声素材がありません: ${track.asset_id}`);
    }
  }
  const safeProjectUuid = typeof projectUuid === 'string' && /^[A-Za-z0-9-]{1,80}$/.test(projectUuid)
    ? projectUuid
    : (globalThis.crypto?.randomUUID?.() || `vos-${Date.now()}-${Math.random().toString(16).slice(2)}`);
  const manifest = {
    format: FORMAT_ID,
    format_version: FORMAT_VERSION,
    project_uuid: safeProjectUuid,
    created_at: new Date().toISOString(),
    assets: manifestAssets,
  };
  entries.unshift({ path: 'manifest.json', data: encoder.encode(JSON.stringify(manifest, null, 2)) });
  return writeStoredZip(entries);
}

export async function parseVosArchive(input) {
  const entries = readStoredZip(input);
  const manifestBytes = entries.get('manifest.json');
  const projectBytes = entries.get('project.json');
  if (!manifestBytes || !projectBytes) throw new Error('.vosにmanifest.jsonまたはproject.jsonがありません。');
  let manifest;
  let project;
  try {
    manifest = JSON.parse(decoder.decode(manifestBytes));
    project = JSON.parse(decoder.decode(projectBytes));
  } catch (error) {
    throw new Error(`.vos内のJSONを解析できません: ${error instanceof Error ? error.message : String(error)}`);
  }
  if (!manifest || manifest.format !== FORMAT_ID || manifest.format_version !== FORMAT_VERSION
    || typeof manifest.project_uuid !== 'string' || !/^[A-Za-z0-9-]{1,80}$/.test(manifest.project_uuid)
    || !Array.isArray(manifest.assets) || !project || typeof project !== 'object' || Array.isArray(project)) {
    throw new Error('未対応の.vos形式、またはマニフェストが不正です。');
  }
  if (manifest.assets.length > MAX_ENTRIES - 2) throw new Error('.vos内の素材数が上限を超えています。');
  for (const track of Array.isArray(project.tracks) ? project.tracks : []) {
    if (!track || typeof track !== 'object' || Array.isArray(track)) throw new Error('トラックデータの形式が不正です。');
    if (['audio_path', 'audio_url', 'sourcePath', 'audioUrl'].some((key) =>
      typeof track[key] === 'string' && track[key].trim().length > 0
    )) {
      throw new Error('.vosにローカルファイルパスまたはブラウザURLが含まれています。');
    }
  }

  const assets = new Map();
  const declaredPaths = new Set(['manifest.json', 'project.json']);
  for (const item of manifest.assets) {
    if (!item || typeof item !== 'object') throw new Error('素材マニフェストが不正です。');
    const id = safeAssetId(item.id);
    const path = safeArchivePath(item.path);
    if (!path.startsWith('assets/audio/') || assets.has(id) || declaredPaths.has(path)) {
      throw new Error('素材IDまたは素材パスが重複しています。');
    }
    declaredPaths.add(path);
    const data = entries.get(path);
    if (!data || !Number.isSafeInteger(item.size) || item.size !== data.length
      || typeof item.sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(item.sha256)) {
      throw new Error(`素材ファイルのサイズまたはメタデータが不正です: ${id}`);
    }
    if (await sha256(data) !== item.sha256) throw new Error(`素材のSHA-256検証に失敗しました: ${id}`);
    assets.set(id, {
      id,
      fileName: String(item.file_name || id),
      mediaType: String(item.media_type || 'application/octet-stream'),
      data,
    });
  }
  if (entries.size !== declaredPaths.size || [...entries.keys()].some((path) => !declaredPaths.has(path))) {
    throw new Error('マニフェストにないファイルが.vosに含まれています。');
  }
  for (const track of Array.isArray(project.tracks) ? project.tracks : []) {
    if (track?.asset_id && !assets.has(track.asset_id)) {
      throw new Error(`トラックが存在しない音声素材を参照しています: ${track.asset_id}`);
    }
  }
  return {
    projectJson: decoder.decode(projectBytes),
    project,
    manifest,
    assets,
  };
}
