import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';
import test from 'node:test';
import { createVosArchive, parseVosArchive } from '../assets/src/utils/vosArchive.js';

if (!globalThis.crypto) Object.defineProperty(globalThis, 'crypto', { value: webcrypto });

test('creates and reads a .vos archive with a portable project manifest', async () => {
  const project = {
    project_name: 'Portable Song',
    tempo: 120,
    tracks: [{ web_track_id: 'wave-1', type: 'wave', asset_id: 'wave-1' }],
  };
  const audio = new TextEncoder().encode('sample-wave-data');
  const archive = await createVosArchive(JSON.stringify(project), [{
    id: 'wave-1',
    fileName: 'recording.wav',
    mediaType: 'audio/wav',
    data: audio,
  }]);
  assert.deepEqual(Array.from(archive.slice(0, 4)), [0x50, 0x4b, 0x03, 0x04]);

  const parsed = await parseVosArchive(archive);
  assert.equal(parsed.project.project_name, 'Portable Song');
  assert.equal(parsed.manifest.format, 'vo-se-project');
  assert.equal(parsed.manifest.format_version, 1);
  assert.equal(parsed.assets.get('wave-1').fileName, 'recording.wav');
  assert.deepEqual(parsed.assets.get('wave-1').data, audio);
});

test('rejects a .vos with a corrupted ZIP entry checksum', async () => {
  const project = { tracks: [] };
  const archive = await createVosArchive(JSON.stringify(project));
  const corrupted = archive.slice();
  const marker = new TextEncoder().encode('project.json');
  let offset = -1;
  for (let index = 0; index <= corrupted.length - marker.length; index += 1) {
    if (marker.every((byte, sub) => corrupted[index + sub] === byte)) {
      offset = index;
      break;
    }
  }
  assert.ok(offset >= 0);
  corrupted[offset + marker.length + 2] ^= 0x01;
  await assert.rejects(() => parseVosArchive(corrupted), /CRC32|JSON|破損/);
});

test('rejects a project that references an asset absent from its manifest', async () => {
  await assert.rejects(
    () => createVosArchive(JSON.stringify({ tracks: [{ asset_id: 'missing' }] })),
    /音声素材がありません/
  );
});


test('rejects non-portable local paths in project JSON', async () => {
  await assert.rejects(
    () => createVosArchive(JSON.stringify({
      tracks: [{ type: 'wave', audio_path: '/Users/example/audio.wav' }],
    })),
    /ローカルファイルパス/
  );
});

test('Web .vos archives preserve a stable project UUID across snapshots', async () => {
  const projectUuid = 'project-identity-12345678';
  const first = await createVosArchive(JSON.stringify({ tracks: [] }), [], { projectUuid });
  const second = await createVosArchive(JSON.stringify({ tracks: [{ name: 'Vocal' }] }), [], { projectUuid });
  const parsedFirst = await parseVosArchive(first);
  const parsedSecond = await parseVosArchive(second);
  assert.equal(parsedFirst.manifest.project_uuid, projectUuid);
  assert.equal(parsedSecond.manifest.project_uuid, projectUuid);
});
