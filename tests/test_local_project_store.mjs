import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const store = fs.readFileSync(path.join(root, 'assets', 'src', 'utils', 'localProjectStore.js'), 'utf8');

test('local project store uses IndexedDB and a versioned recovery snapshot', () => {
  assert.match(store, /indexedDB\.open\(DATABASE_NAME, DATABASE_VERSION\)/);
  assert.match(store, /schemaVersion !== 1/);
  assert.match(store, /objectStore\(STORE_NAME\)\.put\(record\)/);
  assert.match(store, /objectStore\(STORE_NAME\)\.get\(ACTIVE_SNAPSHOT_ID\)/);
  assert.match(store, /objectStore\(STORE_NAME\)\.delete\(ACTIVE_SNAPSHOT_ID\)/);
});

test('local project store retains audio Blobs and enforces storage safety limits', () => {
  assert.match(store, /asset\.blob instanceof Blob/);
  assert.match(store, /MAX_ASSET_BYTES/);
  assert.match(store, /MAX_TOTAL_BYTES/);
  assert.match(store, /assetIds\.has\(asset\.id\)/);
});

test('production Web entry registers a scoped offline service worker', () => {
  const main = fs.readFileSync(path.join(root, 'assets', 'src', 'main.tsx'), 'utf8');
  const serviceWorker = fs.readFileSync(path.join(root, 'public', 'sw.js'), 'utf8');
  assert.match(main, /import\.meta\.env\.PROD/);
  assert.match(main, /serviceWorker\.register\('\/sw\.js'/);
  assert.match(serviceWorker, /request\.mode === 'navigate'/);
  assert.match(serviceWorker, /pathname\.startsWith\('\/api\/'\)/);
  assert.match(serviceWorker, /precacheBuildAssets/);
  assert.ok(serviceWorker.includes("'/wasm/vose_core.wasm'"));
  assert.ok(serviceWorker.includes('/vose-build-manifest.json'));
});

test('Web app manifest exposes a local-first standalone app identity', () => {
  const manifest = JSON.parse(fs.readFileSync(path.join(root, 'public', 'manifest.webmanifest'), 'utf8'));
  assert.equal(manifest.name, 'VO-SE Pro Vocal Synthesizer');
  assert.equal(manifest.display, 'standalone');
  assert.equal(manifest.start_url, '/');
});

test('local project snapshots validate asset references and reject machine paths', () => {
  assert.match(store, /track\.asset_id && !assetIds\.has\(track\.asset_id\)/);
  assert.match(store, /端末固有のファイルパス/);
  assert.match(store, /Date\.parse\(snapshot\.savedAt\)/);
});

test('Vite publishes a build manifest for complete offline chunk precaching', () => {
  const vite = fs.readFileSync(path.join(root, 'vite.config.ts'), 'utf8');
  assert.ok(vite.includes("manifest: 'vose-build-manifest.json'"));
});

test('local recovery accepts and validates Drive project linkage metadata', () => {
  assert.ok(store.includes('snapshot.projectUuid'));
  assert.ok(store.includes('snapshot.driveBaseSnapshotId'));
  assert.ok(store.includes('A-Za-z0-9-]{1,80}'));
});
