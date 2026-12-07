import assert from 'node:assert/strict';
import test from 'node:test';
import { GoogleDriveClient } from '../assets/src/utils/googleDriveClient.js';

function jsonResponse(payload, { status = 200 } = {}) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

test('Drive client creates a visible VO-SE Projects folder when missing', async () => {
  const calls = [];
  const client = new GoogleDriveClient({
    accessToken: 'test-token',
    fetchImpl: async (url, options = {}) => {
      calls.push({ url: String(url), options });
      if (String(url).includes('/files?')) return jsonResponse({ files: [] });
      return jsonResponse({ id: 'folder-1', name: 'VO-SE Projects', mimeType: 'application/vnd.google-apps.folder' });
    },
  });

  assert.equal(await client.ensureProjectFolder(), 'folder-1');
  assert.equal(calls.length, 2);
  assert.match(calls[0].url, /mimeType/);
  assert.equal(calls[1].options.method, 'POST');
  assert.match(calls[1].options.body, /VO-SE Projects/);
});

test('Drive client lists only .vos files from the app project folder', async () => {
  const calls = [];
  const client = new GoogleDriveClient({
    accessToken: 'test-token',
    fetchImpl: async (url) => {
      calls.push(String(url));
      if (String(url).includes('/files?')) {
        const query = new URL(String(url)).searchParams.get('q') || '';
        if (query.includes('mimeType')) {
          return jsonResponse({ files: [{ id: 'folder-1', name: 'VO-SE Projects' }] });
        }
        return jsonResponse({
          files: [
            { id: 'p1', name: 'Song.vos', version: '4', modifiedTime: '2026-12-01T00:00:00Z' },
            { id: 'x1', name: 'notes.txt', version: '1' },
          ],
        });
      }
      throw new Error('Unexpected request: ' + url);
    },
  });

  const files = await client.listProjects();
  assert.equal(files.length, 1);
  assert.equal(files[0].id, 'p1');
  assert.equal(files[0].version, '4');
  assert.equal(calls.length, 2);
});

test('Drive saves create new snapshots and never issue an overwrite request', async () => {
  const calls = [];
  const client = new GoogleDriveClient({
    accessToken: 'test-token',
    fetchImpl: async (url, options = {}) => {
      calls.push({ url: String(url), options });
      if (String(url).includes('/files?')) return jsonResponse({ files: [{ id: 'folder-1', name: 'VO-SE Projects' }] });
      if (String(url).includes('/upload/drive/v3/files?')) {
        return jsonResponse({ id: 'snapshot-1', name: 'Song.vos', version: '1' });
      }
      throw new Error('Unexpected request: ' + url);
    },
  });

  const saved = await client.saveProject({ name: 'Song.vos', blob: new Blob(['vos']) });
  assert.equal(saved.id, 'snapshot-1');
  assert.equal(calls.length, 2);
  assert.equal(calls[1].options.method, 'POST');
  assert.match(calls[1].url, /uploadType=multipart/);
  assert.equal(calls.some((call) => call.options.method === 'PATCH' || call.options.method === 'PUT'), false);
});

test('Drive client requires a safe .vos filename and bounded non-empty Blob', async () => {
  const client = new GoogleDriveClient({ accessToken: 'test-token', fetchImpl: async () => jsonResponse({}) });
  await assert.rejects(client.saveProject({ name: '../notes.txt', blob: new Blob(['x']) }));
  await assert.rejects(client.saveProject({ name: 'empty.vos', blob: new Blob([]) }));
  await assert.rejects(client.saveProject({ name: 'bad/name.vos', blob: new Blob(['x']) }));
});

test('Drive API 401 errors are surfaced as reconnect requests', async () => {
  const client = new GoogleDriveClient({
    accessToken: 'expired',
    fetchImpl: async () => new Response('{}', { status: 401 }),
  });
  await assert.rejects(
    client.listFiles('trashed = false'),
    (error) => error.code === 'AUTH_EXPIRED' && /再接続/.test(error.message)
  );
});
